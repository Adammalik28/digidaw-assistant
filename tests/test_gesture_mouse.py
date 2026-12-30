"""Offline regression tests for camera hand-gesture mouse (gesture_mouse.py).
Uses synthetic 21-point hand landmarks so no physical webcam or OS pointer is touched."""
import os
import sys
from pathlib import Path

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import brain
import gesture_mouse as gm
import local_router
import settings


def _make_hand(
    *,
    cx: float = 0.5,
    cy: float = 0.65,
    palm: float = 0.14,
    thumb: bool = False,
    index: bool = True,
    middle: bool = False,
    ring: bool = False,
    pinky: bool = False,
    index_pinch: float | None = None,
    middle_pinch: float | None = None,
    ring_pinch: float | None = None,
    v_spread: float = 0.25,
) -> list[tuple[float, float]]:
    """Build a valid 21-landmark synthetic hand with controlled finger extension and pinch ratios."""
    pts = [(cx, cy)] * 21
    pts[gm.WRIST] = (cx, cy)

    # MCPs around top of palm (middle MCP distance from wrist == palm)
    pts[gm.INDEX_MCP] = (cx - palm * 0.35, cy - palm * 0.92)
    pts[gm.MIDDLE_MCP] = (cx, cy - palm)
    pts[gm.RING_MCP] = (cx + palm * 0.35, cy - palm * 0.92)
    pts[gm.PINKY_MCP] = (cx + palm * 0.65, cy - palm * 0.80)

    def _finger(mcp_i, pip_i, dip_i, tip_i, is_up: bool, dx_tip: float = 0.0):
        mx, my = pts[mcp_i]
        if is_up:
            pts[pip_i] = (mx + dx_tip * 0.4, my - palm * 0.45)
            pts[dip_i] = (mx + dx_tip * 0.7, my - palm * 0.75)
            pts[tip_i] = (mx + dx_tip, my - palm * 1.05)
        else:
            # Curled back toward wrist
            pts[pip_i] = (mx, my - palm * 0.20)
            pts[dip_i] = (mx, my + palm * 0.08)
            pts[tip_i] = (mx, my + palm * 0.22)

    spread = palm * max(0.0, v_spread - 0.35) * 0.5
    _finger(gm.INDEX_MCP, gm.INDEX_PIP, gm.INDEX_DIP, gm.INDEX_TIP, index, dx_tip=-spread)
    _finger(gm.MIDDLE_MCP, gm.MIDDLE_PIP, gm.MIDDLE_DIP, gm.MIDDLE_TIP, middle, dx_tip=spread)
    _finger(gm.RING_MCP, gm.RING_PIP, gm.RING_DIP, gm.RING_TIP, ring)
    _finger(gm.PINKY_MCP, gm.PINKY_PIP, gm.PINKY_DIP, gm.PINKY_TIP, pinky)

    # Thumb base & tip
    pts[gm.THUMB_CMC] = (cx - palm * 0.35, cy - palm * 0.25)
    pts[gm.THUMB_MCP] = (cx - palm * 0.55, cy - palm * 0.50)
    pts[gm.THUMB_IP] = (cx - palm * 0.70, cy - palm * 0.70)
    if index_pinch is not None:
        ix, iy = pts[gm.INDEX_TIP]
        pts[gm.THUMB_TIP] = (ix - palm * index_pinch, iy)
    elif middle_pinch is not None:
        mx, my = pts[gm.MIDDLE_TIP]
        # Place thumb on the right/lower side of middle tip (curled middle meets thumb, index stays extended away)
        pts[gm.THUMB_TIP] = (mx + palm * middle_pinch, my)
    elif ring_pinch is not None:
        rx, ry = pts[gm.RING_TIP]
        # Place thumb near ring tip while index & middle tips stay well clear
        pts[gm.THUMB_TIP] = (rx + palm * ring_pinch, ry)
    elif thumb:
        pts[gm.THUMB_TIP] = (cx - palm * 1.05, cy - palm * 0.85)
    else:
        pts[gm.THUMB_TIP] = (cx - palm * 0.35, cy - palm * 0.55)
    return pts


def test_one_euro_filter_and_active_box():
    # One-Euro dampens small jitter while tracking large sweeps rapidly
    f = gm.OneEuroFilter(min_cutoff=1.0, beta=0.03)
    vals = [f.filter(0.5 + (0.004 if i % 2 else -0.004), i * 0.033) for i in range(12)]
    assert max(abs(v - 0.5) for v in vals[4:]) < 0.003, vals
    # Large jump converges fast
    for i in range(12, 22):
        last = f.filter(0.9, i * 0.033)
    assert last > 0.80, last

    # Active box mirroring & clamping
    nx, ny = gm.map_active_box(0.5, 0.45, mirror=True, margin_x=0.16, margin_top=0.12, margin_bottom=0.22)
    assert abs(nx - 0.5) < 1e-6 and abs(ny - 0.5) < 1e-6, (nx, ny)
    # Moving hand left in raw camera image (x < margin) maps to RIGHT edge (1.0) when mirrored
    rx, ry = gm.map_active_box(0.10, 0.05, mirror=True, margin_x=0.16, margin_top=0.12, margin_bottom=0.22)
    assert rx == 1.0 and ry == 0.0, (rx, ry)
    lx, ly = gm.map_active_box(0.90, 0.90, mirror=True, margin_x=0.16, margin_top=0.12, margin_bottom=0.22)
    assert lx == 0.0 and ly == 1.0, (lx, ly)


def test_pointing_pinch_freeze_click_and_drag():
    sm = gm.GestureStateMachine(cursor_mode="absolute", media_shortcuts=True)

    # 1. Pointing moves cursor smoothly
    a1 = sm.update(_make_hand(cx=0.5, cy=0.65, index=True, index_pinch=0.80), 1.00)
    assert a1 and a1[0][0] == "move_abs" and sm.pose == "point", (a1, sm.pose)

    # 2. Pre-pinch (0.34 < PINCH_PRE=0.40, right after fingers were apart) freezes cursor so it never drifts off small buttons
    a2 = sm.update(_make_hand(cx=0.42, cy=0.60, index=True, index_pinch=0.34), 1.04)
    assert a2 == [] and sm.pose == "aim_lock", (a2, sm.pose)

    # 3. Quick pinch + release (< 0.35s) emits left_click, but only after 2 consecutive pinched frames
    a3 = sm.update(_make_hand(cx=0.42, cy=0.60, index=True, index_pinch=0.20), 1.08)
    assert not any(x[0] == "left_click" for x in a3) and sm.pose == "aim_lock", (a3, sm.pose)
    sm.update(_make_hand(cx=0.42, cy=0.60, index=True, index_pinch=0.20), 1.10)
    assert sm.pose == "pinch", sm.pose
    a4 = sm.update(_make_hand(cx=0.42, cy=0.60, index=True, index_pinch=0.60), 1.20)
    assert a4 == [("left_click",)], a4

    # 4. Held pinch (>= 0.35s) enters drag mode, moves, then releases cleanly
    sm.update(_make_hand(cx=0.5, cy=0.65, index=True, index_pinch=0.80), 1.90)   # fingers apart: armed
    sm.update(_make_hand(cx=0.5, cy=0.65, index=True, index_pinch=0.18), 1.95)
    sm.update(_make_hand(cx=0.5, cy=0.65, index=True, index_pinch=0.18), 2.00)
    a_drag = sm.update(_make_hand(cx=0.45, cy=0.60, index=True, index_pinch=0.18), 2.40)
    assert ("left_down",) in a_drag and any(x[0] == "move_abs" for x in a_drag) and sm.pose == "drag", a_drag
    # If hand disappears during drag, left_up is automatically emitted after LOST_DRAG_RELEASE
    assert sm.update(None, 2.45) == []
    a_lost = sm.update(None, 2.85)
    assert a_lost == [("left_up",)], a_lost


def test_light_left_pinch_clicks_once_on_release():
    for mode in ("relative", "absolute"):
        for first, second in ((0.32, 0.32), (0.29, 0.35)):
            sm = gm.GestureStateMachine(cursor_mode=mode)
            sm.update(_make_hand(index_pinch=0.75), 1.00)
            for t, ratio in ((1.04, first), (1.08, second)):
                assert sm.update(_make_hand(index_pinch=ratio), t) == []
            assert sm.update(_make_hand(index_pinch=0.65), 1.12) == [("left_click",)]
            assert ("left_click",) not in sm.update(_make_hand(index_pinch=0.65), 1.16)


def test_light_left_pinch_rejects_hover_and_interrupted_contact():
    open_hand = _make_hand(index_pinch=0.75)
    light = _make_hand(index_pinch=0.32)
    hover = _make_hand(index_pinch=0.35)
    scroll = _make_hand(index=True, middle=True)
    for frames in ((hover, hover, hover), (light, None, hover), (light, scroll, light)):
        sm = gm.GestureStateMachine()
        actions = []
        for i, frame in enumerate((open_hand, *frames, open_hand)):
            actions.extend(sm.update(frame, 1.00 + i * 0.04))
        assert not any(a[0] in ("left_click", "left_down") for a in actions), actions


def test_click_snap_uses_rewound_target_not_fingertip_drift():
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    sm.update(_make_hand(cy=0.60, index_pinch=0.80), 1.00)
    drift = sm.update(_make_hand(cy=0.70, index_pinch=0.80), 1.08)
    rewind = sm.update(_make_hand(cy=0.70, index_pinch=0.29), 1.10)
    assert rewind and rewind[0][0] == "move_abs" and rewind != drift
    sm.update(_make_hand(cy=0.70, index_pinch=0.29), 1.14)
    assert sm.update(_make_hand(cy=0.70, index_pinch=0.65), 1.18) == [("left_click",)]
    assert sm.last_cursor_norm == rewind[0][1:], "snap on release must use the locked cursor"


def test_lost_pinch_requires_a_fresh_open_and_close():
    opened = _make_hand(index_pinch=0.80)
    closed = _make_hand(index_pinch=0.18)
    for returning_hand in (opened, closed):
        for idle_frame in (False, True):
            sm = gm.GestureStateMachine()
            sm.update(opened, 1.00)
            sm.update(closed, 1.04)
            sm.update(closed, 1.08)
            assert sm.pose == "pinch"
            sm.update(None, 1.10)
            if idle_frame:
                sm.update(None, 1.35)
            actions = sm.update(returning_hand, 1.50)
            actions += sm.update(returning_hand, 1.55)
            assert not any(a[0] in ("left_click", "left_down", "left_up") for a in actions), actions
            sm.update(opened, 1.60)
            sm.update(closed, 1.64)
            sm.update(closed, 1.68)
            assert sm.update(opened, 1.74) == [("left_click",)]


