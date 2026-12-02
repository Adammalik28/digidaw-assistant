"""
Taking back what Digidaw just did: "kembalikan", "batalkan yang tadi", "balikin", and "tidak jadi" right after a deed.

A command misheard does the wrong thing ("naikkan volume ke 8" set the sound to eight percent, twice, on 13 Nov), and until now the
only way back was to know and say what it had been before. Before a skill that changes something runs, how things are is noted
(brain._logged asks snapshot); after it worked, the way back is kept for UNDO_WINDOW. "Kembalikan" takes back everything the last
command did, the newest first.

What can be taken back: the lamp (colour, mood, brightness, on/off), the volume, the screen's brightness, the fan, a song skipped
or paused, an app opened or closed, the workspace gone to, a window moved, Do Not Disturb, and "aku pergi" (the lamp and the
screen switched off for it: assist.leaving notes its own way back). What cannot (a message sent, a file deleted) is never on this
list: those ask before they act.
"""
import threading
import time

import config
import diag

T = config.USER_TITLE
UNDO_WINDOW = 10 * 60          # how long the last command can be taken back
NEVER_MIND_WINDOW = 25         # "tidak jadi" this soon after a deed takes it back; later it is only "never mind"
_lock = threading.Lock()
_done: list[dict] = []         # {"turn", "at", "tool", "label", "restore"}; the newest last
_turn = 0


def begin_turn():
    global _turn
    _turn += 1


def _lamp(args: dict):
    import smarthome
    name = args.get("name", "") or ""
    before = smarthome.state(name)
    if not before or before.get("mode") not in ("white", "colour", None) and before.get("on"):
        return None                         # (a colour show can't be put back as it was)

    def restore():
        if not before.get("on"):
            return smarthome.set_state(name, on=False, by_user=True)
        if before.get("mode") == "colour" and before.get("rgb"):
            rgb = tuple(int(before["rgb"][i:i + 2], 16) for i in (1, 3, 5))
            return smarthome.set_state(name, rgb=rgb, brightness=before.get("brightness") or 100, by_user=True)
        return smarthome.set_state(name, brightness=before.get("brightness") or 100, warmth=before.get("warmth", 0), by_user=True)
    return restore, "lampunya"


def _volume(args: dict):
    import linux_desktop as ld
    before = ld.get_volume()
    if not before:
        return None
    return (lambda: ld.set_volume(before[0])), "suaranya"


def _screen(args: dict):
    import everyday
    import linux_desktop as ld
    before = everyday._brightness_now()
    if before is None:
        return None
    return (lambda: ld.set_brightness(before)), "kecerahan layarnya"


def _fan(args: dict):
    import pc_control
    if args.get("percent", -1) in (-1, None) and not args.get("auto"):
        return None                         # only asked how it is
    before = pc_control.fan_target()
    return (lambda: pc_control.fan_speed(percent=int(before)) if before is not None else pc_control.fan_speed(auto=True)), "kipasnya"


MEDIA_BACK = {"next": ("previous", {}), "skip": ("previous", {}), "previous": ("next", {}), "prev": ("next", {}), "pause": ("play", {}),
              "stop": ("play", {}), "jeda": ("play", {}), "forward": ("rewind", None), "maju": ("rewind", None), "rewind": ("forward", None),
              "mundur": ("forward", None)}


def _media(args: dict):
    import media
    action = str(args.get("action", "")).lower().strip()
    if action in ("play", "resume", "lanjutkan", "putar"):
        if media.is_playing():
            return None                     # it was playing already: nothing changed
        return (lambda: media.media_control("pause")), "musiknya"
    back = MEDIA_BACK.get(action)
    if not back:
        return None
    again, extra = back
    seconds = {"seconds": args.get("seconds", 10)} if extra is None else {}
    return (lambda: media.media_control(again, **seconds)), "musiknya"


def _opened(args: dict):
    import persona
    import system_control as sc
    import window_manager
    name = str(args.get("name", "")).strip()
    if not name or window_manager.find_app(name):
        return None                         # it was open already: only brought to the front
    return (lambda: sc.close_application(name)), persona.brand(name)


def _closed(args: dict):
    import persona
    import system_control as sc
    import window_manager
    name = str(args.get("name", "")).strip()
    if not name or not window_manager.find_app(name):
        return None
    return (lambda: sc.open_application(name)), persona.brand(name)


def _opened_many(args: dict):
    import persona
    import system_control as sc
    import window_manager
    names = [str(n).strip() for n in (args.get("names") or []) if str(n).strip()]
    new_apps = [n for n in names if not sc._match_key(n, sc.WEBSITES) and not window_manager.find_app(n)]
    if not new_apps:
        return None
    label = " dan ".join(persona.brand(n) for n in new_apps) if len(new_apps) <= 2 else ", ".join(persona.brand(n) for n in new_apps[:-1]) + " dan " + persona.brand(new_apps[-1])
    return (lambda: [sc.close_application(n) for n in new_apps]), label


