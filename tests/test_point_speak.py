"""Point & Speak with a simulated Hyprland desktop, no cursor, camera, or network access."""
import io
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import automations
import brain
import config
import point_speak as ps
import routines
import safety

WIN = {"address": "0xABC", "pid": 100, "class": "firefox", "title": "Dokumen",
       "at": [100, 50], "size": [1000, 600], "workspace": {"id": 1}}
NODE = {"x": 300, "y": 100, "w": 90, "h": 30, "role": "push button", "name": "Unduh"}


@contextmanager
def desktop():
    data = {"activewindow": dict(WIN), "cursorpos": {"x": 325, "y": 120}}
    ps.forget()
    with (
        patch.object(ps.ld, "_hypr_json", side_effect=data.get),
        patch("presence._locked", return_value=False),
        patch("screen_agent.running", return_value=False),
        patch.object(ps.atspi_bridge, "fetch_nodes", return_value=[dict(NODE)]) as nodes,
        patch.object(ps, "_highlight") as show,
        patch.object(config, "BRAIN_MODE", "local"),
        patch("llm.candidates", return_value=["gemini-test"]),
        patch.object(safety, "_pending", None),
    ):
        yield data, nodes, show
    ps.forget()


def test_direct_routes_and_existing_commands():
    for action, text in [
        ("read", "Apa ini?"), ("read", "apa yang saya tunjuk"), ("read", "bacakan teks ini"),
        ("open", "buka yang ini"), ("click", "klik tombol ini"), ("explain", "jelaskan bagian ini"),
        ("explain", "Jelaskan apa ini"), ("explain", "jelasin ini apa"),
        ("debug", "Kenapa error ini?"), ("translate", "tolong terjemahkan bagian ini"),
        ("compare", "bandingkan ini dengan yang tadi"),
    ]:
        actual = brain._route(text)
        assert actual == ("point_and_speak", {"action": action}), (text, actual)
    assert brain._route("pindahkan ini ke workspace dua") == ("point_and_speak", {"action": "move", "workspace": "2"})
    assert brain._route("klik tombol login")[0] == "click_on_screen"
    assert brain._route("jelaskan error ini")[0] == "explain_last_error"
    assert brain._route("jelaskan layar ini")[0] == "analyze_screen"
    assert brain._route("buka Firefox")[0] == "open_application"
    assert not routines.understood("buka yang ini")
    assert not routines.parse_step("buka yang ini")[0]
    assert "point_and_speak" in automations.FORBIDDEN_AUTO_TOOLS


def test_label_and_comparison():
    with desktop() as (_, nodes, show), patch.object(ps, "_crop") as crop, patch("local_llm.available", return_value=False):
        nodes.return_value.append(dict(NODE, w=400, h=90, name="Kontainer"))
        assert "pertama" in ps.point_and_speak("compare")
        reply, quit_now = brain.process_command("Digidaw, apa ini?")
        assert "Unduh" in reply and not quit_now, reply
        show.assert_called_once_with((300, 100, 90, 30), "AT-SPI")
        nodes.return_value = [dict(NODE, name="Lihat")]
        result = ps.point_and_speak("compare")
        assert "Unduh" in result and "Lihat" in result
        brain.process_command("lupakan percakapan")
        assert ps._previous is None
        ps._previous = ps.Reference(time.monotonic() - 91, "lama", "lama")
        assert "pertama" in ps.point_and_speak("compare")
        assert not ps._previous
        crop.assert_not_called()
        assert not any("Unduh" in str(note) for note in brain._system_notes)


