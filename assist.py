"""
Understanding what is meant when it isn't a command: the user says how it is, not what to do.

"Terlalu terang", "silau", "gelap banget", "berisik", "kurang kedengeran": Digidaw does the obvious thing and says what it did, in
one sentence, so that a wrong guess is seen at once (and "kembalikan" puts it back, "layarnya" or "lampunya" moves it to the other).
"Aku pergi dulu" / "saya ingin keluar": the music pauses, the lamp and the screen go off, and all of it comes back with the user.

Every change goes through the same skills a spoken command uses (brain.TOOL_MAP), so it is shown, noted as a habit, and can be undone.
None of these sentences had an answer before (16 Nov): they went to the local brain, which asked "Maksudnya apa?".
"""
import random
import re
import threading
import time

import config
import diag

T = config.USER_TITLE
OTHER_ONE_SECONDS = 40          # "layarnya" / "lampunya" after such a change means: the other one
RESUME_WITHIN = 3 * 3600        # back this soon after "aku pergi dulu": the music goes on by itself
QUIET_HOURS = (23, 6)           # ...but not in the night
_last = {"feeling": "", "what": "", "at": 0.0}
_left = {"at": 0.0, "paused": False, "lamp": False, "screen": False, "kbd": False}


def _skill(name: str):
    import brain
    return brain.TOOL_MAP[name]


def _said(text: str) -> str:
    import persona
    return persona._pronouns(text)


def _lamp_state() -> dict | None:
    try:
        import smarthome
        if not smarthome.has_lamps():
            return None
        state = smarthome.state()
        return state if state and state.get("online", True) else None
    except Exception:
        return None


def _step5(value: float) -> int:
    return int(round(value / 5) * 5)


def _dim_lamp(lamp: dict) -> str:
    now = int(lamp.get("brightness") or 100)
    new = max(10, _step5(now * 0.55))
    if new >= now:
        return ""
    _skill("lamp_brightness")(percent=new, name="lampu")
    return f"Lampunya saya redupkan ke {new} persen"


def _brighten_lamp(lamp: dict) -> str:
    if not lamp.get("on"):
        _skill("lamp_power")(on=True, name="lampu")
        return "Lampunya saya nyalakan"
    now = int(lamp.get("brightness") or 0)
    new = min(100, max(now + 30, _step5(now * 1.6)))
    if new <= now:
        return ""
    _skill("lamp_brightness")(percent=new, name="lampu")
    return f"Lampunya saya terangkan ke {new} persen"


def _screen(change: int) -> str:
    import everyday
    now = everyday._brightness_now()
    if now is None:
        return ""
    new = max(10, min(100, _step5(now + change)))
    if new == now:
        return ""
    _skill("set_brightness")(level=new)
    return f"Layarnya saya {'redupkan' if change < 0 else 'terangkan'} ke {new} persen"


def _sound(change: int) -> str:
    import linux_desktop as ld
    volume = ld.get_volume()
    if not volume:
        return ""
    new = max(5, min(100, _step5(volume[0] + change)))
    if new == volume[0]:
        return ""
    _skill("set_volume")(level=new)
    return f"Suaranya saya {'kecilkan' if change < 0 else 'keraskan'} ke {new} persen"


def _fan(change: int) -> str:
    import pc_control
    now = pc_control.fan_target()
    new = (25 if change < 0 else 60) if now is None else max(10, min(100, _step5(now + change)))
    if now is not None and new == int(now):
        return ""
    _skill("fan_speed")(percent=new)
    return f"Kipasnya saya {'pelankan' if change < 0 else 'kencangkan'} ke {new} persen"


# The feeling as people say it, to the four comfort knows (20 Nov: comfort("silau", "layar") and comfort("panas") were "kurang jelas")
FEELING_WORDS = [(r"^(?:terang|silau|menyilaukan|terlalu terang|kecerahan|kesilauan|ketarangan)\b", "terang"),
                 (r"^(?:gelap|redup|kurang terang|kegelapan|remang)", "gelap"),
                 (r"^(?:keras|berisik|bising|kekencangan|kekencengan|kencang|terlalu keras|kebesaran)", "keras"),
                 (r"^(?:pelan|kekecilan|kurang kedengeran|kurang kedengaran|tidak kedengeran|nggak kedengeran|kecil|kurang keras)", "pelan"),
                 (r"^(?:panas|gerah|kepanasan|sumuk)", "panas")]


