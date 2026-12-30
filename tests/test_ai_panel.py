"""18 Nov: "ui/ux ai apa saja yang tersambung ke digidaw ... bisa melihat apakah ada koneksi yang terputus dan ... sisa token". The HUD's
"Koneksi AI" deck: every AI service with its state, Gemini's requests and tokens of the day (Google can't be asked what is left), the
agents and what Digidaw has learned. Nothing real is asked: no program is run, no service called, no file of the user's written."""
import datetime
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))

import ai_status
import config
import llm
from test_round_11nov import replaced


_EMPTY = Path(tempfile.gettempdir()) / f"digidaw-test-ai-usage-{os.getpid()}.json"     # (never there: the user's own counts are not read)


def _fresh_usage():
    return replaced(llm, _usage={}, _usage_saved={"at": time.time(), "dirty": False}, USAGE_FILE=_EMPTY)


def test_requests_and_tokens_are_counted_per_model_for_googles_day():
    with _fresh_usage(), replaced(llm, save_usage=lambda: None):
        llm.note_request("gemini-3.1-flash-lite")
        llm.note_request("gemini-3.1-flash-lite")
        llm.note_tokens("gemini-3.1-flash-lite", types.SimpleNamespace(total_token_count=1200))
        llm.note_tokens("gemini-3.1-flash-lite", None)                       # (no usage given: nothing)
        llm.note_request("gemini-3.5-flash")
        used = llm.usage_today()
        lite, flash = used["models"]["gemini-3.1-flash-lite"], used["models"]["gemini-3.5-flash"]
        assert lite["requests"] == 2 and lite["tokens"] == 1200 and lite["limit"] is None and lite["left"] is None, lite
        assert flash["requests"] == 1 and flash["limit"] == 20 and flash["left"] == 19, flash
        assert used["requests"] == 3 and used["tokens"] == 1200
        # Google's day ends at midnight Pacific time: the counts start again, what was learned stays
        llm._usage["limits"]["gemini-3.1-flash-lite"] = 500
        with replaced(llm, quota_day=lambda at=None: "2099-01-01"):
            again = llm.usage_today()
        assert again["requests"] == 0 and again["models"]["gemini-3.1-flash-lite"]["limit"] == 500


def test_the_quota_day_turns_at_midnight_in_california():
    winter = datetime.datetime(2026, 11, 18, 14, 59, tzinfo=datetime.timezone(datetime.timedelta(hours=7))).timestamp()
    assert llm.quota_day(winter) == "2026-11-17", "14.59 WIB in November is still the day before in California"
    assert llm.quota_day(winter + 120) == "2026-11-18"
    resets = datetime.datetime.fromtimestamp(llm.quota_resets_at(winter), datetime.timezone(datetime.timedelta(hours=7)))
    assert (resets.hour, resets.minute) == (15, 0), resets


def test_a_used_up_answer_teaches_the_limit_and_leaves_nothing():
    error = Exception("429 RESOURCE_EXHAUSTED. {'error': {'details': [{'violations': [{'quotaMetric': 'generativelanguage.googleapis.com/"
                      "generate_content_free_tier_requests', 'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier', 'quotaValue': '250'}]}]}}")
    with _fresh_usage(), replaced(llm, save_usage=lambda: None, _resting_until={}, _rest_reason={}, _last_error={}):
        llm.report_error("gemini-flash-latest", error)
        used = llm.usage_today()["models"]["gemini-flash-latest"]
    assert used["limit"] == 250 and used["used_up"] and used["left"] == 0, used


def test_tokens_are_counted_from_every_answer_also_a_streamed_one():
    class Models:
        def generate_content(self, model, contents, config=None):
            return types.SimpleNamespace(text="ok", usage_metadata=types.SimpleNamespace(total_token_count=300))

        def generate_content_stream(self, model, contents, config=None):
            yield types.SimpleNamespace(usage_metadata=None)
            yield types.SimpleNamespace(usage_metadata=types.SimpleNamespace(total_token_count=450))
    with _fresh_usage(), replaced(llm, save_usage=lambda: None):
        counted = llm._CountedModels(Models())
        counted.generate_content(model="gemini-3.1-flash-lite", contents="hai")
        assert len(list(counted.generate_content_stream(model="gemini-3.1-flash-lite", contents="hai"))) == 2
        assert llm.usage_today()["models"]["gemini-3.1-flash-lite"]["tokens"] == 750


def test_the_counts_are_never_written_to_the_real_file_by_the_tests():
    written = []
    with _fresh_usage(), replaced(llm, USAGE_FILE=llm._REAL_USAGE_FILE), replaced(__import__("storage"), save_json=lambda *a, **k: written.append(a)):
        llm.note_request("gemini-3.1-flash-lite")
        llm._usage_saved["dirty"] = True
        llm.save_usage()
    assert written == [], "logs/ai_usage.json is the user's"
    with tempfile.TemporaryDirectory() as folder, _fresh_usage(), replaced(llm, USAGE_FILE=Path(folder) / "ai_usage.json"):
        llm.note_request("gemini-3.1-flash-lite")
        llm._usage_saved["dirty"] = True
        llm.save_usage()
        saved = json.loads((Path(folder) / "ai_usage.json").read_text())
        assert saved["models"]["gemini-3.1-flash-lite"]["requests"] == 1 and "limits" in saved