def test_followup_uses_original_text_without_recapture():
    with (desktop() as (_, nodes, _), patch("local_llm.available", return_value=True),
          patch("local_llm.generate", return_value="Simpan perubahan?") as local,
          patch("llm.generate") as cloud, patch.object(ps, "_crop") as crop,
          patch("brain._think", side_effect=AssertionError("unrelated general AI question"))):
        assert not ps.can_follow_up()
        before = list(brain._dialog)
        nodes.return_value = [dict(NODE, name="Save changes?")]
        assert "Save changes?" in brain.process_command("Apa ini?")[0]
        with patch.object(ps, "_pointer", side_effect=AssertionError("cursor moved")):
            reply = brain.process_command("Apa artinya?")[0]
            assert "Simpan perubahan" in reply, reply
            assert local.call_args.args[1] == "<text>Save changes?</text>"
            assert local.call_args.kwargs["chat_template"]
            for cmd in ("artinya apa", "terjemahkan yang tadi", "apa maksudnya", "maksudnya apa", "jelaskan yang tadi"):
                assert brain._route(cmd)[1]["followup"], cmd
            assert "Simpan perubahan" in brain.process_command("maksudnya apa?")[0]
            assert "Jelaskan" in local.call_args.args[0]
        assert brain._dialog == before
        assert "Save changes?" not in str((brain._last_action, brain._tool_results, brain._calls_this_turn))
        assert not any("Save changes?" in str(item) for item in brain._system_notes)
        nodes.assert_called_once()
        crop.assert_not_called()
        cloud.assert_not_called()


def test_context_ends_on_expiry_lock_or_new_topic():
    with desktop(), patch("local_llm.generate") as local, patch("llm.generate") as cloud:
        baseline = brain._route("apa artinya")
        ps.point_and_speak("read")
        with patch.object(ps, "COMPARE_SECONDS", -1):
            assert brain._route("apa artinya") == baseline
            assert ps._previous is None
        ps.point_and_speak("read")
        with patch("presence._locked", return_value=True):
            assert "Tunjuk" in ps.point_and_speak("translate", followup=True)
        assert ps._previous is None
        ps.point_and_speak("read")
        assert brain.process_command("jam berapa sekarang")[0]
        assert brain._route("apa artinya") == baseline
        assert ps._recent()   # Explicit comparison remains possible.
        local.assert_not_called()
        cloud.assert_not_called()


def test_followup_permission_and_local_timeout():
    with (desktop() as (_, nodes, _), patch.object(config, "BRAIN_MODE", "hybrid"),
          patch.object(config, "ADAPTIVE_LATENCY", True), patch("llm.configured_keys", return_value=["fake"]),
          patch("local_llm.available", return_value=True), patch("local_llm.generate", side_effect=TimeoutError) as local,
          patch("llm.generate", return_value="Koneksi terputus.") as cloud,
          patch.object(config, "SILENT_EXECUTION_MODE", True)):
        nodes.return_value = [dict(NODE, name="Connection lost")]
        brain.process_command("Apa ini?")
        assert "teks yang tadi" in brain.process_command("Apa artinya?")[0]
        assert local.call_args.kwargs["timeout"] == 5
        cloud.assert_not_called()
        reply = brain.process_command("ya")[0]
        assert "Koneksi terputus" in reply, (reply, ps.can_follow_up(), cloud.call_count)
        assert cloud.call_args.args[0] == ["Connection lost"]
        assert "Koneksi terputus" not in str((brain._dialog, brain._system_notes, brain._unsynced))
        assert "Gemini" in brain.process_command("terjemahkan yang tadi dengan Gemini")[0]
        with patch.object(ps, "COMPARE_SECONDS", -1):
            assert "berubah" in safety.confirm()
        ps.point_and_speak("read")
        assert "Gemini" in brain.process_command("apa artinya pakai Gemini")[0]
        brain.process_command("tidak")
        cloud.assert_called_once()
        local.assert_called_once()
        with patch("llm.candidates", return_value=[]):
            ps.point_and_speak("translate")
            assert not safety.has_pending()
            assert local.call_args.kwargs["timeout"] is None


def test_screen_origins_and_ocr_on_real_pixels():
    with desktop() as (d, nodes, show):
        for origin in (-1920, 1920):
            d["activewindow"]["at"] = [origin, 1080]
            d["cursorpos"] = {"x": origin + 325, "y": 1200}
            for x, y in [(300, 100), (origin + 300, 1180)]:
                nodes.return_value = [dict(NODE, x=x, y=y)]
                assert "Unduh" in ps.point_and_speak("read")
                show.assert_called_with((origin + 300, 1180, 90, 30), "AT-SPI")

        image = Image.new("RGB", (640, 180), "white")
        font = ImageFont.load_default(size=28)
        draw = ImageDraw.Draw(image)
        draw.text((320, 90), "Download", font=font, anchor="mm", fill="black")
        draw.text((320, 40), "Cancel", font=font, anchor="mm", fill="black")
        nodes.return_value = []
        with patch.object(ps, "_crop", return_value=(image, (1925, 1110, 640, 180))):
            reply = ps.point_and_speak("read")
            assert "download" in reply.lower() and "cancel" not in reply.lower(), reply