def comfort(feeling: str, target: str = "") -> str:
    """The user says how it feels instead of what to do, and Digidaw adjusts it: feeling 'terang' (too bright: 'terlalu terang', 'silau'),
    'gelap' (too dark: 'gelap banget', 'kurang terang'), 'keras' (too loud: 'berisik', 'kekencengan'), 'pelan' (too quiet: 'kurang
    kedengeran', 'kekecilan'). target: 'lampu', 'layar', or 'kipas' when the user named it, else ''."""
    feeling, target = (feeling or "").lower().strip(), (target or "").lower().strip()
    feeling = next((plain for words, plain in FEELING_WORDS if re.search(words, feeling)), feeling)
    if feeling == "panas" and not target:
        target = "kipas"                 # (the laptop's fan is the one thing here that cools)
    lamp = _lamp_state()
    done, other = "", ""
    try:
        if target == "kipas" and feeling in ("keras", "pelan", "panas"):
            done = _fan(-25 if feeling == "keras" else 25)
            if not done:
                return _said(f"Kipasnya sudah {'paling pelan' if feeling == 'keras' else 'paling kencang'}, {T}.")
        elif feeling in ("keras", "pelan"):
            done = _sound(-15 if feeling == "keras" else 15)
            if not done:
                return _said(f"Suaranya sudah {'paling kecil' if feeling == 'keras' else 'paling keras'}, {T}.")
        elif feeling == "terang":
            if target != "layar" and lamp and lamp.get("on"):
                done, other = _dim_lamp(lamp), "layar"
            if not done:
                done, other = _screen(-25), ("lampu" if lamp and lamp.get("on") and target != "lampu" else "")
            if not done:
                return _said(f"Sudah paling redup, {T}.")
        elif feeling == "gelap":
            if target != "layar" and lamp:
                done, other = _brighten_lamp(lamp), "layar"
            if not done:
                done, other = _screen(25), ""
            if not done:
                return _said(f"Sudah paling terang, {T}.")
        else:
            return _said(f"Maaf {T}, kurang jelas. Maksudnya apa?")
    except Exception as e:
        diag.warn_once("assist.comfort", "penyesuaian tidak berhasil", e)
        return _said(f"Maaf {T}, itu tidak berhasil saya atur.")
    what = "lampu" if done.startswith("Lampu") else "layar" if done.startswith("Layar") else "kipas" if done.startswith("Kipas") else "suara"
    _last.update(feeling=feeling, what=what, at=time.time())
    hint = f" Kalau maksudnya {other}, bilang '{other}nya'." if other and not target else ""
    return _said(f"{done}, {T}.{hint}")


def other_one(target: str) -> str | None:
    """ "Layarnya" / "lampunya" / "kipasnya" right after such a change: not that one, the other. None when nothing like that was just done."""
    if time.time() - _last["at"] > OTHER_ONE_SECONDS or _last["what"] == target:
        return None
    feeling = _last["feeling"]
    if feeling in ("terang", "gelap") and target not in ("layar", "lampu"):
        return None
    if feeling in ("keras", "pelan") and target != "kipas":
        return None
    if feeling not in ("terang", "gelap", "keras", "pelan"):
        return None
    import undo
    if undo.can_undo(OTHER_ONE_SECONDS):
        undo.undo_last()                    # the first guess is put back
    return comfort(feeling, target)


def comfort_other(target: str) -> str:
    """Right after Digidaw dimmed or brightened something on a feeling ('terlalu terang'): 'layarnya' / 'lampunya' means the other
    one was meant. target: 'layar', 'lampu', or 'kipas'."""
    return other_one((target or "").lower().strip()) or _said(f"Maaf {T}, kurang jelas. Maksudnya apa?")


def wants_other_one() -> bool:
    return time.time() - _last["at"] <= OTHER_ONE_SECONDS and _last["feeling"] in ("terang", "gelap", "keras", "pelan")


