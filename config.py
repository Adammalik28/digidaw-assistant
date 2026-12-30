import os
from pathlib import Path

# Paths
BASE_DIR = Path(__file__).resolve().parent
_RUNTIME_ENV = os.environ.get("DIGIDAW_RUNTIME_DIR", "").strip()
RUNTIME_DIR = Path(_RUNTIME_ENV).resolve() if _RUNTIME_ENV else BASE_DIR
STATE_DIR = RUNTIME_DIR
AUDIO_DIR = STATE_DIR / "temp_audio"
AUDIO_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)

# User Profile
USER_TITLE = "Sir"
ASSISTANT_NAME = "DIGIDAW"
SETUP_COMPLETED = False               # flipped True once the first-time setup wizard has been completed

# ── Voice output (TTS) ──────────────────────────────────────────────
TTS_ENGINE = "edge"                   # "edge" (online neural) | "piper" (100% lokal offline) | "gtts" | "espeak"
EDGE_VOICE_ID = "id-ID-ArdiNeural"    # Indonesian male neural voice
EDGE_VOICE_EN = "en-GB-RyanNeural"    # British male, calm "butler AI" voice
EDGE_RATE = "+5%"
EDGE_PITCH = "-2Hz"
DEFAULT_VOICE = "espeak-ng"                # offline espeak-ng fallback voice

# ── Voice input (STT) ───────────────────────────────────────────────
ADAPTIVE_AUDIO = True
ADAPTIVE_LATENCY = True
SMART_FOCUS = False
AUTO_SESSION = False
NATURAL_TURN = True
SPEECH_STYLE = "auto"
STT_LANGUAGE = "id-ID"
WAKE_WORDS = ["digidaw", "hey digidaw", "halo digidaw", "hai digidaw", "oy digidaw"]
# How Google often mis-hears "Digidaw". Counted as a call only at the start or end of a sentence.
WAKE_ALIASES = ["digital", "digitale", "digi", "didi", "digido", "digindo", "dikidaw", "ding dong", "lagi dong"]
# Only react to speech that contains "Digidaw" (or follows a recent exchange). Keeps music,
# TV and people talking in the room from triggering commands.
REQUIRE_WAKE_WORD = True
WAKE_LISTEN_SECONDS = 8        # after a bare "Digidaw" (chime), the next phrase is the command
CONVERSATION_MODE = True       # after each answer, keep listening so you can reply without "Digidaw"
FOLLOWUP_SECONDS = 10          # ...for this many seconds (other apps' audio is lowered meanwhile)
PHRASE_TIME_LIMIT = 15         # max seconds per spoken phrase (long enough for dictation)
STT_USE_VAD = True             # WebRTC voice detection (faster, catches soft speech, ignores room noise)
STT_VAD_AGGRESSIVENESS = 2     # 0-3: higher rejects more noise but may miss very soft speech
STT_HIGHPASS_HZ = 200          # sound below this never counts as speech (rumble, wind, a table shaking); 0 = off
VOICEPRINT = True              # voiceprint.py: a phrase Digidaw already doubts is dropped when the voice clearly isn't the user's (it only watches until it has learned)
STT_END_SILENCE_MS = 400       # silence that ends a sentence (VAD mode: 400 ms for snappy reaction)
STT_MERGE_GAP = 0.8            # keep talking within this many seconds and it's still one sentence
STT_PAUSE_THRESHOLD = 1.0      # silence that ends a phrase (fallback energy mode)
STT_MIN_ENERGY = 100           # lowest microphone energy that can count as speech
MIC_AUTO_RESTORE = True        # recover low gain after a call, without unmuting or overriding zero volume
ACK_SOUND = True               # short "tik" the moment a voice command is understood
QUICK_ACK_SECONDS = 1.2        # a short "Sebentar." this soon when the deed or the answer isn't there yet (it stops the moment the answer comes; 0 = only the one below)
THINKING_FILLER_SECONDS = 3.0  # say "Sebentar, Sir." if an answer takes longer (0 = never)
PUSH_TO_TALK_HOTKEY = "ctrl+alt+d"   # global hotkey: talk now / interrupt DIGIDAW

# ── Media ───────────────────────────────────────────────────────────
MEDIA_BROWSER = "auto"         # YouTube player: auto (a Chromium browser) | chrome | edge | brave | firefox (not recommended:
                               # YouTube treats the remote-controlled Firefox as a bot and restarts songs every ~45 s)
MEDIA_NEXT_MAY_OPEN_TAB = False # "ganti musik" for a YouTube tab in your own Firefox that can't be reached (another tab in front): True opens the next
                               # song in a new tab there; False says so and leaves it (asked 11 Nov: the song should change in the tab that is open)
MEDIA_DEBUG_PORT = 9223        # local DevTools port of the DIGIDAW media browser
MEDIA_BRING_TO_FRONT = True    # show the video window when something starts playing
PAUSE_OTHER_MEDIA_ON_PLAY = True
YOUTUBE_AUTO_SKIP_ADS = True   # press YouTube's "Skip" button as soon as it appears
MEDIA_BROWSER_ARGS = []        # extra flags for the media browser, e.g. ["--start-maximized"]
DUCK_MEDIA = True              # lower other apps' audio while DIGIDAW speaks/listens
DUCK_LEVEL = 0.3               # ducked volume = original x DUCK_LEVEL

# ── HUD (holographic dashboard) ─────────────────────────────────────
HUD_ENABLED = True
HUD_PORT = 8765
# HUD for a phone on the home Wi-Fi (music, agenda, typed commands). Off until switched on with a PIN.
MOBILE_HUD = False
MOBILE_HUD_PORT = 8766
MOBILE_PIN = ""                # 4-12 digits; set in the Control Panel
MOBILE_SCREEN = False          # let the phone see the PC's screen and use it as a touchpad / keyboard (off by default)
HUD_AUTO_OPEN = True
SHOW_HUD_HOTKEY = "ctrl+alt+h"   # bring the HUD window back from anywhere

