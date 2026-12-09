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


if __name__ == "__main__":
    for fn in (
        test_one_euro_filter_and_active_box,
        test_pointing_pinch_freeze_click_and_drag,
        test_deadzone_drop_grace_rewind_calibration_and_shaka_volume,
        test_no_spurious_clicks_from_resting_or_fist_hands,
        test_right_click_scroll_clutch_and_shortcuts,
        test_relative_trackpad_mode,
        test_voice_routes_tools_and_settings_integration,
        test_ergonomic_v2_knuckle_aim_double_click_subpixel_and_low_light,
        test_tactile_tick_is_isolated_from_pygame_mixer,
    ):
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