def test_click_checks_identity_and_position():
    with (desktop() as (d, nodes, _), patch("pc_control._device") as device,
          patch("pc_control.click_here", return_value="Sudah diklik.") as click,
          patch.object(config, "SILENT_EXECUTION_MODE", True)):
        reply, _ = brain.process_command("buka yang ini")
        assert "Unduh" in reply and safety.has_pending(), reply
        click.assert_not_called()
        brain.process_command("tidak")
        click.assert_not_called()
        ps.point_and_speak("open")
        d["activewindow"]["address"] = "0xDEF"
        assert "berubah" in safety.confirm()
        d["activewindow"] = dict(WIN)
        ps.point_and_speak("open")
        nodes.return_value = [dict(NODE, name="Hapus")]
        assert "berubah" in safety.confirm()
        ps.point_and_speak("open")
        d["cursorpos"]["x"] = 600
        assert "berubah" in safety.confirm()
        device.assert_called_once()
        click.assert_not_called()
        d["cursorpos"]["x"] = 310
        d["activewindow"]["class"] = "org.gnome.Nautilus"
        nodes.return_value = [dict(NODE, name="Catatan", role="icon")]
        ps.point_and_speak("open")
        assert "dua kali" in safety.question()
        assert brain.process_command("ya")[0]
        click.assert_called_once_with(double=True)


def test_move_and_unavailable_targets():
    with (desktop() as (d, nodes, _), patch.object(ps.ld, "move_to_workspace", return_value=True) as move,
          patch("undo.did") as undo, patch.object(config, "UNDO", True, create=True)):
        assert brain.process_command("pindahkan ini ke workspace dua")[0]
        move.assert_called_once_with("0xABC", "2")
        undo.call_args.args[1][0]()
        move.assert_called_with("0xABC", "1")
        assert "Pilih" in ps.point_and_speak("move", "99")
        with patch("presence._locked", return_value=True):
            assert "jendela aktif" in ps.point_and_speak("read")
        with patch("screen_agent.running", return_value=True):
            assert "Tunggu" in ps.point_and_speak("open")
        d["cursorpos"]["x"] = 1200
        assert "jendela aktif" in ps.point_and_speak("read")
        d["cursorpos"] = None
        assert "jendela aktif" in ps.point_and_speak("read")
        nodes.assert_not_called()
        assert not safety.has_pending()


def test_ocr_region_scale_and_analysis():
    image = Image.new("RGB", (1280, 360))
    buf = io.BytesIO()
    image.save(buf, "PPM")
    boxes = [{"text": "Not Found", "x1": 602, "x2": 756, "y1": 160, "y2": 194, "conf": 0.91},
             {"text": "Wrong", "x1": 602, "x2": 705, "y1": 85, "y2": 102, "conf": 0.99}]
    with (desktop() as (d, nodes, show), patch.object(ps.ld, "run_bytes", return_value=buf.getvalue()) as grab,
          patch("fast_click.extract_text_boxes", return_value=boxes), patch("local_llm.available", return_value=True),
          patch("local_llm.generate", return_value="Tidak ditemukan.") as generate, patch("llm.generate") as cloud):
        nodes.return_value = []
        d["activewindow"]["at"] = [-1200, 80]
        d["cursorpos"] = {"x": -700, "y": 240}
        assert "Tidak ditemukan" in brain.process_command("terjemahkan bagian ini")[0]
        assert "-1020,150 640x180" in grab.call_args.args[0]
        show.assert_called_once_with((-719, 230, 77, 17), "OCR")
        assert "Not Found" in generate.call_args.args[1] and "Wrong" not in generate.call_args.args[1]
        ps.point_and_speak("debug")
        assert "error" in generate.call_args.args[0]
        boxes[0]["conf"] = 0.65
        assert "belum terbaca" in ps.point_and_speak("click")
        assert not safety.has_pending()
        cloud.assert_not_called()