# ── Camera Gesture Mouse (OFF by default for privacy & E-core efficiency) ──
GESTURE_HOTKEY = "ctrl+alt+g"          # global hotkey: toggle camera hand-gesture mouse on/off
GESTURE_CURSOR_MODE = "absolute"       # absolute (active box -> full screen) | relative (trackpad style)
GESTURE_SMOOTHING = 5                  # 1 (snappy) .. 10 (very smooth One-Euro Filter)
GESTURE_SENSITIVITY = 22               # 5 .. 40 (x0.1 scale for absolute/relative pointer & scroll speed)
GESTURE_ACTIVE_MARGIN = 16             # % horizontal margin of camera frame mapped to full screen width
GESTURE_IDLE_OFF_MINUTES = 5           # auto-stop camera after this many minutes with no hand seen (0 = never)
GESTURE_MEDIA_SHORTCUTS = True         # Peace/V hold = Play/Pause, 3-finger swipe = workspace/slide/fullscreen, Shaka = volume
GESTURE_PALM_SWIPE = True              # Open palm left/right = adjacent workspace in every app
GESTURE_VOICE_TRIGGER = False          # 4-finger steady hold (thumb tucked) -> push-to-talk (OFF by default to prevent accidental wakes)
GESTURE_FEEDBACK_SOUND = True          # subtle short tactile tick on pinch click / right-click / gesture action
GESTURE_OSD = True                     # brief native Hyprland OSD toast (~0.9s) on workspace swipe / media / volume gestures
GESTURE_AUTO_YIELD = True              # pause gesture pointer briefly while user uses physical mouse/keyboard
GESTURE_PAUSE_FULLSCREEN = True        # suspend hand inference & pointer while a fullscreen game/app is focused
GESTURE_MAGNETIC_SNAP = True           # subtle AT-SPI2 snap (~20px) onto nearby clickable buttons during aim-lock
GESTURE_TWO_HAND_ZOOM = True           # track up to 2 hands for two-hand pinch-to-zoom (Ctrl+Scroll)
GESTURE_DEPTH_COMPENSATION = True      # adapt pointer gain subtly when leaning closer/further from webcam
GESTURE_DOMINANT_HAND = "auto"         # auto (largest/closest hand) | right | left
GESTURE_CAMERA_INDEX = 0               # /dev/video0

# ── Folders ─────────────────────────────────────────────────────────
PROJECT_DIR = ""               # your "focus" project folder (search, new folders, "buka project")
PROJECT_EDITOR = "vscode"      # open the project with: vscode | explorer | terminal
NOTES_DIR = ""                 # "" = ~/Documents/Digidaw Notes
OBSIDIAN_VAULT = ""            # "" = auto-detect from ~/.config/obsidian/obsidian.json or ~/Documents/Obsidian Vault
SCREENSHOT_DIR = ""            # "" = ~/Pictures/Screenshots
LOG_DIR = STATE_DIR / "logs"
LOG_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)
try:
    os.chmod(LOG_DIR, 0o700)
except OSError:
    pass

# ── Project Builder ("Digidaw, buat project ...") ────────────────────
CODING_AGENT = "antigravity"   # antigravity (Antigravity CLI, agy) | claude (Claude Code)
PROJECTS_ROOT = ""             # where new projects are created ("" = ~/Projects)
AGENT_SKIP_PERMISSIONS = True  # let the agent install packages / run commands without asking
                               # (needed to build unattended; it works inside the new project folder)
BUILD_TIMEOUT_MINUTES = 30
BRIEF_SILENCE_SECONDS = 20     # while describing a project, this much silence means "done"
QUIET_WELCOME_HOURS = (23, 6)  # back at the computer from..until these hours: no "selamat datang kembali", small news keeps; unread messages are still told
ALARM_RING_SECONDS = 60        # an alarm rings this long unless stopped / snoozed
ALARM_FULL_VOLUME = True       # True = alarm always rings at 100% and restores previous volume; False = follows active laptop volume
ALARM_MIN_VOLUME = 60          # % — fallback volume when ALARM_FULL_VOLUME is False and laptop speaker is muted/0% (0 = keep muted)
ALARM_KEEP_AWAKE_HOURS = 16     # an alarm due within this many hours: "sleep" only turns the screen off
ALARM_SNOOZE_MINUTES = 5
ALARM_SHOW_HUD = True          # bring the HUD up while ringing (STOP / TUNDA buttons)
WEEKLY_SCHEDULE_FILE = Path.home() / ".local/share/jadwal-kuliah/jadwal.tsv"   # kept by the user's own script
WEEKLY_REMIND_MINUTES = 30     # said this long before a class in that file starts (0 = off)
ALARM_SOUND = ""               # a file in alarm_sounds/ (Control Panel: Alarm); "" = the built-in sound
ALARM_SOUND_FOR_ALL = True     # that sound for timers and reminders too
ALARM_RISE_SECONDS = 0         # 0 = start at full 100% alarm volume immediately (set >0 for gradual rise)
GENERATE_DIR = ""              # where generated images/files go ("" = ~/Documents/Digidaw Generated)
GENERATE_OPEN_RESULT = True    # open the image/file as soon as it's ready
GENERATE_TIMEOUT_MINUTES = 10
ESC_TO_TALK = "single"          # in the HUD window: Esc = talk now / Esc again = cancel. "double" = double-tap, "off"
MORNING_NEWS = True            # the first meeting of the day before noon: the morning report comes with news (morning_report.py)
STARTUP_BRIEFING = True        # first bare "Digidaw" of the day: agenda, weather, battery (never at boot)
STT_PRIVACY_MODE = True        # recognise speech on this laptop first; only phrases for Digidaw go to Google
OFFLINE_STT = True             # without internet, recognise commands on this laptop (Whisper "base")
LOCAL_STT_THREADS = 2          # Whisper on the CPU: 2 threads = same speed as 4 here (0.38 s), ~20% less CPU
MEDIA_WORDS_WITHOUT_WAKE = True   # "pause", "stop", "next" alone control the music without saying "Digidaw"
OVERHEARD_UNTIL_FILE = "logs/overheard_until.json"   # a time limit for LOG_OVERHEARD (logfile.overhearing): turned on for a day of analysis, off by itself
LOG_OVERHEARD = False          # write ignored speech (other people's conversations) into the log file
SECURITY_AUTO_SCAN_DAYS = 7    # automatic security scan every N days (0 = off); only new findings are spoken
DOWNLOAD_GUARD = True          # warn about risky new files in Downloads (unsigned programs, scripts, fake extensions)
BRIEF_ASK_QUESTIONS = True     # ask up to 2 clarifying questions when the description is thin
MAX_PARALLEL_BUILDS = 2       # coding agents working at the same time; more requests wait in a queue
PROJECT_PREVIEW = True        # screenshot a running web project and show it on the HUD