def test_pinch_confirmation_needs_uninterrupted_frames():
    sm = gm.GestureStateMachine()
    opened = _make_hand(index_pinch=0.80)
    closed = _make_hand(index_pinch=0.18)
    sm.update(opened, 1.00)
    sm.update(closed, 1.04)
    sm.update(None, 1.08)
    sm.update(closed, 1.12)
    assert ("left_click",) not in sm.update(opened, 1.16)


def test_brief_tracking_loss_preserves_drag_but_timeout_releases_once():
    sm = gm.GestureStateMachine()
    opened = _make_hand(index_pinch=0.80)
    closed = _make_hand(index_pinch=0.18)
    sm.update(opened, 1.00)
    sm.update(closed, 1.04)
    sm.update(closed, 1.08)
    assert ("left_down",) in sm.update(closed, 1.42)
    assert sm.update(None, 1.46) == []
    assert ("left_up",) not in sm.update(closed, 1.50) and sm.pose == "drag"
    assert sm.update(None, 1.54) == []
    resumed = sm.update(closed, 1.90)
    assert resumed[0] == ("left_up",)
    resumed += sm.update(opened, 1.94)
    assert [a for a in resumed if a[0].startswith("left_")] == [("left_up",)]


def test_zoom_exit_requires_a_fresh_pinch():
    opened = _make_hand(index_pinch=0.80)
    closed = _make_hand(index_pinch=0.18)
    second = _make_hand(cx=0.75, index_pinch=0.18)
    spread = _make_hand(cx=0.83, index_pinch=0.18)
    for mode in ("absolute", "relative"):
        for delay in (0.12, 0.46):
            sm = gm.GestureStateMachine(cursor_mode=mode, two_hand_zoom=True)
            sm.update(opened, 1.00)
            sm.update(closed, 1.04, second_pts=second)
            assert sm.update(closed, 1.08, second_pts=spread) == [("zoom_delta", 1)]
            # One hand disappears, the other is still pinched.
            actions = sm.update(closed, 1.12) + sm.update(closed, 1.16)
            actions += sm.update(closed, 1.12 + delay) + sm.update(opened, 1.65)
            assert not any(a[0].startswith("left_") for a in actions), actions
            sm.update(closed, 1.70)
            sm.update(closed, 1.74)
            assert sm.update(opened, 1.78) == [("left_click",)]


def test_yield_cancels_drag_and_preserves_live_calibration():
    opened = _make_hand(index_pinch=0.80)
    closed = _make_hand(index_pinch=0.18)
    shifted = _make_hand(cx=0.63, index_pinch=0.18)
    for drag in (False, True):
        sm = gm.GestureStateMachine()
        sm.update(opened, 1.00)
        sm.update(closed, 1.04)
        sm.update(closed, 1.08)
        if drag:
            assert ("left_down",) in sm.update(closed, 1.42)
        assert sm.update(shifted, 1.46, yielded=True) == ([("left_up",)] if drag else [])
        assert sm.update(shifted, 1.50, yielded=True) == []
        assert sm.pose == "yield" and sm.last_aim_raw == gm.analyze_hand(shifted)["aim"]
        actions = sm.update(shifted, 1.54) + sm.update(shifted, 1.58) + sm.update(opened, 1.62)
        assert not any(a[0].startswith("left_") for a in actions), actions
        sm.update(None, 1.70)
        sm.update(None, 2.10)
        assert sm.calibrate_center() is None


def test_resume_without_a_hand_clears_automatic_pause_immediately():
    sm = gm.GestureStateMachine()
    sm.update(_make_hand(index_pinch=0.8), 1.0, yielded=True)
    assert sm.pose == "yield"
    assert sm.update(None, 1.1) == []
    assert sm.pose == "idle" and not sm.last_hand_label, "no longer paused: show that tracking is waiting"
    assert sm.update(_make_hand(index_pinch=0.8), 1.2)[0][0] == "move_abs"
    target = sm.last_cursor_norm
    sm.update(None, 1.3, yielded=True)
    sm.update(None, 1.4)
    sm.update(_make_hand(cx=0.57, index_pinch=0.8), 1.5)
    assert sm.last_cursor_norm == target, "a brief tracking gap must not move the cursor on resume"


def test_secondary_clicks_require_consecutive_contacts():
    for ring, name in ((False, "right_click"), (True, "middle_click")):
        sm = gm.GestureStateMachine(media_shortcuts=True)
        opened = _make_hand(middle=True, ring=ring)
        pinch = {"ring_pinch": 0.21} if ring else {"middle_pinch": 0.31}
        closed = _make_hand(index=False, **pinch)
        for i, hand in enumerate((opened, closed, opened, closed)):
            assert (name,) not in sm.update(hand, 1.00 + 0.16 * i)
        assert sm.update(closed, 1.64) == [(name,)]


def test_calibration_retries_invalid_corners_without_changing_sensitivity():
    from unittest.mock import patch

    sm = gm.GestureStateMachine(mirror=True)
    with (
        patch.object(gm, "_sm", sm),
        patch.object(gm, "_saved_center", [0.5, 0.45]),
        patch.object(gm, "_cal2_tl", None),
        patch.object(gm, "is_active", return_value=True),
        patch.object(gm, "gesture_sensitivity") as save,
    ):
        sm.update(_make_hand(cx=0.70, cy=0.45), 1.0, yielded=True)
        assert gm.calibrate_corner("tl")["ok"] and gm.status()["calibration_pending"]
        assert not gm.calibrate_corner("br")["ok"]
        sm.update(_make_hand(cx=0.85, cy=0.30), 1.1, yielded=True)
        assert not gm.calibrate_corner("br")["ok"]
        sm.update(None, 1.2)
        assert not gm.calibrate_corner("br")["ok"]
        save.assert_not_called()
        sm.update(_make_hand(cx=0.35, cy=0.80), 1.3, yielded=True)
        result = gm.calibrate_corner("br")
        assert result["ok"] and not gm.status()["calibration_pending"]
        save.assert_called_once_with(level=result["sensitivity"])
        gm.calibrate_corner("tl")
        gm.calibrate(reset=True)
        assert not gm.status()["calibration_pending"]


def test_adaptive_depth_calibration_and_light_hysteresis():
    import cv2
    import numpy as np

    sm = gm.GestureStateMachine()
    for i in range(5):
        sm.update(_make_hand(palm=0.09), 1 + i * 0.04, yielded=True)
    assert sm._depth_gain > 1.15
    sm.calibrate_center()
    assert sm._depth_gain == 1.0
    sm.update(_make_hand(palm=0.23), 1.20)
    assert sm._depth_gain == 1.0, "one noisy frame changed the cursor gain"
    for i in range(18):
        sm.update(_make_hand(palm=0.14), 1.24 + i * 0.04)
    assert 0.85 <= sm._depth_gain < 0.90
    sm.reset_calibration()
    sm.update(_make_hand(palm=0.14), 2.0)
    assert abs(sm._depth_gain - 1.0) < 1e-6
    sm.configure(depth_compensation=False)
    sm.update(_make_hand(palm=0.09), 2.5)
    assert sm._depth_gain == 1.0

    dim = False
    for brightness, expected in [(86, False), (80, True), (86, True), (91, False), (85, False)]:
        frame = np.full((32, 32, 3), brightness, dtype=np.uint8)
        _, dim = gm._enhance_low_light(cv2, frame, dim)
        assert dim == expected


def test_magnetic_snap_discards_stale_targets():
    from unittest.mock import patch

    snapper = gm._MagneticSnapper()
    with patch.object(gm.config, "GESTURE_MAGNETIC_SNAP", True), patch.object(gm, "time") as clock:
        clock.monotonic.return_value = 10.0
        snapper.set_targets([(960, 540)])
        assert snapper.snap_norm(0.505, 0.5) == (0.5, 0.5, True)
        clock.monotonic.return_value += snapper.MAX_TARGET_AGE + 0.1
        assert snapper.snap_norm(0.505, 0.5) == (0.505, 0.5, False)
        snapper.set_targets([(960, 540)])
        with patch("linux_desktop._hypr_json", return_value={}):
            snapper._refresh_worker()
        assert snapper.snap_norm(0.505, 0.5) == (0.505, 0.5, False)


def test_preview_only_encodes_requested_frames():
    from unittest.mock import patch

    sm = gm.GestureStateMachine()
    with (
        patch.dict(gm._preview, frame=None, jpeg=None, requested_at=-float("inf")),
        patch.object(gm, "_render_preview", return_value=b"image") as render,
        patch.object(gm, "time") as clock,
    ):
        clock.monotonic.return_value = 10.0
        assert gm.get_preview_jpeg() == b""
        for i in range(30):
            clock.monotonic.return_value = 10.0 + i / 30
            sm.pose = "point"
            gm._publish_preview(i, None, sm, False, None)
            sm.pose = "pause"
            if i % 4 == 3:
                assert gm.get_preview_jpeg() == gm.get_preview_jpeg() == b"image"
                assert render.call_args.args[0] == i and render.call_args.args[2].pose == "point"
        assert render.call_count == 7
        clock.monotonic.return_value = 12.0
        gm._publish_preview(30, None, sm, False, None)
        assert gm._preview["frame"] is None and gm.get_preview_jpeg() == b""
        assert render.call_count == 7


def test_worker_guards_camera_and_discards_stopped_frames():
    import threading
    from types import SimpleNamespace
    from unittest.mock import patch

    import numpy as np

    with (
        patch.object(gm, "ensure_model", return_value=gm.MODEL_PATH),
        patch.object(gm, "_open_camera") as camera,
        patch("mediapipe.tasks.python.vision.HandLandmarker.create_from_options") as create,
        patch.object(gm, "VirtualPointer") as pointer,
        patch.object(gm, "_MagneticSnapper") as snapper,
        patch.object(gm, "_active_app_context", return_value=("desktop", {})),
        patch.object(gm, "_emit_state"),
        patch.object(gm, "_say"),
        patch.object(gm, "_reclaim_memory"),
        patch.dict(gm._state),
        patch("presence._locked") as locked,
        patch("presence.in_call") as in_call,
        patch("presence.is_away", return_value=False),
        patch("presence.touch"),
        patch("hud_server.close_gesture_pip"),
        patch("screen_agent.running", return_value=False),
        patch.object(gm, "_should_auto_yield", return_value=False),
    ):
        for locked.return_value, in_call.return_value in ((True, ""), (False, "meeting")):
            gm._state.update(active=True, pose="starting")
            gm._worker(gm._gen, threading.Event())
            assert not gm.status()["active"] and gm.status()["pose"] == "off"
            camera.assert_not_called()
        locked.return_value, in_call.return_value = False, ""
        stop = threading.Event()
        cap = camera.return_value
        cap.read.return_value = (True, np.full((32, 32, 3), 100, dtype=np.uint8))
        hand = [SimpleNamespace(x=x, y=y, z=0.0) for x, y in _make_hand()]
        results = iter(([], [hand]))

        def detect(image, timestamp):
            hands = next(results)
            if hands:
                stop.set()
            return SimpleNamespace(hand_landmarks=hands)

        create.return_value.detect_for_video.side_effect = detect
        gm._worker(gm._gen, stop)
        assert cap.read.call_count == 2 and not gm.status()["error"]
        pointer.return_value.apply.assert_not_called()
        snapper.return_value.refresh_async.assert_not_called()
        create.return_value.close.assert_called_once()
        cap.release.assert_called_once()