def leaving(where: str = "") -> str:
    """The user goes out ('aku pergi', 'saya ingin keluar', 'aku berangkat kuliah', 'aku mau ke warung', 'aku tinggal dulu'): the music is
    paused, the lamp and the screen are switched off, and all of it comes back when the user does. Messages are kept for the return.
    where: where to, when it was said ('kuliah', 'kampus', 'warung'), else ''."""
    paused = lamp_off = screen = kbd = False
    try:
        # Not gated on media.is_playing() (the players' snapshot): Digidaw's own player answers media_control itself. No goodbye ever said
        # "musik saya jeda" (15.25 on 18 Nov to 12.57 on 20 Nov), and on 20 Nov the music was playing
        said = _skill("media_control")(action="pause")
        paused = "Tidak ada media" not in str(said)
    except Exception as e:
        diag.warn_once("assist.leave.media", "musik tidak bisa dijeda saat pergi", e)
    try:
        import home_auto
        lamp_off = bool(home_auto.off_until_back())
    except Exception as e:
        diag.warn_once("assist.leave.lamp", "lampu tidak bisa dimatikan saat pergi", e)
    try:
        import pc_control
        screen = pc_control.screen_is_on() is True       # (dark already, or no telling: nothing to switch off, nothing to claim)
    except Exception as e:
        diag.warn_once("assist.leave.screen", "keadaan layar tidak terbaca saat pergi", e)
    try:
        import presence
        presence.leave()
    except Exception as e:
        diag.warn_once("assist.leave.presence", "kepergian tidak bisa dicatat", e)
    try:
        import keyboard_light
        kbd = keyboard_light.off()                   # the keyboard's RGB off too, back when the user is
    except Exception as e:
        diag.warn_once("assist.leave.keyboard", "lampu keyboard tidak bisa dimatikan saat pergi", e)
    _left.update(at=time.time(), paused=paused, lamp=lamp_off, screen=screen, kbd=kbd)
    if screen:
        threading.Thread(target=_darken, args=(_left["at"],), daemon=True, name="leave-screen").start()
    if lamp_off or screen or kbd:
        try:
            import undo
            undo.did("leaving", (_stay, _undo_label(lamp_off, screen, paused, kbd)))    # "tidak jadi" right after: all of it back
        except Exception as e:
            diag.warn_once("assist.leave.undo", "kepergian tidak bisa dibatalkan", e)
    return _said(_goodbye(paused, lamp_off, screen, where, kbd))


SCREEN_SAY_WAIT = 8.0           # "aku pergi": the screen goes dark when the goodbye has been said; not begun by then (typed, voice off): dark anyway
SCREEN_SAY_LONGEST = 14.0
NUDGE_QUIET = 20                # the touchpad brushed on the way out lights the screen again (Hyprland): dark again once untouched this long
GRACE_SLACK = 2.0               # ...looked at this long after the steps to the door are over (presence.LEAVING_GRACE)
RAIN_FRESH = 30 * 60            # a forecast this old (the rain watch's, never fetched for this) can still say "bawa payung"
ERRANDS = {"kuliah": r"kuliah|ngampus|kampus", "kerja": r"kerja|ngantor|kantor", "sekolah": r"sekolah",
           "olahraga": r"olahraga|jogging|joging|lari"}


def _goodbye(paused: bool, lamp: bool, screen: bool, where: str, kbd: bool = False) -> str:
    did = ["musik saya jeda"] if paused else []
    parts = [part for part, done in (("lampu", lamp), ("layar", screen), ("lampu keyboard", kbd)) if done]
    off = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " dan " + parts[-1] if parts else ""
    if off:
        did.append(f"{off} saya matikan")
    head = f"Baik, {', '.join(did)}." if did else "Baik."
    return " ".join(part for part in (head, _rain_note(), _bye(where)) if part)


def _bye(where: str) -> str:
    import persona
    import re
    kind = next((k for k, words in ERRANDS.items() if re.search(rf"\b(?:{words})\b", where or "")), "")
    hour = time.localtime().tm_hour
    if kind == "kuliah":
        return persona._pick([f"Semangat kuliahnya, {T}.", f"Semoga kuliahnya lancar, {T}.", f"Selamat kuliah, {T}.", f"Semoga kuliahnya menyenangkan, {T}.",
                              f"Selamat belajar di kuliah, {T}."])
    if kind == "kerja":
        return persona._pick([f"Semangat kerjanya, {T}.", f"Semoga lancar kerjanya, {T}.", f"Selamat bekerja, {T}.", f"Semoga kerjanya produktif, {T}."])
    if kind == "sekolah":
        return persona._pick([f"Semangat sekolahnya, {T}.", f"Semoga lancar di sekolah, {T}.", f"Selamat belajar, {T}."])
    if kind == "olahraga":
        return persona._pick([f"Selamat berolahraga, {T}.", f"Semangat olahraganya, {T}.", f"Jangan lupa minum, {T}. Selamat berolahraga.",
                              f"Olahraga yang menyenangkan, {T}."])
    if hour >= 22 or hour < 4:
        return persona._pick([f"Hati-hati, {T}, sudah malam.", f"Hati-hati di jalan, {T}. Sudah malam.", f"Sudah malam, {T}. Hati-hati di jalan, ya.",
                              f"Hati-hati, {T}. Jalanan malam perlu lebih waspada."])
    return persona._pick([f"Hati-hati di jalan, {T}.", f"Sampai nanti, {T}.", f"Hati-hati, {T}.", f"Hati-hati dan semoga lancar di jalan, {T}.",
                          f"Hati-hati, sampai nanti, {T}.", f"Hati-hati, {T}. Sampai nanti."])