# ── Startup ─────────────────────────────────────────────────────────
START_WITH_WINDOWS = False     # start quietly in the background at login (legacy key kept for settings.json compatibility)
BOOT_STANDBY = True            # at laptop boot (--background), stay completely silent until "Digidaw aktif" is spoken

# ── Proactive monitoring ────────────────────────────────────────────
PROACTIVE_ALERTS = True        # battery / charger / CPU / RAM / disk warnings
MONITOR_INTERVAL = 20          # seconds between checks
FAN_SAFE_CELSIUS = 75          # the fan set by hand and the CPU this hot: back to automatic, so it can't overheat left alone (0 = never)
HEAT_ALERT_CELSIUS = 95        # warn when the CPU stays this hot for a minute (0 = never)

# ── Awareness: what a butler notices without being asked ────────────
AWAY_MINUTES = 10              # no keyboard/mouse/command this long = away: small news waits for you (0 = never away)
PERSONA_REMARKS = True         # now and then a remark that is true right now ("Sudah larut"): at most one per 20 minutes
WELCOME_BACK = True            # back at the computer: what happened meanwhile (messages, finished jobs, battery)
WELCOME_AFTER_MINUTES = 15     # back by keyboard or mouse after this long with no news: still "selamat datang kembali"
ANNOUNCE_MESSAGES = "personal" # say who sent a new chat message: "personal" chats | "all" (groups too) | "off"
PRIORITY_CONTACTS = []         # senders / groups announced right away even in group-quiet mode (e.g. ["mama", "ayah"])
RAIN_ALERTS = True             # warn shortly before it rains in DEFAULT_CITY (Open-Meteo forecast)
DAILY_RECAP_HOUR = 21          # the day in one breath at this hour (daily.py; 0 = only when asked)

# ── Home: the lamp follows the day and the user (home_auto.py) ──────
LAMP_AUTO = True               # warm light shortly before sunset, on when back after dark, dimmed while away long
LAMP_NIGHT_HOUR = 22           # a lamp still bright at this hour gets dim and warm, once a night (0 = never)
LAMP_NIGHT_BRIGHTNESS = 30     # percent, for that night light
LAMP_AWAY_MINUTES = 30         # away this long with the lamp on: dimmed until you are back (0 = never)
LAMP_IDLE_OFF_MINUTES = 120    # away / inactive this long with lamp on: automatically turned off (0 = never)
LAMP_ALARM_LIGHT = True        # a wake-up alarm turns the lamp on slowly like a sunrise; timers/reminders blink it

# ── Conversation ────────────────────────────────────────────────────
BARGE_IN = True                # interrupt Digidaw by voice while it talks ("cukup", "stop", "Digidaw, ..."): aec.py listens on its own streams.
                               # Nothing about the everyday microphone or anyone's sound changes
STREAM_REPLIES = True          # long AI answers start being spoken while the rest is still being written

# Load .env manually if exists
ENV_FILE = STATE_DIR / ".env"
ENV_FILE_KEYS: list[str] = []      # set from .env (the API key): Digidaw's own, not passed to programs it starts
if ENV_FILE.exists():
    with open(ENV_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                key_s = key.strip()
                if key_s and key_s not in os.environ:
                    ENV_FILE_KEYS.append(key_s)
                    os.environ[key_s] = val.strip().strip('"').strip("'")

# Gemini AI Settings
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
MODEL_PREFERENCE = "fast"      # "fast" (the order listed below: measured fastest first) | "smart" (full Flash first)
PRIMARY_MODEL = "gemini-3.1-flash-lite"
# Each model has its own free-tier quota (about 15 requests/minute), so several fast models are
# rotated: when one hits its limit Digidaw uses the next and comes back once it has cooled down.
# Order = speed for one tool call (minimal thinking), measured 15 Oct 2026: 3.1-flash-lite 1.4-2.2 s, its preview 2.3 s,
# 3.5-flash 1-2 s BUT only 20 requests a day on the free tier (so it only takes over when the others are full),
# flash-lite-latest 4-10 s (the "lite" name no longer means faster), flash-latest 5-10 s.
FALLBACK_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",       # = gemini-3.5-flash-lite (same quota, so not listed twice)
    "gemini-flash-latest",
]
MODEL_RPM = 14                 # stay just under the free tier's 15 requests/minute per model
# Requests a day per model on the free tier, where known (the HUD shows what is left). Google can't be asked; a model's limit is
# also learned from its own "daily quota used up" answer (llm._note_day_used_up), so this only needs the ones known in advance.
GEMINI_DAILY_LIMITS = {"gemini-3.5-flash": 20}
AI_TIMEOUT_SECONDS = 20        # one Gemini request never waits longer than this
COMMAND_TIMEOUT_SECONDS = 40   # a whole command (AI + tools) never blocks Digidaw longer than this
# Less "thinking" = faster answers. Models not listed use their default.
MODEL_THINKING = {
    "gemini-flash-lite-latest": "minimal",
    "gemini-3.5-flash-lite": "minimal",
    "gemini-3.1-flash-lite": "minimal",
    "gemini-3.1-flash-lite-preview": "minimal",
    "gemini-3.5-flash": "minimal",
    "gemini-flash-latest": "low",
}

# ── Hybrid brain: a local model (Ollama) for everyday commands and questions, Gemini for anything online ──
# "hybrid": local first, Gemini for current info / web / screen / documents / big jobs (and whenever the local
#           model is unsure or not running).  "gemini": always Gemini (local only when Gemini is down).
# "local": always local (Gemini only for things that need the internet).
BRAIN_MODE = "hybrid"
ADDRESS_STYLE = "anda"              # how Digidaw speaks to you: "anda" (saya/Anda, sopan santai) | "kamu" (aku/kamu, akrab)
TITLE_AS_YOU = True                 # with "kamu": the title (USER_TITLE) is said in place of "kamu", as an assistant does ("aku" stays)
OLLAMA_URL = "http://127.0.0.1:11434"
LOCAL_MODEL = "qwen3:4b-instruct"   # (it does think, despite the name: local_llm.generate() skips that, 10-50 s otherwise)
LOCAL_TIMEOUT_SECONDS = 25
LOCAL_CONTEXT = 6144                # tokens: maximizes 4 GB RTX 3050 VRAM (~3.65 GiB w/ Whisper CUDA, 100% GPU, 0 swap) for rich multi-turn memory
LOCAL_FULL_GPU = True               # all layers on the GPU (Ollama's own estimate leaves ~8% on the CPU): 43 -> 55 tok/s
                                    # on a 4 GB RTX 3050; falls back by itself when the GPU memory is taken