def _quiet_services():
    """Every check that would ask something real, answered here."""
    import local_llm
    import project_builder
    return [replaced(ai_status, _version=lambda name, exe: "1.0.0", _ollama_loaded=lambda: [{"name": config.LOCAL_MODEL, "size_vram": 3 * 1024 ** 3}]),
            replaced(local_llm, available=lambda refresh=False: True, status_reason=lambda: ""),
            replaced(project_builder, agent_exe=lambda agent: f"/usr/bin/{agent}", quota_left=lambda: "")]


def _snapshot(*more):
    import contextlib
    with contextlib.ExitStack() as stack:
        for change in [*_quiet_services(), *more]:
            stack.enter_context(change)
        return ai_status.snapshot()


def test_the_snapshot_names_every_service_and_never_a_key():
    snap = _snapshot()
    ids = [p["id"] for p in snap["providers"]]
    for wanted in ("gemini", "qwen", "antigravity", "claude", "google_stt", "whisper", "edge", "piper", "voiceprint", "images"):
        assert wanted in ids, (wanted, ids)
    for p in snap["providers"]:
        assert p["state"] in ("ok", "warn", "down", "off") and p["name"] and p["status"] and p.get("short"), p
    assert snap["total"] == sum(p["state"] != "off" for p in snap["providers"]) and 0 <= snap["connected"] <= snap["total"]
    assert {a["id"] for a in snap["agents"]} >= {"listen", "web", "screen", "build", "time"}
    assert {"facts", "habits", "corrections", "commands", "routes"} <= set(snap["memory"])
    said = json.dumps(snap)
    for key in llm.configured_keys():
        assert key not in said, "an API key never goes to the HUD"


def test_a_broken_service_shows_as_broken():
    import project_builder
    import tts
    gone = _snapshot(replaced(llm, health=lambda: {"state": "network", "detail": "getaddrinfo failed", "model": "gemini-3.1-flash-lite",
                                                   "last_ok": 0, "per_day": False, "key": 1}),
                     replaced(project_builder, quota_left=lambda: "Kuota Antigravity habis, pulih sekitar 2 hari 16 jam lagi"),
                     replaced(tts.tts_engine, edge_down_until=time.time() + 30))
    by = {p["id"]: p for p in gone["providers"]}
    assert by["gemini"]["state"] == "down" and by["gemini"]["status"] == "Terputus"
    assert by["antigravity"]["state"] == "down" and by["antigravity"]["detail"] == "pulih sekitar 2 hari 16 jam", by["antigravity"]
    assert by["edge"]["state"] == "down" and gone["down"] >= 3
    missing = _snapshot(replaced(project_builder, agent_exe=lambda agent: None))
    claude = next(p for p in missing["providers"] if p["id"] == "claude")
    assert claude["state"] == "off" and claude["status"] == "Tidak terpasang", "not installed is nothing wrong: grey, not red"


def test_the_daily_quota_is_shown_where_the_limit_is_known():
    with _fresh_usage(), replaced(llm, save_usage=lambda: None):
        for _ in range(5):
            llm.note_request("gemini-3.5-flash")
        snap = _snapshot(replaced(llm, health=lambda: {"state": "ok", "detail": "", "model": "gemini-3.5-flash", "last_ok": time.time(),
                                                       "per_day": False, "key": 1}))
    gemini = next(p for p in snap["providers"] if p["id"] == "gemini")
    assert gemini["meter"]["limit"] == 20 and gemini["meter"]["used"] == 5 and "sisa 15 dari 20" in gemini["meter"]["text"], gemini["meter"]
    row = next(r for r in gemini["models"] if r["model"] == "gemini-3.5-flash")
    assert row["today"] == "5/20" and row["active"]


def test_the_hud_serves_and_streams_it():
    import hud_server
    server = Path(hud_server.__file__).read_text(encoding="utf-8")
    assert '"/api/ai"' in server and '"ai_status"' in server
    page = (Path(hud_server.__file__).parent / "hud" / "index.html").read_text(encoding="utf-8")
    assert 'case "ai_status"' in page and "renderDeck(ev.ai_status)" in page
    assert 'id="moreChips"' not in page and 'id="quickUsed"' not in page, "the buttons under the command bar are gone (asked 18 Nov)"
    assert 'id="cmdInput"' in page and '<kbd aria-hidden="true">/</kbd>' in page
    assert 'id="healthPanel"' not in page and "/api/health" not in page and '"/api/health"' not in server, \
        "the Health menu and /api/health endpoint are completely removed (asked 28 Nov)"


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