def _rain_note() -> str:
    """'Bawa payung' when the forecast already at hand says it rains now or within about three hours. Nothing is fetched for it: the
    goodbye doesn't wait for the internet."""
    try:
        import datetime
        import weather
        data = weather._cache.get("data")
        if not data or time.time() - weather._cache.get("at", 0) > RAIN_FRESH:
            return ""
        if weather._raining(data):
            return "Di luar sedang hujan, jangan lupa payung."
        now = weather._local_now(data)
        first = weather._first_rain(data, now, now + datetime.timedelta(hours=3), chance=weather.RAIN_CHANCE)
        if first:
            when = "sebentar lagi" if first[0] <= now + datetime.timedelta(minutes=20) else f"sekitar jam {first[0]:%H.%M}"
            weather.told_on_the_way_out()
            return f"Bawa payung, {when} kemungkinan hujan."
    except Exception as e:
        diag.warn_once("assist.leave.rain", "prakiraan hujan tidak terbaca saat pergi", e)
    return ""


def _undo_label(lamp: bool, screen: bool, paused: bool, kbd: bool = False) -> str:
    """What "tidak jadi" says it put back. The music is undone on its own, and its "musiknya" comes last: "lampu, layar dan musiknya"."""
    parts = [part for part, done in (("lampu", lamp), ("layar", screen), ("lampu keyboard", kbd)) if done]
    if not parts:
        return ""
    if paused:
        return ", ".join(parts)
    return (parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " dan " + parts[-1]) + "nya"


def gone_out() -> bool:
    """The user said they were going ("aku pergi") and isn't back yet: nobody in the room to tell anything to."""
    import presence
    return bool(_left.get("at")) and presence.is_away() and abs(presence.away_since() - _left["at"]) < 10


def _still_gone(at: float) -> bool:
    import presence
    return _left["at"] == at and _left["screen"] and presence.is_away()


def wait_till_said(wait: float | None = None, longest: float | None = None):
    """Until the answer being given now has been said (also "saya ingin tidur"): not begun after `wait` s (typed, voice off), or `longest` s
    gone by, that is the end of waiting as well."""
    import tts
    wait = SCREEN_SAY_WAIT if wait is None else wait
    longest = SCREEN_SAY_LONGEST if longest is None else longest
    began, said = time.time(), False
    while time.time() - began < longest:
        speaking = tts.is_speaking()
        said = said or speaking
        if (said and not speaking) or (not said and time.time() - began >= wait):
            return
        time.sleep(0.2)


def _darken(at: float):
    """The screen goes dark once the goodbye has been heard, and once more when the steps to the door lit it again."""
    import pc_control
    import presence
    wait_till_said()
    if not _still_gone(at):
        return                                   # back already, or "tidak jadi"
    pc_control.set_screen(False)
    print("[bantu] pengguna pamit: layar dimatikan sampai kembali")
    time.sleep(max(0.0, presence.leaving_until() - time.time()) + GRACE_SLACK)
    if _still_gone(at) and presence.hands_off_for() >= NUDGE_QUIET and pc_control.screen_is_on():
        pc_control.set_screen(False)
        print("[bantu] layar menyala tersentuh saat pergi: dimatikan lagi")


def _stay():
    """'Tidak jadi' / 'kembalikan' right after "aku pergi": not going after all. The lamp and the screen come back now, and nobody is
    welcomed back (the music has its own way back in undo)."""
    import home_auto
    import pc_control
    import presence
    presence.stay()
    lamp, screen, kbd = _left["lamp"], _left["screen"], _left.get("kbd")
    _left.update(at=0.0, paused=False, lamp=False, screen=False, kbd=False)
    if screen:
        pc_control.set_screen(True)
    if kbd:
        _keyboard_back()
    if lamp:
        home_auto.on_return(0, "command", False, time.time())
        home_auto.lamp_was_restored()            # (undo says so; the next bare "Digidaw" or welcome doesn't again)