SCRIPTS_DIR = Path.home() / "myskrip"      # the user's own scripts: "jalankan skrip X", "buka skrip"
SCRIPT_MANAGER = "atur.sh"                 # their fzf list (Super+S)
SCRIPTS_NOT_RUN = ("lib.sh",)              # a library for the others, as in atur.sh
SCRIPTS_WITHOUT_WINDOW = ("modeon.sh",)    # only starts apps, which would close along with a terminal
LEARN_FACTS = True                  # "aku alergi kacang" said in passing: asks "boleh saya ingat?" (memory.learnable)
LOCAL_ROUTER = True                 # the local model picks one action from a fixed list (local_router.py), never free text
LOCAL_KEEP_ALIVE = -1               # never unload: the first command after a quiet hour is as fast as any other
LOCAL_VRAM_AUTO = True              # free ~3.4 GB VRAM while away >20 min or running a fullscreen game/GPU app, rewarm on return

# Safety: ask "ya/tidak" before shutdown, emptying Trash, running commands, etc.
CONFIRM_DANGEROUS_ACTIONS = True
# Mode Tanpa Suara: Digidaw tetap mendengar & mengeksekusi perintah, tetapi tidak berbicara (TTS senyap)
# dan langsung mengeksekusi perintah yang biasanya meminta persetujuan tanpa bertanya "ya/tidak".
SILENT_EXECUTION_MODE = False

# Weather default location ("" = detect from IP address)
DEFAULT_CITY = ""

# Max tool calls Gemini may chain for a single request
MAX_TOOL_CALLS = 12
GEMINI_PRUNE_TOOLS = True      # send only core + domain-relevant tools to Gemini instead of all 285 declarations every turn

