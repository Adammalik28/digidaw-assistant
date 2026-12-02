"""
Unit tests for Digidaw Health Tracker (smartwatch data from Huawei Watch GT 3 / Health Sync).
Tests:
- Sleep stage parsing (TruSleep deep, light, REM, awake)
- Heart rate parsing (resting bpm, min/max/avg, status)
- Step count parsing
- Fast router integration
- Graceful handling of missing files
"""
import datetime
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import brain
import health_tracker
import routes


def test_parse_dt():
    dt1 = health_tracker._parse_dt("2026.11.06 23:24:00")
    assert dt1 == datetime.datetime(2026, 11, 6, 23, 24, 0)

    dt2 = health_tracker._parse_dt("2026-11-08 14:27:00")
    assert dt2 == datetime.datetime(2026, 11, 8, 14, 27, 0)

    dt3 = health_tracker._parse_dt("08/11/2026 10:00:00")
    assert dt3 == datetime.datetime(2026, 11, 8, 10, 0, 0)

    assert health_tracker._parse_dt("") is None
    assert health_tracker._parse_dt("invalid") is None


def test_format_duration():
    assert health_tracker._format_duration(3600) == "1 jam"
    assert health_tracker._format_duration(5400) == "1 jam 30 menit"
    assert health_tracker._format_duration(180) == "3 menit"


def test_sleep_summary_calculation():
    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = Path(tmpdir) / "Tidur 2026.11.06 23_24_00 Huawei Health.csv"
        csv_path.write_text(
            "Tanggal,Waktu,Durasi dalam detik,Tahap tidur\n"
            "2026.11.06 23:24:00,23:24:00,600,light\n"
            "2026.11.06 23:34:00,23:34:00,3600,deep\n"
            "2026.11.07 00:34:00,00:34:00,1800,rem\n"
            "2026.11.07 01:04:00,01:04:00,120,awake\n",
            encoding="utf-8"
        )
        old_dir = health_tracker.HEALTH_DIR
        health_tracker.HEALTH_DIR = Path(tmpdir)
        try:
            res = health_tracker.get_sleep_summary()
            assert res["found"] is True
            assert res["deep_seconds"] == 3600
            assert res["rem_seconds"] == 1800
            assert res["light_seconds"] == 600
            assert res["awake_seconds"] == 120
            assert res["sleep_seconds"] == 6000  # 600 + 3600 + 1800
            assert "tidur nyenyak 1 jam" in res["spoken"]
            assert "fase REM 30 menit" in res["spoken"]
        finally:
            health_tracker.HEALTH_DIR = old_dir


def test_heart_rate_calculation():
    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = Path(tmpdir) / "Detak jantung 2026.11.08 Huawei Health.csv"
        csv_path.write_text(
            "Tanggal,Waktu,Detak jantung,Sumber\n"
            "2026.11.08 08:00:00,08:00:00,58,\n"
            "2026.11.08 10:30:00,10:30:00,72,\n"
            "2026.11.08 14:27:00,14:27:00,55,\n",
            encoding="utf-8"
        )
        old_dir = health_tracker.HEALTH_DIR
        health_tracker.HEALTH_DIR = Path(tmpdir)
        try:
            res = health_tracker.get_heart_rate_summary()
            assert res["found"] is True
            assert res["latest_bpm"] == 55
            assert res["min_bpm"] == 55
            assert res["max_bpm"] == 72
            assert res["avg_bpm"] == 62
            assert "55 bpm" in res["spoken"]
        finally:
            health_tracker.HEALTH_DIR = old_dir


def test_steps_calculation():
    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = Path(tmpdir) / "Langkah 2026.11.08 Huawei Health.csv"
        csv_path.write_text(
            "Tanggal,Waktu,Jumlah langkah,Jarak,Kalori\n"
            "2026.11.08 10:00:00,10:00:00,2500,1.8,90\n"
            "2026.11.08 14:00:00,14:00:00,3500,2.5,130\n",
            encoding="utf-8"
        )
        old_dir = health_tracker.HEALTH_DIR
        health_tracker.HEALTH_DIR = Path(tmpdir)
        try:
            res = health_tracker.get_steps_summary()
            assert res["found"] is True
            assert res["steps"] == 6000
            assert round(res["distance_km"], 1) == 4.3
            assert res["calories"] == 220
            assert "6.000 langkah" in res["spoken"]
        finally:
            health_tracker.HEALTH_DIR = old_dir


def test_missing_files_graceful():
    with tempfile.TemporaryDirectory() as tmpdir:
        old_dir = health_tracker.HEALTH_DIR
        old_dl = health_tracker.DOWNLOADS_DIR
        health_tracker.HEALTH_DIR = Path(tmpdir)
        health_tracker.DOWNLOADS_DIR = Path(tmpdir)
        try:
            res_sleep = health_tracker.get_sleep_summary()
            assert res_sleep["found"] is False
            assert "Belum ada data tidur" in res_sleep["spoken"]

            res_hr = health_tracker.get_heart_rate_summary()
            assert res_hr["found"] is False
            assert "Belum ada data detak jantung" in res_hr["spoken"]

            res_steps = health_tracker.get_steps_summary()
            assert res_steps["found"] is False

            assert health_tracker.morning_briefing_line() == ""
        finally:
            health_tracker.HEALTH_DIR = old_dir
            health_tracker.DOWNLOADS_DIR = old_dl


def test_health_menu_and_routes_removed():
    import hud_server
    import system_control
    assert not hasattr(routes, "HEALTH"), "HEALTH route group should be removed from routes.py"
    tool_names = {fn.__name__ for fn in system_control.AI_TOOLS}
    for removed in ("get_heart_rate", "get_sleep_info", "get_steps_info", "get_health_status", "sync_health_data"):
        assert removed not in tool_names, f"{removed} should be removed from system_control.AI_TOOLS"
    hud_html = (Path(hud_server.__file__).parent / "hud" / "index.html").read_text(encoding="utf-8")
    assert 'id="healthPanel"' not in hud_html and "renderHealth" not in hud_html


if __name__ == "__main__":
    ok = True
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]:
        try:
            test()
            print(f"✓ {test.__name__}")
        except Exception as e:
            ok = False
            import traceback
            print(f"✗ {test.__name__}: {e!r}")
            traceback.print_exc()
    print("semua lulus" if ok else "ADA YANG GAGAL")
    sys.stdout.flush()
    os._exit(0 if ok else 1)
