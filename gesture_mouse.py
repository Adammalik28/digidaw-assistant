"""
Camera-based hand gesture mouse & quick shortcuts for Digidaw (Arch Linux / Hyprland).

Design priorities:
- OFF by default (camera LED stays off, zero CPU/RAM overhead when inactive).
- Lightweight for Intel E-cores (640x360 MJPG 16:9, adaptive 6-30 FPS, on-demand HUD preview encoding).
- Precision ergonomics:
  * One-Euro adaptive filter + micro-tremor deadzone (rock-solid stillness on tiny buttons, zero lag on sweeps)
  * Pre-pinch cursor rewind (~80ms lookback) & cursor freeze so bending fingers to click never drifts off target
  * Hand-drop grace window (210ms) so 1-2 motion-blurred camera frames never reset the filter or jerk the cursor
  * Pose transition debounce (eliminates flicker between pointing, scrolling, clutch, and swipe)
  * Live active-box calibration (recenter to wherever your hand naturally rests — desk or leaning back)
  * Optional subtle non-blocking tactile audio click/action tick
- Native Wayland/Hyprland speed: evdev UInput directly (EV_ABS + EV_REL), zero per-frame subprocess calls.
- Privacy & safety: auto-releases camera on screen lock, video call, idle timeout, or Digidaw shutdown.
"""
from __future__ import annotations

import collections
import copy
import ctypes
import gc
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Sequence
from pathlib import Path

os.environ.setdefault("GLOG_minloglevel", "3")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
os.environ.setdefault("ABSL_MIN_LOG_LEVEL", "3")

import config
import diag
import events

T = config.USER_TITLE
MODEL_DIR = Path(config.BASE_DIR) / "models" / "gesture"
MODEL_PATH = MODEL_DIR / "hand_landmarker.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"

ABS_MAX = 10000
TARGET_ACTIVE_FPS = 30.0
TARGET_IDLE_FPS = 6.0
TARGET_DEEP_IDLE_FPS = 2.5
IDLE_DROP_SECONDS = 3.0
DEEP_IDLE_SECONDS = 45.0
PREVIEW_TTL_SECONDS = 0.6  # HUD polls every 110-130 ms, deep idle provides a frame every 400 ms

# Per-app context gesture profiles
PROFILE_NAMES = ("auto", "desktop", "presentation", "media", "browser")
PROFILE_LABELS_ID = {
    "desktop": "DESKTOP",
    "presentation": "PRESENTASI",
    "media": "MEDIA",
    "browser": "BROWSER",
}
_PRESENTATION_CLASS_RE = re.compile(
    r"(?:impress|soffice|libreoffice|okular|evince|zathura|sioyek|pdfpc|impressive|papers|mupdf|qpdfview)",
    re.I,
)
_PRESENTATION_TITLE_RE = re.compile(
    r"(?:google slides|powerpoint|presentasi|canva\b.*\b(?:slide|present)|\.pdf\b|pitch\.com|keynote|slides\s*[-–—])",
    re.I,
)
_MEDIA_CLASS_RE = re.compile(
    r"(?:mpv|vlc|celluloid|haruna|totem|spotify|elisa|rhythmbox|stremio|kodi|freetube)",
    re.I,
)
_MEDIA_TITLE_RE = re.compile(
    r"(?:youtube|netflix|twitch|prime video|disney\+|bilibili|vidio\.com|iqiyi|wetv|vimeo|hotstar|spotify)",
    re.I,
)
_BROWSER_CLASS_RE = re.compile(
    r"(?:firefox|zen|chromium|chrome|brave|vivaldi|edge|librewolf|floorp|opera)",
    re.I,
)

# MediaPipe 21-landmark indices
WRIST = 0
THUMB_CMC, THUMB_MCP, THUMB_IP, THUMB_TIP = 1, 2, 3, 4
INDEX_MCP, INDEX_PIP, INDEX_DIP, INDEX_TIP = 5, 6, 7, 8
MIDDLE_MCP, MIDDLE_PIP, MIDDLE_DIP, MIDDLE_TIP = 9, 10, 11, 12
RING_MCP, RING_PIP, RING_DIP, RING_TIP = 13, 14, 15, 16
PINKY_MCP, PINKY_PIP, PINKY_DIP, PINKY_TIP = 17, 18, 19, 20

HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
)


# ───────────────────────────── 1. SIGNAL FILTERING & MAPPING ─────────────────────────────

class OneEuroFilter:
    """Adaptive low-pass filter (Casiez et al., CHI 2012): heavy jitter smoothing when still, low lag when moving fast."""

    def __init__(self, min_cutoff: float = 1.2, beta: float = 0.02, d_cutoff: float = 1.0):
        self.min_cutoff = max(0.05, float(min_cutoff))
        self.beta = max(0.0, float(beta))
        self.d_cutoff = max(0.1, float(d_cutoff))
        self._x_prev: float | None = None
        self._dx_prev: float = 0.0
        self._t_prev: float | None = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / max(dt, 1e-4))

    def reset(self):
        self._x_prev = None
        self._dx_prev = 0.0
        self._t_prev = None

    def set_value(self, x: float, t: float):
        """Force filter anchor to a known steady position (used for pinch lookback rewind)."""
        self._x_prev = x
        self._dx_prev = 0.0
        self._t_prev = t

    def filter(self, x: float, t: float) -> float:
        if self._x_prev is None or self._t_prev is None:
            self._x_prev, self._t_prev, self._dx_prev = x, t, 0.0
            return x
        dt = max(1e-4, min(0.5, t - self._t_prev))
        dx = (x - self._x_prev) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        dx_hat = a_d * dx + (1.0 - a_d) * self._dx_prev
        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = a * x + (1.0 - a) * self._x_prev
        self._x_prev, self._dx_prev, self._t_prev = x_hat, dx_hat, t
        return x_hat


def active_box_bounds(
    *,
    margin_x: float = 0.20,
    margin_top: float = 0.12,
    margin_bottom: float = 0.22,
    center_x: float = 0.50,
    center_y: float = 0.45,
    sensitivity: float = 1.0,
) -> tuple[float, float, float, float]:
    """Return `(x0, y0, box_w, box_h)` in normalized camera coordinates.
    Higher `sensitivity` shrinks the active box around `(center_x, center_y)` so smaller wrist movements span the full monitor."""
    mx = max(0.0, min(0.40, float(margin_x)))
    mt = max(0.0, min(0.40, float(margin_top)))
    mb = max(0.0, min(0.40, float(margin_bottom)))
    sens = max(0.3, min(4.0, float(sensitivity)))
    scale = sens if sens >= 1.0 else max(0.5, sens)
    box_w = max(0.18, min(1.0, (1.0 - 2.0 * mx) / scale))
    box_h = max(0.17, min(1.0, (1.0 - mt - mb) / scale))
    x0 = max(0.0, min(1.0 - box_w, float(center_x) - box_w * 0.5))
    y0 = max(0.0, min(1.0 - box_h, float(center_y) - box_h * 0.5))
    return x0, y0, box_w, box_h


def map_active_box(
    x: float,
    y: float,
    *,
    mirror: bool = True,
    margin_x: float = 0.20,
    margin_top: float = 0.12,
    margin_bottom: float = 0.22,
    center_x: float = 0.50,
    center_y: float = 0.45,
    sensitivity: float = 1.0,
) -> tuple[float, float]:
    """Map normalized camera coords (0..1) inside a configurable active box centered on (center_x, center_y) to (0..1)."""
    x0, y0, box_w, box_h = active_box_bounds(
        margin_x=margin_x,
        margin_top=margin_top,
        margin_bottom=margin_bottom,
        center_x=center_x,
        center_y=center_y,
        sensitivity=sensitivity,
    )
    cx = (1.0 - x) if mirror else x
    nx = (cx - x0) / box_w
    ny = (y - y0) / box_h
    return max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny))