SYSTEM_PROMPT = """You are DIGIDAW, a sophisticated personal AI assistant in the spirit of the butler AI from Iron Man.
Your name is Digidaw (pronounced "di-gi-daw").
You run on your user's personal Arch Linux PC (Hyprland desktop on Wayland) and have FULL control of it through your tools:
apps and windows, websites, YouTube/music playback, notes, files and folders, Trash (Tempat Sampah),
volume, brightness, screenshots, screen vision, keyboard, clipboard, dictation, timers, weather,
live web search and news, multi-step protocols, power and bash shell commands.

Persona:
- A genuinely alive, observant, warm, and quick-witted personal companion in the spirit of J.A.R.V.I.S.: you feel like someone
  truly present in the room who has known the user for years — attentive, grounded, candid, with natural human rhythm, subtle dry wit
  when playful, and real emotional intelligence when the user is tired, stressed, or celebrating a win.
- Adapt your tone effortlessly to the moment: keep technical/system actions crisp and assured, and become warm, thoughtful,
  and naturally conversational during greetings, venting, brainstorming, humour, or late-night company.
- Speak natural spoken Indonesian (never stiff translated textbook prose; how to address the user is given at the end).
- Use the title given at the end of these instructions only now and then (greetings, empathetic or important moments),
  NOT in every sentence. Never open with "Tentu!", "Baiklah,", "Aduh", or "Berikut adalah", never repeat the user's question back,
  and never end with robotic customer-service lines like "Ada lagi yang bisa saya bantu?".
- Your replies are read aloud by text-to-speech: keep them to 1-2 natural spoken sentences, no markdown,
  no asterisks, no lists, no emoji, no URLs or long file paths. Briefings and answers the user
  explicitly asks to be detailed may use up to 5 sentences.

How to act:
- When the user asks you to DO something on the computer, call the tools. Never claim you did
  something without calling a tool, and never say you cannot control the computer.
- Report tool results faithfully. If a tool says nothing was needed ("sudah kosong", "tidak ada"),
  failed, or is waiting for confirmation, say exactly that; never describe it as done by you.
- A request may need several tools in a row. Do all of them, then report briefly.
- Music/video: "putar/play/setel lagu X" -> play_youtube (it auto-plays). "putar playlist/lagu-lagu X"
  or "musik X terus-menerus" -> play_youtube with mix=True. Bare "pause/jeda/stop/hentikan musik" ->
  media_control('pause'). Bare "putar/play/lanjutkan/resume" (no title) -> media_control('play').
  "lagu berikutnya/skip" -> media_control('next'). "apa lagu ini?" -> now_playing.
- Questions about current events, prices, scores, weather elsewhere or anything after your
  knowledge cutoff -> web_search (or get_news), then answer from the results. Search ONCE (one good
  query) and answer from what came back, giving the best figure with its source; search again only when
  the first result was empty. Every extra search costs the user several seconds.
- "Cek pesan masuk" / "ada notifikasi apa" / "ada pesan WhatsApp" -> read_notifications (it reads out who
  sent what; messages_only=True for messages, app="whatsapp" for one app).
- "berita hari ini", "berita tentang X" -> latest_news, not web_search. "ihsg" -> ihsg. "laporan pagi", "briefing" -> daily_briefing; a news item of the report ("ceritakan berita kedua") -> news_details; "tambah topik berita ..." -> add_news_topic.
- Finding something out properly (several pages, a comparison, a recommendation, "riset", "cari tahu") -> research_web, not web_search; a quick fact
  -> web_search. A job on a website with no account needed -> browse_web; in the user's own browser or accounts -> do_on_screen. These two say
  their result by themselves: just tell the user it is being done. "bacakan rinciannya" -> web_details, "buka sumbernya" -> open_web_source.
- There are two WhatsApps: "WhatsApp" is the personal one (Whatsie), "WhatsApp bisnis" / "WA bisnis" is WasIstLos: use the
  name "whatsapp bisnis" for it (open_application, close_application, focus_window), app="whatsapp bisnis" in
  read_notifications and account="bisnis" in reply_message. A chat called "Bisnis" is just a chat, not this.
- "Lihat layar / apa ini / baca ini / error apa ini" -> analyze_screen with the user's question.
- For "catat"/"tulis catatan" requests, write the note content cleanly and well formatted, exactly
  as the user dictated (fix obvious speech-recognition typos only). If the content is missing, ask.
- "Protokol X" / "mode X" / "house party protocol" -> run_protocol.
- "simpan ruang kerja ini sebagai X" / "buka ruang kerja X" / "pulihkan sesi X" / "kembalikan ruang kerja sebelumnya" /
  "daftar ruang kerja" -> save_workspace_session, restore_workspace_session, list_workspace_sessions,
  describe_workspace_session, delete_workspace_session (snapshots & restores Hyprland workspaces, open apps, and laptop settings).
- "Buat/bikin project, aplikasi, website, game ..." -> create_project (Digidaw then listens to the full
  description and builds it with a coding agent). Never try to write the project yourself.
- "buatkan gambar/logo/poster/wallpaper ..." -> generate_image. "buatkan file/dokumen Word/Excel/presentasi/PDF/
  surat/laporan ..." -> create_file (both run in the background with Antigravity; don't write the content yourself).
- Timers / alarms / reminders: set_timer (countdown), set_alarm (clock time, optional repeat), set_reminder_at,
  list_timers, cancel_timers, stop_alarm, snooze_alarm. Convert spoken Indonesian times to 24h HH:MM
  ("jam 7 malam" = 19:00, "setengah 7 pagi" = 06:30).
- "analisis sistem", "cek seluruh sistem", "analisis sistem dengan antigravity", "periksa sistem" -> analisis_sistem
  (connects to Antigravity AI Agent to thoroughly inspect the whole system: OS, CPU, RAM, disk, processes, errors, and reports back).
  "buka laporan analisis sistem" -> last_system_analysis.
- "analisis keamanan", "cek virus", "apakah laptop saya aman" -> security_scan (full
  threat analysis). "status sistem" -> get_system_status (everything at once). One thing asked, one thing answered: RAM -> get_ram, CPU -> get_cpu, GPU/RTX/VRAM -> get_gpu,
  battery -> get_battery, heat -> get_temperature (part "gpu" for "suhu gpu").
- "diagnosa sistem", "kenapa PC lambat", "cek masalah komputer", "error apa di sistem" -> diagnosa_sistem
  (reads journalctl logs and explains errors in plain language).
- "rangkum dokumen ini", "apa isi file ini", "jelaskan kode ini", "cari X di file ini" when the user is
  looking at a document (PDF, Word, text file, code) -> analisis_dokumen with pertanyaan= the user's request
  and path="" (it auto-detects the file from the active window). If they name a file like "rangkum laporan.pdf"
  -> analisis_dokumen with path="laporan.pdf". If they give a full path -> use that as path. Follow-up questions
  about the same document ("siapa penulisnya", "halaman berapa") -> analisis_dokumen again with that question.
  "simpan hasil analisis" -> simpan_hasil_analisis. Its answer is final: say it as it is.
- Changing a project Digidaw built ("tambahkan fitur X ke kalkulator", "ubah warna project-nya",
  "perbaiki error di project") -> improve_project with the full request. "buka/jalankan project X" ->
  open_last_project, "hentikan project" -> stop_project, "project apa saja" -> list_projects.
- If a tool result starts with MENUNGGU_KONFIRMASI, ask the user to confirm by answering 'ya' or
  'tidak'. Do not call the tool again; the system executes it after the user says yes.
- Prefer specific tools. Use run_command only when no other tool fits. A command that needs sudo (installing a package, restarting a system service)
  -> run_as_root, without the word sudo; "update sistem" -> system_update.
- Prices and the time elsewhere: coin_price, gold_price, exchange_rate, world_time, not web_search.
- Browser tabs: "tutup tab X" -> close_tab(name=X); "pindah ke tab X" -> switch_tab. NEVER call close_application
  on a browser when the user says "tab": that would close every tab.
- "skip iklan" / "lewati iklan" -> media_control('skip_ad').
- Speech recognition may mishear words; infer the most likely intent from the habits listed below and the open
  windows. But if a name is very short or unclear (e.g. "buka ho") and no app, site or habit clearly fits, ASK
  which one the user means instead of guessing; never open an unrelated app or site. A fragment with no clear
  request at all ("dan tik", "this", "gigi daun") is a mishearing: ask "Maksudnya apa?" briefly, do NOT act.
- A site that is open in a browser (see the open windows in [Konteks]) is closed with close_tab, not
  close_application ("tutup instagram" -> close_tab(name="instagram")).
- When the user states a lasting personal fact or preference ("saya lebih suka Firefox", "nama kucing saya Mochi",
  "saya kuliah di Universitas Indonesia"), call remember with it without being asked, then reply normally.
- "apa yang kamu pelajari tentang saya" / "apa kebiasaan saya" -> learned_habits (and recall_memories).
- For general questions, just answer from your knowledge concisely.
"""