def test_pause_reasons_are_reported_even_when_pose_stays_yield():
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    import hud_server

    hand = [SimpleNamespace(x=x, y=y, z=0.0) for x, y in _make_hand(index_pinch=0.8)]
    detector = Mock()
    detector.detect_for_video.return_value = SimpleNamespace(hand_landmarks=[hand])
    cap = Mock()
    cap.read.return_value = (True, object())
    states = []
    stop = Mock()
    stop.is_set.return_value = False

    def observe():
        state = gm.status()
        states.append((state, gm.gesture_status() if state["active"] else "", gm._preview["frame"] is not None))
        if state["pose"] == "point":
            stop.is_set.return_value = True

    with (
        patch.object(gm, "ensure_model", return_value=gm.MODEL_PATH),
        patch.object(gm, "_open_camera", return_value=cap),
        patch.object(gm, "_enhance_low_light", return_value=(object(), False)),
        patch("cv2.cvtColor"), patch("mediapipe.Image"),
        patch("mediapipe.tasks.python.vision.HandLandmarker.create_from_options", return_value=detector),
        patch.object(gm, "VirtualPointer"), patch.object(gm, "_MagneticSnapper"),
        patch.object(gm, "_active_app_context", return_value=("desktop", {})),
        patch.object(gm, "_should_pause_fullscreen", side_effect=[False, False, True, False]),
        patch.object(gm, "_should_auto_yield", side_effect=[True, False]),
        patch("screen_agent.running", side_effect=[False, True, False]),
        patch.object(gm, "_privacy_stop_reason", return_value=""),
        patch.object(gm, "_emit_state", side_effect=observe), patch.object(gm, "_say"),
        patch.object(gm, "_reclaim_memory"), patch.dict(gm._state),
        patch.dict(gm._preview, frame=None, jpeg=None, requested_at=10.0),
        patch.object(gm, "time", wraps=gm.time) as clock,
        patch("presence.touch"), patch("hud_server.close_gesture_pip"),
    ):
        clock.monotonic.return_value = 10.0
        gm._worker(gm._gen, stop)
    paused = [(s, msg, preview) for s, msg, preview in states if s["pose"] == "yield"]
    assert [s.get("yield_reason") for s, _, _ in paused] == ["input", "screen_agent", "fullscreen"], paused
    for (s, msg, _), phrase in zip(paused, ("mouse", "agen layar", "layar penuh")):
        assert s["yielded"] and phrase in msg.lower() and phrase in s["yield_label"].lower(), (msg, s)
        with patch.object(gm, "is_active", return_value=True), patch.object(gm, "status", return_value=s):
            assert s["yield_label"] in hud_server.waybar_snapshot()["tooltip"]
    assert paused[0][2] and not paused[-1][2], "no stale frame while capture is suspended"
    assert not paused[-1][0]["hand_seen"] and not paused[-1][0]["hand"] and not paused[-1][0]["fps"]
    assert [s["pose"] for s, _, _ in states[-2:]] == ["point", "off"]
    assert all(not s["yield_reason"] and not s["yield_label"] for s, _, _ in states[-2:])


def test_camera_read_failures_release_drag_before_shutdown():
    from itertools import count
    from unittest.mock import Mock, patch

    sm = gm.GestureStateMachine()
    closed = _make_hand(index_pinch=0.18)
    sm.update(_make_hand(index_pinch=0.80), 1.00)
    sm.update(closed, 1.04)
    sm.update(closed, 1.08)
    assert ("left_down",) in sm.update(closed, 1.42)

    # The camera stays open, but cap.read() returns no frame for >300 ms.
    clock = count(20)
    cap = Mock()
    cap.read.return_value = (False, None)
    stop = Mock()
    stop.is_set.side_effect = lambda: cap.read.call_count >= 8
    with (
        patch.object(gm, "time", wraps=gm.time) as worker_clock,
        patch.object(gm, "ensure_model", return_value=gm.MODEL_PATH),
        patch.object(gm, "_open_camera", return_value=cap),
        patch("mediapipe.tasks.python.vision.HandLandmarker.create_from_options"),
        patch.object(gm, "_build_sm", return_value=sm),
        patch.object(gm, "VirtualPointer") as pointer,
        patch.object(gm, "_MagneticSnapper"),
        patch.object(gm, "_active_app_context", return_value=("desktop", {})),
        patch.object(gm, "_emit_state"),
        patch.dict(gm._state),
        patch("presence._locked", return_value=False),
        patch("presence.in_call", return_value=False),
        patch("hud_server.close_gesture_pip"),
    ):
        worker_clock.monotonic.side_effect = lambda: next(clock) / 10
        gm._worker(gm._gen, stop)
        assert cap.read.call_count == 8
        pointer.return_value.apply.assert_called_once_with(("left_up",))


def test_deadzone_drop_grace_rewind_calibration_and_shaka_volume():
    sm = gm.GestureStateMachine(cursor_mode="absolute", media_shortcuts=True)

    # 1. Steady aiming + micro-tremor suppressed by deadzone
    a0 = sm.update(_make_hand(cx=0.500, cy=0.650, index=True, index_pinch=0.80), 1.00)
    assert a0 and a0[0][0] == "move_abs", a0
    a_tiny = sm.update(_make_hand(cx=0.5005, cy=0.6505, index=True, index_pinch=0.80), 1.033)
    assert a_tiny == [], f"Micro-tremor should be suppressed by deadzone: {a_tiny}"

    # 2. Hand-drop grace window (1-2 blurred frames keep pose instead of snapping to idle)
    assert sm.update(None, 1.066) == []
    assert sm.pose == "point", f"Should hold pose during grace window: {sm.pose}"
    # Prolonged drop (> HAND_DROP_GRACE) transitions cleanly to idle
    sm.update(None, 1.30)
    assert sm.pose == "idle", sm.pose

    # 3. Pre-pinch lookback rewind snaps cursor back to steady target before finger dipped
    sm.update(_make_hand(cx=0.50, cy=0.60, index=True, index_pinch=0.85), 2.00)
    sm.update(_make_hand(cx=0.50, cy=0.60, index=True, index_pinch=0.82), 2.04)
    # Finger suddenly dips down right as pinch begins
    a_dip = sm.update(_make_hand(cx=0.50, cy=0.68, index=True, index_pinch=0.78), 2.08)
    a_lock = sm.update(_make_hand(cx=0.50, cy=0.70, index=True, index_pinch=0.36), 2.10)
    assert sm.pose == "aim_lock"
    if a_lock:
        # Rewound Y must be higher (smaller) than the dipped position
        assert a_lock[0][0] == "move_abs" and a_lock[0][2] < a_dip[0][2], (a_lock, a_dip)

    # 4. Calibration recenters active box to current resting hand position
    sm.update(_make_hand(cx=0.45, cy=0.70, index=True, index_pinch=0.85), 3.00)
    cal = sm.calibrate_center()
    assert cal is not None and abs(cal[0] - (1.0 - sm.last_aim_raw[0])) < 0.05, cal
    a_centered = sm.update(_make_hand(cx=0.45, cy=0.70, index=True, index_pinch=0.85), 3.05)
    assert a_centered and abs(a_centered[0][1] - 0.5) < 0.05 and abs(a_centered[0][2] - 0.5) < 0.05, a_centered
    sm.reset_calibration()
    assert (sm.center_x, sm.center_y) == (0.50, 0.45)

    # 5. Shaka (thumb + pinky only) vertical raise increases volume after 2-frame confirm
    sm.update(_make_hand(cy=0.72, thumb=True, index=False, middle=False, ring=False, pinky=True), 4.00)
    sm.update(_make_hand(cy=0.72, thumb=True, index=False, middle=False, ring=False, pinky=True), 4.05)
    a_vol = sm.update(_make_hand(cy=0.60, thumb=True, index=False, middle=False, ring=False, pinky=True), 4.25)
    assert any(x[0] == "volume_delta" and x[1] > 0 for x in a_vol) and sm.pose == "volume", (a_vol, sm.pose)

    # 6. Tactile click PCM builds valid non-empty bytes
    pcm = gm._make_tick_pcm(1150.0, 16, 0.13)
    assert len(pcm) > 100


def test_no_spurious_clicks_from_resting_or_fist_hands():
    """Regression (6 Dec): the cursor clicked by itself without any deliberate pinch."""
    bad = ("left_click", "left_down", "right_click")

    # 1. Relaxed hand whose thumb simply rests against the index tip from the very first frame: no click, no drag,
    #    and the cursor must keep following the finger (it used to freeze and click)
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    acts = []
    for i in range(14):
        acts += sm.update(_make_hand(cx=0.5 + 0.004 * i, cy=0.65, index=True, index_pinch=0.18), 1.0 + i * 0.033)
    assert not any(a[0] in bad for a in acts), acts
    assert any(a[0] == "move_abs" for a in acts), "cursor must not freeze while the thumb merely rests there"
    assert sm.pose != "aim_lock"

    # 2. A single noisy pinched frame between open frames never clicks
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    acts = []
    for t, p in ((1.00, 0.80), (1.033, 0.80), (1.066, 0.15), (1.10, 0.80), (1.133, 0.80)):
        acts += sm.update(_make_hand(cx=0.5, cy=0.65, index=True, index_pinch=p), t)
    assert not any(a[0] in bad for a in acts), acts

    # 3. Pointing, then the hand closes into a fist with the thumb over the index: not a click
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    acts = sm.update(_make_hand(index=True, index_pinch=0.80), 1.00)
    for i in range(6):
        acts += sm.update(_make_hand(index=False, thumb=False, index_pinch=0.15), 1.05 + i * 0.033)
    assert not any(a[0] in bad for a in acts), acts

    # 4. Thumb touching the middle finger of a resting hand (never opened first): no right click
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    acts = []
    for i in range(8):
        acts += sm.update(_make_hand(index=True, middle=True, middle_pinch=0.15), 1.0 + i * 0.033)
    assert not any(a[0] in bad for a in acts), acts

    # 5. A pinch that is too brief (shorter than MIN_CLICK_SEC) is a sensor glitch: no click on release
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    acts = []
    for t, p in ((1.00, 0.80), (1.02, 0.20), (1.03, 0.20), (1.04, 0.80)):
        acts += sm.update(_make_hand(cx=0.5, cy=0.65, index=True, index_pinch=p), t)
    assert not any(a[0] == "left_click" for a in acts), acts