def test_unlabeled_crop_requires_permission():
    with (desktop() as (_, nodes, _), patch.object(ps, "_crop", return_value=(Image.new("RGB", (150, 100)), (250, 70, 150, 100))) as capture,
          patch("fast_click.extract_text_boxes", return_value=[]), patch("llm.configured_keys", return_value=["fake"]),
          patch("llm.generate", return_value="Tombol pencarian.") as cloud,
          patch.object(config, "SILENT_EXECUTION_MODE", True)):
        nodes.return_value = []
        assert "belum terbaca" in ps.point_and_speak("read")
        assert not safety.has_pending()
        with patch.object(config, "BRAIN_MODE", "hybrid"):
            ps.point_and_speak("read")
            assert "potongan layar" in safety.question()
            safety.cancel()
            cloud.assert_not_called()
            ps.point_and_speak("read")
            assert safety.confirm() == "Tombol pencarian."
            assert capture.call_count == 3
            contents = cloud.call_args.args[0]
            marked = Image.open(io.BytesIO(contents[0].inline_data.data))
            assert marked.size == (150, 100)
            assert marked.getpixel((75, 50)) == (0, 0, 0)
            assert marked.getpixel((90, 50)) == (229, 0, 82)
            assert "pusat lingkaran" in contents[1]
            assert "kursor" not in contents[1].lower()


def test_explain_point_not_whole_screen_and_reject_pointer_only():
    image = Image.new("RGB", (480, 360), "navy")
    buf = io.BytesIO()
    image.save(buf, "PPM")
    with (desktop() as (d, nodes, show), patch.object(config, "BRAIN_MODE", "hybrid"),
          patch("llm.configured_keys", return_value=["fake"]), patch("fast_click.extract_text_boxes", return_value=[]),
          patch.object(ps.ld, "run_bytes", return_value=buf.getvalue()) as grab,
          patch("llm.generate", return_value="Kursor mouse") as cloud,
          patch("brain._think", side_effect=AssertionError("routed to general model"))):
        nodes.return_value = []
        reply = brain.process_command("Digidaw, jelaskan apa ini?")[0]
        assert "potongan layar" in reply, reply
        assert "100,50 465x250" in grab.call_args.args[0]
        show.assert_called_once_with((313, 108, 24, 24), "area kursor")
        cloud.assert_not_called()
        reply = brain.process_command("iya")[0]
        assert "belum terlihat" in reply and "kursor mouse" not in reply.lower(), reply
        assert ps._previous is None
        grab.assert_called_once()
        cloud.assert_called_once()
        marked = Image.open(io.BytesIO(cloud.call_args.args[0][0].inline_data.data))
        px, py = round(225 * 480 / 465), round(70 * 360 / 250)
        assert marked.getpixel((px, py)) == image.getpixel((px, py))
        assert marked.getpixel((px, py + 15)) == (229, 0, 82)
        assert image.getpixel((px, py + 15)) != (229, 0, 82)


def test_gemini_receives_only_label_and_only_after_approval():
    with (desktop() as (d, _, _), patch.object(config, "BRAIN_MODE", "gemini"),
          patch("llm.configured_keys", return_value=["fake"]), patch("llm.generate", return_value="Download") as cloud,
          patch.object(ps, "_crop") as grab):
        ps.point_and_speak("translate")
        assert "teks sasaran" in safety.question()
        cloud.assert_not_called()
        d["activewindow"]["title"] = "Dokumen lain"
        assert "berubah" in safety.confirm()
        cloud.assert_not_called()
        ps.point_and_speak("translate")
        assert safety.confirm() == "Download"
        contents = cloud.call_args.args[0]
        assert len(contents) == 1 and "Unduh" in contents[0] and "Dokumen lain" not in contents[0]
        grab.assert_not_called()


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("✓", name)
    print("semua lulus")