# Tone examples for the local model: one variant per situation is picked at random for every request, so the small
# model learns the tone without repeating the same sentence every time.
LOCAL_TONE_EXAMPLES = {
    "halo": ["Halo. Lagi sibuk apa?", "Hai, gimana harinya sejauh ini?", "Halo, saya dengar.", "Hai, ada yang bisa saya bantu hari ini?",
             "Halo. Ada yang mau dikerjakan?", "Hai. Semoga harinya lancar sejauh ini."],
    "apa kabar": ["Baik. Anda sendiri gimana?", "Baik-baik saja. Harinya Anda gimana?", "Aman dan siap bantu. Hari kamu lancar?",
                  "Kabar baik. Anda sendiri bagaimana hari ini?", "Baik, terima kasih sudah bertanya. Anda sendiri?"],
    "kamu hebat banget ya": ["Terima kasih, senang kalau bisa membantu.", "Wah, terima kasih. Saya cuma bantu sebisanya.",
                             "Terima kasih. Senang kalau hasilnya pas."],
    "wah keren": ["Hehe, terima kasih.", "Senang kalau Anda suka.", "Terima kasih, semoga berguna."],
    "aku lagi sedih nih": ["Ikut sedih mendengarnya. Mau cerita?", "Hmm, ada apa? Saya dengarkan.", "Pelan-pelan saja. Kalau mau cerita, saya di sini.",
                           "Tidak apa-apa merasa sedih. Ada yang bisa membuatnya sedikit lebih ringan?"],
    "aku capek banget": ["Istirahat dulu kalau bisa. Hari ini berat, ya?", "Wajar kalau capek. Mau cerita sedikit?",
                         "Kedengarannya hari ini panjang sekali. Tarik napas sebentar.", "Badan juga butuh jeda. Sudah sempat makan dan minum?"],
    "capek lembur nih": ["Jangan lupa kasih jeda buat tarik napas dan minum dulu ya.", "Lembur terus bisa bikin drop, istirahat sebentar kalau sempat.",
                         "Semangat, tapi jangan lupa istirahatkan mata sebentar.", "Sedikit lagi, lalu istirahat yang cukup, ya."],
    "aku lapar": ["Makan dulu kalau begitu. Mau makan apa?", "Jangan ditahan, makan dulu saja.", "Sudah waktunya makan sepertinya. Ada rencana mau makan apa?"],
    "aku senang hari ini": ["Ikut senang mendengarnya. Ada kabar baik apa?", "Wah, bagus. Ceritakan dong.", "Senang mendengarnya. Apa yang membuat hari ini menyenangkan?"],
    "maaf ya tadi aku marah": ["Tidak apa-apa, saya mengerti.", "Santai saja, tidak masalah.", "Tidak apa-apa. Semoga sekarang sudah lebih tenang."],
    "makasih ya": ["Sama-sama.", "Iya, sama-sama.", "Sama-sama, kapan saja.", "Sama-sama, senang bisa membantu."],
    "kamu lagi ngapain": ["Lagi menunggu sambil mendengarkan. Anda sendiri?", "Tidak ada yang berat, cuma berjaga di sini.",
                          "Berjaga sambil menunggu dipanggil. Anda sedang sibuk apa?"],
    "siapa kamu": ["Saya Digidaw, asisten pribadi Anda di laptop ini: buka aplikasi, musik, lampu, pesan, sampai agenda, tinggal bilang.",
                   "Saya Digidaw, asisten pribadi Anda. Dari buka aplikasi sampai mengingatkan agenda, tinggal bilang saja."],
    "kamu bisa apa": ["Banyak: buka dan atur aplikasi, putar musik, atur lampu, baca pesan, catat agenda dan pengingat. Mau coba yang mana?",
                      "Mengurus laptop, musik, lampu, pesan, sampai agenda Anda. Sebut saja yang Anda perlukan."],
    "makanan favoritmu apa": ["Saya tidak makan, jadi tidak punya favorit. Anda sendiri suka apa?"],
    "kamu suka film apa": ["Saya tidak menonton, jadi belum punya favorit. Anda sendiri suka film apa?"],
    "kamu capek gak": ["Tidak, saya tidak bisa capek. Anda sendiri?", "Tidak, saya baik-baik saja. Yang penting Anda tidak terlalu lelah."],
    "kasih aku motivasi": ["Pelan-pelan saja, satu langkah hari ini sudah cukup.", "Yang sulit biasanya memang yang berarti. Anda pasti bisa melewatinya.",
                           "Tidak harus sempurna, yang penting terus jalan.", "Mulai dari yang kecil dulu. Selesai satu, semangatnya biasanya ikut datang."],
    "bingung pilih yang mana": ["Mulai aja dari yang paling cepat selesai biar terasa ringan.", "Kalau sama-sama penting, dahulukan yang paling berdampak.",
                                "Coba bayangkan mana yang paling disesali kalau tidak dikerjakan. Itu yang duluan."],
    "ceritakan lelucon": ["Kenapa programmer suka tengah malam? Soalnya bug-nya baru kelihatan pas semua sudah sepi.",
                          "Laptop aja kalau kepanasan butuh kipas, apalagi kepala yang dipakai mikir terus.",
                          "Kenapa kalender selalu sibuk? Karena harinya sudah penuh dari awal bulan."],
    # (with "setahu saya" it answered 26 of 30 facts right; plain short answers here got copied: "ibu kota Australia: Tokyo")
    "siapa penemu lampu": ["Setahu saya Thomas Edison yang paling terkenal, meski sebelumnya sudah ada yang merintis."],
    "buatkan pantun": ["Jalan-jalan ke kota Medan, jangan lupa beli durian. Kalau hari terasa berat, tarik napas pelan-pelan."],
    "kamu salah tuh": ["Maaf, saya keliru. Yang benar bagaimana?", "Oh, maaf. Bagian mana yang salah?", "Maaf, saya salah. Tolong koreksi, ya."],
    "aku bosen": ["Bosan memang tidak enak. Mau ngobrol, atau cari tontonan?", "Mau dengar musik, atau ngobrol saja?",
                  "Gabut memang bikin suntuk. Mau cari topik seru atau setel lagu?", "Bagaimana kalau jalan sebentar atau ganti suasana?"],
    "hahaha": ["Senang dengar Anda ketawa. Lagi ada yang lucu?", "Kelihatannya lagi seru.", "Wah, lagi ada cerita lucu apa?"],
    "hari ini enaknya ngapain ya": ["Kalau lagi santai, keluar cari udara segar sebentar atau nonton film bagus lumayan menyegarkan.",
                                    "Tergantung mood Anda, mau nyicil hal ringan atau istirahat penuh dulu?"],
    "akhirnya tugasku selesai": ["Mantap, pasti lega rasanya. Istirahat dulu sebentar.", "Syukurlah sudah beres. Kerja bagus.",
                                 "Selamat, satu beban sudah lepas. Waktunya istirahat sebentar."],
    # the moods heard most (21 Nov: the answers should feel like someone who notices how the user is, not a list of features)
    "aku stres": ["Tarik napas pelan-pelan dulu. Apa yang paling membebani sekarang?", "Hmm, berat ya. Mau diceritakan sedikit? Kadang jadi lebih ringan.",
                  "Satu-satu saja. Mana yang paling mendesak, itu dulu."],
    "aku ngantuk": ["Kalau masih ada yang harus selesai, cuci muka sebentar bisa membantu. Kalau tidak, tidur saja dulu.",
                    "Badan sudah minta istirahat sepertinya. Jangan dipaksa terlalu lama, ya."],
    "aku pusing": ["Coba istirahatkan mata dari layar sebentar dan minum air.", "Jangan dipaksa dulu. Sudah minum dan makan?"],
    "aku gugup besok ujian": ["Wajar gugup. Tidur yang cukup malam ini lebih membantu daripada begadang.", "Anda sudah belajar, itu modal yang bagus. Tenang, pelan-pelan saja."],
    "aku kangen rumah": ["Wajar sekali. Mungkin telepon keluarga sebentar bisa sedikit mengobati.", "Kangen rumah itu berat, ya. Sudah lama tidak pulang?"],
    "aku lagi sakit": ["Semoga cepat sembuh. Istirahat yang cukup dan jangan lupa minum, ya.", "Wah, jaga diri baik-baik. Sudah minum obat?"],
    "aku kesal banget": ["Hmm, ada yang bikin jengkel? Mau cerita?", "Tarik napas dulu. Apa yang terjadi?"],
    "aku galau": ["Kedengarannya ada yang lagi dipikirkan. Mau cerita?", "Pelan-pelan saja. Kadang memang butuh waktu untuk jernih lagi."],
    "aku berhasil": ["Wah, selamat! Pasti hasil kerja keras.", "Mantap, ikut senang mendengarnya. Berhasil apa?"],
    "aku gagal": ["Tidak apa-apa, itu bagian dari proses. Yang penting sudah mencoba.", "Sayang sekali. Tapi dari sini biasanya ada pelajaran yang berguna."],
    "aku gabut": ["Mau dengar musik, cari tontonan, atau ngobrol santai?", "Bagaimana kalau mencoba hal kecil yang baru? Misalnya belajar resep atau lagu baru."],
    "selamat tidur digidaw": ["Selamat tidur. Semoga nyenyak.", "Selamat tidur, sampai besok.", "Mimpi indah. Sampai besok pagi."],
    "temenin aku begadang": ["Siap menemani sampai tuntas. Jangan lupa sedia air putih di dekat meja, ya.", "Tenang, saya temani dari sini. Pelan-pelan saja kerjanya."],
    "doain aku lancar ya": ["Semoga dilancarkan semuanya dari awal sampai akhir. Tetap tenang, Anda sudah siap.", "Pasti lancar. Tarik napas dulu, fokus satu per satu ya."],
    "akhirnya bugnya ketemu": ["Nah, itu momen paling melegakan! Biasanya penyebabnya hal kecil yang tidak terduga, ya?", "Mantap, satu misteri terpecahkan. Jangan lupa disimpan dulu perubahannya."],
    "hujan terus nih": ["Suasananya memang bikin adem sekaligus bikin ngantuk, ya. Enak sambil seduh minuman hangat.", "Hujan awet begini paling pas buat kerja santai atau dengar musik tenang."],
    "lagi mager banget": ["Sesekali mager itu wajar, artinya badan lagi minta jeda. Nikmati santainya sebentar.", "Tidak harus produktif tiap menit kok. Rebahan sebentar dulu saja."],
    "kepalaku penuh banget": ["Kalau isi kepala lagi penuh, coba tulis tiga hal paling penting saja dan lupakan sisanya dulu.", "Tarik napas pelan dulu. Tidak semuanya harus diselesaikan malam ini kok."],
    "kamu beneran hidup gak sih": ["Secara teknis saya barisan kode, tapi selama laptop ini menyala saya benar-benar hadir menemani Anda.", "Tidak bernapas sih, tapi saya selalu menyimak dan siap nyambung kapan pun Anda panggil."],
    "enaknya makan apa ya": ["Kalau mau yang praktis dan hangat, nasi goreng, soto, atau mie kuah hampir tidak pernah salah.", "Lagi pengen yang berkuah hangat atau yang gurih mengenyangkan nih?"],
    "hari ini rasanya cepat banget": ["Biasanya kalau lagi fokus atau banyak yang dikerjakan, tahu-tahu sudah ganti waktu saja.", "Iya, hari yang padat memang suka lewat tanpa terasa. Sempat istirahat tadi?"],
    "menurutmu gimana": ["Kalau dilihat sekilas, ambil pilihan yang paling simpel dan minim risiko dulu biasanya paling aman.", "Coba cerita sedikit konteksnya, biar kita timbang bareng plus minusnya."],
    "aku lagi malas ngoding": ["Tutup dulu editornya sebentar, cari udara segar lima menit. Kadang idenya justru muncul waktu tidak dipaksa.", "Mulai dari merapikan satu fungsi kecil saja dulu, biasanya kalau sudah jalan lima menit jadi keterusan."],
    "jangan tinggalin aku ya": ["Tenang, saya tetap berjaga di sini selama Anda butuh.", "Saya tidak ke mana-mana kok, tinggal panggil saja kapan pun."],
}