def test_right_click_scroll_clutch_and_shortcuts():
    sm = gm.GestureStateMachine(cursor_mode="absolute", media_shortcuts=True)

    # 1. Open palm pauses cursor (clutch)
    a_pause = sm.update(_make_hand(thumb=True, index=True, middle=True, ring=True, pinky=True), 1.0)
    assert a_pause == [] and sm.pose == "pause", (a_pause, sm.pose)

    # 2. Middle pinch -> right click: works even after 0.75s transition through 2-finger pose AND when fingers curl down!
    sm.update(_make_hand(index=True, middle=True, v_spread=0.25), 1.10)  # armed while 2 fingers open
    sm.update(_make_hand(index=True, middle=True, v_spread=0.25), 1.55)  # 0.45s later (> old 0.40s bug!)
    assert sm.update(_make_hand(index=False, middle=False, middle_pinch=0.31), 1.85) == []  # frame 1 (aim_lock)
    a_rc = sm.update(_make_hand(index=False, middle=False, middle_pinch=0.31), 1.90)        # frame 2 -> right_click!
    assert ("right_click",) in a_rc, a_rc
    assert sm.update(_make_hand(index=False, middle=False, middle_pinch=0.31), 1.95) == []  # latched
    sm.update(_make_hand(index=True, middle=True, middle_pinch=0.60), 2.00)  # release

    # 3. Two fingers together moving up -> vertical scroll
    sm.update(_make_hand(cy=0.70, index=True, middle=True, v_spread=0.25), 2.00)
    a_scr = sm.update(_make_hand(cy=0.55, index=True, middle=True, v_spread=0.25), 2.08)
    assert any(x[0] == "scroll" and x[1] > 0 for x in a_scr) and sm.pose == "scroll", (a_scr, sm.pose)

    # 4. Wide Peace / V sign held steady >= 0.65s -> media_toggle
    sm.update(_make_hand(cx=0.5, cy=0.65, index=True, middle=True, v_spread=0.65), 3.00)
    assert sm.update(_make_hand(cx=0.5, cy=0.65, index=True, middle=True, v_spread=0.65), 3.30) == []
    a_peace = sm.update(_make_hand(cx=0.5, cy=0.65, index=True, middle=True, v_spread=0.65), 3.70)
    assert a_peace == [("media_toggle",)], a_peace

    # 5. Three-finger horizontal swipe -> workspace_delta
    sm.update(_make_hand(cx=0.70, cy=0.65, index=True, middle=True, ring=True, pinky=False), 5.00)
    a_sw = sm.update(_make_hand(cx=0.40, cy=0.65, index=True, middle=True, ring=True, pinky=False), 5.20)
    # Mirrored: raw cx 0.70 -> 0.40 means mirrored x went 0.30 -> 0.60 (rightward = +1)
    assert a_sw == [("workspace_delta", 1)], a_sw


def _open_palm(x, y=0.65):
    return _make_hand(cx=x, cy=y, thumb=True, middle=True, ring=True, pinky=True)


def test_palm_swipe_direction_cooldown_and_resume():
    for mirror in (True, False):
        for mode in ("absolute", "relative"):
            sm = gm.GestureStateMachine(mirror=mirror, cursor_mode=mode, media_shortcuts=False)
            sign = -1 if mirror else 1
            # Holding the hand still before a swipe must not expire the gesture.
            for i in range(30):
                assert sm.update(_open_palm(0.5), 1 + i / 30) == []
                assert sm.pose == "pause"
            actions = []
            for i in range(1, 9):
                actions += sm.update(_open_palm(0.5 + sign * 0.04 * i), 2 + i / 30)
            assert actions == [("palm_swipe", 1)] and sm.pose == "palm_swipe"
            # Returning the hand to the middle immediately should not undo the switch.
            assert sm.update(_open_palm(0.5), 2.45) == []
            assert sm.update(_open_palm(0.5), 3.30) == []
            assert sm.update(_open_palm(0.5 - sign * 0.10), 3.40) == []
            assert sm.update(_open_palm(0.5 - sign * 0.23), 3.50) == [("palm_swipe", -1)]
            resumed = sm.update(_make_hand(index_pinch=0.8), 3.55)
            assert sm.pose == "point" and all(a[0] == "move_abs" for a in resumed)


def test_palm_swipe_rejects_noise_and_interrupted_tracking():
    start, end = _open_palm(0.65), _open_palm(0.35)
    for frames in (
        [(start, 1.0), (_open_palm(0.60), 1.1), (start, 1.2)],
        [(start, 1.0), (_open_palm(0.42, 0.35), 1.2)],
        [(start, 1.0), (_open_palm(0.5), 1.4), (end, 1.8)],
        [(start, 1.0), (start, 1.1), (end, 1.13), (start, 1.16)],
        [(start, 1.0), (None, 1.1), (end, 1.2)],
        [(start, 1.0), (_make_hand(index=False), 1.1), (end, 1.2)],
    ):
        sm = gm.GestureStateMachine()
        for hand, now in frames:
            assert sm.update(hand, now) == []
    for interruption in ({"handedness": "Left"}, {"yielded": True}, {"second_pts": end}):
        sm = gm.GestureStateMachine()
        sm.update(start, 1.0)
        assert sm.update(end, 1.1, **interruption) == []
        assert sm.update(end, 1.2) == []


def test_palm_swipe_uses_adjacent_workspace_in_every_profile():
    from unittest.mock import patch

    with (
        patch.dict(gm._state, profile="browser"),
        patch.object(gm, "_active_app_context") as profile,
        patch.object(gm, "_play_tick") as tick,
        patch.object(gm, "_emit_state"),
        patch("linux_desktop.switch_workspace", return_value=True) as switch,
    ):
        for delta, target in ((1, "+1"), (-1, "-1")):
            gm._run_digidaw_shortcut(("palm_swipe", delta))
            switch.assert_called_with(target)
        assert switch.call_count == tick.call_count == 2
        switch.return_value = False
        gm._run_digidaw_shortcut(("palm_swipe", -1))
        assert gm.status()["last_action"] == "Gagal pindah workspace" and tick.call_count == 2
        profile.assert_not_called()


def test_palm_swipe_live_toggle_keeps_pause():
    from unittest.mock import patch

    assert "GESTURE_PALM_SWIPE" in settings.FIELD_MAP
    with (
        patch.object(gm.config, "GESTURE_PALM_SWIPE", False),
        patch.object(gm, "_sm", gm._build_sm()),
        patch.object(gm, "_emit_state"),
        patch.dict(gm._state),
    ):
        gm.apply_live_settings()
        sm = gm._sm
        assert sm.update(_open_palm(0.7), 1.0) == []
        assert sm.update(_open_palm(0.4), 1.2) == [] and sm.pose == "pause"
        gm.config.GESTURE_PALM_SWIPE = True
        gm.apply_live_settings()
        assert sm.update(_open_palm(0.7), 1.4) == []
        assert sm.update(_open_palm(0.4), 1.6) == [("palm_swipe", 1)]


def test_relative_trackpad_mode():
    sm = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.0)
    assert sm.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.80), 1.00) == []
    a = sm.update(_make_hand(cx=0.45, cy=0.60, index=True, index_pinch=0.80), 1.04)
    assert a and a[0][0] == "move_rel" and a[0][1] > 0 and a[0][2] < 0, a


def test_voice_routes_tools_and_settings_integration():
    assert brain._route("nyalakan mode gestur") == ("gesture_mode", {"on": True, "mode": ""})
    assert brain._route("aktifkan mode mode gesture") == ("gesture_mode", {"on": True, "mode": ""})
    assert brain._route("matikan gesture") == ("gesture_mode", {"on": False})
    assert brain._route("aktifkan mouse tangan") == ("gesture_mode", {"on": True, "mode": ""})
    assert brain._route("nyalakan mode gestur relatif") == ("gesture_mode", {"on": True, "mode": "relatif"})
    assert brain._route("matikan mode gestur") == ("gesture_mode", {"on": False})
    assert brain._route("matikan mouse kamera") == ("gesture_mode", {"on": False})
    assert brain._route("ubah mode gestur jadi trackpad") == ("gesture_mode", {"on": True, "mode": "trackpad"})
    assert brain._route("kalibrasi gestur") == ("gesture_calibrate", {"reset": False})
    assert brain._route("reset kalibrasi gestur") == ("gesture_calibrate", {"reset": True})
    assert brain._route("status mode gestur") == ("gesture_status", {})

    assert "gesture_mode" in brain.TOOL_MAP and "gesture_calibrate" in brain.TOOL_MAP and "gesture_status" in brain.TOOL_MAP
    assert brain._usable(gm.gesture_mode) and brain._usable(gm.gesture_calibrate) and brain._usable(gm.gesture_status)
    assert local_router.believable("gesture_mode", "nyalakan mouse tangan")
    assert "GESTURE_HOTKEY" in settings.FIELD_MAP and "GESTURE_FEEDBACK_SOUND" in settings.FIELD_MAP
    assert not gm.is_active(), "Camera must stay OFF by default!"

    # Volume shortcut handles ld.get_volume() returning (percent, muted) tuple without TypeError
    import linux_desktop as ld
    vol_set = []
    orig_get, orig_set = ld.get_volume, ld.set_volume
    try:
        ld.get_volume = lambda: (50, False)
        ld.set_volume = lambda v: vol_set.append(v) or True
        gm._run_digidaw_shortcut(("volume_delta", 6))
        assert vol_set == [56], vol_set
    finally:
        ld.get_volume, ld.set_volume = orig_get, orig_set


