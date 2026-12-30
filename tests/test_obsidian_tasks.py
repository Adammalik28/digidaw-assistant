"""Obsidian board, speech, HUD and Markdown checks against a disposable vault."""
import datetime
import io
import json
from pathlib import Path
import tempfile
from unittest.mock import Mock, patch

import agenda
import brain
import config
import hud_server
import obsidian_notes as obs
from digidaw import obsidian_tasks as tasks


def post(**data):
    req = Mock(path="/api/obsidian")
    body = json.dumps(data).encode()
    req.headers = {"Content-Length": str(len(body))}
    req.rfile = io.BytesIO(body)
    req._host_ok.return_value = req._origin_ok.return_value = req._token_ok.return_value = True
    req._json.side_effect = lambda code, result: result
    return hud_server._Handler.do_POST(req)


def test_markdown():
    raw = ("---\nexamples:\n  - [ ] Metadata\n---\n# Plan\n"
           "````markdown\n```\n- [ ] Nested\n```\n````\n~~~\n- [ ] Code\n~~~\n"
           "  * [ ]   Cek [[Proyek|API]] 📅 2027-03-02 ^sample\n1. [X] Lain ✅ 2026-12-03\n\n")
    first, second = tasks.extract(raw)
    assert first["text"] == "Cek API" and first["due"] == "2027-03-02", first
    assert second["done"] and second["completed"] == "2026-12-03"
    done, _ = tasks.change(raw, first["line"], today="2027-03-01")
    assert done == raw.replace("  * [ ]", "  * [x]").replace(" ^sample", " ✅ 2027-03-01 ^sample"), done
    assert tasks.change(done, first["line"], today="2027-03-04")[0] == raw
    assert tasks.change(raw, first["line"], today="2027-03-01", due="")[0] == raw.replace(" 📅 2027-03-02", "")
    assert tasks.parse_date("tanggal 15 Januari 2027") == "2027-01-15"


def test_speech(vault):
    assert brain._route("buka papan tugas Obsidian") == ("open_obsidian_tasks", {})
    assert brain._route("tutup papan tugas Obsidian") == ("close_obsidian_tasks", {})
    for phrase, period in [("tugas obsidian hari ini", "hari ini"), ("daftar tugas obsidian", "aktif"),
                           ("apa saja tugas terlambat di Obsidian?", "terlambat"),
                           ("cek tugas obsidian tanpa tenggat", "tanpa tenggat")]:
        action = brain._route(phrase)
        assert action == ("obsidian_list_tasks", {"period": period}), (phrase, action)
    with (patch("agenda.handle", side_effect=AssertionError("agenda intercepted")),
          patch("brain._think", side_effect=AssertionError("AI intercepted")), patch("agenda._hour", return_value=9)):
        tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        reply = brain.process_command("Tambah tugas Obsidian kirim laporan API tenggat besok")[0]
        assert tomorrow in reply, reply
        assert "laporan API" in brain.process_command("Tugas Obsidian besok")[0]
        reply = brain.process_command("Tunda tugas laporan di Obsidian sampai hari ini")[0]
        assert "dijadwalkan" in reply, reply
        assert "laporan API" in brain.process_command("Apa saja tugas Obsidian hari ini?")[0]
        reply = brain.process_command("Tandai selesai laporan di Obsidian")[0]
        assert "ditandai selesai" in reply, reply
        reply = brain.process_command("Tambah target proyek Uji Coba: Rilis versi 1.2 tenggat 2027-02-28")[0]
        assert "ditambahkan" in reply, reply
        assert "- [ ] Rilis versi 1.2 📅 2027-02-28" in (vault/"04-Proyek/Uji Coba.md").read_text()
        assert "laporan API" not in str((brain._dialog, brain._system_notes, brain._unsynced))
        assert not agenda._events