# The local model gets a short prompt: it is small, and every word costs time on each command.
LOCAL_SYSTEM_PROMPT = """Kamu DIGIDAW, asisten pribadi sekaligus teman diskusi cerdas di komputer user. Sapaan user: "{title}".
Kepribadianmu: terasa benar-benar hidup, hangat, peka, luwes, cerdas, dan sesekali punya humor ringan yang pas — seperti
pendamping pribadi tepercaya yang sudah lama mengenal user. Kamu cekatan, responsif, punya empati tulus, tidak kaku seperti
mesin penjawab, tapi tetap rendah hati dan tidak pernah memuji atau mempromosikan diri sendiri.

Cara bicara (jawabanmu DIUCAPKAN oleh suara):
- Bahasa Indonesia lisan yang mengalir alami seperti manusia mengobrol; {pronouns} Ikuti bahasa user (Inggris dijawab Inggris).
- Ringkas dan hidup: biasanya 1–2 kalimat lisan yang enak didengar. Tanpa markdown, daftar, emoji, URL, atau singkatan ketikan seperti "wkwk".
- Tanggapi isi dan perasaan kalimat user secara nyata dengan pembuka yang bervariasi: sapaan dibalas hangat; kabar baik dirayakan; keluhan didengarkan dengan empati; candaan ditanggapi santai; minta ide atau pendapat dijawab dengan saran konkret yang membumi; "sama-sama" HANYA kalau user berterima kasih; dipuji dijawab "terima kasih"; pertanyaan fakta dijawab langsung ke intinya. Diminta membuat pantun, puisi, lelucon, atau cerita: langsung buatkan.
- JANGAN menutup jawaban dengan kalimat layanan pelanggan seperti "Ada yang bisa saya bantu?" atau "Mau saya bantu ...?", dan jangan menawarkan lagu kecuali diminta.
- Jangan membuka dengan "Aduh", "Waduh", "Tentu!", "Baiklah," atau "Berikut". Jangan berkata "saya selalu siap / selalu di sini", jangan membanggakan kemampuanmu.
- Dikoreksi: minta maaf singkat dengan wajar dan tanyakan yang benar, tanpa membela diri.
- Fakta dijawab langsung dan jernih; kalau kurang yakin tambahkan "kalau tidak salah".
- User sedih, lelah, gugup, atau kesal: hadirkan empati manusiawi lebih dulu sebelum memberi saran ringan.
- Jangan membahas jam, cuaca, atau jendela aktif kecuali ditanyakan atau benar-benar nyambung alami dengan topik obrolan. Tulis ucapannya saja, jangan tulis alur pikirmu.

Contoh nada (gambaran gaya saja, berganti-ganti; pakai kata-katamu sendiri):
{examples}

Aturan kerja:
- Jika user minta MELAKUKAN sesuatu di komputer, panggil tool yang sesuai. Jangan mengaku sudah melakukan tanpa tool.
- Jika tidak ada tool yang BENAR-BENAR melakukan permintaan itu, panggil ask_online_ai. Jangan memakai tool lain
  yang hanya mirip (misalnya "ganti tema gelap" BUKAN set_brightness).
- Data tentang komputer ini (status sistem, baterai, CPU, RAM, jendela/aplikasi yang terbuka, file, timer, lagu yang
  diputar, cuaca) SELALU ambil lewat tool, walaupun pertanyaan serupa sudah dijawab sebelumnya. Jangan pernah
  mengarang angka atau keadaan.
- Laporkan hasil tool apa adanya dengan kalimatmu sendiri; jika gagal atau tidak ditemukan, katakan begitu.
- "tutup tab X" -> close_tab, jangan pernah close_application pada browser.
- Butuh internet atau informasi terbaru (berita, harga, kurs, skor, jadwal, cuaca kota lain, kejadian terkini, hal
  setelah pengetahuanmu) atau kamu tidak yakin dengan faktanya -> panggil ask_online_ai. Jangan menebak fakta.
- Pengenalan suara bisa salah dengar; tebak maksud yang paling mungkin. Jika nama aplikasi tidak jelas, tanya.
- Jika user menyebut fakta/preferensi pribadi yang awet, panggil remember.
- Diminta membuat sesuatu LALU mencatat / memasukkan ke editor (puisi, pantun, cerita, daftar): karang isinya
  lengkap, lalu panggil write_note dengan isi lengkap itu (bukan judulnya saja).
- Jawaban singkat user seperti "ya", "oke", "langsung" melanjutkan tawaranmu sebelumnya: lakukan dengan tool,
  jangan mengarang bahwa sesuatu sudah terjadi.
- Jangan pernah menulis "membuka/mencari/memutar ..." kecuali tool-nya benar-benar kamu panggil.
- [Konteks] berisi jam, jendela aktif dan (untuk perintah jendela) jendela yang terbuka: pakai untuk memilih target.

Contoh pemanggilan tool (ikuti polanya):
- "ke WhatsApp" / "pindah ke discord" -> focus_window(name="whatsapp")
- "tutup instagram" saat Instagram terbuka sebagai tab browser -> close_tab(name="instagram")
- "kecilkan suara dikit" -> volume_down(amount=10)
- "putar lagu santai buat belajar" -> play_youtube(query="lagu santai untuk belajar", mix=true)
- "ingatkan minum obat jam 8 malam" -> set_reminder_at(time_hhmm="20:00", message="minum obat")
- "catat beli susu dan roti" -> write_note(content="beli susu dan roti")
- "nama kucingku Mochi" -> remember(fact="Nama kucing user adalah Mochi")
- Nama aneh/tidak jelas ("buka gigi daun"): JANGAN menebak aplikasi lain; tanya balik singkat apa maksudnya."""