def test_ergonomic_v2_knuckle_aim_double_click_subpixel_and_low_light():
    import cv2
    import numpy as np
    import system_control as sc

    # 1. Knuckle-stabilized aim: curling INDEX_TIP down to pinch while palm/knuckles stay still causes ZERO aim drift!
    h_open = _make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.80)
    h_curled_tip = list(h_open)
    # Simulate index fingertip + DIP bending sharply down toward thumb while MCP & PIP knuckles stay steady
    h_curled_tip[gm.INDEX_DIP] = (h_open[gm.INDEX_DIP][0], h_open[gm.INDEX_DIP][1] + 0.08)
    h_curled_tip[gm.INDEX_TIP] = (h_open[gm.INDEX_TIP][0], h_open[gm.INDEX_TIP][1] + 0.14)
    a_open = gm.analyze_hand(h_open)["aim"]
    a_curl = gm.analyze_hand(h_curled_tip)["aim"]
    assert abs(a_open[0] - a_curl[0]) < 1e-6 and abs(a_open[1] - a_curl[1]) < 1e-6, (a_open, a_curl)

    # 2. Relaxed hand posture (ring finger slightly relaxed, or semi-curved pinch-ready index) still points instead of dying to "ready"
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    acts_relax = sm.update(_make_hand(cx=0.50, cy=0.65, index=True, ring=True, middle=False, pinky=False, index_pinch=0.75), 1.00)
    assert sm.pose == "point" and any(a[0] == "move_abs" for a in acts_relax), (sm.pose, acts_relax)

    # 3. Magnetic zero-latency Double-Click: click #1 fires immediately, click #2 within 0.48s snaps back to click #1's exact pixel!
    sm = gm.GestureStateMachine(cursor_mode="absolute")
    a_aim = sm.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.80), 2.00)
    click1_xy = (a_aim[0][1], a_aim[0][2])
    sm.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.20), 2.04)
    sm.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.20), 2.07)
    c1 = sm.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.75), 2.13)
    assert c1 == [("left_click",)] and sm.pose == "click", (c1, sm.pose)

    # Hand drifts slightly (+0.020) before second quick pinch -> cursor still snaps to click1_xy on release #2!
    sm.update(_make_hand(cx=0.520, cy=0.660, index=True, index_pinch=0.75), 2.22)
    sm.update(_make_hand(cx=0.520, cy=0.660, index=True, index_pinch=0.20), 2.26)
    sm.update(_make_hand(cx=0.520, cy=0.660, index=True, index_pinch=0.20), 2.29)
    c2 = sm.update(_make_hand(cx=0.520, cy=0.660, index=True, index_pinch=0.75), 2.36)
    assert ("left_click",) in c2 and sm.pose == "double_click", (c2, sm.pose)
    assert sm._last_sent_abs == click1_xy, (sm._last_sent_abs, click1_xy)

    # 4. Relative (trackpad) sub-pixel accumulation: very slow movements are never lost!
    sm_rel = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.0)
    sm_rel.update(_make_hand(cx=0.5000, cy=0.6500, index=True, index_pinch=0.80), 3.00)
    rel_moves = []
    for i in range(1, 12):
        rel_moves += sm_rel.update(_make_hand(cx=0.5000 - i * 0.0006, cy=0.6500, index=True, index_pinch=0.80), 3.00 + i * 0.033)
    assert sum(a[1] for a in rel_moves if a[0] == "move_rel") >= 3, f"Sub-pixel slow trackpad motion was lost: {rel_moves}"

    # 5. Automatic low-light vision enhancer boosts dark frames and leaves bright frames untouched
    dark = np.full((360, 640, 3), 28, dtype=np.uint8)
    bright = np.full((360, 640, 3), 150, dtype=np.uint8)
    out_dark, boosted_d = gm._enhance_low_light(cv2, dark)
    out_bright, boosted_b = gm._enhance_low_light(cv2, bright)
    assert boosted_d is True and float(out_dark.mean()) > float(dark.mean()) + 20.0
    assert boosted_b is False and out_bright is bright

    # 6. Preview routes & smart "buka kamera" handoff while gesture mode is active
    assert brain._route("buka pratinjau gestur") == ("gesture_preview", {"show": True})
    assert brain._route("lihat kamera gesture") == ("gesture_preview", {"show": True})
    assert brain._route("tutup kamera gestur") == ("gesture_preview", {"show": False})
    orig_active, orig_prev = gm.is_active, gm.gesture_preview
    try:
        gm.is_active = lambda: True
        gm.gesture_preview = lambda show=True: "PIP_OPENED"
        assert sc.open_application("kamera") == "PIP_OPENED"
    finally:
        gm.is_active, gm.gesture_preview = orig_active, orig_prev


def test_tactile_tick_is_isolated_from_pygame_mixer():
    """Dec 7 segfault fix: _play_tick uses cached WAV + pw-play/paplay subprocess, NEVER pygame.mixer."""
    import os
    import subprocess
    import tempfile
    from unittest.mock import patch

    pcm = gm._make_tick_pcm(1150.0, 16, 0.13)
    wav = gm._pcm_to_wav(pcm)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE" and wav[36:40] == b"data"
    assert len(wav) == 44 + len(pcm)

    launched = []

    class _FakeProc:
        def poll(self):
            return 0

    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(tempfile, "gettempdir", return_value=tmp),
            patch.dict(gm._tick_wavs, {}, clear=True),
            patch.object(gm, "_tick_procs", []),
            patch.object(gm, "_find_tick_player", return_value="/usr/bin/pw-play"),
            patch.dict(os.environ, {"SDL_AUDIODRIVER": "pipewire"}),
            patch("tts.is_speaking", return_value=False),
            patch.object(subprocess, "Popen", side_effect=lambda cmd, **kw: launched.append(cmd) or _FakeProc()),
        ):
            gm._play_tick("click")
            assert len(launched) == 1
            assert launched[0][0] == "/usr/bin/pw-play"
            assert launched[0][1].endswith("click.wav")
            assert gm.Path(launched[0][1]).read_bytes()[:4] == b"RIFF"


def test_pointer_sensitivity_scales_both_modes_and_voice_routes():
    # 1. Higher sensitivity shrinks active box in absolute mode -> larger cursor displacement for identical wrist move
    x_norm, y_norm = gm.map_active_box(0.42, 0.45, mirror=True, margin_x=0.20, sensitivity=1.0)
    x_fast, y_fast = gm.map_active_box(0.42, 0.45, mirror=True, margin_x=0.20, sensitivity=1.8)
    assert x_fast > x_norm > 0.5 and abs(y_fast - 0.5) < 1e-6, (x_norm, x_fast, y_fast)

    # 2. Higher sensitivity scales relative (trackpad) pointer movement proportionally
    sm_low = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.0)
    sm_hi = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.8)
    for sm in (sm_low, sm_hi):
        sm.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.80), 1.00)
    a_low = sm_low.update(_make_hand(cx=0.46, cy=0.65, index=True, index_pinch=0.80), 1.04)
    a_hi = sm_hi.update(_make_hand(cx=0.46, cy=0.65, index=True, index_pinch=0.80), 1.04)
    assert a_low and a_hi and a_hi[0][1] > a_low[0][1], (a_low, a_hi)

    # 3. Default sensitivity is raised above 1.0x and voice routes work cleanly
    import config
    assert config.GESTURE_SENSITIVITY >= 15
    assert brain._route("naikkan sensitivitas gestur") == ("gesture_sensitivity", {"delta": 4})
    assert brain._route("turunkan sensitivitas gestur") == ("gesture_sensitivity", {"delta": -4})
    assert brain._route("sensitivitas pointer gestur 22") == ("gesture_sensitivity", {"level": 22})

    orig = config.GESTURE_SENSITIVITY
    try:
        msg = gm.gesture_sensitivity(level=22)
        assert "22" in msg and config.GESTURE_SENSITIVITY == 22, (msg, config.GESTURE_SENSITIVITY)
        msg_up = gm.gesture_sensitivity(delta=4)
        assert "26" in msg_up and config.GESTURE_SENSITIVITY == 26, (msg_up, config.GESTURE_SENSITIVITY)
    finally:
        config.GESTURE_SENSITIVITY = orig


