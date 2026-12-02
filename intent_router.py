"""Keyword-indexed fast intent router and domain route registry for Digidaw.

Extracts mandatory literal substrings from each compiled ``FAST_ROUTES`` regular expression's
AST (via ``re._parser``) at startup and builds a 2/3-gram inverted index.

Guarantees **100% mathematical equivalence** with a linear ``for pattern, handler in FAST_ROUTES``
scan:
  - A rule ``i`` is skipped if and only if every top-level branch of ``pattern_i`` requires at
    least one ASCII literal substring ``s`` (``len(s) >= 2``) and none of those substrings occur
    in ``cmd.lower()``.
  - Candidate rules (plus any unconstrained ``always_indices``) are evaluated in strictly
    ascending rule index order, preserving exact route priority and handler fallthrough semantics.
"""

from __future__ import annotations

import re
from typing import Any, Callable

try:
    import re._parser as _re_parser
    import re._constants as _re_const
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    import sre_parse as _re_parser      # type: ignore[no-redef]
    import sre_constants as _re_const   # type: ignore[no-redef]


LITERAL = _re_const.LITERAL
SUBPATTERN = _re_const.SUBPATTERN
BRANCH = _re_const.BRANCH
MAX_REPEAT = _re_const.MAX_REPEAT
MIN_REPEAT = _re_const.MIN_REPEAT

MAX_BRANCH_ANCHORS = 96


def _ascii_runs(seq: Any) -> list[str]:
    """Collect contiguous ASCII literal runs of length >= 2 at the current concatenation level."""
    runs: list[str] = []
    buf: list[str] = []
    for op, av in seq:
        if op is LITERAL and isinstance(av, int) and 0x20 <= av <= 0x7E:
            buf.append(chr(av).lower())
        else:
            if len(buf) >= 2:
                runs.append("".join(buf))
            buf.clear()
    if len(buf) >= 2:
        runs.append("".join(buf))
    return runs


def _select_best(candidates: list[set[str]]) -> set[str] | None:
    """Choose the most selective mandatory disjunction from concatenation items."""
    if not candidates:
        return None
    # Fewer alternatives and longer minimum literal length = highest selectivity.
    return min(
        candidates,
        key=lambda s: (len(s), -min(len(x) for x in s)),
    )


def _required_anchors(seq: Any) -> set[str] | None:
    """Return a finite set S of lowercase ASCII substrings such that EVERY match of ``seq``
    contains at least one ``s in S``, or ``None`` if ``seq`` can match without one."""
    options: list[set[str]] = []

    for run in _ascii_runs(seq):
        stripped = run.strip()
        # Prefer non-whitespace-only anchors of length >= 2; keep space-padded 2-char words like "ke ".
        if len(stripped) >= 2:
            options.append({stripped})
        elif len(run) >= 2 and any(c.isalnum() for c in run):
            options.append({run})

    for op, av in seq:
        if op is SUBPATTERN:
            # av = (group, add_flags, del_flags, p)
            sub = _required_anchors(av[-1])
            if sub:
                options.append(sub)
        elif op is BRANCH:
            # av = (None, [branch1, branch2, ...])
            union: set[str] = set()
            possible = True
            for br in av[1]:
                sub = _required_anchors(br)
                if not sub:
                    possible = False
                    break
                union |= sub
                if len(union) > MAX_BRANCH_ANCHORS:
                    possible = False
                    break
            if possible and union:
                options.append(union)
        elif op in (MAX_REPEAT, MIN_REPEAT):
            # av = (min_repeat, max_repeat, item_seq)
            min_rep, _max_rep, item_seq = av
            if min_rep >= 1:
                sub = _required_anchors(item_seq)
                if sub:
                    options.append(sub)

    return _select_best(options)


def extract_pattern_anchors(pattern: re.Pattern[str]) -> set[str] | None:
    """Extract mandatory lowercase ASCII substrings for ``pattern.fullmatch``."""
    try:
        parsed = _re_parser.parse(pattern.pattern, pattern.flags)
        return _required_anchors(parsed)
    except Exception:
        return None