def arriving() -> str:
    """The user says they are back ('aku pulang', 'aku sudah pulang', 'aku balik', 'aku sudah kembali'): a welcome; what was paused
    or switched off for the absence comes back by itself."""
    restored = []
    # the music first, and here: coming back also starts _on_return on a thread of its own, and whichever came first took the note
    # that music was paused, so this said "musik saya lanjutkan" when it was night and nothing was resumed, or said nothing when it was
    resumed = _on_return(0, "command", False, _left["at"] or time.time())
    try:
        import presence
        if presence.is_away():
            presence.touch("command")
    except Exception:
        pass
    try:
        import home_auto
        if home_auto._away.get("idle_turned_off"):
            home_auto.on_return(0, "command", False, _left["at"] or time.time())
        if home_auto.lamp_was_restored() or _left.get("lamp"):
            _left["lamp"] = False
            restored.append("lampu saya nyalakan kembali")
    except Exception:
        pass
    if resumed:
        restored.append("musik saya lanjutkan")
    try:
        import automations
        automations.notify_arriving()
    except Exception:
        pass
    import persona
    greet = persona._pick([f"Senang {T} sudah kembali.", f"Selamat datang di rumah, {T}.", f"Sudah aku tunggu, {T}.", f"Selamat datang kembali, {T}.",
                           f"Halo lagi, {T}. Selamat datang.", f"Akhirnya {T} pulang."])
    if restored:
        what = " dan ".join(restored)
        return _said(f"{greet} {what[:1].upper() + what[1:]}.")
    return _said(greet)


JUST_BACK_SECONDS = 30


def just_back(within: float = JUST_BACK_SECONDS) -> bool:
    """The user said "aku pergi" and is away now, or came back a moment ago: a bare "kembali" / "pulang" means they are home, not "back a page"."""
    if not _left.get("at"):
        return False
    try:
        import presence
        if presence.is_away():
            return True
        last = presence.last_absence()
        return bool(last and last["back_at"] >= _left["at"] and time.time() - last["back_at"] <= within)
    except Exception:
        return False


def _keyboard_waiting() -> bool:
    """The keyboard light was switched off by Digidaw and not back yet, and the user isn't asleep (then it waits for "saya bangun")."""
    try:
        import keyboard_light
        import sleep_assistant
        return keyboard_light.waiting() and not sleep_assistant.asleep()
    except Exception:
        return False


def _keyboard_back():
    try:
        import keyboard_light
        keyboard_light.restore()
    except Exception as e:
        diag.warn_once("assist.return.keyboard", "lampu keyboard tidak bisa dinyalakan saat kembali", e)


def _on_return(seconds: float, how: str, media_played: bool, left_at: float) -> bool:
    """presence: the user is back. The screen darkened by "aku pergi" is lit (in Hyprland a key doesn't wake it, only the mouse does);
    music paused by it goes on, unless it has been long or it is night. True when the music was resumed."""
    if _left.get("screen"):
        _left["screen"] = False
        try:
            import pc_control
            pc_control.set_screen(True)
        except Exception as e:
            diag.warn_once("assist.return.screen", "layar tidak bisa dinyalakan saat kembali", e)
    if _left.get("kbd") or _keyboard_waiting():
        _left["kbd"] = False
        _keyboard_back()                 # (also when Digidaw restarted meanwhile: the keyboard's saved state says it is still off)
    if not _left["paused"]:
        return False
    since, _left["paused"] = time.time() - _left["at"], False
    hour = time.localtime().tm_hour
    night = hour >= QUIET_HOURS[0] or hour < QUIET_HOURS[1]
    if since > RESUME_WITHIN or night:
        return False
    try:
        import media
        if not media.is_playing():
            _skill("media_control")(action="play")
            print("[bantu] musik yang dijeda saat pergi dilanjutkan")
            return True
    except Exception as e:
        diag.warn_once("assist.return.media", "musik tidak bisa dilanjutkan saat kembali", e)
    return False


def start():
    try:
        import presence
        presence.on_return(lambda *info: threading.Thread(target=_on_return, args=info, daemon=True, name="assist-return").start())
    except Exception as e:
        diag.warn_once("assist.start", "bantuan saat kembali tidak terpasang", e)


AI_TOOLS = [comfort, comfort_other, leaving, arriving]