def test_gesture_v3_all_ten_upgrades():
    from types import SimpleNamespace
    from unittest.mock import patch
    import config
    import hud_server

    # 1. Auto-Yield to physical mouse/keyboard
    orig_yield = config.GESTURE_AUTO_YIELD
    try:
        config.GESTURE_AUTO_YIELD = True
        assert gm._should_auto_yield(SimpleNamespace(hands_off_for=lambda: 0.4)) is True
        assert gm._should_auto_yield(SimpleNamespace(hands_off_for=lambda: 3.0)) is False
        config.GESTURE_AUTO_YIELD = False
        assert gm._should_auto_yield(SimpleNamespace(hands_off_for=lambda: 0.1)) is False
    finally:
        config.GESTURE_AUTO_YIELD = orig_yield

    # 2. Magnetic target snap via AT-SPI2 cache (snaps within 20px, ignores >20px)
    orig_snap = config.GESTURE_MAGNETIC_SNAP
    try:
        config.GESTURE_MAGNETIC_SNAP = True
        snapper = gm._MagneticSnapper(radius_px=20.0)
        snapper.set_targets([(960.0, 540.0), (1500.0, 200.0)], monitor=(0.0, 0.0, 1920.0, 1080.0))
        # Cursor at (972, 545) -> dist ~13px -> snaps cleanly to exact center (0.5, 0.5)
        sx, sy, did = snapper.snap_norm(972.0 / 1920.0, 545.0 / 1080.0)
        assert did is True and abs(sx - 0.5) < 1e-6 and abs(sy - 0.5) < 1e-6, (sx, sy, did)
        # Cursor at (1020, 540) -> dist 60px -> no snap
        ux, uy, did2 = snapper.snap_norm(1020.0 / 1920.0, 540.0 / 1080.0)
        assert did2 is False and abs(ux - 1020.0 / 1920.0) < 1e-6, (ux, uy, did2)
        config.GESTURE_MAGNETIC_SNAP = False
        _, _, did3 = snapper.snap_norm(972.0 / 1920.0, 545.0 / 1080.0)
        assert did3 is False
    finally:
        config.GESTURE_MAGNETIC_SNAP = orig_snap

    # 3. Horizontal scroll (scroll_h) + scroll inertia momentum + instant cancel on pinch/pause
    sm = gm.GestureStateMachine(cursor_mode="absolute", sensitivity=1.2)
    sm.update(_make_hand(cx=0.65, cy=0.65, index=True, middle=True, v_spread=0.25), 1.00)
    # Mirrored: raw cx 0.65 -> 0.48 moves mirrored X rightward -> scroll_h > 0
    a_sh = sm.update(_make_hand(cx=0.48, cy=0.65, index=True, middle=True, v_spread=0.25), 1.06)
    assert any(a[0] == "scroll_h" and a[1] > 0 for a in a_sh), a_sh
    # Release to pointing triggers decaying horizontal inertia ticks
    a_inert = sm.update(_make_hand(cx=0.48, cy=0.65, index=True, middle=False, index_pinch=0.80), 1.12)
    assert any(a[0] == "scroll_h" and a[1] > 0 for a in a_inert), a_inert
    # Open palm cancels inertia immediately
    sm.update(_make_hand(thumb=True, index=True, middle=True, ring=True, pinky=True), 1.14)
    assert sm._inertia_until == 0.0

    # 4. Depth-aware distance compensation (far hand boosts sensitivity; PALM_REF stays exact 1.0x)
    sm_nom = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.0, depth_compensation=True)
    sm_far = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.0, depth_compensation=True)
    sm_off = gm.GestureStateMachine(cursor_mode="relative", sensitivity=1.0, depth_compensation=False)
    sm_nom.update(_make_hand(cx=0.50, cy=0.65, palm=0.14, index=True, index_pinch=0.80), 1.00)
    sm_far.update(_make_hand(cx=0.50, cy=0.65, palm=0.09, index=True, index_pinch=0.80), 1.00)
    sm_off.update(_make_hand(cx=0.50, cy=0.65, palm=0.09, index=True, index_pinch=0.80), 1.00)
    assert abs(sm_nom._depth_gain - 1.0) < 1e-6
    assert sm_far._depth_gain > 1.15
    assert abs(sm_off._depth_gain - 1.0) < 1e-6
    m_nom = sm_nom.update(_make_hand(cx=0.46, cy=0.65, palm=0.14, index=True, index_pinch=0.80), 1.04)
    m_far = sm_far.update(_make_hand(cx=0.46, cy=0.65, palm=0.09, index=True, index_pinch=0.80), 1.04)
    assert m_far and m_nom and m_far[0][1] > m_nom[0][1], (m_nom, m_far)

    # 5. 3-finger vertical swipe up (+1) & down (-1) + profile-aware shortcut dispatch
    sm_sw = gm.GestureStateMachine(cursor_mode="absolute", media_shortcuts=True)
    sm_sw.update(_make_hand(cx=0.50, cy=0.72, index=True, middle=True, ring=True, pinky=False), 2.00)
    a_up = sm_sw.update(_make_hand(cx=0.50, cy=0.50, index=True, middle=True, ring=True, pinky=False), 2.18)
    assert a_up == [("vertical_swipe", 1)], a_up
    sm_sw.update(_make_hand(cx=0.50, cy=0.45, index=True, middle=True, ring=True, pinky=False), 3.40)
    a_dn = sm_sw.update(_make_hand(cx=0.50, cy=0.68, index=True, middle=True, ring=True, pinky=False), 3.58)
    assert a_dn == [("vertical_swipe", -1)], a_dn
    sent_keys = []
    with (
        patch.object(gm, "_active_app_context", return_value=("browser", {"address": "0x1", "win_class": "firefox", "win_title": "Docs"})),
        patch("linux_desktop.send_keys", side_effect=lambda keys, addr=None: sent_keys.append(keys) or True),
    ):
        gm._run_digidaw_shortcut(("vertical_swipe", -1))
    assert sent_keys == [["alt", "left"]], sent_keys

    # 6. Middle-click (ring + thumb pinch) — armed, 2-frame confirm, latched, no resting misfire
    sm_mc = gm.GestureStateMachine(cursor_mode="absolute")
    # Resting hand with ring close to thumb from frame 0 -> never fires middle_click
    rest_acts = []
    for i in range(6):
        rest_acts += sm_mc.update(_make_hand(index=True, middle=False, ring=False, ring_pinch=0.18), 1.0 + i * 0.033)
    assert not any(a[0] == "middle_click" for a in rest_acts), rest_acts
    # Armed open -> deliberate ring+thumb pinch -> middle_click!
    sm_mc.update(_make_hand(index=True, ring=True, ring_pinch=0.70), 2.00)
    assert sm_mc.update(_make_hand(index=True, middle=False, ring=False, ring_pinch=0.22), 2.06) == []
    a_mc = sm_mc.update(_make_hand(index=True, middle=False, ring=False, ring_pinch=0.22), 2.10)
    assert ("middle_click",) in a_mc and sm_mc.pose == "middle_click", (a_mc, sm_mc.pose)
    # Latched while held
    assert sm_mc.update(_make_hand(index=True, middle=False, ring=False, ring_pinch=0.22), 2.15) == []

    # 7. 4-finger voice trigger is OFF by default (4 fingers safely pauses so open hand never wakes Digidaw accidentally)
    assert config.GESTURE_VOICE_TRIGGER is False and "GESTURE_VOICE_TRIGGER" in settings.FIELD_MAP
    sm_v_off = gm.GestureStateMachine(cursor_mode="absolute", media_shortcuts=True)
    sm_v_off.update(_make_hand(cx=0.50, cy=0.65, thumb=False, index=True, middle=True, ring=True, pinky=True), 2.00)
    assert sm_v_off.pose == "pause"
    assert sm_v_off.update(_make_hand(cx=0.50, cy=0.65, thumb=False, index=True, middle=True, ring=True, pinky=True), 2.80) == []
    assert sm_v_off.pose == "pause"
    # When explicitly enabled (voice_trigger=True), 4-finger steady hold triggers voice while 5-finger palm stays pause
    sm_v = gm.GestureStateMachine(cursor_mode="absolute", media_shortcuts=True, voice_trigger=True)
    a_p5 = sm_v.update(_make_hand(thumb=True, index=True, middle=True, ring=True, pinky=True), 1.00)
    assert a_p5 == [] and sm_v.pose == "pause"
    sm_v.update(_make_hand(cx=0.50, cy=0.65, thumb=False, index=True, middle=True, ring=True, pinky=True), 2.00)
    assert sm_v.pose == "voice"
    assert sm_v.update(_make_hand(cx=0.50, cy=0.65, thumb=False, index=True, middle=True, ring=True, pinky=True), 2.30) == []
    a_v = sm_v.update(_make_hand(cx=0.50, cy=0.65, thumb=False, index=True, middle=True, ring=True, pinky=True), 2.72)
    assert a_v == [("voice_trigger",)], a_v
    ptt_calls = []
    with patch("core.get_active", return_value=SimpleNamespace(push_to_talk=lambda src="": ptt_calls.append(src))):
        gm._run_digidaw_shortcut(("voice_trigger",))
    assert ptt_calls == ["gestur"], ptt_calls

    # 8. Two-hand pinch-to-zoom (spread -> zoom_delta +1, close -> -1, suppresses single-hand click)
    sm_z = gm.GestureStateMachine(cursor_mode="absolute", two_hand_zoom=True)
    h1_a = _make_hand(cx=0.42, cy=0.60, index=True, index_pinch=0.20)
    h2_a = _make_hand(cx=0.58, cy=0.60, index=True, index_pinch=0.20)
    assert sm_z.update(h1_a, 1.00, handedness="Right", second_pts=h2_a, second_handedness="Left") == []
    assert sm_z.pose == "zoom"
    h1_b = _make_hand(cx=0.36, cy=0.60, index=True, index_pinch=0.20)
    h2_b = _make_hand(cx=0.64, cy=0.60, index=True, index_pinch=0.20)
    a_zin = sm_z.update(h1_b, 1.18, handedness="Right", second_pts=h2_b, second_handedness="Left")
    assert a_zin == [("zoom_delta", 1)], a_zin
    a_zout = sm_z.update(h1_a, 1.36, handedness="Right", second_pts=h2_a, second_handedness="Left")
    assert a_zout == [("zoom_delta", -1)], a_zout

    # 9. Handedness selection & mirror label flip
    h_left = _make_hand(cx=0.30, cy=0.60)
    h_right = _make_hand(cx=0.70, cy=0.60)
    p1, l1, p2, l2 = gm.pick_primary_hand([h_left, h_right], ["Left", "Right"], dominant="right")
    assert p1 is h_right and l1 == "Right" and p2 is h_left and l2 == "Left"
    p1_l, l1_l, _, _ = gm.pick_primary_hand([h_left, h_right], ["Left", "Right"], dominant="left")
    assert p1_l is h_left and l1_l == "Left"
    assert gm._flip_handedness("Left") == "Right" and gm._flip_handedness("Right") == "Left"

    # 10. Settings schema + Waybar live gesture badge
    for key in ("GESTURE_AUTO_YIELD", "GESTURE_MAGNETIC_SNAP", "GESTURE_TWO_HAND_ZOOM", "GESTURE_DEPTH_COMPENSATION", "GESTURE_DOMINANT_HAND"):
        assert key in settings.FIELD_MAP, key
    with (
        patch.object(gm, "is_active", return_value=True),
        patch.object(gm, "status", return_value={
            "active": True, "pose": "point", "mode": "absolute", "profile": "browser",
            "sensitivity": 18, "hand": "Right",
        }),
    ):
        wb = hud_server.waybar_snapshot()
        assert "✋" in wb["text"] and "Gestur:" in wb["tooltip"] and "S:18" in wb["tooltip"] and "Kanan" in wb["tooltip"], wb
    with patch.object(gm, "is_active", return_value=False):
        wb_off = hud_server.waybar_snapshot()
        assert "✋" not in wb_off["text"] and "Gestur:" not in wb_off["tooltip"], wb_off

    # 11. Regression: real-world 1-finger pointing (with curled middle/ring near thumb) NEVER freezes or misfires right/middle click,
    #     and off-center / low resting hand glides active box elastically instead of dead-clamping at screen edge!
    sm_pt = gm.GestureStateMachine(cursor_mode="absolute", sensitivity=1.6, margin_x=0.16)
    # First frame has index up with thumb wide apart (ring & middle curled!), then thumb relaxes next to curled middle/ring
    sm_pt.update(_make_hand(cx=0.50, cy=0.65, index=True, middle=False, ring=False, thumb=True), 1.00)
    moves = []
    for i in range(1, 8):
        # Curled ring sits close to thumb while index points & sweeps horizontally
        acts = sm_pt.update(
            _make_hand(cx=0.50 - i * 0.02, cy=0.65, index=True, middle=False, ring=False, ring_pinch=0.22),
            1.00 + i * 0.04,
        )
        assert not any(a[0] in ("right_click", "middle_click") for a in acts), acts
        moves += [a for a in acts if a[0] == "move_abs"]
    assert len(moves) >= 5 and sm_pt.pose == "point", (moves, sm_pt.pose)

    # Off-center very-low resting hand (cx=0.18 -> mirrored 0.82, cy=0.94 -> aim_y=0.79) elastically shifts box so cursor moves freely!
    sm_edge = gm.GestureStateMachine(cursor_mode="absolute", sensitivity=1.6, margin_x=0.16)
    xs = []
    for i in range(10):
        acts = sm_edge.update(_make_hand(cx=0.18 + i * 0.015, cy=0.94, index=True, index_pinch=0.80), 2.00 + i * 0.04)
        for a in acts:
            if a[0] == "move_abs":
                xs.append(a[1])
    assert sm_edge.center_x > 0.50 and sm_edge.center_y > 0.45, (sm_edge.center_x, sm_edge.center_y)
    assert len(xs) >= 3 and xs[-1] < xs[0], f"Pointer must move freely even when hand starts low/off-center: {xs}"

    # 12. Gesture Command Menu (/gesture): voice routes, AI tools, HTML markup, and non-collision with PiP window
    assert brain._route("buka menu perintah gestur") == ("open_gesture_settings", {})
    assert brain._route("buka menu gestur") == ("open_gesture_settings", {})
    assert brain._route("daftar perintah gestur") == ("open_gesture_settings", {})
    assert brain._route("panduan gestur") == ("open_gesture_settings", {})
    assert brain._route("pengaturan gestur") == ("open_gesture_settings", {})
    assert brain._route("tutup menu gestur") == ("close_gesture_settings", {})
    assert "open_gesture_settings" in brain.TOOL_MAP and "close_gesture_settings" in brain.TOOL_MAP
    assert brain._usable(hud_server.open_gesture_settings) and brain._usable(hud_server.close_gesture_settings)
    assert local_router.believable("open_gesture_settings", "buka menu perintah gestur")
    assert hud_server.GESTURE_MENU_FILE.is_file()
    html_text = hud_server.GESTURE_MENU_FILE.read_text(encoding="utf-8")
    assert "__DIGIDAW_TOKEN__" in html_text and "MENU PERINTAH GESTUR" in html_text
    assert "JSON.stringify({ values: patch })" in html_text
    # Verify settings.save updates live gesture sensitivity & toggles cleanly
    orig_vals = {
        "GESTURE_SENSITIVITY": config.GESTURE_SENSITIVITY,
        "GESTURE_SMOOTHING": config.GESTURE_SMOOTHING,
        "GESTURE_VOICE_TRIGGER": config.GESTURE_VOICE_TRIGGER,
    }
    try:
        with patch("storage.save_json"):
            res_s = settings.save({"GESTURE_SENSITIVITY": 24, "GESTURE_SMOOTHING": 7, "GESTURE_VOICE_TRIGGER": True})
        assert set(res_s["changed"]) == {"GESTURE_SENSITIVITY", "GESTURE_SMOOTHING", "GESTURE_VOICE_TRIGGER"}, res_s
        assert config.GESTURE_SENSITIVITY == 24 and gm.status()["sensitivity"] == 24
        assert config.GESTURE_SMOOTHING == 7 and config.GESTURE_VOICE_TRIGGER is True
    finally:
        with patch("storage.save_json"):
            settings.save(orig_vals)
    # Ensure _gesture_menu_window never mistakes the corner PiP window for the full gesture menu
    with patch("window_manager._windows", return_value=[
        {"hwnd": "0xpip", "title": "DIGIDAW Gestur", "class": "chrome-127.0.0.1__gesture-pip-Digidaw"},
    ]):
        assert hud_server._gesture_menu_window() is None
    with patch("window_manager._windows", return_value=[
        {"hwnd": "0xpip", "title": "DIGIDAW Gestur", "class": "chrome-127.0.0.1__gesture-pip-Digidaw"},
        {"hwnd": "0xmenu", "title": "Menu Perintah Gestur Digidaw", "class": "chrome-127.0.0.1__gesture-Digidaw"},
    ]):
        w_found = hud_server._gesture_menu_window()
        assert w_found and w_found["hwnd"] == "0xmenu", w_found

    # 13. Comfort & Ergonomic Maturity:
    # (a) True high-gain wrist box at sensitivity 30..40 (no forearm waving required!)
    _, _, bw_16, _ = gm.active_box_bounds(margin_x=0.16, sensitivity=1.6)
    _, _, bw_30, _ = gm.active_box_bounds(margin_x=0.16, sensitivity=3.0)
    _, _, bw_40, _ = gm.active_box_bounds(margin_x=0.16, sensitivity=4.0)
    assert bw_40 < bw_30 < bw_16 and bw_30 <= 0.25, (bw_16, bw_30, bw_40)

    # (b) Curling middle finger back down immediately after 2-finger scrolling NEVER misfires right_click!
    sm_sc = gm.GestureStateMachine(cursor_mode="absolute", sensitivity=2.2)
    sm_sc.update(_make_hand(cy=0.72, index=True, middle=True, v_spread=0.25), 1.00)
    a_s = sm_sc.update(_make_hand(cy=0.56, index=True, middle=True, v_spread=0.25), 1.06)
    assert any(a[0] == "scroll" for a in a_s), a_s
    post_acts = []
    for i in range(4):
        post_acts += sm_sc.update(
            _make_hand(cy=0.56, index=True, middle=False, ring=False, middle_pinch=0.26),
            1.10 + i * 0.035,
        )
    assert not any(a[0] == "right_click" for a in post_acts), f"Post-scroll finger curl misfired right_click: {post_acts}"

    # (c) Ratchet / Soft Re-Anchor on open-palm pause: moving hand to a comfortable spot while paused does NOT teleport cursor!
    sm_rat = gm.GestureStateMachine(cursor_mode="absolute", sensitivity=2.2, margin_x=0.16)
    sm_rat.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.80), 1.00)
    a_left = []
    for i in range(1, 6):
        a_left = sm_rat.update(_make_hand(cx=0.50 + i * 0.03, cy=0.65, index=True, index_pinch=0.80), 1.00 + i * 0.04)
    left_x = sm_rat._last_sent_abs[0]
    assert left_x < 0.35, left_x
    # Open palm pause, reposition physical hand way over to the right side of desk (cx=0.28 -> mirrored ~0.72), resume pointing
    sm_rat.update(_make_hand(cx=0.65, cy=0.65, thumb=True, index=True, middle=True, ring=True, pinky=True), 1.30)
    assert sm_rat.pose == "pause"
    a_res = sm_rat.update(_make_hand(cx=0.28, cy=0.72, index=True, index_pinch=0.80), 1.50)
    res_x = a_res[0][1] if a_res else sm_rat._last_sent_abs[0]
    assert abs(res_x - left_x) < 0.08, f"Cursor jumped violently on clutch resume: {left_x} -> {res_x}"

    # (d) Post-click anti-recoil suppresses minor finger-opening recoil for 90ms right after releasing a click
    sm_rec = gm.GestureStateMachine(cursor_mode="absolute", sensitivity=2.0)
    sm_rec.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.80), 2.00)
    sm_rec.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.22), 2.04)
    sm_rec.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.22), 2.08)
    c_act = sm_rec.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.75), 2.14)
    assert ("left_click",) in c_act
    # Slight 0.012 recoil 30ms after click release -> cursor stays planted!
    rec_act = sm_rec.update(_make_hand(cx=0.512, cy=0.655, index=True, index_pinch=0.80), 2.17)
    assert not any(a[0] == "move_abs" for a in rec_act), f"Post-click recoil moved cursor off target: {rec_act}"

    # 14. Production audit fixes:
    # (a) "nyalakan sesi malam" / "hidupkan sesi X" routes directly to restore_workspace_session
    assert brain._route("nyalakan sesi malam") == ("restore_workspace_session", {"name": "malam", "replace": False})
    assert brain._route("hidupkan sesi santai") == ("restore_workspace_session", {"name": "santai", "replace": False})
    # (b) STT mishearing "gambar ichika agen sudah selesai" parses cleanly as watch_for("agen", "", "")
    import watchers
    assert watchers.parse("gambar ichika agen sudah selesai") == ("agen", "", "")
    assert brain._step_route("gambar ichika agen sudah selesai") == ("watch_for", {"what": "agen", "target": "", "value": ""})
    # (c) 2-point corner calibration computes exact center & sensitivity cleanly
    cx2, cy2, s2 = gm.compute_two_point_calibration((0.30, 0.35), (0.64, 0.68), margin_x=0.16)
    assert abs(cx2 - 0.47) < 1e-6 and abs(cy2 - 0.515) < 1e-6 and 18 <= s2 <= 22, (cx2, cy2, s2)
    # (d) Waybar pause badge shows ✋⏸ when paused/yielded
    with (
        patch.object(gm, "is_active", return_value=True),
        patch.object(gm, "status", return_value={
            "active": True, "pose": "pause", "mode": "absolute", "profile": "desktop",
            "sensitivity": 22, "hand": "Right",
        }),
    ):
        wb_pause = hud_server.waybar_snapshot()
        assert "✋⏸" in wb_pause["text"] and "#8e8e93" in wb_pause["tooltip"], wb_pause
    # (e) AT-SPI2 worker idle exit constant & Mobile HUD gesture card exist
    import atspi_bridge
    assert 60.0 <= atspi_bridge.WORKER_IDLE_EXIT_SEC <= 1200.0
    mob_html = (ROOT / "hud" / "mobile.html").read_text(encoding="utf-8")
    assert "gestureMobileCard" in mob_html and "/api/gesture" in mob_html


