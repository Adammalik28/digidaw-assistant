"""18 Nov, evening: "fokus pada perbaikan bug dan peningkatan fitur". From the log of the afternoon:
- the system update gave up on a slow mirror ("Operation too slow") and upgraded nothing, after 7.7 GB;
- "Buka folder Project" three times: it went to VS Code, which didn't come, and said "Project Projects.";
- "sudah berapa persen update" went to Gemini (3.4 s); "berapa persen baterai" and "lampu model santai" weren't understood;
- while that download filled the line, Whisper (offline) wrote its own prompt back ("Digidaw, jam berapa sekarang?") and put "Digidaw," in front
  of someone else's voice, which was answered.
Nothing real is run: pacman is a shell function here, no window opens, no sound is recorded."""
import collections
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import brain
import config
import core
import local_stt
import stt
import sysadmin
import system_control as sc
import voiceprint
from test_round_11nov import replaced


def _run_update(results: list[int]) -> tuple[int, str]:
    """The update script with a pacman that answers -Su with these exit codes in turn."""
    script = sysadmin.UPDATE_SCRIPT.replace("sleep 20", "sleep 0")
    plan = " ".join(str(r) for r in results)
    fake = f'n=0; plan=({plan}); pacman() {{ if [ "$1" = -Su ]; then r=${{plan[$n]}}; n=$((n+1)); echo try$n; return $r; fi; return 0; }}; '
    done = subprocess.run(["bash", "-c", fake + script + "; echo EXIT=$?"], capture_output=True, text=True, timeout=20)
    return int(done.stdout.strip().rsplit("EXIT=", 1)[1]), done.stdout


def test_a_slow_mirror_doesnt_end_the_update():
    assert "--disable-download-timeout" in sysadmin.UPDATE_SCRIPT, "pacman gave up on a mirror sending < 1 byte/s for 10 s"
    code, out = _run_update([0])
    assert code == 0 and out.count("try") == 1
    code, out = _run_update([1, 0])
    assert code == 0 and sysadmin.RETRY_MARK + "1" in out, "a failed download is tried again, and then it is a success"
    code, out = _run_update([1, 1, 1])
    assert code == 1 and out.count("try") == sysadmin.UPDATE_TRIES, "three failures are a failure (not hidden by the loop)"
    with replaced(sysadmin, _update={"running": True, "done": 0, "total": 0, "phase": "mengunduh", "started": time.time()}, _publish=lambda: None):
        sysadmin._note_line(f"{sysadmin.RETRY_MARK}1")
        assert sysadmin._update["phase"] == "mengunduh ulang" and sysadmin._update["retries"] == 1


def test_the_words_of_the_afternoon():
    for said, expected in (("Buka folder Project", ("open_project", {"app": "explorer"})), ("buka project", ("open_project", {})),
                           ("sudah berapa persen update", ("update_status", {})), ("updatenya sudah selesai belum", ("update_status", {})),
                           ("berapa persen baterai", ("get_battery", {})),
                           ("lampu model santai", ("lamp_scene", {"scene": "santai", "name": "lampu"})),
                           ("lampu kamar mode baca", ("lamp_scene", {"scene": "baca", "name": "lampu kamar"}))):
        assert brain._route(said) == expected, (said, brain._route(said))


def test_opening_the_project_folder_says_where_in_plain_words():
    import persona
    said = sc._project_opened(Path("/x/Project"), "explorer")
    assert said.startswith("Folder Project saya buka di pengelola file"), said
    assert "Project Project" not in persona.speak(said) and "VS Code" in sc._project_opened(Path("/x/Project"), "vscode")


def test_whisper_writing_its_own_prompt_is_not_a_command():
    engine = stt.stt_engine
    with replaced(engine, offline_heard=collections.deque(maxlen=8)):
        with replaced(local_stt, speech_in=lambda audio: ""):
            assert engine._offline_text("Digidaw, jam berapa sekarang?", object()) == "", "nobody said it: a noise"
        with replaced(local_stt, speech_in=lambda audio: "buka firefox"):
            assert engine._offline_text("Digidaw, buka Firefox.", object()) == "Digidaw, buka Firefox.", "said for real: it stays"
        assert engine._offline_text("Digidaw, buka, buka, buka.") == "Digidaw, buka, buka, buka."
        assert "Digidaw, buka, buka, buka." in engine.offline_heard


def test_a_name_whisper_wrote_offline_is_no_sure_call():
    """16.48 on 18 Nov: "Digidaw, buka, buka, buka" in a voice scored 0.28 (the user's line 0.35) was answered "Maaf, masih kurang jelas"."""
    c = core.DigidawCore(voice_enabled=False)
    ran = []
    done = __import__("threading").Event()
    done.set()
    c.submit = lambda text, source: ran.append(text) or done
    heard = "Digidaw, buka, buka, buka."
    with replaced(stt.stt_engine, offline_heard=collections.deque([heard], maxlen=8)), \
            replaced(c, _voice=lambda started, ended: (0.28, None)), replaced(voiceprint, line=lambda: 0.35):
        now = time.time()
        c.on_heard(heard, now, now + 1.2)
    assert ran == [], ran
    with replaced(stt.stt_engine, offline_heard=collections.deque(maxlen=8)), \
            replaced(c, _voice=lambda started, ended: (0.28, None)), replaced(voiceprint, line=lambda: 0.35):
        now = time.time()
        c.on_heard("Digidaw, buka terminal", now, now + 1.2)
    assert ran and "terminal" in ran[0], "a name Google wrote is a sure call, whoever says it (as before)"


def test_the_words_of_the_evening():
    import assist
    import presence
    import test_router
    test_router.setup_module()
    assert brain._route("WhatsApp ke word PS1") == ("move_to_workspace", {"workspace": "1", "follow": False, "name": "whatsapp"}), \
        "19.31: it switched to workspace 1 instead, and the user said it again"
    assert brain._route("pindah ke workspace 3") == ("switch_workspace", {"workspace": "3"})
    assert brain._route("kembali") == ("navigate", {"action": "back"}), "on its own, still a page back"
    with replaced(assist, _left={"at": time.time() - 60, "paused": False, "lamp": True, "screen": True}), replaced(presence, is_away=lambda: True):
        assert brain._route("kembali") == ("arriving", {}), "17.04: after \"saya ingin pergi\", \"kembali\" went back a page in the browser"
    with replaced(assist, _left={"at": time.time() - 600, "paused": False, "lamp": False, "screen": False}), replaced(presence, is_away=lambda: False,
                                                                                                                        last_absence=lambda: {"seconds": 500, "back_at": time.time() - 5}):
        assert brain._route("sudah pulang") == ("arriving", {})
    assert core.PAUSE_RE.fullmatch("mode sinyal"), "20.24: heard for \"mode senyap\", the user had to say it again"


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            try:
                test()
                print(f"✓ {name}")
            except Exception as e:
                failed += 1
                import traceback
                print(f"✗ {name}: {e!r}")
                traceback.print_exc()
    print("semua lulus" if not failed else "ADA YANG GAGAL")
    sys.exit(1 if failed else 0)
