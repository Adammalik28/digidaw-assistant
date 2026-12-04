#!/usr/bin/env bash
# Every test suite of Digidaw, offline (no sound, no network, nothing opened), executed in parallel
# with isolated per-suite DIGIDAW_RUNTIME_DIR and TMPDIR so suites never pollute real user data or race.
# Exit code 0 = all passed.
#   tests/run_all.sh                      all suites in parallel (default: 6 workers)
#   DIGIDAW_TEST_JOBS=1 tests/run_all.sh  serial execution
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
PY="${DIGIDAW_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/digidaw/venv}/bin/python"
JOBS="${DIGIDAW_TEST_JOBS:-6}"

RUN_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/digidaw-tests.XXXXXX")"
trap 'rm -rf "$RUN_ROOT"' EXIT

suites=(tests/test_*.py)
pids=()
active=0

run_one() {
    local idx="$1"
    local t="$2"
    local work="$RUN_ROOT/suite_$idx"
    local tmp="$work/tmp"
    mkdir -p "$work" "$tmp"
    local out rc
    out=$(env -u DIGIDAW_NO_CONSOLE \
        NO_PROXY=127.0.0.1,localhost \
        no_proxy=127.0.0.1,localhost \
        SDL_AUDIODRIVER=dummy \
        OMP_NUM_THREADS=2 \
        DIGIDAW_RUNTIME_DIR="$work/runtime" \
        TMPDIR="$tmp" \
        PYTHONPATH=. \
        timeout 300 "$PY" "$t" 2>&1)
    rc=$?
    printf '%s\n' "$out" >"$work/out.txt"
    if [[ $rc -eq 0 ]] && grep -q "semua lulus" "$work/out.txt"; then
        echo "0" >"$work/rc"
    else
        echo "1" >"$work/rc"
    fi
}

for idx in "${!suites[@]}"; do
    run_one "$idx" "${suites[$idx]}" &
    pids+=("$!")
    ((active++))
    if (( active >= JOBS )); then
        wait -n 2>/dev/null || wait "${pids[0]}"
        ((active--))
    fi
done
wait

failed=()
for idx in "${!suites[@]}"; do
    t="${suites[$idx]}"
    work="$RUN_ROOT/suite_$idx"
    if [[ -f "$work/rc" && "$(cat "$work/rc")" == "0" ]]; then
        printf '  ✓ %s\n' "$t"
    else
        printf '  ✗ %s\n' "$t"
        if [[ -f "$work/out.txt" ]]; then
            grep -E "✗|Error|assert" "$work/out.txt" | head -8 | sed 's/^/      /'
        fi
        failed+=("$t")
    fi
done

if (( ${#failed[@]} )); then
    echo "GAGAL: ${failed[*]}"
    exit 1
fi
echo "semua tes lulus"