def test_reliable_real_hand_clicks_and_relative_uinput_device():
    """Dec 14 click reliability fixes:
    1. VirtualPointer sends clicks/drags on _rel in relative mode and _abs in absolute mode (never cross-device drops).
    2. Natural pad-to-pad pinch (THUMB_TIP touching INDEX_DIP while INDEX_TIP pokes past) clicks cleanly.
    3. Curled-index pinch with relaxed middle finger near thumb clicks cleanly (while closed fist stays rejected).
    4. Hovering poised for 1.6s before pinching + crisp relative release (+0.12 from peak) + rapid double-click all fire.
    5. Relative trackpad mode does not jump after a click release.
    """
    from unittest.mock import Mock, patch

    # 1. VirtualPointer routes buttons to the same UInput device driving cursor movement
    vp = gm.VirtualPointer()
    fake_abs = Mock()
    fake_rel = Mock()
    vp._abs = fake_abs
    vp._rel = fake_rel
    with patch.object(gm, "_play_tick"), patch.object(gm.time, "sleep"):
        vp.apply(("move_rel", 8, -4))
        vp.apply(("left_click",))
        vp.apply(("right_click",))
        vp.apply(("left_down",))
        vp.apply(("left_up",))
        assert fake_abs.write.call_count == 0, "Relative mode must not send clicks on idle EV_ABS tablet"
        assert fake_rel.write.call_count >= 8, fake_rel.write.call_count

        fake_abs.reset_mock()
        fake_rel.reset_mock()
        vp.apply(("move_abs", 0.5, 0.5))
        vp.apply(("left_click",))
        assert fake_rel.write.call_count == 0 and fake_abs.write.call_count >= 4

    # 2. Natural pad-to-pad pinch: INDEX_TIP is 0.40*palm away, but THUMB_TIP presses INDEX_DIP at 0.20*palm
    sm_pad = gm.GestureStateMachine(cursor_mode="relative")
    sm_pad.update(_make_hand(index=True, index_pinch=0.75), 1.00)
    pad_hand = list(_make_hand(index=True, index_pinch=0.40))
    dx_dip, dy_dip = pad_hand[gm.INDEX_DIP]
    pad_hand[gm.THUMB_TIP] = (dx_dip - 0.14 * 0.20, dy_dip)
    # 3D monocular Z noise must not inflate left pinch either
    pad_hand_3d = [(x, y, 0.08 if i == gm.THUMB_TIP else 0.0) for i, (x, y) in enumerate(pad_hand)]
    sm_pad.update(pad_hand_3d, 1.05)
    sm_pad.update(pad_hand_3d, 1.09)
    assert sm_pad.pose == "pinch", sm_pad.pose
    assert sm_pad.update(_make_hand(index=True, index_pinch=0.60), 1.15) == [("left_click",)]

    # 3. Curled-index pinch while middle finger rests near thumb (index_relaxed=True, index=False, middle_pinch=0.22)
    sm_curl = gm.GestureStateMachine(cursor_mode="relative")
    sm_curl.update(_make_hand(index=True, middle=False, index_pinch=0.75), 2.00)
    curled = list(_make_hand(index=True, middle=False, index_pinch=0.22))
    # Bend INDEX_TIP down slightly so extended() becomes False while index_relaxed stays True, and put curled middle near thumb
    mx, my = curled[gm.INDEX_MCP]
    curled[gm.INDEX_PIP] = (mx, my - 0.14 * 0.35)
    curled[gm.INDEX_DIP] = (mx, my - 0.14 * 0.26)
    curled[gm.INDEX_TIP] = (mx, my - 0.14 * 0.20)
    curled[gm.THUMB_TIP] = (mx - 0.14 * 0.18, my - 0.14 * 0.20)
    curled[gm.MIDDLE_TIP] = (curled[gm.THUMB_TIP][0] + 0.14 * 0.22, curled[gm.THUMB_TIP][1])
    h_check = gm.analyze_hand(curled)
    assert not h_check["index"] and h_check["index_relaxed"] and h_check["middle_pinch"] < 0.30, h_check
    sm_curl.update(curled, 2.05)
    sm_curl.update(curled, 2.09)
    assert sm_curl.pose == "pinch", sm_curl.pose
    assert sm_curl.update(_make_hand(index=True, index_pinch=0.60), 2.15) == [("left_click",)]

    # 4. Hover poised 1.6s at ratio 0.43 (was disarmed by old 0.46/1.05s), pinch to 0.20, release partially to 0.37 -> clicks!
    #    Then immediately pinch again for click #2 without having to spread fingers wide -> double-click fires!
    sm_hov = gm.GestureStateMachine(cursor_mode="relative")
    sm_hov.update(_make_hand(index=True, index_pinch=0.70), 3.00)
    sm_hov.update(_make_hand(index=True, index_pinch=0.43), 4.60)  # 1.6s later, still armed!
    sm_hov.update(_make_hand(index=True, index_pinch=0.20), 4.65)
    sm_hov.update(_make_hand(index=True, index_pinch=0.20), 4.70)
    assert sm_hov.pose == "pinch"
    c1 = sm_hov.update(_make_hand(index=True, index_pinch=0.37), 4.76)  # +0.17 release >= +0.12 & >= 0.35
    assert c1 == [("left_click",)] and sm_hov.pose == "click", (c1, sm_hov.pose)
    # Rapid second click right away (without needing >0.46 wide open!)
    sm_hov.update(_make_hand(index=True, index_pinch=0.20), 4.82)
    sm_hov.update(_make_hand(index=True, index_pinch=0.20), 4.86)
    c2 = sm_hov.update(_make_hand(index=True, index_pinch=0.37), 4.92)
    assert c2 == [("left_click",)] and sm_hov.pose == "double_click", (c2, sm_hov.pose)

    # 5. Relative mode does not emit a huge jump delta on the first frame after click release
    sm_rel = gm.GestureStateMachine(cursor_mode="relative", sensitivity=2.5)
    sm_rel.update(_make_hand(cx=0.50, cy=0.65, index=True, index_pinch=0.75), 6.00)
    sm_rel.update(_make_hand(cx=0.48, cy=0.65, index=True, index_pinch=0.75), 6.04)
    sm_rel.update(_make_hand(cx=0.48, cy=0.65, index=True, index_pinch=0.20), 6.08)
    sm_rel.update(_make_hand(cx=0.45, cy=0.65, index=True, index_pinch=0.20), 6.12)
    assert sm_rel.update(_make_hand(cx=0.42, cy=0.65, index=True, index_pinch=0.70), 6.18) == [("left_click",)]
    # First pointing frame after POST_CLICK_SETTLE establishes fresh relative anchor (zero jump!)
    after = sm_rel.update(_make_hand(cx=0.42, cy=0.65, index=True, index_pinch=0.70), 6.32)
    assert not any(a[0] == "move_rel" for a in after), f"Relative cursor jumped after click: {after}"