def _closed_many(args: dict):
    import persona
    import system_control as sc
    import window_manager
    names = [str(n).strip() for n in (args.get("names") or []) if str(n).strip()]
    open_apps = [n for n in names if window_manager.find_app(n)]
    if not open_apps:
        return None
    label = " dan ".join(persona.brand(n) for n in open_apps) if len(open_apps) <= 2 else ", ".join(persona.brand(n) for n in open_apps[:-1]) + " dan " + persona.brand(open_apps[-1])
    return (lambda: [sc.open_application(n) for n in open_apps]), label


def _opened_on_workspace(args: dict):
    import window_manager
    name = str(args.get("name", "")).strip()
    if name and window_manager.find_app(name):
        return _moved(args)
    return _opened(args)


def _workspace(args: dict):
    import linux_desktop as ld
    before = ld.active_workspace_id()
    if not before or str(before) == str(args.get("workspace", "")):
        return None
    return (lambda: ld.switch_workspace(str(before))), "workspace-nya"


def _moved(args: dict):
    import persona
    import window_manager
    name = str(args.get("name", "")).strip()
    window = window_manager._find(name) if name else None
    before = str(window.get("workspace", "")) if window else ""
    if not before.isdigit() or before == str(args.get("workspace", "")):
        return None
    return (lambda: window_manager.move_to_workspace(name, before)), persona.brand(name)


def _quiet(args: dict):
    import pc_control
    on = bool(args.get("on", True))
    return (lambda: pc_control.do_not_disturb(on=not on)), "mode jangan ganggu"


SNAPSHOTS = {"lamp_color": _lamp, "lamp_scene": _lamp, "lamp_brightness": _lamp, "lamp_power": _lamp, "set_volume": _volume,
             "volume_up": _volume, "volume_down": _volume, "volume_mute": _volume, "set_brightness": _screen, "brightness_step": _screen,
             "fan_speed": _fan, "media_control": _media, "open_application": _opened, "close_application": _closed,
             "open_many": _opened_many, "close_many": _closed_many, "open_on_workspace": _opened_on_workspace,
             "switch_workspace": _workspace, "move_to_workspace": _moved, "do_not_disturb": _quiet}


def snapshot(tool: str, args: dict):
    """Called before a skill runs: (the way back, what it is called) when this skill changes something that can be put back."""
    look = SNAPSHOTS.get(tool)
    if not look or not getattr(config, "UNDO", True):
        return None
    try:
        return look(args or {})
    except Exception as e:
        diag.warn_once(f"undo.snapshot.{tool}", f"keadaan sebelum {tool} tidak bisa dicatat", e)
        return None


def did(tool: str, way_back):
    """The skill worked: its way back is kept."""
    if not way_back:
        return
    restore, label = way_back
    try:
        import mind
        mind_turn = mind._turn if mind._by == "user" else f"{mind._turn}m"
    except Exception:
        mind_turn = None
    with _lock:
        _done.append({"turn": _turn, "mind_turn": mind_turn, "at": time.time(), "tool": tool, "label": label, "restore": restore})
        del _done[:-40]


def _last_deeds(within: float) -> list[dict]:
    """Everything the last command (not this one) did that can be taken back, the newest first."""
    now = time.time()
    with _lock:
        earlier = [d for d in _done if d["turn"] != _turn and now - d["at"] <= within]
        if not earlier:
            return []
        turn = earlier[-1]["turn"]
        deeds = [d for d in earlier if d["turn"] == turn]
        for deed in deeds:
            _done.remove(deed)
    return deeds[::-1]


def can_undo(within: float = UNDO_WINDOW) -> bool:
    now = time.time()
    with _lock:
        return any(d["turn"] != _turn and now - d["at"] <= within for d in _done)


def undo_last() -> str:
    """Take back what the last command did: the lamp, the volume, the screen, the fan, the song, an app opened or closed, the workspace
    ('kembalikan', 'batalkan yang tadi', 'balikin', 'kembalikan seperti tadi', 'urungkan')."""
    import persona
    deeds = _last_deeds(UNDO_WINDOW)
    if not deeds:
        return persona._pronouns(f"Tidak ada yang bisa saya kembalikan, {T}. Yang terakhir sudah terlalu lama atau memang tidak mengubah apa-apa.")
    labels, failed = [], 0
    for deed in deeds:
        try:
            deed["restore"]()
            if deed["label"] not in labels:
                labels.append(deed["label"])
        except Exception as e:
            failed += 1
            diag.warn_once(f"undo.restore.{deed['tool']}", f"{deed['tool']} tidak bisa dikembalikan", e)
    try:
        import mind
        mind.undone({deed["tool"] for deed in deeds})
        for mt in {deed.get("mind_turn") for deed in deeds if deed.get("mind_turn")}:
            mind.pop_last_turn(mt)
    except Exception:
        pass
    if not labels:
        return persona._pronouns(f"Maaf {T}, itu tidak berhasil saya kembalikan.")
    what = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " dan " + labels[-1]
    return persona._pronouns(f"{what[:1].upper() + what[1:]} saya kembalikan seperti tadi, {T}.")


def never_mind() -> str:
    """ "Tidak jadi" / "nggak jadi": right after Digidaw did something, that is taken back; otherwise it only says so."""
    if can_undo(NEVER_MIND_WINDOW):
        return undo_last()
    return f"Baik, {T}, tidak jadi."


AI_TOOLS = [undo_last, never_mind]