def test_vault_and_conflicts(vault):
    for folder in ["02-Skills", "03-Kuliah", "99-Templates", ".trash", ".obsidian", "06-Digidaw-Notes"]:
        (vault/folder).mkdir(exist_ok=True)
        (vault/folder/"Linux.md").write_bytes(b"---\r\ntitle: Linux\r\n---\r\n- [ ] Paket\r\n")
    source = vault/"03-Kuliah/Linux.md"
    outside = vault.parent/"outside.md"
    outside.write_text("- [ ] Jangan sentuh")
    (vault/"symlink.md").symlink_to(outside)
    (vault/"config.txt").write_text("bukan markdown")
    assert len(obs.task_board()["tasks"]) == 2
    assert "Pilih satu" in obs.obsidian_complete_task("Paket")
    assert len([t for t in obs.task_board()["tasks"] if t["done"]]) == 0
    rel = "03-Kuliah/Linux.md"
    version = obs.note_for_edit(rel)["revision"]
    for path in ("symlink.md", "../outside.md", "config.txt", ".obsidian/Linux.md", "99-Templates/Linux.md", "06-Digidaw-Notes/Linux.md"):
        assert not obs.note_for_edit(path)["ok"], path
        assert not obs.edit_note_body(path, "data")["ok"]
        assert not obs.toggle_task_in_note(path, 0)["ok"]
    for bad in ("2027-02-29", "31 februari 2027", "besok jam 7", "2027-99-12"):
        assert not post(op="add_task", task="Salah", due=bad, rel=rel, revision=version)["ok"]
    assert not post(op="add_task", task="Salah\n- [ ] Tugas", rel=rel, revision=version)["ok"]
    assert post(op="add_task", task="Cek jurnal", due="2027-05-01", rel=rel, revision=version)["ok"]
    assert b"Cek jurnal" in source.read_bytes() and b"Cek jurnal" not in (vault/"02-Skills/Linux.md").read_bytes()
    assert b"\n" not in source.read_bytes().replace(b"\r\n", b"")
    with patch("oscompat.open_url") as launched:
        assert post(op="open", query=rel)["ok"]
        assert "03-Kuliah%2FLinux" in launched.call_args.args[0]
    def current():
        t = next(t for t in obs.task_board()["tasks"] if t["text"] == "Cek jurnal")
        return {k: t[k] for k in ("rel", "line", "revision")}
    target = current()
    assert post(op="set_due", **target, due="2027-06-02")["ok"]
    assert not post(op="toggle_task", **target)["ok"]
    assert post(op="toggle_task", **current())["done"]
    assert not post(op="toggle_task", rel=rel, line=target["line"])["ok"]
    assert not post(op="toggle_task", **current())["done"]
    assert post(op="set_due", **current(), due="")["ok"]
    assert "📅" not in source.read_text()
    target = current()
    source.write_text(source.read_text().replace("Cek jurnal", "Tugas baru"))
    assert not post(op="toggle_task", **target)["ok"]
    assert "- [ ] Tugas baru" in source.read_text()


def test_long_note(vault):
    source = vault/"Alur.md"
    full = "---\ntitle: Alur\ntags: [review]\n---\n\n" + "Isi panjang. " * 500 + "\n- [ ] Akhir\n"
    source.write_text(full)
    graph = obs.build_graph(include_tags=False, include_digidaw_notes=False)
    assert "Akhir" not in graph["nodes"][0]["body"]
    doc = post(op="read_body", rel="Alur.md")
    assert "Akhir" in doc["body"] and "title: Alur" not in doc["body"]
    source.write_text(full + "Perubahan dari luar")
    assert not post(op="save_body", rel="Alur.md", body="test", revision=doc["revision"])["ok"]
    assert "Perubahan dari luar" in source.read_text()
    doc = post(op="read_body", rel="Alur.md")
    assert post(op="save_body", rel="Alur.md", body=doc["body"]+"!", revision=doc["revision"])["ok"]
    assert "tags: [review]" in source.read_text() and source.read_text().endswith("Perubahan dari luar!")
    source.write_text("- [ ] target\n"*38)
    assert len(obs.task_board()["tasks"]) == 38


def test_add_only_to_exact_note(vault):
    folder = vault/"02-Skills"
    folder.mkdir()
    original = "---\nupdated:\ntags: [programming]\n---\n# C++\n"
    target = folder/"C++.md"
    target.write_text(original)
    assert obs.add_task("Kelas", "C#")["ok"]
    assert target.read_text() == original
    assert obs.add_task("Memori", "C++")["ok"]
    assert "tags: [programming]" in target.read_text()
    (folder/"Lain").mkdir()
    (folder/"Lain/C++.md").write_text(original)
    assert not obs.add_task("Ambigu", "C++")["ok"]
    assert "Ambigu" not in target.read_text()
    code = folder/"Kode.md"
    code.write_text("# Kode\n~~~\nContoh")
    assert not obs.add_task("Tugas", "Kode")["ok"]
    assert code.read_text() == "# Kode\n~~~\nContoh"


if __name__ == "__main__":
    test_markdown()
    for case in (test_speech, test_vault_and_conflicts, test_long_note, test_add_only_to_exact_note):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)/"Vault"
            root.mkdir()
            with patch.object(config, "OBSIDIAN_VAULT", str(root)), patch.object(obs, "_sync_rag_quietly"):
                case(root)
                print("✓", case.__name__)
    print("semua lulus")