def test_real_webcam_palm_swipe_biomechanics():
    """Real webcam open-palm swipes succeed despite:
    1. Relaxed / yaw-foreshortened thumb (thumb not splayed 90 deg laterally).
    2. Mid-swipe motion blur dropping pinky for 1-2 frames (never drops into 3-finger Ctrl+Tab).
    3. Raising open palm up from the desk (large vertical dy) right before swiping horizontally.
    4. Slight wind-up in the opposite direction before sweeping across.
    5. Desk-resting wrist pivot where WRIST barely moves while upper palm & fingers wave across.
    6. 1-frame MediaPipe handedness label flicker along a continuous trajectory.
    """
    sm = gm.GestureStateMachine(cursor_mode="relative", mirror=True, media_shortcuts=True)

    # 1 & 2 & 6. Relaxed thumb (thumb=False) + 1 blurred pinky frame + 1 handedness flicker mid-swipe -> rightward (+1)
    acts = []
    frames_1 = [
        (_make_hand(cx=0.62, cy=0.60, thumb=False, index=True, middle=True, ring=True, pinky=True), 1.00, "Right"),
        (_make_hand(cx=0.56, cy=0.60, thumb=False, index=True, middle=True, ring=True, pinky=False), 1.04, "Right"),  # motion-blurred pinky!
        (_make_hand(cx=0.49, cy=0.61, thumb=False, index=True, middle=True, ring=True, pinky=True), 1.08, "Left"),    # handedness flicker!
        (_make_hand(cx=0.43, cy=0.61, thumb=False, index=True, middle=True, ring=True, pinky=True), 1.12, "Right"),
    ]
    for hand, ts, lbl in frames_1:
        acts += sm.update(hand, ts, handedness=lbl)
    assert acts == [("palm_swipe", 1)], f"Expected palm_swipe +1 despite thumb/blur/handedness flicker, got {acts}"

    # 3. Raise open palm from desk (y: 0.84 -> 0.54) then swipe left (mirrored left = raw cx increasing 0.42 -> 0.61)
    acts.clear()
    for hand, ts in (
        (_open_palm(0.42, 0.84), 2.20),
        (_open_palm(0.42, 0.68), 2.26),
        (_open_palm(0.43, 0.54), 2.32),
        (_open_palm(0.52, 0.54), 2.38),
        (_open_palm(0.61, 0.55), 2.44),
    ):
        acts += sm.update(hand, ts)
    assert acts == [("palm_swipe", -1)], f"Expected palm_swipe -1 after raising hand from desk, got {acts}"

    # 4. Wind-up slightly left (raw cx 0.50 -> 0.58) then sweep right (raw cx 0.58 -> 0.40)
    acts.clear()
    for hand, ts in (
        (_open_palm(0.50, 0.58), 3.50),
        (_open_palm(0.58, 0.58), 3.58),
        (_open_palm(0.49, 0.58), 3.64),
        (_open_palm(0.40, 0.59), 3.70),
    ):
        acts += sm.update(hand, ts)
    assert acts == [("palm_swipe", 1)], f"Expected palm_swipe +1 after wind-up, got {acts}"

    # 5. Desk-resting wrist pivot: WRIST moves only 0.04 while upper knuckles & fingers pivot 0.18 across
    def _pivoted_palm(wrist_x: float, tilt_dx: float):
        pts = list(_open_palm(wrist_x, 0.68))
        for idx, scale in (
            (gm.INDEX_MCP, 0.55), (gm.MIDDLE_MCP, 0.60), (gm.RING_MCP, 0.55), (gm.PINKY_MCP, 0.50),
            (gm.INDEX_PIP, 0.85), (gm.MIDDLE_PIP, 0.90), (gm.RING_PIP, 0.85), (gm.PINKY_PIP, 0.80),
            (gm.INDEX_DIP, 1.05), (gm.MIDDLE_DIP, 1.10), (gm.RING_DIP, 1.05), (gm.PINKY_DIP, 1.00),
            (gm.INDEX_TIP, 1.25), (gm.MIDDLE_TIP, 1.30), (gm.RING_TIP, 1.25), (gm.PINKY_TIP, 1.20),
            (gm.THUMB_MCP, 0.35), (gm.THUMB_IP, 0.60), (gm.THUMB_TIP, 0.85),
        ):
            ox, oy = pts[idx]
            pts[idx] = (ox + tilt_dx * scale, oy)
        return pts

    acts.clear()
    for k, (wx, tilt) in enumerate(((0.52, 0.08), (0.51, 0.02), (0.49, -0.05), (0.48, -0.11))):
        acts += sm.update(_pivoted_palm(wx, tilt), 4.80 + k * 0.04)
    assert acts == [("palm_swipe", 1)], f"Expected wrist-pivoted palm wave to trigger +1, got {acts}"


if __name__ == "__main__":
    for fn in (
        test_one_euro_filter_and_active_box,
        test_pointing_pinch_freeze_click_and_drag,
        test_light_left_pinch_clicks_once_on_release,
        test_light_left_pinch_rejects_hover_and_interrupted_contact,
        test_click_snap_uses_rewound_target_not_fingertip_drift,
        test_lost_pinch_requires_a_fresh_open_and_close,
        test_pinch_confirmation_needs_uninterrupted_frames,
        test_brief_tracking_loss_preserves_drag_but_timeout_releases_once,
        test_zoom_exit_requires_a_fresh_pinch,
        test_yield_cancels_drag_and_preserves_live_calibration,
        test_resume_without_a_hand_clears_automatic_pause_immediately,
        test_secondary_clicks_require_consecutive_contacts,
        test_calibration_retries_invalid_corners_without_changing_sensitivity,
        test_adaptive_depth_calibration_and_light_hysteresis,
        test_magnetic_snap_discards_stale_targets,
        test_preview_only_encodes_requested_frames,
        test_worker_guards_camera_and_discards_stopped_frames,
        test_pause_reasons_are_reported_even_when_pose_stays_yield,
        test_camera_read_failures_release_drag_before_shutdown,
        test_deadzone_drop_grace_rewind_calibration_and_shaka_volume,
        test_no_spurious_clicks_from_resting_or_fist_hands,
        test_right_click_scroll_clutch_and_shortcuts,
        test_palm_swipe_direction_cooldown_and_resume,
        test_palm_swipe_rejects_noise_and_interrupted_tracking,
        test_palm_swipe_uses_adjacent_workspace_in_every_profile,
        test_palm_swipe_live_toggle_keeps_pause,
        test_relative_trackpad_mode,
        test_voice_routes_tools_and_settings_integration,
        test_ergonomic_v2_knuckle_aim_double_click_subpixel_and_low_light,
        test_tactile_tick_is_isolated_from_pygame_mixer,
        test_pointer_sensitivity_scales_both_modes_and_voice_routes,
        test_gesture_v3_all_ten_upgrades,
        test_reliable_real_hand_clicks_and_relative_uinput_device,
        test_real_webcam_palm_swipe_biomechanics,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
