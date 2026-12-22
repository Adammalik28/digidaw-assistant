"""Small HTTP-independent operations shared by the local Studio and voice context lookup."""
from collections import defaultdict
from pathlib import Path
import re

import config
import events
from digidaw import listening, performance, resilience, workflow


def overview():
    return dict(**performance.snapshot(), **resilience.snapshot(), workflow=workflow.review(),
                online=events.state.get("online"), status=events.state.get("status"),
                microphone=events.state.get("voice_input", {}), audio=listening.snapshot(),
                adaptive=config.ADAPTIVE_AUDIO, private=config.STT_PRIVACY_MODE,
                autoSession=config.AUTO_SESSION, smartFocus=config.SMART_FOCUS,
                model=config.LOCAL_MODEL, mode=config.BRAIN_MODE, voice=config.TTS_ENGINE)


_STOP = set("saya aku anda kami kamu yang untuk mau sedang dengan dalam pada adalah hari dari akan tentang punya atau sudah bisa supaya saja tolong minggu baru tahun".split())


def connections(rows):
    """Inverted index of significant terms shared across at least two types of local item."""
    by_term = defaultdict(list)
    for kind, label in rows:
        for term in sorted(set(re.findall(r"[^\W\d_]{4,}", label.casefold())) - _STOP):
            by_term[term].append((kind, label))
    links = []
    for term, items in by_term.items():
        if len({kind for kind, _ in items}) < 2:
            continue
        ordered = sorted(items, key=lambda x: (x[0], x[1]))
        unique = dict(ordered)
        links.append(dict(topic=term, items=list(unique.items()), count=len(ordered)))
    return sorted(links, key=lambda x: (-len(x["items"]), -x["count"], x["topic"]))


def context():
    import agenda
    import generator
    import memory
    import storage
    import workspace_sessions as ws
    facts = memory.all_facts()
    pins = workflow.pins()
    sessions = [s for s in ws.snapshot() if not s["auto"]]
    rows = [("Memori", fact) for fact in facts]
    rows += [("Sesi", s["name"]) for s in sessions]
    rows += [("Agenda", e["title"]) for _, e in agenda.upcoming(30) if e.get("title")]
    rows += [("Percakapan", name) for name in pins]
    rows += [("Dokumen", Path(r["path"]).name) for r in generator.results(50)]
    root = Path(config.PROJECTS_ROOT) if config.PROJECTS_ROOT else Path.home() / "Projects"
    for path in sorted(root.glob("*/.digidaw/project.json"))[:50]:
        meta = storage.load_json(path)
        if isinstance(meta, dict):
            rows.append(("Proyek", str(meta.get("name") or path.parent.parent.name)))
    return dict(facts=facts, sessions=sessions, pins=pins, links=connections(rows)[:50])


def change(data):
    op = data.get("op")
    if op == "profile":
        listening.save_profile(data.get("mode"))
    elif op == "checkpoint":
        resilience.checkpoint()
    elif op == "check":
        return dict(issues=resilience.check_data())
    elif op == "restore":
        result = resilience.restore(data.get("id"))
        events.emit("settings", changed=result["changed"])
        return result
    elif op in ("edit", "delete"):
        import memory
        memory.change_exact(data.get("fact"), data.get("replacement") if op == "edit" else None,
                            deleting=op == "delete")
    elif op == "unpin":
        workflow.remove_pin(_name(data))
    elif op == "forget":
        import habits
        key = _name(data)
        if not habits.forget_alias(key):
            raise ValueError("Koreksi tidak ditemukan.")
        import protocols
        events.emit("routines", items=protocols.for_hud())
    elif op in ("accept_word", "dismiss_word"):
        import experience
        import habits
        import routines
        heard, target = _name(data), _name(data, "meant")
        if not any((row["heard"], row["meant"]) == (heard, target) for row in experience.alias_suggestions()):
            raise ValueError("Saran ini sudah berubah. Muat ulang Studio.")
        if op == "accept_word":
            message = routines.teach_word(heard, target)
            if habits.learned_aliases().get(heard) != target:
                return {"message": message}
        experience.mark_reviewed(heard, target)
        return {"message": message if op == "accept_word" else "Saran diabaikan."}
    elif op == "teach":
        import routines
        return {"message": routines.teach_word(_name(data), _name(data, "meant"))}
    else:
        raise ValueError("Tindakan tidak dikenal.")
    return {}


def _name(data, key="name"):
    value = data.get(key)
    if isinstance(value, str) and value.strip() and len(value) <= 100:
        return value.strip()
    raise ValueError("Nama tidak valid.")