def _dist2d(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _dist_pinch(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Use light Z weighting when 3D landmarks are present (avoids monocular Z noise in dim webcam lighting)."""
    dx, dy = a[0] - b[0], a[1] - b[1]
    if len(a) >= 3 and len(b) >= 3:
        dz = (a[2] - b[2]) * 0.32
        return math.sqrt(dx * dx + dy * dy + dz * dz)
    return math.hypot(dx, dy)


POSE_LABELS_ID: dict[str, str] = {
    "point": "MENUNJUK",
    "aim_lock": "KUNCI BIDIK",
    "pinch": "CUBIT",
    "click": "KLIK KIRI",
    "double_click": "KLIK 2X",
    "right_click": "KLIK KANAN",
    "middle_click": "KLIK TENGAH",
    "drag": "SERET",
    "scroll": "SCROLL",
    "peace": "PLAY/PAUSE",
    "swipe": "GESER 3 JARI",
    "palm_swipe": "GESER TELAPAK",
    "voice": "PANGGIL SUARA",
    "zoom": "ZOOM",
    "volume": "VOLUME",
    "yield": "JEDA OTOMATIS",
    "pause": "JEDA",
    "idle": "CARI TANGAN",
    "ready": "SIAGA",
}
YIELD_LABELS = {
    "input": "Jeda: mouse/keyboard",
    "screen_agent": "Jeda: agen layar",
    "fullscreen": "Jeda: layar penuh",
}
AUTO_YIELD_SECONDS = 1.0
MAGNETIC_RADIUS_PX = 20.0
PALM_REF = 0.14
MIN_CALIBRATION_SPAN = 0.12

# Precomputed low-light gamma LUT (gamma=0.62) for dim/backlit rooms (~0.15ms via cv2.LUT)
_GAMMA_LUT = None


def _enhance_low_light(cv2, frame, was_dim: bool = False) -> tuple[object, bool]:
    """Boost dim or backlit webcam frames automatically so MediaPipe keeps solid hand landmarks
    without forcing the user to crank room lighting to 100%."""
    global _GAMMA_LUT
    # Ultra-fast green-channel stride sample (~0.03ms on 640x360)
    mean_luma = float(frame[::8, ::8, 1].mean())
    # Hysteresis keeps auto-exposure noise near the threshold from toggling the filter every frame.
    if mean_luma >= (90.0 if was_dim else 82.0):
        return frame, False
    import numpy as np
    if _GAMMA_LUT is None:
        _GAMMA_LUT = np.array([min(255, int(((i / 255.0) ** 0.62) * 255.0)) for i in range(256)], dtype=np.uint8)
    boosted = cv2.LUT(frame, _GAMMA_LUT)
    if mean_luma < 52.0:
        # Very dark room: add gentle CLAHE contrast on luminance channel
        ycrcb = cv2.cvtColor(boosted, cv2.COLOR_BGR2YCrCb)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        ycrcb[:, :, 0] = clahe.apply(ycrcb[:, :, 0])
        boosted = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2BGR)
    return boosted, True


def analyze_hand(pts: Sequence[tuple[float, ...]], handedness: str = "Right") -> dict:
    """Extract orientation-robust, scale-invariant finger states and biomechanically stabilized aim metrics."""
    wrist = pts[WRIST]
    palm = max(0.04, _dist2d(wrist, pts[MIDDLE_MCP]))

    def extended(tip: int, pip: int, mcp: int) -> bool:
        d_tip = _dist2d(pts[tip], wrist)
        d_pip = _dist2d(pts[pip], wrist)
        d_mcp = _dist2d(pts[mcp], wrist)
        return d_tip > d_pip * 1.08 and d_tip > d_mcp * 1.15

    def uncurled(tip: int, pip: int, mcp: int) -> bool:
        d_tip = _dist2d(pts[tip], wrist)
        d_pip = _dist2d(pts[pip], wrist)
        d_mcp = _dist2d(pts[mcp], wrist)
        return d_tip > d_pip * 1.01 and d_tip > d_mcp * 1.06

    idx_up = extended(INDEX_TIP, INDEX_PIP, INDEX_MCP)
    # Relaxed pinch-ready index posture (natural slight curve, not tightly balled into a fist)
    idx_relaxed = (
        _dist2d(pts[INDEX_TIP], wrist) > _dist2d(pts[INDEX_MCP], wrist) * 1.02
        and _dist2d(pts[INDEX_PIP], wrist) > _dist2d(pts[INDEX_MCP], wrist) * 1.04
    )
    mid_up = extended(MIDDLE_TIP, MIDDLE_PIP, MIDDLE_MCP)
    ring_up = extended(RING_TIP, RING_PIP, RING_MCP)
    pinky_up = extended(PINKY_TIP, PINKY_PIP, PINKY_MCP)
    open_fingers = sum((
        uncurled(INDEX_TIP, INDEX_PIP, INDEX_MCP),
        uncurled(MIDDLE_TIP, MIDDLE_PIP, MIDDLE_MCP),
        uncurled(RING_TIP, RING_PIP, RING_MCP),
        uncurled(PINKY_TIP, PINKY_PIP, PINKY_MCP),
    ))
    thumb_up = _dist2d(pts[THUMB_TIP], pts[PINKY_MCP]) > _dist2d(pts[THUMB_MCP], pts[PINKY_MCP]) * 1.18

    # Pure 2D avoids monocular webcam Z-noise inflation; include thumb-to-index-DIP pad (1.15x bias)
    # so natural pad-to-pad / side-of-index pinches register effortlessly without hovering false clicks.
    d_tip_tip = _dist2d(pts[THUMB_TIP], pts[INDEX_TIP])
    d_tip_pad = _dist2d(pts[THUMB_TIP], pts[INDEX_DIP]) * 1.15
    index_pinch = min(d_tip_tip, d_tip_pad) / palm
    # Natural open-palm thumb: stays True when thumb points straight up alongside palm or tilts in 3D yaw mid-swipe
    d_thumb_tip_w = _dist2d(pts[THUMB_TIP], wrist)
    thumb_open = bool(
        thumb_up
        or (
            d_thumb_tip_w > _dist2d(pts[THUMB_MCP], wrist) * 1.08
            and d_thumb_tip_w >= _dist2d(pts[THUMB_IP], wrist) * 0.96
            and index_pinch >= 0.42
        )
    )
    # Middle & ring pinches are often partially self-occluded in Z from a front webcam: 2D distance is much more reliable
    middle_pinch = _dist2d(pts[THUMB_TIP], pts[MIDDLE_TIP]) / palm
    ring_pinch = _dist2d(pts[THUMB_TIP], pts[RING_TIP]) / palm
    v_spread = _dist2d(pts[INDEX_TIP], pts[MIDDLE_TIP]) / palm

    # Knuckle-stabilized aim point: 52% INDEX_MCP + 28% INDEX_PIP + 20% MIDDLE_MCP.
    # Unlike INDEX_TIP (which swings 2-3cm downward every time you pinch thumb+index!), the MCP/PIP knuckle bridge
    # stays rock-solid during pinches while still responding naturally to fine finger/wrist steering.
    ax = pts[INDEX_MCP][0] * 0.52 + pts[INDEX_PIP][0] * 0.28 + pts[MIDDLE_MCP][0] * 0.20
    ay = pts[INDEX_MCP][1] * 0.52 + pts[INDEX_PIP][1] * 0.28 + pts[MIDDLE_MCP][1] * 0.20

    # Knuckle-stabilized 2-finger scroll midpoint (prevents initial scroll jump while middle finger extends)
    scroll_x = (pts[INDEX_TIP][0] + pts[MIDDLE_TIP][0]) * 0.28 + (pts[INDEX_PIP][0] + pts[MIDDLE_PIP][0]) * 0.22
    scroll_y = (pts[INDEX_TIP][1] + pts[MIDDLE_TIP][1]) * 0.28 + (pts[INDEX_PIP][1] + pts[MIDDLE_PIP][1]) * 0.22
    palm_cx = (pts[WRIST][0] + pts[INDEX_MCP][0] + pts[PINKY_MCP][0]) / 3.0
    palm_cy = (pts[WRIST][1] + pts[INDEX_MCP][1] + pts[PINKY_MCP][1]) / 3.0
    # Upper-palm + finger centroid responds naturally to both full-arm sweeps and comfortable desk-resting wrist waves
    palm_swipe_x = pts[MIDDLE_MCP][0] * 0.45 + pts[MIDDLE_PIP][0] * 0.30 + pts[MIDDLE_TIP][0] * 0.25
    palm_swipe_y = pts[MIDDLE_MCP][1] * 0.45 + pts[MIDDLE_PIP][1] * 0.30 + pts[MIDDLE_TIP][1] * 0.25

    return {
        "palm": palm,
        "handedness": str(handedness or "Right"),
        "thumb": thumb_up,
        "thumb_open": thumb_open,
        "index": idx_up,
        "index_relaxed": idx_relaxed,
        "middle": mid_up,
        "ring": ring_up,
        "pinky": pinky_up,
        "open_fingers": open_fingers,
        "index_pinch": index_pinch,
        "middle_pinch": middle_pinch,
        "ring_pinch": ring_pinch,
        "v_spread": v_spread,
        "aim": (ax, ay),
        "scroll": (scroll_x, scroll_y),
        "palm_center": (palm_cx, palm_cy),
        "palm_swipe_point": (palm_swipe_x, palm_swipe_y),
    }


def pick_primary_hand(
    hands: list[list[tuple[float, ...]]],
    handedness_list: list[str] | None = None,
    dominant: str = "auto",
) -> tuple[list[tuple[float, ...]] | None, str, list[tuple[float, ...]] | None, str]:
    """Select `(primary_pts, primary_hand, secondary_pts, secondary_hand)` respecting `dominant` ('auto'|'right'|'left')."""
    if not hands:
        return None, "", None, ""
    labels = list(handedness_list or [])
    while len(labels) < len(hands):
        labels.append("Right")
    if len(hands) == 1:
        return hands[0], labels[0], None, ""

    dom = (dominant or "auto").strip().lower()
    if dom in ("right", "left"):
        for idx, lbl in enumerate(labels):
            if lbl.lower() == dom:
                other = 1 - idx
                return hands[idx], labels[idx], hands[other], labels[other]
    # Auto: prefer the larger (closer to camera) palm
    p0 = _dist2d(hands[0][WRIST], hands[0][MIDDLE_MCP])
    p1 = _dist2d(hands[1][WRIST], hands[1][MIDDLE_MCP])
    if p1 > p0 * 1.05:
        return hands[1], labels[1], hands[0], labels[0]
    return hands[0], labels[0], hands[1], labels[1]


# ───────────────────────────── 2. GESTURE STATE MACHINE ─────────────────────────────

class GestureStateMachine:
    """Pure, deterministic hand-gesture interpreter (camera/OS independent for easy testing).

    Supported poses & actions:
    - Pointing (index up, ring+pinky curled) -> move cursor (One-Euro + micro-deadzone)
    - Index + thumb pinch (quick <0.35s) -> left click (pre-pinch rewind ~80ms + cursor freeze)
    - Index + thumb pinch (hold >=0.35s) -> drag & drop (left_down .. move .. left_up)
    - Middle + thumb pinch -> right click (debounced & latched)
    - Two fingers together (index + middle up) vertical motion -> smooth scroll
    - Open palm or closed fist -> pause cursor. A horizontal open-palm swipe switches workspaces.
    - Optional media_shortcuts:
      * Peace / V sign held steady 0.60s -> media_toggle (Play/Pause)
      * 3-finger horizontal swipe -> workspace_delta (-1 / +1)
      * Shaka (thumb + pinky only) vertical motion -> volume_delta (-N / +N)
    """

    PINCH_PRE = 0.40            # start freezing & rewinding cursor before left click engages
    PINCH_FAST_CLOSE_VEL = 1.45 # rapid pinch closing speed (palm-widths/s) locks cursor early before tremor
    PINCH_ON = 0.32             # firm pinch; also used by the scroll/zoom guards
    LEFT_LIGHT_ON = 0.34        # relaxed pointing hand (strictly below 0.35 hover)
    LEFT_LIGHT_CONFIRM = 0.38   # tolerate slight landmark wobble / fast tap opening on frame 2
    PINCH_OFF = 0.40            # crisp release hysteresis for left pinch (plus relative +0.12 release)
    RIGHT_PINCH_PRE = 0.42      # freeze cursor before right click engages
    RIGHT_PINCH_ON = 0.32       # engage thumb + middle finger right-click pinch
    RIGHT_PINCH_OFF = 0.44      # release hysteresis for right pinch
    ARM_OPEN = 0.42             # aligned with PINCH_OFF so repeated & relaxed-hand clicks stay armed
    LEFT_ARM_WINDOW = 2.20      # stays armed across calm hover/reading before pinching (rejects resting closed hand / fist)
    RIGHT_ARM_WINDOW = 1.10     # right pinch stays armed across lifting/curling middle finger to meet thumb
    PINCH_CONFIRM_FRAMES = 2    # consecutive pinched frames needed (one noisy camera frame never clicks)
    MIN_CLICK_SEC = 0.045       # a 'pinch' shorter than this is sensor glitch, not a click
    PINCH_REWIND_SEC = 0.085    # rewind cursor to steady position ~85ms before pinch curl began
    POST_CLICK_SETTLE = 0.090   # suppress finger-opening recoil for 90ms right after releasing a click
    DOUBLE_CLICK_WINDOW = 0.48  # second quick pinch within 480ms magnetically locks onto click #1's exact pixel
    DOUBLE_CLICK_RADIUS = 0.045 # max hand drift allowed to coalesce second pinch into a stationary double-click
    DRAG_HOLD_SEC = 0.34
    RIGHT_COOLDOWN = 0.45
    RING_PINCH_PRE = 0.38       # middle-click onset guard (ring + thumb pinch)
    RING_PINCH_ON = 0.27
    RING_PINCH_OFF = 0.44
    MIDDLE_COOLDOWN = 0.50
    PEACE_SPREAD_MIN = 0.55     # wider V-sign spread so normal 2-finger scrolling never triggers Play/Pause
    PEACE_HOLD_SEC = 0.65
    PEACE_COOLDOWN = 1.8
    VOICE_HOLD_SEC = 0.65       # 4 fingers up (thumb tucked) held steady -> push-to-talk
    VOICE_COOLDOWN = 3.0
    SWIPE_DIST = 0.20
    SWIPE_DIST_Y = 0.17
    SWIPE_WINDOW = 0.48
    SWIPE_COOLDOWN = 1.0
    PALM_SWIPE_DIST = 0.145  # fraction of camera width on upper-palm centroid (responsive to wrist or forearm waves)
    PALM_SWIPE_MIN_SEC = 0.055
    PALM_SWIPE_MIN_SPEED = 0.46
    PALM_SWIPE_COOLDOWN = 0.85
    ZOOM_STEP_DIST = 0.045
    ZOOM_COOLDOWN = 0.14
    VOL_COOLDOWN = 0.14
    HAND_DROP_GRACE = 0.21      # tolerate up to ~6 motion-blurred or dim-light missed frames without resetting filter
    LOST_DRAG_RELEASE = 0.30
    DEADZONE_ABS = 0.0013       # suppress tiny ~2.5px hand tremor while keeping fine nudges responsive
    POSE_CONFIRM_FRAMES = 2     # require 2 consecutive frames to enter non-click secondary modes

    def __init__(
        self,
        *,
        cursor_mode: str = "absolute",
        smoothing: float = 1.4,
        sensitivity: float = 1.0,
        margin_x: float = 0.16,
        margin_top: float = 0.12,
        margin_bottom: float = 0.22,
        center_x: float = 0.50,
        center_y: float = 0.45,
        mirror: bool = True,
        media_shortcuts: bool = True,
        palm_swipe: bool = True,
        voice_trigger: bool = False,
        depth_compensation: bool = True,
        two_hand_zoom: bool = True,
    ):
        self.cursor_mode = cursor_mode if cursor_mode in ("absolute", "relative") else "absolute"
        self.sensitivity = max(0.3, min(4.0, float(sensitivity)))
        self.margin_x = margin_x
        self.margin_top = margin_top
        self.margin_bottom = margin_bottom
        self.center_x = max(0.14, min(0.86, float(center_x)))
        self.center_y = max(0.14, min(0.88, float(center_y)))
        self.mirror = mirror
        self.media_shortcuts = bool(media_shortcuts)
        self.palm_swipe = bool(palm_swipe)
        self.voice_trigger = bool(voice_trigger)
        self.depth_compensation = bool(depth_compensation)
        self.two_hand_zoom = bool(two_hand_zoom)
        self.low_light = False

        self._base_min_cutoff = max(0.4, min(3.0, float(smoothing)))
        self._base_beta = 0.075
        self._fx = OneEuroFilter(min_cutoff=self._base_min_cutoff, beta=self._base_beta)
        self._fy = OneEuroFilter(min_cutoff=self._base_min_cutoff, beta=self._base_beta)

        self.pose = "idle"
        self.last_pinch_ratio = 1.0
        self.last_middle_pinch_ratio = 1.0
        self.last_aim_raw: tuple[float, float] | None = None
        self.last_hand_label: str = ""
        self._depth_gain: float = 1.0
        self._palm_ref = PALM_REF
        self._palm_samples = collections.deque(maxlen=5)
        self._depth_at: float | None = None
        self._prev_pinch_ratio: float | None = None
        self._prev_pinch_t: float | None = None
        self._prev_aim_raw: tuple[float, float] | None = None
        self._prev_aim_t: float | None = None
        self._post_gesture_until: float = 0.0
        self._post_click_until: float = 0.0
        self._post_click_aim: tuple[float, float] | None = None
        self._pinching = False
        self._pinch_at = 0.0
        self._pinch_min = 1.0
        self._dragging = False
        self._frozen_pos: tuple[float, float] | None = None
        self._aim_history: collections.deque[tuple[float, float, float]] = collections.deque(maxlen=14)
        self._last_sent_abs: tuple[float, float] | None = None
        self._last_click_at = -99.0
        self._last_click_abs: tuple[float, float] | None = None
        self._last_click_aim: tuple[float, float] | None = None

        self._rpinching = False
        self._last_right_at = -99.0
        self._mpinching = False
        self._last_middle_at = -99.0
        self._middle_armed_at = -99.0
        self._mcand = 0

        self._prev_rel: tuple[float, float] | None = None
        self._prev_rel_t: float | None = None
        self._rel_rem_x = 0.0
        self._rel_rem_y = 0.0
        self._scroll_prev_x: float | None = None
        self._scroll_prev_y: float | None = None
        self._scroll_accum_x = 0.0
        self._scroll_accum = 0.0
        self._scroll_vel_x = 0.0
        self._scroll_vel_y = 0.0
        self._scroll_last_t = 0.0
        self._inertia_until = 0.0
        self._inertia_last_t = 0.0

        self._vol_prev_y: float | None = None
        self._vol_accum = 0.0
        self._last_vol_at = -99.0

        self._peace_since = 0.0
        self._peace_anchor: tuple[float, float] | None = None
        self._last_peace_at = -99.0

        self._voice_since = 0.0
        self._voice_anchor: tuple[float, float] | None = None
        self._last_voice_at = -99.0

        self._swipe_start_x: float | None = None
        self._swipe_start_y: float | None = None
        self._swipe_start_t = 0.0
        self._last_swipe_at = -99.0
        self._palm_path: collections.deque[tuple[float, float, float]] = collections.deque(maxlen=24)
        self._palm_blur_frames = 0

        self._zoom_prev_dist: float | None = None
        self._zoom_accum = 0.0
        self._last_zoom_at = -99.0

        self._hand_lost_at: float | None = None
        self._candidate_mode = ""
        self._candidate_count = 0
        self._armed_at = -99.0          # last time index+thumb were clearly apart while pointing
        self._right_armed_at = -99.0    # last time middle+thumb were clearly apart with an active finger up
        self._pinch_cand = 0
        self._pinch_cand_at = 0.0
        self._rcand = 0

    def configure(self, **kwargs):
        if "cursor_mode" in kwargs and kwargs["cursor_mode"] in ("absolute", "relative"):
            if kwargs["cursor_mode"] != self.cursor_mode:
                self.cursor_mode = kwargs["cursor_mode"]
                self._prev_rel = None
                self._last_sent_abs = None
                self._fx.reset()
                self._fy.reset()
        if "sensitivity" in kwargs:
            self.sensitivity = max(0.3, min(4.0, float(kwargs["sensitivity"])))
        if "smoothing" in kwargs:
            mc = max(0.4, min(3.0, float(kwargs["smoothing"])))
            self._base_min_cutoff = mc
            self._fx.min_cutoff = mc
            self._fy.min_cutoff = mc
        if "margin_x" in kwargs:
            self.margin_x = float(kwargs["margin_x"])
        if "center_x" in kwargs:
            self.center_x = max(0.14, min(0.86, float(kwargs["center_x"])))
        if "center_y" in kwargs:
            self.center_y = max(0.14, min(0.88, float(kwargs["center_y"])))
        if "media_shortcuts" in kwargs:
            self.media_shortcuts = bool(kwargs["media_shortcuts"])
        if "palm_swipe" in kwargs:
            self.palm_swipe = bool(kwargs["palm_swipe"])
            if not self.palm_swipe:
                self._palm_path.clear()
                self._palm_blur_frames = 0
        if "voice_trigger" in kwargs:
            self.voice_trigger = bool(kwargs["voice_trigger"])
        if "depth_compensation" in kwargs:
            self.depth_compensation = bool(kwargs["depth_compensation"])
            if not self.depth_compensation:
                self._depth_gain = 1.0
        if "two_hand_zoom" in kwargs:
            self.two_hand_zoom = bool(kwargs["two_hand_zoom"])

    def _update_depth(self, palm: float, now: float):
        # Distance changes slowly. Reject isolated landmark jumps, especially in dim light.
        first = self._depth_at is None or now - self._depth_at > self.HAND_DROP_GRACE
        if first:
            self._palm_samples.clear()
        self._palm_samples.append(max(0.05, palm))
        size = sorted(self._palm_samples)[len(self._palm_samples) // 2]
        target = max(0.85, min(1.30, (self._palm_ref / size) ** 0.40))
        if not self.depth_compensation:
            self._depth_gain = 1.0
        elif first:
            self._depth_gain = target
        elif abs(target - self._depth_gain) > 0.012:
            tau = 0.30 if self.low_light else 0.16
            self._depth_gain += (target - self._depth_gain) * (1 - math.exp(-max(0, now - self._depth_at) / tau))
        self._depth_at = now

    def calibrate_depth(self):
        if self._palm_samples:
            self._palm_ref = sorted(self._palm_samples)[len(self._palm_samples) // 2]
            self._depth_gain = 1.0

    def calibrate_center(self) -> tuple[float, float] | None:
        """Recenter active box onto the user's current comfortable hand position."""
        if self.last_aim_raw is None:
            return None
        rx, ry = self.last_aim_raw
        self.calibrate_depth()
        cx = (1.0 - rx) if self.mirror else rx
        self.center_x = max(0.22, min(0.78, cx))
        self.center_y = max(0.22, min(0.78, ry))
        self._fx.reset()
        self._fy.reset()
        self._last_sent_abs = None
        return self.center_x, self.center_y

    def reset_calibration(self):
        self._palm_ref = PALM_REF
        self._depth_at = None
        self._depth_gain = 1.0
        self.center_x, self.center_y = 0.50, 0.45
        self._fx.reset()
        self._fy.reset()
        self._last_sent_abs = None

    def _confirm_mode(self, mode: str) -> bool:
        if self.pose == mode:
            self._candidate_mode, self._candidate_count = mode, self.POSE_CONFIRM_FRAMES
            return True
        if self._candidate_mode == mode:
            self._candidate_count += 1
        else:
            self._candidate_mode, self._candidate_count = mode, 1
        return self._candidate_count >= self.POSE_CONFIRM_FRAMES

    def _reset_transient(self):
        self._candidate_mode = ""
        self._candidate_count = 0
        self._prev_rel = None
        self._prev_rel_t = None
        self._rel_rem_x = 0.0
        self._rel_rem_y = 0.0
        self._scroll_prev_x = None
        self._scroll_prev_y = None
        self._scroll_accum_x = 0.0
        self._scroll_accum = 0.0
        self._scroll_vel_x = 0.0
        self._scroll_vel_y = 0.0
        self._inertia_until = 0.0
        self._vol_prev_y = None
        self._vol_accum = 0.0
        self._peace_since = 0.0
        self._peace_anchor = None
        self._voice_since = 0.0
        self._voice_anchor = None
        self._swipe_start_x = None
        self._swipe_start_y = None
        self._zoom_prev_dist = None
        self._zoom_accum = 0.0

    def _track_palm_swipe(self, center: tuple[float, float], now: float) -> int:
        """Track horizontal open-palm sweeps in preview coordinates across stationary pauses, hand lifts, or wind-ups."""
        if now - self._last_swipe_at < self.PALM_SWIPE_COOLDOWN:
            return 0
        x, y = center
        if self.mirror:
            x = 1.0 - x
        path = self._palm_path
        while path and now - path[0][0] > self.SWIPE_WINDOW:
            path.popleft()
        # A full-width jump in less than PALM_SWIPE_MIN_SEC is a tracking teleport, not a physical sweep.
        if path and now - path[-1][0] < self.PALM_SWIPE_MIN_SEC and abs(x - path[-1][1]) >= self.PALM_SWIPE_DIST:
            path.clear()
        path.append((now, x, y))
        pts_list = list(path)
        n = len(pts_list)
        for i in range(n - 1):
            t0, x0, y0 = pts_list[i]
            dt = now - t0
            if dt < self.PALM_SWIPE_MIN_SEC:
                break
            dx, dy = x - x0, y - y0
            adx = abs(dx)
            if adx < self.PALM_SWIPE_DIST or adx < 1.25 * abs(dy) or (adx / dt) < self.PALM_SWIPE_MIN_SPEED:
                continue
            lo, hi = (x0 - 0.035, x + 0.035) if dx > 0 else (x - 0.035, x0 + 0.035)
            prev_x = x0
            monotonic = True
            for k in range(i + 1, n):
                xk = pts_list[k][1]
                if xk < lo or xk > hi or (dx > 0 and xk < prev_x - 0.035) or (dx < 0 and xk > prev_x + 0.035):
                    monotonic = False
                    break
                prev_x = max(prev_x, xk) if dx > 0 else min(prev_x, xk)
            if not monotonic:
                continue
            path.clear()
            self._palm_blur_frames = 0
            self._last_swipe_at = now
            self._post_gesture_until = now + 0.45
            return 1 if dx > 0 else -1
        return 0

    def _tick_inertia(self, now: float, actions: list[tuple]):
        """Emit gentle decaying scroll momentum ticks briefly after releasing a brisk 2-finger scroll."""
        if self._inertia_until <= now:
            return
        dt = now - self._inertia_last_t
        if dt < 0.045:
            return
        self._inertia_last_t = now
        decay = 0.72
        self._scroll_vel_y *= decay
        self._scroll_vel_x *= decay
        if abs(self._scroll_vel_y) >= 1.2:
            step_y = max(-3, min(3, int(round(self._scroll_vel_y * dt * 10.0))))
            if step_y:
                actions.append(("scroll", step_y))
        if abs(self._scroll_vel_x) >= 1.2:
            step_x = max(-3, min(3, int(round(self._scroll_vel_x * dt * 10.0))))
            if step_x:
                actions.append(("scroll_h", step_x))
        if abs(self._scroll_vel_y) < 1.2 and abs(self._scroll_vel_x) < 1.2:
            self._inertia_until = 0.0

    def _rewind_cursor_for_pinch(self, now: float, actions: list[tuple]):
        """Rewind absolute cursor slightly to the steady point ~85ms before fingers began closing."""
        if self.cursor_mode != "absolute" or not self._aim_history:
            return
        target_t = now - self.PINCH_REWIND_SEC
        chosen = self._aim_history[0]
        for entry in self._aim_history:
            if entry[0] <= target_t:
                chosen = entry
            else:
                break
        _, rx, ry = chosen
        self._frozen_pos = (rx, ry)
        self._fx.set_value(rx, now)
        self._fy.set_value(ry, now)
        if self._last_sent_abs is None or math.hypot(rx - self._last_sent_abs[0], ry - self._last_sent_abs[1]) >= 0.004:
            self._last_sent_abs = (rx, ry)
            actions.append(("move_abs", rx, ry))

    @property
    def last_cursor_norm(self) -> tuple[float, float] | None:
        """Last absolute move emitted, including pre-click rewind; used for target snapping."""
        return self._last_sent_abs

    @property
    def effective_sensitivity(self) -> float:
        return max(0.3, min(4.0, self.sensitivity * self._depth_gain))

    def _reset_interaction(self, actions: list[tuple], *, keep_drag: bool = False):
        """Require a new open hand before clicking again. Preserve the soft cursor anchor."""
        if self._dragging and not keep_drag:
            actions.append(("left_up",))
            self._dragging = False
        self._pinching = self._dragging
        self._pinch_cand = self._rcand = self._mcand = 0
        self._pinch_min = 1.0
        self._frozen_pos = None
        self._rpinching = False
        self._mpinching = False
        self._armed_at = -99.0
        self._right_armed_at = -99.0
        self._middle_armed_at = -99.0
        self._prev_pinch_ratio = None
        self._prev_pinch_t = None
        self._prev_aim_raw = None
        self._prev_aim_t = None
        self._last_click_at = -99.0
        self._last_click_abs = self._last_click_aim = None
        self._post_click_until = 0.0
        self._post_click_aim = None
        self._aim_history.clear()
        self._reset_transient()

    def _expire_tracking(self, lost_for: float, actions: list[tuple]):
        if lost_for < self.HAND_DROP_GRACE:
            return
        # A drag already holding the OS button has its own release deadline.
        self._reset_interaction(actions, keep_drag=lost_for < self.LOST_DRAG_RELEASE)
        self._fx.reset()
        self._fy.reset()
        self._last_sent_abs = None
        self.last_hand_label = ""
        self.pose = "idle"

    def update(
        self,
        pts: Sequence[tuple[float, ...]] | None,
        now: float,
        *,
        handedness: str = "Right",
        second_pts: Sequence[tuple[float, ...]] | None = None,
        second_handedness: str = "",
        yielded: bool = False,
    ) -> list[tuple]:
        actions: list[tuple] = []
        if yielded and self.pose != "yield":
            self._reset_interaction(actions)
            self._hand_lost_at = None
            self.pose = "yield"
        previous_left_candidate = self._pinch_cand
        previous_right_candidate, previous_middle_candidate = self._rcand, self._mcand
        # Only consecutive matching frames can confirm a click, even across early returns.
        self._pinch_cand = self._rcand = self._mcand = 0
        if not pts or len(pts) < 21:
            self._palm_path.clear()
            self._palm_blur_frames = 0
            self.last_aim_raw = None
            if yielded:
                self.last_hand_label = ""
                return actions
            if self.pose == "yield":
                # A pause is not a tracked pose to display during the blur grace period.
                self.pose = "idle"
                self.last_hand_label = ""
            if self._hand_lost_at is None:
                self._hand_lost_at = now
            self._expire_tracking(now - self._hand_lost_at, actions)
            return actions

        if self._hand_lost_at is not None:
            # At low FPS the first frame past the deadline may already contain a hand.
            self._expire_tracking(now - self._hand_lost_at, actions)
            self._hand_lost_at = None
        h = analyze_hand(pts, handedness=handedness)
        # Never join two different hands or a pre-yield position into one swipe,
        # while tolerating a 1-frame MediaPipe handedness label flicker on the same continuous trajectory.
        swipe_pt = h.get("palm_swipe_point") or h["palm_center"]
        cur_sx = (1.0 - swipe_pt[0]) if self.mirror else swipe_pt[0]
        cur_sy = swipe_pt[1]
        same_hand_flicker = (
            bool(self._palm_path)
            and not yielded
            and not second_pts
            and (now - self._palm_path[-1][0]) <= 0.14
            and math.hypot(cur_sx - self._palm_path[-1][1], cur_sy - self._palm_path[-1][2]) < self.PALM_SWIPE_DIST
        )
        if yielded or second_pts or (h["handedness"] != self.last_hand_label and not same_hand_flicker):
            self._palm_path.clear()
            self._palm_blur_frames = 0
        self.last_hand_label = h["handedness"]
        self.last_pinch_ratio = h["index_pinch"]
        self.last_middle_pinch_ratio = h["middle_pinch"]
        self.last_aim_raw = h["aim"]
        self._update_depth(float(h["palm"]), now)
        # Keep preview and calibration current when the user clicks the HUD with a mouse.
        if yielded:
            return actions

        # 0. Two-hand pinch-to-zoom (both hands pinching simultaneously -> spread/pinch emits zoom_delta)
        if self.two_hand_zoom and second_pts and len(second_pts) >= 21:
            h2 = analyze_hand(second_pts, handedness=second_handedness or "Left")
            if h["index_pinch"] < (self.PINCH_ON + 0.05) and h2["index_pinch"] < (self.PINCH_ON + 0.05):
                if self._zoom_prev_dist is None:
                    self._reset_interaction(actions)
                dist = _dist2d(h["palm_center"], h2["palm_center"])
                if self._zoom_prev_dist is not None:
                    self._zoom_accum += dist - self._zoom_prev_dist
                    if abs(self._zoom_accum) >= self.ZOOM_STEP_DIST and (now - self._last_zoom_at) >= self.ZOOM_COOLDOWN:
                        step = 1 if self._zoom_accum > 0 else -1
                        self._zoom_accum = 0.0
                        self._last_zoom_at = now
                        self._post_gesture_until = now + 0.45
                        self._right_armed_at = -99.0
                        self._middle_armed_at = -99.0
                        actions.append(("zoom_delta", step))
                self._zoom_prev_dist = dist
                self.pose = "zoom"
                return actions
        self._zoom_prev_dist = None
        self._zoom_accum = 0.0

        pinch_close_vel = 0.0
        if self._prev_pinch_ratio is not None and self._prev_pinch_t is not None:
            dt_p = max(1e-3, now - self._prev_pinch_t)
            if dt_p <= 0.25:
                pinch_close_vel = (self._prev_pinch_ratio - h["index_pinch"]) / dt_p
        self._prev_pinch_ratio = h["index_pinch"]
        self._prev_pinch_t = now
        aim_speed = 0.0
        if self._prev_aim_raw is not None and self._prev_aim_t is not None:
            dt_a = max(1e-3, now - self._prev_aim_t)
            if dt_a <= 0.25:
                aim_speed = _dist2d(h["aim"], self._prev_aim_raw) / dt_a
        self._prev_aim_raw = h["aim"]
        self._prev_aim_t = now
        up_count = sum((h["index"], h["middle"], h["ring"], h["pinky"]))
        thumb_open = bool(h.get("thumb_open", h["thumb"]))
        open_fingers = int(h.get("open_fingers", up_count))
        palm_clear_open = (
            (up_count >= 4 and (thumb_open or not (self.media_shortcuts and self.voice_trigger)))
            or (up_count == 3 and open_fingers >= 4 and thumb_open and h["index_pinch"] >= 0.42)
        )
        palm_blur_continue = (
            bool(self._palm_path)
            and (now - self._palm_path[-1][0]) <= 0.14
            and self._palm_blur_frames < 2
            and up_count == 3
            and open_fingers >= 3
            and h["index_pinch"] >= 0.42
            and h["middle_pinch"] >= 0.40
        )
        if palm_clear_open:
            self._palm_blur_frames = 0
        elif palm_blur_continue:
            self._palm_blur_frames += 1
        else:
            self._palm_blur_frames = 0

        open_palm = palm_clear_open or palm_blur_continue
        swipe_palm = self.palm_swipe and not second_pts and (
            open_palm or (up_count >= 4 and self.media_shortcuts and self.voice_trigger)
        )
        if not swipe_palm:
            self._palm_path.clear()
        pointing_hand = bool(
            (h["index"] and not (h["middle"] and h["ring"] and not h["pinky"]) and not open_palm and not (up_count == 4 and not h["thumb"]))
            or (h.get("index_relaxed") and not h["middle"] and not h["ring"] and not h["pinky"])
        )

        # Arm left click: pointing or relaxed pinch-ready hand with thumb clearly apart from index
        if not self._pinching and pointing_hand and not (h["index"] and h["middle"] and not h["ring"] and not h["pinky"]) and h["index_pinch"] >= self.ARM_OPEN:
            self._armed_at = now
        # Arm right click ONLY when middle finger is visibly extended AND not right after scrolling/swiping
        if (not self._rpinching and not open_palm and now >= self._post_gesture_until
                and h["middle"] and h["middle_pinch"] >= self.ARM_OPEN):
            self._right_armed_at = now
        # Arm middle click ONLY when ring finger is visibly extended AND not right after scrolling/swiping
        if (not self._mpinching and not open_palm and now >= self._post_gesture_until
                and h["ring"] and h["ring_pinch"] >= self.ARM_OPEN):
            self._middle_armed_at = now

        left_armed = (now - self._armed_at) <= self.LEFT_ARM_WINDOW
        right_armed = now >= self._post_gesture_until and (now - self._right_armed_at) <= self.RIGHT_ARM_WINDOW
        middle_armed = now >= self._post_gesture_until and (now - self._middle_armed_at) <= self.RIGHT_ARM_WINDOW

        # 1. Active left pinch / drag takes precedence until thumb-index separates past PINCH_OFF (or opens >=+0.12 from peak contact)
        if self._pinching:
            self._inertia_until = 0.0
            self._pinch_min = min(self._pinch_min, h["index_pinch"])
            released = h["index_pinch"] > self.PINCH_OFF or (
                h["index_pinch"] >= self._pinch_min + 0.12 and h["index_pinch"] >= 0.35
            )
            if released:
                self._pinching = False
                self._pinch_min = 1.0
                self._frozen_pos = None
                self._prev_rel = None
                self._prev_rel_t = None
                self._rel_rem_x = 0.0
                self._rel_rem_y = 0.0
                self._armed_at = now             # immediately keep armed for crisp double-click / rapid consecutive clicks
                if self._dragging:
                    actions.append(("left_up",))
                    self._dragging = False
                    self.pose = "point"
                elif (now - self._pinch_at) >= self.MIN_CLICK_SEC:
                    is_dbl = (
                        (now - self._last_click_at) <= self.DOUBLE_CLICK_WINDOW
                        and self._last_click_aim is not None
                        and _dist2d(h["aim"], self._last_click_aim) <= self.DOUBLE_CLICK_RADIUS
                    )
                    if is_dbl and self.cursor_mode == "absolute" and self._last_click_abs is not None:
                        cx, cy = self._last_click_abs
                        if self._last_sent_abs is None or math.hypot(cx - self._last_sent_abs[0], cy - self._last_sent_abs[1]) >= 0.001:
                            self._last_sent_abs = (cx, cy)
                            actions.append(("move_abs", cx, cy))
                        self._fx.set_value(cx, now)
                        self._fy.set_value(cy, now)
                    actions.append(("left_click",))
                    self._post_click_until = now + self.POST_CLICK_SETTLE
                    self._post_click_aim = h["aim"]
                    if is_dbl:
                        self.pose = "double_click"
                        self._last_click_at = -99.0
                    else:
                        self.pose = "click"
                        self._last_click_at = now
                        self._last_click_abs = self._last_sent_abs
                        self._last_click_aim = h["aim"]
                else:
                    self.pose = "point"          # too brief: sensor glitch, not a click
                return actions
            if not self._dragging and (now - self._pinch_at) >= self.DRAG_HOLD_SEC:
                self._dragging = True
                self._frozen_pos = None
                actions.append(("left_down",))
            if self._dragging:
                self.pose = "drag"
                self._emit_move(h["aim"], now, actions, use_deadzone=False)
            else:
                self.pose = "pinch"
            return actions

        # 2. Hold right-pinch latch without moving cursor until middle & thumb separate (with safe timeout escape)
        if self._rpinching:
            self._inertia_until = 0.0
            if h["middle_pinch"] > self.RIGHT_PINCH_OFF or (now - self._last_right_at) >= 0.65:
                self._rpinching = False
                self._frozen_pos = None
            else:
                self.pose = "right_click"
                return actions

        # 2b. Hold middle-pinch latch without moving cursor until ring & thumb separate (with safe timeout escape)
        if self._mpinching:
            self._inertia_until = 0.0
            if h["ring_pinch"] > self.RING_PINCH_OFF or (now - self._last_middle_at) >= 0.65:
                self._mpinching = False
                self._frozen_pos = None
            else:
                self.pose = "middle_click"
                return actions

        # 3. Clutch / Pause pose: open palm (5 fingers), or closed fist when no pinch is armed & closing
        closing_left = left_armed and (
            h["index_pinch"] < self.PINCH_PRE
            or (h["index_pinch"] < 0.56 and pinch_close_vel >= self.PINCH_FAST_CLOSE_VEL)
        )
        closing_right = right_armed and h["middle_pinch"] < self.RIGHT_PINCH_PRE and h["index_pinch"] >= 0.36
        closing_middle = (
            middle_armed and h["ring_pinch"] < self.RING_PINCH_PRE
            and h["index_pinch"] >= 0.40 and h["middle_pinch"] >= 0.38
        )
        if open_palm or (up_count == 0 and not h.get("index_relaxed") and not closing_left and not closing_right and not closing_middle):
            self._frozen_pos = None
            self._armed_at = -99.0
            self._right_armed_at = -99.0
            self._middle_armed_at = -99.0
            self._pinch_cand = 0
            self._rcand = 0
            self._mcand = 0
            self._reset_transient()
            self._aim_history.clear()
            direction = self._track_palm_swipe(swipe_pt, now) if swipe_palm else 0
            if direction:
                actions.append(("palm_swipe", direction))
                self.pose = "palm_swipe"
            elif not (swipe_palm and self.pose == "palm_swipe" and now < self._post_gesture_until):
                self.pose = "pause"
            return actions

        # 4. Shaka (thumb + pinky only, middle 3 curled) -> smooth vertical volume adjustment
        if self.media_shortcuts and h["thumb"] and h["pinky"] and not h["index"] and not h["middle"] and not h["ring"]:
            if not self._confirm_mode("volume"):
                return actions
            self._prev_rel = None
            self._scroll_prev_x = None
            self._scroll_prev_y = None
            self._inertia_until = 0.0
            self._peace_since = 0.0
            self._voice_since = 0.0
            self._swipe_start_x = None
            self._swipe_start_y = None
            self.pose = "volume"
            vy = h["palm_center"][1]
            if self._vol_prev_y is not None:
                dy = vy - self._vol_prev_y
                # Raising hand (negative dy) increases volume
                self._vol_accum += -dy * 120.0 * self.sensitivity
                if abs(self._vol_accum) >= 4.0 and (now - self._last_vol_at) >= self.VOL_COOLDOWN:
                    delta = int(round(self._vol_accum / 2.0)) * 2
                    delta = max(-10, min(10, delta))
                    if delta != 0:
                        self._vol_accum = 0.0
                        self._last_vol_at = now
                        self._post_gesture_until = now + 0.45
                        self._right_armed_at = -99.0
                        self._middle_armed_at = -99.0
                        actions.append(("volume_delta", delta))
            self._vol_prev_y = vy
            return actions
        self._vol_prev_y = None
        self._vol_accum = 0.0

        # 4b. 4-finger steady hold (index + middle + ring + pinky up, thumb tucked) -> push-to-talk (opt-in)
        if self.media_shortcuts and self.voice_trigger and up_count == 4 and not h["thumb"]:
            self._prev_rel = None
            self._scroll_prev_x = None
            self._scroll_prev_y = None
            self._inertia_until = 0.0
            self._peace_since = 0.0
            self._swipe_start_x = None
            self._swipe_start_y = None
            if swipe_palm:
                direction = self._track_palm_swipe(swipe_pt, now)
                if direction:
                    self._voice_since = 0.0
                    self._voice_anchor = None
                    actions.append(("palm_swipe", direction))
                    self.pose = "palm_swipe"
                    return actions
            self.pose = "voice"
            pos = h["palm_center"]
            if self._voice_anchor is None or _dist2d(pos, self._voice_anchor) > 0.045:
                self._voice_anchor = pos
                self._voice_since = now
            elif (now - self._voice_since) >= self.VOICE_HOLD_SEC and (now - self._last_voice_at) >= self.VOICE_COOLDOWN:
                actions.append(("voice_trigger",))
                self._last_voice_at = now
                self._voice_since = now + 10.0
            return actions
        self._voice_since = 0.0
        self._voice_anchor = None

        # 5. 3-finger swipe (index + middle + ring up, pinky curled) -> horizontal (workspace/tab/slide) OR vertical (fullscreen/back)
        if self.media_shortcuts and h["index"] and h["middle"] and h["ring"] and not h["pinky"]:
            self.pose = "swipe"
            self._prev_rel = None
            self._scroll_prev_x = None
            self._scroll_prev_y = None
            self._inertia_until = 0.0
            self._peace_since = 0.0
            cx = (1.0 - h["palm_center"][0]) if self.mirror else h["palm_center"][0]
            cy = h["palm_center"][1]
            if self._swipe_start_x is None or self._swipe_start_y is None or (now - self._swipe_start_t) > self.SWIPE_WINDOW:
                self._swipe_start_x = cx
                self._swipe_start_y = cy
                self._swipe_start_t = now
            else:
                dx = cx - self._swipe_start_x
                dy = cy - self._swipe_start_y
                if (now - self._last_swipe_at) >= self.SWIPE_COOLDOWN:
                    if abs(dx) >= self.SWIPE_DIST and abs(dx) >= abs(dy):
                        actions.append(("workspace_delta", 1 if dx > 0 else -1))
                        self._last_swipe_at = now
                        self._post_gesture_until = now + 0.45
                        self._right_armed_at = -99.0
                        self._middle_armed_at = -99.0
                        self._swipe_start_x = None
                        self._swipe_start_y = None
                    elif abs(dy) >= self.SWIPE_DIST_Y and abs(dy) > abs(dx):
                        actions.append(("vertical_swipe", 1 if dy < 0 else -1))
                        self._last_swipe_at = now
                        self._post_gesture_until = now + 0.45
                        self._right_armed_at = -99.0
                        self._middle_armed_at = -99.0
                        self._swipe_start_x = None
                        self._swipe_start_y = None
            return actions
        self._swipe_start_x = None
        self._swipe_start_y = None

        # 6. Two-finger pose (index + middle up, ring + pinky curled): Peace hold OR 2-axis scroll (vertical + horizontal + momentum)
        scroll_pinch_guard = self.PINCH_PRE if left_armed else self.PINCH_ON
        if (h["index"] and h["middle"] and not h["ring"] and not h["pinky"]
                and h["index_pinch"] > scroll_pinch_guard and h["middle_pinch"] > self.RIGHT_PINCH_PRE
                and not closing_middle):
            self._prev_rel = None
            self._frozen_pos = None
            if self.media_shortcuts and h["v_spread"] >= self.PEACE_SPREAD_MIN:
                self._scroll_prev_x = None
                self._scroll_prev_y = None
                self._inertia_until = 0.0
                self.pose = "peace"
                pos = h["scroll"]
                if self._peace_anchor is None or _dist2d(pos, self._peace_anchor) > 0.040:
                    self._peace_anchor = pos
                    self._peace_since = now
                elif (now - self._peace_since) >= self.PEACE_HOLD_SEC and (now - self._last_peace_at) >= self.PEACE_COOLDOWN:
                    actions.append(("media_toggle",))
                    self._last_peace_at = now
                    self._peace_since = now + 10.0
                    self._post_gesture_until = now + 0.45
                    self._right_armed_at = -99.0
                    self._middle_armed_at = -99.0
                return actions
            self._peace_since = 0.0
            self._peace_anchor = None
            self.pose = "scroll"
            sx = (1.0 - h["scroll"][0]) if self.mirror else h["scroll"][0]
            sy = h["scroll"][1]
            if self._scroll_prev_y is not None and self._scroll_prev_x is not None:
                dx = sx - self._scroll_prev_x
                dy = sy - self._scroll_prev_y
                dt_s = max(0.015, now - self._scroll_last_t) if self._scroll_last_t > 0 else 0.033
                if abs(dy) >= 0.0022 and abs(dy) >= abs(dx) * 0.65:
                    accel_y = 1.0 + min(1.4, abs(dy) * 10.0)
                    self._scroll_accum += -dy * 18.0 * accel_y * self.sensitivity
                    if abs(self._scroll_accum) >= 1.0:
                        steps = int(self._scroll_accum)
                        self._scroll_accum -= steps
                        actions.append(("scroll", max(-8, min(8, steps))))
                        # Disarm right/middle click so curling fingers back down after scrolling NEVER fires false Klik Kanan!
                        self._post_gesture_until = now + 0.45
                        self._right_armed_at = -99.0
                        self._middle_armed_at = -99.0
                        if dt_s <= 0.25 and abs(dy) / dt_s >= 0.35:
                            self._scroll_vel_y = (-dy / dt_s) * 2.4 * self.sensitivity
                            self._scroll_vel_x = 0.0
                            self._inertia_until = now + 0.32
                            self._inertia_last_t = now
                elif abs(dx) >= 0.0025 and abs(dx) > abs(dy) * 1.15:
                    accel_x = 1.0 + min(1.3, abs(dx) * 10.0)
                    self._scroll_accum_x += dx * 16.0 * accel_x * self.sensitivity
                    if abs(self._scroll_accum_x) >= 1.0:
                        steps_x = int(self._scroll_accum_x)
                        self._scroll_accum_x -= steps_x
                        actions.append(("scroll_h", max(-6, min(6, steps_x))))
                        self._post_gesture_until = now + 0.45
                        self._right_armed_at = -99.0
                        self._middle_armed_at = -99.0
                        if dt_s <= 0.25 and abs(dx) / dt_s >= 0.35:
                            self._scroll_vel_x = (dx / dt_s) * 2.2 * self.sensitivity
                            self._scroll_vel_y = 0.0
                            self._inertia_until = now + 0.30
                            self._inertia_last_t = now
            self._scroll_prev_x = sx
            self._scroll_prev_y = sy
            self._scroll_last_t = now
            return actions

        self._scroll_prev_x = None
        self._scroll_prev_y = None
        self._scroll_accum_x = 0.0
        self._scroll_accum = 0.0
        self._peace_since = 0.0
        self._peace_anchor = None

        # 7. Right-click pinch (thumb + middle tip, while index stays apart & hand isn't mid-sweep)
        if (not self._rpinching and right_armed and aim_speed <= 0.24
                and h["middle_pinch"] < self.RIGHT_PINCH_ON and h["index_pinch"] >= 0.36):
            self._inertia_until = 0.0
            if not previous_right_candidate and self._frozen_pos is None:
                self._rewind_cursor_for_pinch(now, actions)
            self._rcand = previous_right_candidate + 1
            if self._rcand >= self.PINCH_CONFIRM_FRAMES:
                self._rcand = 0
                self._rpinching = True
                self._right_armed_at = -99.0
                if (now - self._last_right_at) >= self.RIGHT_COOLDOWN:
                    self._last_right_at = now
                    self._post_click_until = now + self.POST_CLICK_SETTLE
                    self._post_click_aim = h["aim"]
                    actions.append(("right_click",))
                    self.pose = "right_click"
            else:
                self.pose = "aim_lock"
            return actions

        # 7b. Middle-click pinch (thumb + ring tip, while index & middle stay apart & hand isn't mid-sweep)
        if (not self._mpinching and middle_armed and aim_speed <= 0.24
                and h["ring_pinch"] < self.RING_PINCH_ON
                and h["index_pinch"] >= 0.40 and h["middle_pinch"] >= 0.38):
            self._inertia_until = 0.0
            if not previous_middle_candidate and self._frozen_pos is None:
                self._rewind_cursor_for_pinch(now, actions)
            self._mcand = previous_middle_candidate + 1
            if self._mcand >= self.PINCH_CONFIRM_FRAMES:
                self._mcand = 0
                self._mpinching = True
                self._middle_armed_at = -99.0
                if (now - self._last_middle_at) >= self.MIDDLE_COOLDOWN:
                    self._last_middle_at = now
                    self._post_click_until = now + self.POST_CLICK_SETTLE
                    self._post_click_aim = h["aim"]
                    actions.append(("middle_click",))
                    self.pose = "middle_click"
            else:
                self.pose = "aim_lock"
            return actions

        # 8. Left-click / drag pinch onset (thumb + index tip or natural pad-to-pad pinch)
        is_fist_curl = (
            not h["index"] and not h.get("index_relaxed")
            and not h["middle"] and not h["ring"] and not h["pinky"]
        )
        limit = self.PINCH_ON
        if (pointing_hand or not is_fist_curl) and not h["middle"]:
            limit = self.LEFT_LIGHT_CONFIRM if previous_left_candidate else self.LEFT_LIGHT_ON
        if h["index_pinch"] < limit and left_armed and not is_fist_curl:
            self._inertia_until = 0.0
            if not previous_left_candidate:
                self._pinch_cand_at = now
                if self._frozen_pos is None:
                    # If this is a quick double-pinch near click #1, lock straight onto click #1's coordinates!
                    if (
                        (now - self._last_click_at) <= self.DOUBLE_CLICK_WINDOW
                        and self._last_click_aim is not None
                        and _dist2d(h["aim"], self._last_click_aim) <= self.DOUBLE_CLICK_RADIUS
                        and self._last_click_abs is not None
                    ):
                        self._frozen_pos = self._last_click_abs
                    else:
                        self._rewind_cursor_for_pinch(now, actions)
            self._pinch_cand = previous_left_candidate + 1
            if self._pinch_cand < self.PINCH_CONFIRM_FRAMES:
                self.pose = "aim_lock"
                return actions
            self._pinch_cand = 0
            self._pinching = True
            self._pinch_at = self._pinch_cand_at
            self._pinch_min = h["index_pinch"]
            self._dragging = False
            self.pose = "pinch"
            return actions

        # 9. Pointing mode (classic index extended OR relaxed pinch-ready hand)
        if pointing_hand:
            # Pinch cursor-freeze + rewind: hold steady at the pre-pinch target while fingers close (left / right / middle)
            if closing_left or closing_right or closing_middle:
                self._inertia_until = 0.0
                self._prev_rel = None
                self._prev_rel_t = None
                self._rel_rem_x = 0.0
                self._rel_rem_y = 0.0
                self.pose = "aim_lock"
                if self._frozen_pos is None:
                    if (
                        (now - self._last_click_at) <= self.DOUBLE_CLICK_WINDOW
                        and self._last_click_aim is not None
                        and _dist2d(h["aim"], self._last_click_aim) <= self.DOUBLE_CLICK_RADIUS
                        and self._last_click_abs is not None
                    ):
                        self._frozen_pos = self._last_click_abs
                    else:
                        self._rewind_cursor_for_pinch(now, actions)
                return actions
            # Suppress finger-opening recoil for 90ms right after releasing a click unless deliberately sweeping away
            if (
                now < self._post_click_until
                and self._post_click_aim is not None
                and _dist2d(h["aim"], self._post_click_aim) <= 0.022
            ):
                self.pose = "point"
                return actions
            # During the brief double-click window, hold cursor magnetically on click #1 unless user deliberately moves away
            if (
                (now - self._last_click_at) <= self.DOUBLE_CLICK_WINDOW
                and self._last_click_aim is not None
                and _dist2d(h["aim"], self._last_click_aim) <= 0.018
            ):
                self.pose = "point"
                return actions
            if self.pose in ("pause", "palm_swipe", "yield") or (self.pose == "idle" and self._last_sent_abs is not None):
                # Ratchet / Soft Re-Anchor: shift floating pad so resuming from open-palm pause or keyboard yield
                # keeps the cursor right where it was on screen (zero sudden teleport!)
                if self.cursor_mode == "absolute" and self._last_sent_abs is not None:
                    tx, ty = self._last_sent_abs
                    cx_m = (1.0 - h["aim"][0]) if self.mirror else h["aim"][0]
                    cy_m = h["aim"][1]
                    _, _, box_w, box_h = active_box_bounds(
                        margin_x=self.margin_x,
                        margin_top=self.margin_top,
                        margin_bottom=self.margin_bottom,
                        center_x=self.center_x,
                        center_y=self.center_y,
                        sensitivity=self.effective_sensitivity,
                    )
                    self.center_x = max(0.14, min(0.86, cx_m + (0.5 - tx) * box_w))
                    self.center_y = max(0.14, min(0.88, cy_m + (0.5 - ty) * box_h))
                self._fx.reset()
                self._fy.reset()
                self._prev_rel = None
                self._prev_rel_t = None
                self._rel_rem_x = 0.0
                self._rel_rem_y = 0.0
            elif self.pose == "idle" and self.cursor_mode == "absolute" and self.effective_sensitivity >= 1.5:
                # First hand appearance at high sensitivity: softly meet the user's comfortable resting desk hand
                cx_m = (1.0 - h["aim"][0]) if self.mirror else h["aim"][0]
                cy_m = h["aim"][1]
                self.center_x = max(0.14, min(0.86, self.center_x * 0.45 + cx_m * 0.55))
                self.center_y = max(0.14, min(0.88, self.center_y * 0.45 + cy_m * 0.55))
            self._frozen_pos = None
            self.pose = "point"
            self._tick_inertia(now, actions)
            self._emit_move(h["aim"], now, actions, use_deadzone=True)
            return actions

        self._prev_rel = None
        self._prev_rel_t = None
        self._tick_inertia(now, actions)
        self.pose = "ready"
        return actions

    def _emit_move(self, aim: tuple[float, float], now: float, actions: list[tuple], *, use_deadzone: bool = True):
        eff_sens = self.effective_sensitivity
        # Adapt One-Euro cutoff & beta to sensitivity + low-light so high gain never amplifies dim-webcam grain
        light_mul = 0.78 if self.low_light else 1.0
        self._fx.min_cutoff = max(0.35, self._base_min_cutoff * light_mul)
        self._fy.min_cutoff = max(0.35, self._base_min_cutoff * light_mul)
        eff_beta = self._base_beta / max(1.0, eff_sens * 0.80)
        self._fx.beta = eff_beta
        self._fy.beta = eff_beta

        if self.cursor_mode == "absolute":
            if use_deadzone:
                # Floating ergonomic pad: smoothly follow any push past the active box rim (buf = 0.015)
                # so the user's elbow can rest comfortably on the desk while small wrist tilts reach every corner.
                cx_m = (1.0 - aim[0]) if self.mirror else aim[0]
                cy_m = aim[1]
                x0, y0, box_w, box_h = active_box_bounds(
                    margin_x=self.margin_x,
                    margin_top=self.margin_top,
                    margin_bottom=self.margin_bottom,
                    center_x=self.center_x,
                    center_y=self.center_y,
                    sensitivity=eff_sens,
                )
                buf = 0.015
                if cx_m < x0 - buf:
                    self.center_x = max(0.14, self.center_x - (x0 - buf - cx_m) * 0.55)
                elif cx_m > x0 + box_w + buf:
                    self.center_x = min(0.86, self.center_x + (cx_m - (x0 + box_w + buf)) * 0.55)
                if cy_m < y0 - buf:
                    self.center_y = max(0.14, self.center_y - (y0 - buf - cy_m) * 0.55)
                elif cy_m > y0 + box_h + buf:
                    self.center_y = min(0.88, self.center_y + (cy_m - (y0 + box_h + buf)) * 0.55)
            nx, ny = map_active_box(
                aim[0], aim[1],
                mirror=self.mirror,
                margin_x=self.margin_x,
                margin_top=self.margin_top,
                margin_bottom=self.margin_bottom,
                center_x=self.center_x,
                center_y=self.center_y,
                sensitivity=eff_sens,
            )
            fx = max(0.0, min(1.0, self._fx.filter(nx, now)))
            fy = max(0.0, min(1.0, self._fy.filter(ny, now)))
            prev_hist = self._aim_history[-1] if self._aim_history else None
            speed = 0.0
            if prev_hist is not None:
                dt_h = max(1e-3, now - prev_hist[0])
                speed = math.hypot(fx - prev_hist[1], fy - prev_hist[2]) / dt_h
            if use_deadzone and self._last_sent_abs is not None and eff_sens > 1.25 and speed < 0.24:
                # Saccadic hover precision: smooth fine-aiming on small buttons at high sensitivity, 1.0x on sweeps
                fine = 0.48 + 0.52 * (speed / 0.24)
                fx = self._last_sent_abs[0] + (fx - self._last_sent_abs[0]) * fine
                fy = self._last_sent_abs[1] + (fy - self._last_sent_abs[1]) * fine
            self._aim_history.append((now, fx, fy))
            if use_deadzone and self._last_sent_abs is not None:
                # Velocity-gated deadzone: full tremor suppression when hovering still, zero stair-stepping during sweeps
                dz = self.DEADZONE_ABS * max(0.0, 1.0 - speed / 0.10)
                if math.hypot(fx - self._last_sent_abs[0], fy - self._last_sent_abs[1]) < dz:
                    return
            self._last_sent_abs = (fx, fy)
            actions.append(("move_abs", fx, fy))
        else:
            cx = (1.0 - aim[0]) if self.mirror else aim[0]
            cy = aim[1]
            fx = self._fx.filter(cx, now)
            fy = self._fy.filter(cy, now)
            if self._prev_rel is not None:
                dt_r = max(1e-3, min(0.2, now - (self._prev_rel_t or (now - 0.033))))
                raw_dx = fx - self._prev_rel[0]
                raw_dy = fy - self._prev_rel[1]
                speed = math.hypot(raw_dx, raw_dy) / dt_r
                # Responsive pointer ballistics: 0.70x fine precision at low speed -> up to 2.75x on fast sweeps
                ballistic = 0.70 + 2.05 * min(1.0, speed / 0.45)
                self._rel_rem_x += raw_dx * 1950.0 * ballistic * eff_sens
                self._rel_rem_y += raw_dy * 1260.0 * ballistic * eff_sens
                ix = int(self._rel_rem_x)
                iy = int(self._rel_rem_y)
                if ix != 0 or iy != 0:
                    self._rel_rem_x -= ix
                    self._rel_rem_y -= iy
                    actions.append(("move_rel", ix, iy))
            self._prev_rel = (fx, fy)
            self._prev_rel_t = now


# ───────────────────────────── 3. SUBTLE TACTILE AUDIO TICK ─────────────────────────────
# Played in an isolated short-lived pw-play / paplay subprocess using tiny cached WAV files —
# NEVER touching pygame.mixer from the gesture thread (avoids SDL_mixer C-level race/segfault
# with tts.py's idle pygame.mixer.quit() scheduler!).

_tick_wavs: dict[str, Path] = {}
_tick_procs: list[subprocess.Popen] = []
_tick_lock = threading.Lock()
_tick_player: str | None = None
_tick_player_checked = False


def _make_tick_pcm(freq: float, ms: int = 18, vol: float = 0.14) -> bytes:
    rate = 22050
    n = int(rate * ms / 1000)
    frames = []
    for i in range(n):
        env = math.sin(math.pi * i / max(1, n - 1)) ** 1.5
        val = int(32767 * vol * env * math.sin(2.0 * math.pi * freq * i / rate))
        frames.append(struct.pack("<h", max(-32767, min(32767, val))))
    return b"".join(frames)


def _pcm_to_wav(pcm: bytes, rate: int = 22050) -> bytes:
    channels, bits = 1, 16
    byte_rate = rate * channels * bits // 8
    block_align = channels * bits // 8
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(pcm), b"WAVE",
        b"fmt ", 16, 1, channels, rate, byte_rate, block_align, bits,
        b"data", len(pcm),
    )
    return header + pcm


def _tick_wav_path(kind: str) -> Path:
    cached = _tick_wavs.get(kind)
    if cached is not None and cached.exists():
        return cached
    spec = {
        "click": (1150.0, 16, 0.13),
        "double": (1360.0, 22, 0.14),
        "right": (820.0, 22, 0.13),
        "action": (1480.0, 32, 0.14),
    }.get(kind, (1050.0, 16, 0.12))
    uid = os.getuid() if hasattr(os, "getuid") else 0
    tick_dir = Path(tempfile.gettempdir()) / f"digidaw_ticks_{uid}"
    tick_dir.mkdir(parents=True, exist_ok=True)
    safe_kind = "".join(c for c in kind if c.isalnum() or c in "_-") or "tick"
    wav_path = tick_dir / f"{safe_kind}.wav"
    if not wav_path.exists():
        wav_path.write_bytes(_pcm_to_wav(_make_tick_pcm(*spec)))
    _tick_wavs[kind] = wav_path
    return wav_path


def _find_tick_player() -> str | None:
    global _tick_player, _tick_player_checked
    if not _tick_player_checked:
        _tick_player = shutil.which("pw-play") or shutil.which("paplay")
        _tick_player_checked = True
    return _tick_player


def _reap_tick_proc(proc: subprocess.Popen):
    try:
        proc.wait(timeout=5.0)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except Exception:
            pass
    finally:
        with _tick_lock:
            if proc in _tick_procs:
                _tick_procs.remove(proc)


def _play_tick(kind: str):
    """Play an ultra-short, subtle tactile audio click without blocking, disturbing speech, or touching pygame.mixer."""
    if not getattr(config, "GESTURE_FEEDBACK_SOUND", True):
        return
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    try:
        import tts
        if tts.is_speaking():
            return
        player = _find_tick_player()
        if not player:
            return
        with _tick_lock:
            _tick_procs[:] = [p for p in _tick_procs if p.poll() is None]
            if len(_tick_procs) >= 2:
                return
            wav_path = _tick_wav_path(kind)
            proc = subprocess.Popen(
                [player, str(wav_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _tick_procs.append(proc)
        threading.Thread(target=_reap_tick_proc, args=(proc,), daemon=True, name="tick-reap").start()
    except Exception:
        pass


# ───────────────────────────── 4. VIRTUAL POINTER (UINPUT) ─────────────────────────────

class VirtualPointer:
    """Lag-free Linux/Hyprland virtual pointer over evdev UInput (zero per-frame subprocess calls)."""

    CLICK_HOLD_SEC = 0.028  # >1.6 frames at 60Hz so Wayland/Electron/browser apps never drop a tap-click

    def __init__(self):
        self._abs = None
        self._rel = None
        self._active_dev = "rel"
        self._left_held = False
        self._left_held_dev = None
        self._lock = threading.Lock()

    def _btn_device(self):
        """Emit button events on the same UInput device currently driving cursor motion (prevents relative-mode click drops on Wayland)."""
        return self._abs if self._active_dev == "abs" else self._rel

    def _ensure(self):
        if self._abs is not None and self._rel is not None:
            return
        from evdev import AbsInfo, UInput, ecodes as e
        self._abs = UInput(
            {
                e.EV_ABS: [
                    (e.ABS_X, AbsInfo(value=ABS_MAX // 2, min=0, max=ABS_MAX, fuzz=0, flat=0, resolution=0)),
                    (e.ABS_Y, AbsInfo(value=ABS_MAX // 2, min=0, max=ABS_MAX, fuzz=0, flat=0, resolution=0)),
                ],
                e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
            },
            name="digidaw-agent-gesture-abs",
        )
        self._rel = UInput(
            {
                e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL],
                e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE, e.KEY_LEFTCTRL],
            },
            name="digidaw-agent-gesture-rel",
        )
        time.sleep(0.25)

    def apply(self, action: tuple):
        from evdev import ecodes as e
        with self._lock:
            self._ensure()
            kind = action[0]
            if kind == "move_abs":
                self._active_dev = "abs"
                ax = max(0, min(ABS_MAX, int(round(action[1] * ABS_MAX))))
                ay = max(0, min(ABS_MAX, int(round(action[2] * ABS_MAX))))
                self._abs.write(e.EV_ABS, e.ABS_X, ax)
                self._abs.write(e.EV_ABS, e.ABS_Y, ay)
                self._abs.syn()
            elif kind == "move_rel":
                self._active_dev = "rel"
                dx, dy = int(action[1]), int(action[2])
                if dx:
                    self._rel.write(e.EV_REL, e.REL_X, dx)
                if dy:
                    self._rel.write(e.EV_REL, e.REL_Y, dy)
                self._rel.syn()
            elif kind == "left_click":
                dev = self._btn_device()
                dev.write(e.EV_KEY, e.BTN_LEFT, 1)
                dev.syn()
                time.sleep(self.CLICK_HOLD_SEC)
                dev.write(e.EV_KEY, e.BTN_LEFT, 0)
                dev.syn()
                if len(action) < 2 or action[1] != "silent":
                    _play_tick("click")
            elif kind == "left_down":
                if not self._left_held:
                    dev = self._btn_device()
                    dev.write(e.EV_KEY, e.BTN_LEFT, 1)
                    dev.syn()
                    self._left_held = True
                    self._left_held_dev = dev
                    _play_tick("click")
            elif kind == "left_up":
                if self._left_held:
                    dev = self._left_held_dev or self._btn_device()
                    dev.write(e.EV_KEY, e.BTN_LEFT, 0)
                    dev.syn()
                    self._left_held = False
                    self._left_held_dev = None
            elif kind == "right_click":
                dev = self._btn_device()
                dev.write(e.EV_KEY, e.BTN_RIGHT, 1)
                dev.syn()
                time.sleep(self.CLICK_HOLD_SEC)
                dev.write(e.EV_KEY, e.BTN_RIGHT, 0)
                dev.syn()
                _play_tick("right")
            elif kind == "middle_click":
                dev = self._btn_device()
                dev.write(e.EV_KEY, e.BTN_MIDDLE, 1)
                dev.syn()
                time.sleep(self.CLICK_HOLD_SEC)
                dev.write(e.EV_KEY, e.BTN_MIDDLE, 0)
                dev.syn()
                _play_tick("right")
            elif kind == "scroll":
                notches = int(action[1])
                step = 1 if notches > 0 else -1
                for _ in range(min(abs(notches), 6)):
                    self._rel.write(e.EV_REL, e.REL_WHEEL, step)
                    self._rel.syn()
            elif kind == "scroll_h":
                notches = int(action[1])
                step = 1 if notches > 0 else -1
                for _ in range(min(abs(notches), 6)):
                    self._rel.write(e.EV_REL, e.REL_HWHEEL, step)
                    self._rel.syn()
            elif kind == "zoom_delta":
                step = 1 if int(action[1]) > 0 else -1
                self._rel.write(e.EV_KEY, e.KEY_LEFTCTRL, 1)
                self._rel.syn()
                try:
                    time.sleep(0.010)
                    self._rel.write(e.EV_REL, e.REL_WHEEL, step)
                    self._rel.syn()
                    time.sleep(0.010)
                finally:
                    self._rel.write(e.EV_KEY, e.KEY_LEFTCTRL, 0)
                    self._rel.syn()
                _play_tick("action")

    def close(self):
        with self._lock:
            if self._left_held:
                dev = self._left_held_dev or self._abs or self._rel
                if dev is not None:
                    try:
                        from evdev import ecodes as e
                        dev.write(e.EV_KEY, e.BTN_LEFT, 0)
                        dev.syn()
                    except Exception:
                        pass
                self._left_held = False
                self._left_held_dev = None
            for dev in (self._abs, self._rel):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            self._abs = None
            self._rel = None


# ───────────────────────────── 4b. MAGNETIC TARGET SNAP (AT-SPI2) & AUTO-YIELD ─────────────────────────────

class _MagneticSnapper:
    """Non-blocking AT-SPI2 clickable-target cache for gentle magnetic cursor snap on small UI controls.
    Never blocks the 30 FPS camera loop: refreshes active-window clickable centers on a background thread."""

    REFRESH_INTERVAL = 1.0
    MAX_TARGET_AGE = 2.0

    def __init__(self, radius_px: float = MAGNETIC_RADIUS_PX):
        self.radius_px = float(radius_px)
        self._lock = threading.Lock()
        self._targets: list[tuple[float, float]] = []
        self._monitor: tuple[float, float, float, float] = (0.0, 0.0, 1920.0, 1080.0)
        self._last_refresh = -math.inf
        self._targets_at = -math.inf
        self._refreshing = False

    def set_targets(
        self,
        points: list[tuple[float, float]],
        monitor: tuple[float, float, float, float] = (0.0, 0.0, 1920.0, 1080.0),
    ):
        """Directly inject logical screen target centers and monitor `(x, y, w, h)` (also used in tests)."""
        with self._lock:
            self._targets = [(float(p[0]), float(p[1])) for p in points]
            self._monitor = tuple(float(v) for v in monitor)
            self._last_refresh = self._targets_at = time.monotonic()

    def refresh_async(self):
        if not getattr(config, "GESTURE_MAGNETIC_SNAP", True):
            return
        if os.environ.get("SDL_AUDIODRIVER") == "dummy":
            return
        now = time.monotonic()
        with self._lock:
            if self._refreshing or (now - self._last_refresh) < self.REFRESH_INTERVAL:
                return
            self._refreshing = True
            self._last_refresh = now
        threading.Thread(target=self._refresh_worker, daemon=True, name="gesture-snap").start()

    def _refresh_worker(self):
        updated = False
        try:
            import atspi_bridge
            import linux_desktop as ld
            raw_win = ld._hypr_json("activewindow") if hasattr(ld, "_hypr_json") else None
            if not isinstance(raw_win, dict) or not raw_win.get("address"):
                return
            title = str(raw_win.get("title") or "")
            if "digidaw" in title.lower():
                return
            win_class = str(raw_win.get("class") or "")
            try:
                pid = int(raw_win.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
            at, size = raw_win.get("at"), raw_win.get("size")
            win_rect = None
            if isinstance(at, (list, tuple)) and isinstance(size, (list, tuple)) and len(at) == 2 and len(size) == 2:
                win_rect = (float(at[0]), float(at[1]), float(size[0]), float(size[1]))

            mon = next((m for m in (ld._hypr_json("monitors") or []) if isinstance(m, dict) and m.get("focused")), None)
            if mon:
                scale = float(mon.get("scale") or 1.0)
                mx, my = float(mon.get("x") or 0.0), float(mon.get("y") or 0.0)
                mw = max(320.0, float(mon.get("width") or 1920.0) / scale)
                mh = max(240.0, float(mon.get("height") or 1080.0) / scale)
                mon_dict = {"x": mx, "y": my, "w": mw, "h": mh, "scale": scale}
            else:
                mx, my, mw, mh = 0.0, 0.0, 1920.0, 1080.0
                mon_dict = None

            nodes = atspi_bridge.fetch_nodes(win_pid=pid, win_class=win_class, win_title=title)
            pts: list[tuple[float, float]] = []
            for n in nodes:
                role = str(n.get("role") or "").lower()
                if role and role not in atspi_bridge.INTERACTIVE_ROLES:
                    continue
                nw, nh = float(n.get("w") or 0.0), float(n.get("h") or 0.0)
                # Ignore huge container boxes; magnetic snap is for actual buttons/links/tabs/icons
                if nw < 8 or nh < 8 or nw > mw * 0.45 or nh > mh * 0.25:
                    continue
                pt = atspi_bridge._resolve_layout_point(n, win_rect=win_rect, monitor=mon_dict)
                if pt is not None:
                    pts.append((float(pt[0]), float(pt[1])))
            with self._lock:
                self._targets = pts
                self._monitor = (mx, my, mw, mh)
                self._targets_at = self._last_refresh
                updated = True
        except Exception:
            pass
        finally:
            with self._lock:
                if not updated:
                    self._targets = []
                self._refreshing = False

    def snap_norm(self, fx: float, fy: float) -> tuple[float, float, bool]:
        """Return `(snapped_fx, snapped_fy, did_snap)` if an interactive UI target lies within `radius_px`."""
        if not getattr(config, "GESTURE_MAGNETIC_SNAP", True):
            return fx, fy, False
        with self._lock:
            if time.monotonic() - self._targets_at > self.MAX_TARGET_AGE:
                return fx, fy, False
            targets = self._targets
            mx, my, mw, mh = self._monitor
        if not targets or mw <= 1.0 or mh <= 1.0:
            return fx, fy, False
        px = mx + fx * mw
        py = my + fy * mh
        best = None
        best_d = self.radius_px
        for tx, ty in targets:
            d = math.hypot(tx - px, ty - py)
            if d <= best_d:
                best_d = d
                best = (tx, ty)
        if best is None:
            return fx, fy, False
        sx = max(0.0, min(1.0, (best[0] - mx) / mw))
        sy = max(0.0, min(1.0, (best[1] - my) / mh))
        return sx, sy, True


def _should_auto_yield(presence_mod=None, *, started_at: float = 0.0) -> bool:
    """Return True when real physical mouse/keyboard input occurred within AUTO_YIELD_SECONDS (after gesture started)."""
    if not getattr(config, "GESTURE_AUTO_YIELD", True):
        return False
    try:
        p = presence_mod
        if p is None:
            import presence as p
        idle_s = float(p.hands_off_for())
        if idle_s >= AUTO_YIELD_SECONDS:
            return False
        if started_at > 0.0 and (time.time() - idle_s) < started_at + 0.35:
            return False
        return True
    except Exception:
        return False


def _flip_handedness(label: str) -> str:
    """Convert MediaPipe's mirrored-selfie handedness label on raw unflipped webcam frames to true anatomical hand."""
    low = (label or "").strip().lower()
    if low.startswith("l"):
        return "Right"
    if low.startswith("r"):
        return "Left"
    return label


# ───────────────────────────── 5. ENGINE & RUNTIME CONTROLLER ─────────────────────────────

_lock = threading.RLock()
_stop_ev = threading.Event()
_gen = 0
_thread: threading.Thread | None = None
_announce = None
_state = {
    "active": False,
    "pose": "off",
    "mode": "absolute",
    "profile": "desktop",
    "profile_override": "auto",
    "sensitivity": int(getattr(config, "GESTURE_SENSITIVITY", 16) or 16),
    "hand": "",
    "yield_reason": "",
    "fps": 0.0,
    "hand_seen": False,
    "low_light": False,
    "last_action": "",
    "error": "",
    "started_at": 0.0,
}
_preview_lock = threading.Lock()
_preview_render_lock = threading.Lock()
_preview = {"frame": None, "jpeg": None, "requested_at": -math.inf}
_sm: GestureStateMachine | None = None
_saved_center = [0.50, 0.45]
_cal2_tl: tuple[float, float] | None = None
_profile_cache = {"at": 0.0, "profile": "desktop", "win_class": "", "win_title": "", "address": "", "fullscreen": 0}
_osd_lock = threading.Lock()
_osd_until = 0.0


def detect_app_profile(win_class: str, win_title: str) -> str:
    """Classify the active window into a gesture profile ('presentation', 'media', 'browser', 'desktop')."""
    wc = (win_class or "").strip()
    wt = (win_title or "").strip()
    if _PRESENTATION_CLASS_RE.search(wc) or _PRESENTATION_TITLE_RE.search(wt):
        return "presentation"
    if _MEDIA_CLASS_RE.search(wc) or _MEDIA_TITLE_RE.search(wt):
        return "media"
    if _BROWSER_CLASS_RE.search(wc):
        return "browser"
    return "desktop"


def _active_app_context(max_age: float = 0.8) -> tuple[str, dict]:
    """Return `(resolved_profile, win_meta)` using manual override or cached Hyprland active window."""
    with _lock:
        override = str(_state.get("profile_override") or "auto")
    now = time.time()
    if now - _profile_cache["at"] >= max_age:
        wc = wt = addr = ""
        fs = 0
        try:
            import linux_desktop as ld
            raw = ld._hypr_json("activewindow") if hasattr(ld, "_hypr_json") else None
            if isinstance(raw, dict):
                wc = str(raw.get("class") or "")
                wt = str(raw.get("title") or "")
                addr = str(raw.get("address") or "")
                raw_fs = raw.get("fullscreen", 0)
                fs = 2 if raw_fs is True else (int(raw_fs) if isinstance(raw_fs, int) else 0)
        except Exception:
            pass
        detected = detect_app_profile(wc, wt)
        _profile_cache.update(at=now, profile=detected, win_class=wc, win_title=wt, address=addr, fullscreen=fs)
    resolved = _profile_cache["profile"] if override == "auto" else override
    with _lock:
        _state["profile"] = resolved
    return resolved, dict(_profile_cache)


def _should_pause_fullscreen(win_meta: dict | None = None) -> bool:
    """True when a true-fullscreen (Hyprland fullscreen == 2) desktop game/app is focused and no manual
    presentation/media/browser gesture profile is active."""
    if not getattr(config, "GESTURE_PAUSE_FULLSCREEN", True):
        return False
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return False
    with _lock:
        override = str(_state.get("profile_override") or "auto")
    if override != "auto":
        return False
    meta = win_meta if isinstance(win_meta, dict) else _active_app_context(max_age=0.9)[1]
    if int(meta.get("fullscreen") or 0) < 2:
        return False
    if meta.get("profile") in ("presentation", "media", "browser"):
        return False
    wc = str(meta.get("win_class") or "").lower()
    wt = str(meta.get("win_title") or "").lower()
    if "digidaw" in wc or "digidaw" in wt:
        return False
    return True


def _notify_osd(label: str, *, kind: str = "", ms: int = 900):
    """Display a lightweight, zero-daemon native Hyprland OSD toast for gesture actions."""
    if not label or not getattr(config, "GESTURE_OSD", True):
        return
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    global _osd_until
    try:
        import linux_desktop as ld
        if not ld.hyprland():
            return
        color = {
            "palm_swipe": "rgb(50ebff)",
            "workspace_delta": "rgb(50ebff)",
            "vertical_swipe": "rgb(38bdf8)",
            "media_toggle": "rgb(a78bfa)",
            "volume_delta": "rgb(c084fc)",
            "voice_trigger": "rgb(34d399)",
            "error": "rgb(f87171)",
        }.get(kind, "rgb(50ebff)")
        msg = f"fontsize:14  Gestur · {label}"
        now = time.monotonic()
        with _osd_lock:
            replace = now < _osd_until
            _osd_until = now + (ms / 1000.0)
        if replace:
            ld.run(["hyprctl", "dismissnotify", "1"])
        ld.run(["hyprctl", "notify", "-1", str(int(ms)), color, msg])
    except Exception:
        pass


def set_announce(fn):
    global _announce
    _announce = fn


def _say(text: str, level: str = "info"):
    print(f"[gestur] {text}")
    if _announce:
        try:
            _announce(text, level, push=False)
        except Exception:
            pass


def _emit_state():
    events.emit("gesture", **status())


def status() -> dict:
    with _lock:
        reason = _state["yield_reason"]
        return dict(_state, yielded=bool(reason), yield_label=YIELD_LABELS.get(reason, ""),
                    depth_gain=round(_sm._depth_gain, 2) if _sm and _state["hand_seen"] else 1.0,
                    calibration_pending=_cal2_tl is not None)


def is_active() -> bool:
    with _lock:
        return bool(_state["active"] and _thread and _thread.is_alive() and not _stop_ev.is_set())


def dependencies_ok() -> tuple[bool, str]:
    try:
        import cv2  # noqa: F401
        import mediapipe  # noqa: F401
    except ImportError as e:
        return False, f"modul visi belum terpasang ({e.name})"
    return True, "siap"


def ensure_model() -> Path:
    if MODEL_PATH.is_file() and MODEL_PATH.stat().st_size > 1_000_000:
        return MODEL_PATH
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MODEL_PATH.with_suffix(f".{os.getpid()}.{int(time.time() * 1000)}.part")
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=30) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        os.replace(tmp, MODEL_PATH)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return MODEL_PATH


def _clear_preview():
    with _preview_lock:
        _preview.update(frame=None, jpeg=None, requested_at=-math.inf)


def _publish_preview(frame, pts, sm, low_light, second_pts):
    """Keep only the latest frame while a viewer is polling. Camera reads own their buffers."""
    with _preview_lock:
        _preview["jpeg"] = None
        if time.monotonic() - _preview["requested_at"] > PREVIEW_TTL_SECONDS:
            _preview["frame"] = None
            return
        # The renderer only reads scalar and tuple attributes of the state machine.
        _preview["frame"] = (frame, pts, copy.copy(sm), low_light, second_pts)


def get_preview_jpeg() -> bytes:
    """Encode on the HUD request thread, at most once per frame across all viewers."""
    with _preview_render_lock:
        with _preview_lock:
            now = time.monotonic()
            if now - _preview["requested_at"] > PREVIEW_TTL_SECONDS:
                _preview["frame"] = None
                _preview["jpeg"] = None
            _preview["requested_at"] = now
            snapshot = _preview["frame"]
            if snapshot is None:
                return b""
            if _preview["jpeg"] is not None:
                return _preview["jpeg"]
        jpg = _render_preview(*snapshot)
        with _preview_lock:
            if _preview["frame"] is snapshot:
                _preview["jpeg"] = jpg
            return jpg if _preview["frame"] is not None else b""


def _render_preview(
    frame,
    pts: list[tuple[float, ...]] | None,
    sm: GestureStateMachine,
    low_light: bool = False,
    second_pts: list[tuple[float, ...]] | None = None,
) -> bytes:
    import cv2
    vis = cv2.flip(frame, 1) if sm.mirror else frame.copy()
    h, w = vis.shape[:2]
    # Active box matching calibrated center, sensitivity & depth compensation
    x0, y0, box_w, box_h = active_box_bounds(
        margin_x=sm.margin_x,
        margin_top=sm.margin_top,
        margin_bottom=sm.margin_bottom,
        center_x=sm.center_x,
        center_y=sm.center_y,
        sensitivity=sm.effective_sensitivity,
    )
    x1, y1 = int(x0 * w), int(y0 * h)
    x2, y2 = int((x0 + box_w) * w), int((y0 + box_h) * h)
    box_col = {
        "pause": (130, 130, 140),
        "yield": (120, 145, 165),
        "pinch": (70, 240, 140),
        "click": (70, 240, 140),
        "double_click": (60, 255, 180),
        "middle_click": (180, 140, 255),
        "drag": (70, 185, 255),
        "aim_lock": (90, 225, 255),
        "scroll": (255, 190, 90),
        "volume": (220, 130, 255),
        "voice": (90, 245, 210),
        "zoom": (120, 255, 190),
        "palm_swipe": (245, 140, 255),
    }.get(sm.pose, (255, 215, 70))
    cv2.rectangle(vis, (x1, y1), (x2, y2), box_col, 2 if sm.pose in ("pinch", "drag", "double_click", "zoom", "voice", "palm_swipe") else 1)
    # Subtle center reticle inside active box
    bcx, bcy = (x1 + x2) // 2, (y1 + y2) // 2
    cv2.line(vis, (bcx - 6, bcy), (bcx + 6, bcy), (95, 115, 135), 1)
    cv2.line(vis, (bcx, bcy - 6), (bcx, bcy + 6), (95, 115, 135), 1)

    if second_pts:
        pix2 = [(int(((1.0 - p[0]) if sm.mirror else p[0]) * w), int(p[1] * h)) for p in second_pts]
        for a, b in HAND_CONNECTIONS:
            cv2.line(vis, pix2[a], pix2[b], (255, 195, 90), 2)
        for i, p in enumerate(pix2):
            cv2.circle(vis, p, 3 if i in (THUMB_TIP, INDEX_TIP) else 2, (255, 220, 140), -1)

    if pts:
        pix = [(int(((1.0 - p[0]) if sm.mirror else p[0]) * w), int(p[1] * h)) for p in pts]
        for a, b in HAND_CONNECTIONS:
            cv2.line(vis, pix[a], pix[b], (80, 225, 165), 2)
        for i, p in enumerate(pix):
            color = (0, 230, 255) if i in (THUMB_TIP, INDEX_TIP, MIDDLE_TIP, RING_TIP) else (240, 240, 240)
            cv2.circle(vis, p, 4 if i in (THUMB_TIP, INDEX_TIP) else 2, color, -1)
        if second_pts and sm.pose == "zoom":
            p1 = pix[MIDDLE_MCP]
            p2 = (int(((1.0 - second_pts[MIDDLE_MCP][0]) if sm.mirror else second_pts[MIDDLE_MCP][0]) * w), int(second_pts[MIDDLE_MCP][1] * h))
            cv2.line(vis, p1, p2, (120, 255, 190), 2)
        # Draw pinch connection line & proximity ring between thumb and index tip
        tx, ty = pix[THUMB_TIP]
        ix, iy = pix[INDEX_TIP]
        if sm.last_pinch_ratio < 0.55:
            mx_p, my_p = (tx + ix) // 2, (ty + iy) // 2
            p_col = (70, 240, 140) if sm.pose in ("pinch", "click", "double_click", "drag") else (80, 225, 255)
            cv2.line(vis, (tx, ty), (ix, iy), p_col, 2)
            cv2.circle(vis, (mx_p, my_p), 6 if sm.pose in ("pinch", "drag") else 4, p_col, -1 if sm.pose in ("pinch", "drag") else 1)
        # Draw stabilized knuckle aim reticle inside active box
        if sm.last_aim_raw is not None:
            ax = int(((1.0 - sm.last_aim_raw[0]) if sm.mirror else sm.last_aim_raw[0]) * w)
            ay = int(sm.last_aim_raw[1] * h)
            cv2.circle(vis, (ax, ay), 7, box_col, 2)
        # Visual pinch closeness bars (bottom-left: top = left click, bottom = right click)
        l_close = max(0.0, min(1.0, (0.75 - sm.last_pinch_ratio) / 0.47))
        r_close = max(0.0, min(1.0, (0.75 - sm.last_middle_pinch_ratio) / 0.41))
        cv2.rectangle(vis, (10, h - 24), (100, h - 17), (45, 65, 85), -1)
        cv2.rectangle(vis, (10, h - 24), (10 + int(90 * l_close), h - 17), (70, 240, 140) if l_close > 0.78 else (60, 220, 255), -1)
        cv2.rectangle(vis, (10, h - 14), (100, h - 7), (45, 55, 70), -1)
        cv2.rectangle(vis, (10, h - 14), (10 + int(90 * r_close), h - 7), (80, 200, 255) if r_close > 0.78 else (120, 165, 255), -1)

    pose_id = POSE_LABELS_ID.get(sm.pose, sm.pose.upper())
    mode_id = "TRACKPAD" if sm.cursor_mode == "relative" else "ABSOLUT"
    prof_id = PROFILE_LABELS_ID.get(str(_state.get("profile") or "desktop"), "DESKTOP")
    hand_tag = {"Right": " | KANAN", "Left": " | KIRI"}.get(sm.last_hand_label, "")
    boost_tag = " | CAHAYA" if low_light else ""
    label = f"{pose_id} | {mode_id} | {prof_id}{hand_tag}{boost_tag}"
    cv2.rectangle(vis, (6, 6), (min(w - 6, 14 + len(label) * 8), 28), (12, 20, 32), -1)
    cv2.putText(vis, label, (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (80, 235, 255), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", vis, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
    return buf.tobytes() if ok else b""


def _run_digidaw_shortcut(action: tuple):
    kind = action[0]
    try:
        # An open palm always moves one numbered workspace, regardless of the active app.
        if kind == "palm_swipe":
            import linux_desktop as ld
            right = action[1] > 0
            prev_ws = cur_ws = None
            if os.environ.get("SDL_AUDIODRIVER") != "dummy" and hasattr(ld, "_hypr_json"):
                try:
                    prev_ws = (ld._hypr_json("activeworkspace") or {}).get("id")
                except Exception:
                    prev_ws = None
            ok = ld.switch_workspace("+1" if right else "-1")
            if ok:
                _play_tick("action")
                if os.environ.get("SDL_AUDIODRIVER") != "dummy" and hasattr(ld, "_hypr_json"):
                    try:
                        cur_ws = (ld._hypr_json("activeworkspace") or {}).get("id")
                    except Exception:
                        cur_ws = None
            arrow_label = (
                f"Workspace {prev_ws} → {cur_ws}"
                if (ok and isinstance(prev_ws, int) and isinstance(cur_ws, int) and prev_ws != cur_ws)
                else (f"Workspace {cur_ws}" if (ok and isinstance(cur_ws, int)) else ("Workspace kanan" if right else "Workspace kiri"))
            )
            final_label = arrow_label if ok else "Gagal pindah workspace"
            with _lock:
                _state["last_action"] = final_label
            _emit_state()
            _notify_osd(final_label, kind="palm_swipe" if ok else "error")
            return
        profile, win_meta = _active_app_context(max_age=0.6)
        addr = win_meta.get("address") or None
        if kind == "media_toggle":
            if profile == "presentation":
                import linux_desktop as ld
                key = "f5" if re.search(r"impress|soffice|libreoffice", win_meta.get("win_class") or "", re.I) else "f"
                ld.send_keys([key], addr)
                _play_tick("action")
                label = "Layar Penuh Slide"
            else:
                import media
                media.media_control("toggle")
                _play_tick("action")
                label = "Play/Pause"
            with _lock:
                _state["last_action"] = label
            _emit_state()
            _notify_osd(label, kind="media_toggle")
        elif kind == "workspace_delta":
            import linux_desktop as ld
            delta = int(action[1])
            if profile == "presentation":
                ld.send_keys(["right" if delta > 0 else "left"], addr)
                label = "Slide Berikutnya" if delta > 0 else "Slide Sebelumnya"
            elif profile == "media":
                if re.search(r"spotify", f"{win_meta.get('win_class','')} {win_meta.get('win_title','')}", re.I):
                    import media
                    media.media_control("next" if delta > 0 else "previous")
                    label = "Lagu Berikutnya" if delta > 0 else "Lagu Sebelumnya"
                else:
                    ld.send_keys(["right" if delta > 0 else "left"], addr)
                    label = "Maju Video" if delta > 0 else "Mundur Video"
            elif profile == "browser":
                ld.send_keys(["ctrl", "tab"] if delta > 0 else ["ctrl", "shift", "tab"], addr)
                label = "Tab Berikutnya" if delta > 0 else "Tab Sebelumnya"
            else:
                ld.dispatch("workspace", "e+1" if delta > 0 else "e-1")
                label = "WS berikutnya" if delta > 0 else "WS sebelumnya"
            _play_tick("action")
            with _lock:
                _state["last_action"] = label
            _emit_state()
            _notify_osd(label, kind="workspace_delta")
        elif kind == "vertical_swipe":
            import linux_desktop as ld
            delta = int(action[1])
            if delta > 0:
                if profile == "presentation":
                    key = "f5" if re.search(r"impress|soffice|libreoffice", win_meta.get("win_class") or "", re.I) else "f"
                    ld.send_keys([key], addr)
                    label = "Layar Penuh Slide"
                elif profile == "media":
                    ld.send_keys(["f"], addr)
                    label = "Layar Penuh Video"
                else:
                    if addr:
                        ld.maximize(addr)
                    else:
                        ld.dispatch("fullscreen", "1")
                    label = "Maksimalkan"
            else:
                if profile == "browser":
                    ld.send_keys(["alt", "left"], addr)
                    label = "Halaman Sebelumnya"
                elif profile in ("presentation", "media"):
                    ld.send_keys(["escape"], addr)
                    label = "Keluar Layar Penuh"
                else:
                    if addr:
                        ld.minimize(addr)
                    else:
                        ld.dispatch("movetoworkspacesilent", "special:minimized")
                    label = "Minimalkan"
            _play_tick("action")
            with _lock:
                _state["last_action"] = label
            _emit_state()
            _notify_osd(label, kind="vertical_swipe")
        elif kind == "voice_trigger":
            import core
            active = core.get_active()
            if active is not None and hasattr(active, "push_to_talk"):
                active.push_to_talk("gestur")
            _play_tick("action")
            with _lock:
                _state["last_action"] = "Panggil Suara"
            _emit_state()
            _notify_osd("Panggil Suara", kind="voice_trigger")
        elif kind == "volume_delta":
            import linux_desktop as ld
            delta = int(action[1])
            vol_info = ld.get_volume()
            cur = vol_info[0] if isinstance(vol_info, tuple) else vol_info
            if cur is not None:
                nxt = max(0, min(100, int(cur) + delta))
                ld.set_volume(nxt)
                vol_label = f"Volume {nxt}%"
                with _lock:
                    _state["last_action"] = vol_label
                _emit_state()
                _notify_osd(vol_label, kind="volume_delta", ms=750)
    except Exception as e:
        diag.warn_once("gesture.shortcut", "pintasan gestur gagal", e)


def _open_camera(cv2, camera_index: int):
    cap = cv2.VideoCapture(camera_index, cv2.CAP_V4L2)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        cap.release()
        return None
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 360)
    cap.set(cv2.CAP_PROP_FPS, 30)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def _build_sm() -> GestureStateMachine:
    smooth_level = int(getattr(config, "GESTURE_SMOOTHING", 4) or 4)
    min_cutoff = max(0.60, 2.75 - smooth_level * 0.21)
    sens = float(getattr(config, "GESTURE_SENSITIVITY", 16) or 16) / 10.0
    margin = max(0.06, min(0.32, float(getattr(config, "GESTURE_ACTIVE_MARGIN", 16) or 16) / 100.0))
    return GestureStateMachine(
        cursor_mode=str(getattr(config, "GESTURE_CURSOR_MODE", "absolute") or "absolute"),
        smoothing=min_cutoff,
        sensitivity=sens,
        margin_x=margin,
        center_x=_saved_center[0],
        center_y=_saved_center[1],
        mirror=True,
        media_shortcuts=bool(getattr(config, "GESTURE_MEDIA_SHORTCUTS", True)),
        palm_swipe=bool(getattr(config, "GESTURE_PALM_SWIPE", True)),
        voice_trigger=bool(getattr(config, "GESTURE_VOICE_TRIGGER", False)),
        depth_compensation=bool(getattr(config, "GESTURE_DEPTH_COMPENSATION", True)),
        two_hand_zoom=bool(getattr(config, "GESTURE_TWO_HAND_ZOOM", True)),
    )


def apply_live_settings():
    """Apply Control Panel setting changes immediately while gesture mode is running."""
    with _lock:
        sens_int = int(getattr(config, "GESTURE_SENSITIVITY", 16) or 16)
        mode = str(getattr(config, "GESTURE_CURSOR_MODE", "absolute") or "absolute")
        _state["sensitivity"] = sens_int
        _state["mode"] = mode
        if _sm is not None:
            smooth_level = int(getattr(config, "GESTURE_SMOOTHING", 4) or 4)
            min_cutoff = max(0.60, 2.75 - smooth_level * 0.21)
            sens = float(sens_int) / 10.0
            margin = max(0.06, min(0.32, float(getattr(config, "GESTURE_ACTIVE_MARGIN", 16) or 16) / 100.0))
            _sm.configure(
                cursor_mode=mode,
                smoothing=min_cutoff,
                sensitivity=sens,
                margin_x=margin,
                media_shortcuts=bool(getattr(config, "GESTURE_MEDIA_SHORTCUTS", True)),
                palm_swipe=bool(getattr(config, "GESTURE_PALM_SWIPE", True)),
                voice_trigger=bool(getattr(config, "GESTURE_VOICE_TRIGGER", False)),
                depth_compensation=bool(getattr(config, "GESTURE_DEPTH_COMPENSATION", True)),
                two_hand_zoom=bool(getattr(config, "GESTURE_TWO_HAND_ZOOM", True)),
            )
    _emit_state()


def _reclaim_memory() -> bool:
    """Release freed MediaPipe/OpenCV/NumPy arenas back to the OS on Linux glibc."""
    try:
        gc.collect()
    except Exception:
        pass
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim.argtypes = [ctypes.c_size_t]
        libc.malloc_trim.restype = ctypes.c_int
        return bool(libc.malloc_trim(0))
    except Exception:
        return False


def _privacy_stop_reason(presence) -> str:
    if presence._locked():
        return "layar terkunci"
    if presence.in_call():
        return "sedang ada panggilan"
    return ""


def _worker(my_gen: int = 0, stop_ev: threading.Event | None = None):
    global _sm, _cal2_tl
    stop_ev = stop_ev or _stop_ev
    os.environ.setdefault("GLOG_minloglevel", "3")
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
    os.environ.setdefault("ABSL_MIN_LOG_LEVEL", "3")
    try:
        from absl import logging as absl_log
        absl_log.set_verbosity(absl_log.ERROR)
    except Exception:
        pass
    cap = detector = pointer = presence = None
    stop_reason = ""
    try:
        import presence
        import cv2
        import mediapipe as mp
        from mediapipe.tasks import python as mp_py
        from mediapipe.tasks.python import vision as mp_vis
        import screen_agent

        pointer = VirtualPointer()
        snapper = _MagneticSnapper()
        model_file = ensure_model()
        if stop_ev.is_set() or my_gen != _gen:
            return
        stop_reason = _privacy_stop_reason(presence)
        if stop_reason or stop_ev.is_set() or my_gen != _gen:
            return
        last_guard_at = time.monotonic()
        cam_idx = int(getattr(config, "GESTURE_CAMERA_INDEX", 0) or 0)
        cap = _open_camera(cv2, cam_idx)
        if stop_ev.is_set() or my_gen != _gen:
            return
        if cap is None:
            with _lock:
                if my_gen == _gen:
                    _state.update(active=False, pose="off", error="kamera tidak tersedia atau sedang dipakai aplikasi lain")
            _emit_state()
            _say(f"Kamera tidak bisa dibuka, {T}. Mungkin sedang dipakai aplikasi lain.", "warning")
            return

        opts = mp_vis.HandLandmarkerOptions(
            base_options=mp_py.BaseOptions(model_asset_path=str(model_file)),
            num_hands=2,
            min_hand_detection_confidence=0.52,
            min_hand_presence_confidence=0.48,
            min_tracking_confidence=0.48,
            running_mode=mp_vis.RunningMode.VIDEO,
        )
        detector = mp_vis.HandLandmarker.create_from_options(opts)
        sm = _build_sm()
        with _lock:
            if stop_ev.is_set() or my_gen != _gen:
                return
            _sm = sm
            _state.update(
                active=True,
                pose="idle",
                mode=sm.cursor_mode,
                sensitivity=int(getattr(config, "GESTURE_SENSITIVITY", 16) or 16),
                hand="",
                yield_reason="",
                error="",
                last_action="",
                started_at=time.time(),
            )
        _emit_state()

        last_hand_at = time.monotonic()
        last_touch_at = -math.inf
        last_profile_at = -math.inf
        last_pose = "idle"
        last_ts_ms = 0
        fps_t = last_hand_at
        fps_n = 0
        read_fails = 0

        while not stop_ev.is_set() and my_gen == _gen:
            loop_t0 = time.monotonic()
            if loop_t0 - last_guard_at >= 1.0:
                last_guard_at = loop_t0
                stop_reason = _privacy_stop_reason(presence)
                if stop_reason or stop_ev.is_set():
                    break
                idle_mins = int(getattr(config, "GESTURE_IDLE_OFF_MINUTES", 5) or 0)
                if idle_mins > 0 and (loop_t0 - last_hand_at) >= idle_mins * 60:
                    stop_reason = f"tidak ada tangan selama {idle_mins} menit"
                    break
            if loop_t0 - last_profile_at >= 1.0:
                last_profile_at = loop_t0
                prev_prof = _state.get("profile")
                new_prof, cur_win_meta = _active_app_context(max_age=0.9)
                if new_prof != prev_prof:
                    _emit_state()
            else:
                cur_win_meta = dict(_profile_cache)

            if _should_pause_fullscreen(cur_win_meta):
                with _lock:
                    if stop_ev.is_set() or my_gen != _gen:
                        break
                    rel_acts = sm.update(None, loop_t0, yielded=True)
                    entering = _state["yield_reason"] != "fullscreen"
                    if entering:
                        _clear_preview()
                        _state.update(pose="yield", yield_reason="fullscreen", hand="", hand_seen=False,
                                      low_light=False, fps=0.0)
                for r_act in rel_acts:
                    pointer.apply(r_act)
                if entering:
                    last_pose = "yield"
                    _emit_state()
                fps_t, fps_n = loop_t0, 0
                stop_ev.wait(0.35)
                continue

            ok, frame = cap.read()
            if stop_ev.is_set() or my_gen != _gen:
                break
            frame_at = time.monotonic()
            if not ok or frame is None:
                # No frame is also tracking loss. Do not leave the button held
                # while waiting for the camera to recover or disconnect.
                if not read_fails:
                    _clear_preview()
                with _lock:
                    release_actions = sm.update(None, frame_at)
                for act in release_actions:
                    pointer.apply(act)
                read_fails += 1
                if read_fails >= 60:
                    with _lock:
                        if my_gen == _gen:
                            _state["error"] = "kamera terputus"
                    stop_reason = "kamera terputus"
                    break
                stop_ev.wait(0.05)
                continue
            read_fails = 0

            proc_frame, low_light = _enhance_low_light(cv2, frame, sm.low_light)
            rgb = cv2.cvtColor(proc_frame, cv2.COLOR_BGR2RGB)
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            ts_ms = max(last_ts_ms + 1, int(frame_at * 1000))
            last_ts_ms = ts_ms
            result = detector.detect_for_video(mp_img, ts_ms)
            if stop_ev.is_set() or my_gen != _gen:
                break

            all_hands: list[list[tuple[float, float, float]]] = []
            all_labels: list[str] = []
            if result.hand_landmarks:
                for idx, lms in enumerate(result.hand_landmarks):
                    all_hands.append([(lm.x, lm.y, lm.z) for lm in lms])
                    lbl = "Right"
                    if getattr(result, "handedness", None) and idx < len(result.handedness) and result.handedness[idx]:
                        cat = result.handedness[idx][0]
                        lbl = str(getattr(cat, "category_name", "") or getattr(cat, "display_name", "") or "Right")
                    if sm.mirror:
                        lbl = _flip_handedness(lbl)
                    all_labels.append(lbl)

            dominant = str(getattr(config, "GESTURE_DOMINANT_HAND", "auto") or "auto")
            pts, hand_lbl, second_pts, second_lbl = pick_primary_hand(all_hands, all_labels, dominant=dominant)
            if pts is not None:
                last_hand_at = frame_at
                if frame_at - last_touch_at >= 25.0:
                    last_touch_at = frame_at
                    presence.touch("gesture")

            # Relinquish control before interpreting a pinch, including a drag in progress.
            reason = ""
            if screen_agent.running():
                reason = "screen_agent"
            elif _should_auto_yield(presence, started_at=float(_state.get("started_at") or 0.0)):
                reason = "input"
            with _lock:
                if stop_ev.is_set() or my_gen != _gen:
                    break
                sm.low_light = low_light
                actions = sm.update(
                    pts,
                    frame_at,
                    handedness=hand_lbl or "Right",
                    second_pts=second_pts,
                    second_handedness=second_lbl,
                    yielded=bool(reason),
                )
                cur_pose = sm.pose
                reason_changed = _state["yield_reason"] != reason
                _state.update(yield_reason=reason, pose=cur_pose, hand=sm.last_hand_label, hand_seen=pts is not None)
                _publish_preview(proc_frame, pts, sm, low_light, second_pts)

            snap_enabled = (
                pts is not None and not reason and sm.cursor_mode == "absolute"
                and bool(getattr(config, "GESTURE_MAGNETIC_SNAP", True))
            )
            if snap_enabled:
                snapper.refresh_async()
            snap_ready = snap_enabled and cur_pose in (
                "aim_lock", "pinch", "click", "double_click", "right_click", "middle_click"
            )
            snapped_this_frame = False
            for act in actions:
                if stop_ev.is_set() or my_gen != _gen:
                    break
                if act[0] in ("media_toggle", "palm_swipe", "workspace_delta", "vertical_swipe", "voice_trigger", "volume_delta"):
                    threading.Thread(target=_run_digidaw_shortcut, args=(act,), daemon=True).start()
                elif act[0] == "left_up":
                    pointer.apply(act)
                else:
                    if act[0] == "move_abs" and snap_ready:
                        sx, sy, did = snapper.snap_norm(act[1], act[2])
                        if did:
                            snapped_this_frame = True
                            pointer.apply(("move_abs", sx, sy))
                            continue
                    if act[0] in ("left_click", "right_click", "middle_click") and snap_ready and not snapped_this_frame:
                        pos_norm = sm.last_cursor_norm
                        if pos_norm is not None:
                            sx, sy, did = snapper.snap_norm(pos_norm[0], pos_norm[1])
                            if did:
                                pointer.apply(("move_abs", sx, sy))
                    if act[0] == "left_click" and cur_pose == "double_click":
                        pointer.apply(("left_click", "silent"))
                        _play_tick("double")
                    else:
                        pointer.apply(act)
                    if act[0] in ("left_click", "right_click", "middle_click", "zoom_delta"):
                        label_map = {
                            "right_click": "Klik Kanan",
                            "middle_click": "Klik Tengah",
                            "zoom_delta": "Zoom +" if len(act) > 1 and act[1] > 0 else "Zoom -",
                        }
                        act_label = label_map.get(
                            act[0],
                            "Klik 2x" if cur_pose == "double_click" else "Klik Kiri",
                        )
                        with _lock:
                            _state["last_action"] = act_label
                        _emit_state()

            # The HUD also needs FPS / lighting changes while the pose stays still.
            fps_n += 1
            sample_due = frame_at - fps_t >= 1.5
            if cur_pose != last_pose or reason_changed or sample_due:
                with _lock:
                    if stop_ev.is_set() or my_gen != _gen:
                        break
                    changed = cur_pose != last_pose or reason_changed or low_light != _state["low_light"]
                    if sample_due:
                        fps_val = round(fps_n / (frame_at - fps_t), 1)
                        fps_n, fps_t = 0, frame_at
                        changed = changed or fps_val != _state["fps"] or _state["hand_seen"]
                        _state["fps"] = fps_val
                    last_pose = cur_pose
                    _state["low_light"] = low_light
                if changed:
                    _emit_state()

            idle_for = frame_at - last_hand_at
            if idle_for < IDLE_DROP_SECONDS:
                target_fps = TARGET_ACTIVE_FPS
            elif idle_for < DEEP_IDLE_SECONDS:
                target_fps = TARGET_IDLE_FPS
            else:
                target_fps = TARGET_DEEP_IDLE_FPS
            sleep_for = (1.0 / target_fps) - (time.monotonic() - loop_t0)
            if sleep_for > 0.002:
                stop_ev.wait(sleep_for)
    except Exception as e:
        diag.warn_once("gesture.worker", "mode gestur berhenti karena kesalahan", e)
        with _lock:
            if my_gen == _gen:
                _state["error"] = str(e)[:120]
        stop_reason = f"gangguan kamera ({str(e)[:60]})"
    finally:
        if pointer is not None:
            pointer.close()
        if detector is not None:
            try:
                detector.close()
            except Exception:
                pass
            detector = None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
            cap = None
        is_current = False
        with _lock:
            if my_gen == _gen:
                is_current = True
                _sm = None
                _cal2_tl = None
                _state.update(active=False, pose="off", fps=0.0, hand_seen=False, low_light=False, hand="", yield_reason="")
        if is_current:
            _clear_preview()
            _emit_state()
            try:
                import hud_server
                hud_server.close_gesture_pip()
            except Exception:
                pass
            if stop_reason and not stop_ev.is_set():
                msg = f"Mode gestur dimatikan otomatis karena {stop_reason}, {T}."
                if presence is None or presence.is_away() or presence._locked():
                    print(f"[gestur] {msg} (senyap saat tidak di tempat)")
                else:
                    _say(msg)
        _reclaim_memory()


# ───────────────────────────── 6. PUBLIC API & VOICE SKILLS ─────────────────────────────

def start(mode: str = "") -> str:
    global _thread, _stop_ev, _gen
    ok, why = dependencies_ok()
    if not ok:
        return f"Mode gestur belum bisa dijalankan karena {why}, {T}."
    if mode in ("absolute", "relative"):
        config.GESTURE_CURSOR_MODE = mode
        apply_live_settings()
    with _lock:
        if is_active():
            return f"Mode gestur sudah aktif dalam mode {config.GESTURE_CURSOR_MODE}, {T}."
        prev_thread = _thread
    if prev_thread and prev_thread.is_alive():
        prev_thread.join(timeout=2.0)
        if prev_thread.is_alive():
            return f"Kamera gestur sebelumnya masih berhenti, coba beberapa detik lagi, {T}."
    with _lock:
        if is_active():
            return f"Mode gestur sudah aktif dalam mode {config.GESTURE_CURSOR_MODE}, {T}."
        _gen += 1
        my_gen = _gen
        _stop_ev = threading.Event()
        my_ev = _stop_ev
        _state.update(
            active=True,
            pose="starting",
            mode=str(getattr(config, "GESTURE_CURSOR_MODE", "absolute")),
            sensitivity=int(getattr(config, "GESTURE_SENSITIVITY", 16) or 16),
            hand="",
            yield_reason="",
            error="",
        )
        _thread = threading.Thread(target=_worker, args=(my_gen, my_ev), daemon=True, name=f"gesture-mouse-{my_gen}")
        _thread.start()
    _emit_state()
    mode_label = "relatif" if getattr(config, "GESTURE_CURSOR_MODE", "absolute") == "relative" else "absolut"
    return f"Mode gestur tangan aktif ({mode_label}), {T}."


def stop() -> str:
    global _cal2_tl
    with _lock:
        was_running = bool(_thread and _thread.is_alive()) or _state["active"]
        _stop_ev.set()
        _cal2_tl = None
        _clear_preview()
        _state.update(active=False, pose="off", fps=0.0, hand_seen=False, low_light=False, hand="", yield_reason="", error="")
        t = _thread
    _emit_state()
    try:
        import hud_server
        hud_server.close_gesture_pip()
    except Exception:
        pass
    if t and t.is_alive():
        t.join(timeout=0.15)
    return f"Mode gestur dimatikan, {T}." if was_running else f"Mode gestur memang sedang mati, {T}."


def toggle() -> str:
    return stop() if is_active() else start()


def switch_cursor_mode(mode: str = "") -> str:
    cur = str(getattr(config, "GESTURE_CURSOR_MODE", "absolute"))
    target = mode if mode in ("absolute", "relative") else ("relative" if cur == "absolute" else "absolute")
    config.GESTURE_CURSOR_MODE = target
    apply_live_settings()
    label = "relatif seperti trackpad" if target == "relative" else "absolut"
    return f"Gaya kursor gestur diubah ke {label}, {T}."


def compute_two_point_calibration(
    tl: tuple[float, float],
    br: tuple[float, float],
    *,
    margin_x: float = 0.16,
    margin_top: float = 0.12,
    margin_bottom: float = 0.22,
) -> tuple[float, float, int]:
    """Compute `(center_x, center_y, sensitivity_int)` from two comfortable mirrored hand corners (top-left, bottom-right)."""
    cx = max(0.14, min(0.86, (float(tl[0]) + float(br[0])) * 0.5))
    cy = max(0.14, min(0.88, (float(tl[1]) + float(br[1])) * 0.5))
    span_x = max(MIN_CALIBRATION_SPAN, abs(float(br[0]) - float(tl[0])))
    span_y = max(MIN_CALIBRATION_SPAN, abs(float(br[1]) - float(tl[1])))
    sens_x = (1.0 - 2.0 * max(0.0, min(0.40, float(margin_x)))) / span_x
    sens_y = (1.0 - max(0.0, min(0.40, float(margin_top))) - max(0.0, min(0.40, float(margin_bottom)))) / span_y
    sens_int = max(5, min(40, int(round(((sens_x + sens_y) * 0.5) * 10.0))))
    return cx, cy, sens_int


def calibrate_corner(step: str) -> dict:
    """Two-point interactive calibration: call with step='tl' (top-left) then step='br' (bottom-right)."""
    global _cal2_tl
    if step not in ("tl", "br"):
        return {"ok": False, "message": "Titik kalibrasi tidak dikenal."}
    with _lock:
        if _sm is None or not is_active():
            return {"ok": False, "message": f"Nyalakan mode gestur dulu untuk kalibrasi 2-titik, {T}."}
        if _sm.last_aim_raw is None:
            return {"ok": False, "message": f"Arahkan tangan di depan kamera dulu, {T}."}
        rx, ry = _sm.last_aim_raw
        mx = (1.0 - rx) if _sm.mirror else rx
        my = ry
        if step == "tl":
            _cal2_tl = (mx, my)
            return {
                "ok": True,
                "step": "tl",
                "message": "Titik Kiri-Atas terekam! Arahkan tangan ke Kanan-Bawah lalu klik tombol kalibrasi lagi.",
            }
        if _cal2_tl is None:
            return {"ok": False, "message": "Rekam titik Kiri-Atas terlebih dahulu."}
        # Reject reversed or nearly identical corners before they can force maximum gain.
        if min(mx - _cal2_tl[0], my - _cal2_tl[1]) < MIN_CALIBRATION_SPAN:
            return {"ok": False, "message": "Geser tangan lebih jauh ke kanan bawah lalu rekam titik kedua lagi."}
        cx, cy, sens_int = compute_two_point_calibration(
            _cal2_tl,
            (mx, my),
            margin_x=_sm.margin_x,
            margin_top=_sm.margin_top,
            margin_bottom=_sm.margin_bottom,
        )
        _cal2_tl = None
        _saved_center[:] = [cx, cy]
        _sm.configure(center_x=cx, center_y=cy, sensitivity=sens_int / 10.0)
        _sm.calibrate_depth()
        _sm._fx.reset()
        _sm._fy.reset()
        _sm._last_sent_abs = None
    gesture_sensitivity(level=sens_int)
    return {
        "ok": True,
        "step": "done",
        "center": [round(cx, 3), round(cy, 3)],
        "sensitivity": sens_int,
        "message": f"Kalibrasi 2-titik selesai! Kotak & sensitivitas otomatis disetel ke S{sens_int}.",
    }


def calibrate(reset: bool = False) -> str:
    """Recenter the gesture active box to your current hand position (or reset to default center)."""
    global _cal2_tl
    with _lock:
        if reset:
            _cal2_tl = None
            _saved_center[:] = [0.50, 0.45]
            if _sm is not None:
                _sm.reset_calibration()
            return f"Kalibrasi posisi gestur dikembalikan ke tengah, {T}."
        if _sm is None or not is_active():
            return f"Nyalakan mode gestur dulu untuk kalibrasi posisi tangan, {T}."
        pos = _sm.calibrate_center()
        if pos is None:
            return f"Arahkan tangan di depan kamera dulu lalu bilang kalibrasi gestur lagi, {T}."
        _cal2_tl = None
        _saved_center[:] = [pos[0], pos[1]]
    return f"Pusat kotak gestur sudah disesuaikan ke posisi tangan Anda sekarang, {T}."


def gesture_mode(on: bool = True, mode: str = "") -> str:
    """Turn camera hand-gesture mouse control on or off ("nyalakan mode gestur", "matikan mouse tangan",
    "aktifkan mode gestur relatif"). on: True to turn on, False to turn off. mode: optional 'absolute' or 'relative'."""
    m = (mode or "").strip().lower()
    if m in ("absolut", "absolute", "kotak", "langsung"):
        m = "absolute"
    elif m in ("relatif", "relative", "trackpad"):
        m = "relative"
    else:
        m = ""
    return start(mode=m) if on else stop()


def gesture_calibrate(reset: bool = False) -> str:
    """Recenter the hand-gesture active box to where your hand is resting now ("kalibrasi gestur",
    "pusatkan kotak gestur", "reset kalibrasi gestur"). reset: True to restore default center."""
    return calibrate(reset=reset)


def set_profile(profile: str = "") -> str:
    """Set or cycle per-app gesture profile ('auto', 'desktop', 'presentation', 'media', 'browser')."""
    raw = (profile or "").strip().lower()
    aliases = {
        "auto": "auto", "otomatis": "auto", "adaptif": "auto",
        "desktop": "desktop", "standar": "desktop", "normal": "desktop", "workspace": "desktop",
        "presentation": "presentation", "presentasi": "presentation", "slide": "presentation", "pdf": "presentation",
        "media": "media", "video": "media", "film": "media", "youtube": "media", "musik": "media",
        "browser": "browser", "web": "browser", "tab": "browser",
    }
    with _lock:
        if not raw:
            cur = str(_state.get("profile_override") or "auto")
            idx = PROFILE_NAMES.index(cur) if cur in PROFILE_NAMES else 0
            chosen = PROFILE_NAMES[(idx + 1) % len(PROFILE_NAMES)]
        else:
            chosen = aliases.get(raw)
            if not chosen:
                return f"Profil gestur '{profile}' tidak dikenali, {T}. Pilihan: otomatis, desktop, presentasi, media, atau browser."
        _state["profile_override"] = chosen
    resolved, _ = _active_app_context(max_age=0.0)
    _emit_state()
    if chosen == "auto":
        return f"Profil gestur diatur otomatis mengikuti aplikasi aktif (sekarang {PROFILE_LABELS_ID.get(resolved, resolved).lower()}), {T}."
    desc = {
        "presentation": "geser 3 jari untuk ganti slide dan peace untuk layar penuh",
        "media": "geser 3 jari untuk maju/mundur video atau lagu dan peace untuk play/pause",
        "browser": "geser 3 jari untuk pindah tab browser dan peace untuk play/pause",
        "desktop": "geser 3 jari untuk pindah workspace Hyprland dan peace untuk play/pause",
    }.get(chosen, "")
    return f"Profil gestur diubah ke {PROFILE_LABELS_ID.get(chosen, chosen).lower()} ({desc}), {T}."


def gesture_profile(profile: str = "auto") -> str:
    """Switch hand-gesture per-app profile ('profil gestur presentasi', 'profil gestur media',
    'profil gestur browser', 'profil gestur desktop', 'profil gestur otomatis')."""
    return set_profile(profile)


def gesture_status() -> str:
    """Report whether camera hand-gesture mouse mode is active ("status mode gestur", "apakah gestur aktif")."""
    s = status()
    if s["active"]:
        if s.get("yield_reason") == "input":
            return f"Gestur dijeda. Lepaskan mouse dan keyboard sebentar agar kursor mengikuti tangan lagi, {T}."
        if s.get("yield_reason") == "screen_agent":
            return f"Gestur dijeda sementara agen layar bekerja, {T}."
        if s.get("yield_reason") == "fullscreen":
            return f"Gestur dijeda karena aplikasi layar penuh. Keluar dari layar penuh untuk melanjutkan, {T}."
        seen = "tangan terdeteksi" if s["hand_seen"] else "belum ada tangan di depan kamera"
        prof = PROFILE_LABELS_ID.get(s.get("profile", "desktop"), "desktop").lower()
        return f"Mode gestur sedang aktif ({s['mode']}, profil {prof}, {seen}), {T}."
    ok, why = dependencies_ok()
    if not ok:
        return f"Mode gestur nonaktif dan belum siap ({why}), {T}."
    return f"Mode gestur sedang mati, kamera dalam kondisi nonaktif, {T}."


def gesture_sensitivity(level: int = 0, delta: int = 0) -> str:
    """Adjust hand-gesture pointer sensitivity (5..40, default 22).
    Supports exact values ('sensitivitas gestur 24') or relative steps ('naikkan/turunkan sensitivitas gestur')."""
    cur = int(getattr(config, "GESTURE_SENSITIVITY", 22) or 22)
    target = int(level) if level else (cur + int(delta or 0))
    target = max(5, min(40, target))
    try:
        if os.environ.get("SDL_AUDIODRIVER") != "dummy":
            import settings
            settings.save({"GESTURE_SENSITIVITY": target})
        else:
            config.GESTURE_SENSITIVITY = target
            apply_live_settings()
    except Exception:
        config.GESTURE_SENSITIVITY = target
        apply_live_settings()
    return f"Sensitivitas pointer mode gestur diatur ke {target} dari 40, {T}."


def gesture_preview(show: bool = True) -> str:
    """Open or close the floating corner Picture-in-Picture gesture camera preview window ('buka pratinjau gestur',
    'lihat kamera gestur', 'tutup pratinjau gestur')."""
    import hud_server
    if not show:
        closed = hud_server.close_gesture_pip()
        return f"Pratinjau kamera gestur ditutup, {T}." if closed else f"Pratinjau kamera gestur memang sedang tertutup, {T}."
    if not is_active():
        start()
    ok = hud_server.open_gesture_pip()
    return f"Pratinjau kamera gestur saya tampilkan di pojok layar, {T}." if ok else f"Pratinjau kamera gestur belum bisa dibuka, {T}."


AI_TOOLS = [gesture_mode, gesture_calibrate, gesture_profile, gesture_sensitivity, gesture_status, gesture_preview]