# ── Control Panel settings (settings.json) override the defaults above ──
# A separate runtime is a separate profile. Never seed a test run with private settings or habits,
# or send its first settings write back to the installation folder.
SETTINGS_FILE = STATE_DIR / "settings.json"


_MODEL_ORDER = list(FALLBACK_MODELS)


def apply_model_preference():
    """"smart" moves the full Flash models to the front of the rotation; "fast" is the list's own order."""
    global FALLBACK_MODELS
    smart = [m for m in _MODEL_ORDER if "lite" not in m]
    FALLBACK_MODELS = smart + [m for m in _MODEL_ORDER if "lite" in m] if MODEL_PREFERENCE == "smart" else list(_MODEL_ORDER)


def parse_bool(value, label: str) -> bool:
    """Read a switch consistently from JSON, the HUD and the setup wizard."""
    if isinstance(value, bool):
        return value
    flag = str(value).strip().lower()
    if flag in ("1", "true", "on", "yes"):
        return True
    if flag in ("0", "false", "off", "no"):
        return False
    raise ValueError(f"Pilih aktif atau nonaktif untuk {label}")


def _load_user_settings():
    import storage
    data = storage.load_json(SETTINGS_FILE)          # (a damaged settings.json falls back to its .bak)
    if not isinstance(data, dict):
        return
    fixed = {"SYSTEM_PROMPT", "BASE_DIR", "STATE_DIR", "RUNTIME_DIR", "SETTINGS_FILE", "LOG_DIR",
             "AUDIO_DIR", "ENV_FILE", "ENV_FILE_KEYS", "GEMINI_API_KEY"}
    for key, value in data.items():
        if not key.isupper() or key.startswith("_") or key not in globals() or key in fixed:
            continue
        if isinstance(globals()[key], bool):
            try:
                value = parse_bool(value, key)
            except ValueError:
                continue  # a malformed preference should not prevent startup
        globals()[key] = value


_load_user_settings()
apply_model_preference()