class RouteIndex:
    """2/3-gram inverted index over ``FAST_ROUTES`` preserving exact evaluation order."""

    def __init__(
        self,
        routes: list[tuple[re.Pattern[str], Callable[[re.Match[str]], Any]]],
        domain_groups: list[tuple[str, list[Any]]] | None = None,
    ) -> None:
        self._routes_ref = routes
        self._routes_len = len(routes)
        self._first_last = (routes[0][0] if routes else None, routes[-1][0] if routes else None)
        self.always_indices: list[int] = []
        self.gram_buckets: dict[str, list[tuple[str, int]]] = {}
        self.indexed_count = 0
        self.domains: dict[str, tuple[int, int]] = {}

        if domain_groups:
            offset = 0
            for name, group in domain_groups:
                end = offset + len(group)
                self.domains[name] = (offset, end)
                offset = end

        for idx, (pat, _handler) in enumerate(routes):
            anchors = extract_pattern_anchors(pat)
            if not anchors:
                self.always_indices.append(idx)
                continue
            self.indexed_count += 1
            for anchor in anchors:
                gram = anchor[:3] if len(anchor) >= 3 else anchor[:2]
                self.gram_buckets.setdefault(gram, []).append((anchor, idx))

    def is_valid_for(self, routes: list[tuple[re.Pattern[str], Callable[[re.Match[str]], Any]]]) -> bool:
        if routes is not self._routes_ref or len(routes) != self._routes_len:
            return False
        first_last = (routes[0][0] if routes else None, routes[-1][0] if routes else None)
        return first_last == self._first_last

    def candidate_indices(self, cmd: str) -> list[int]:
        """Return sorted rule indices whose mandatory anchors match ``cmd``."""
        low = cmd.lower()
        n = len(low)
        matched: set[int] = set(self.always_indices)
        if n >= 2:
            grams = {low[i : i + 2] for i in range(n - 1)}
            if n >= 3:
                grams.update(low[i : i + 3] for i in range(n - 2))
            buckets = self.gram_buckets
            for g in grams:
                entries = buckets.get(g)
                if entries:
                    for anchor, idx in entries:
                        if idx not in matched and anchor in low:
                            matched.add(idx)
        return sorted(matched)

    def match(
        self,
        cmd: str,
        routes: list[tuple[re.Pattern[str], Callable[[re.Match[str]], Any]]],
    ) -> tuple[Any, int] | tuple[None, int]:
        """Evaluate only candidate routes in exact priority order. Returns ``(action, checked_count)``."""
        checked = 0
        for idx in self.candidate_indices(cmd):
            pattern, handler = routes[idx]
            checked += 1
            m = pattern.fullmatch(cmd)
            if m:
                action = handler(m)
                if action:
                    return action, checked
        return None, checked

    def stats(self) -> dict[str, Any]:
        return {
            "total_routes": self._routes_len,
            "indexed_routes": self.indexed_count,
            "always_routes": len(self.always_indices),
            "gram_buckets": len(self.gram_buckets),
            "domains": dict(self.domains),
        }


_cached_index: RouteIndex | None = None


def get_index(
    routes: list[tuple[re.Pattern[str], Callable[[re.Match[str]], Any]]],
    domain_groups: list[tuple[str, list[Any]]] | None = None,
) -> RouteIndex:
    global _cached_index
    if _cached_index is None or not _cached_index.is_valid_for(routes):
        _cached_index = RouteIndex(routes, domain_groups=domain_groups)
    return _cached_index


def match_fast_route(
    cmd: str,
    routes: list[tuple[re.Pattern[str], Callable[[re.Match[str]], Any]]],
    domain_groups: list[tuple[str, list[Any]]] | None = None,
) -> Any:
    action, _checked = get_index(routes, domain_groups=domain_groups).match(cmd, routes)
    return action
