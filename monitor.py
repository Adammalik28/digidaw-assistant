"""Proactive monitor: DIGIDAW speaks up on his own when the system needs attention."""
import os
import time
import threading

import psutil

import config
import local_llm
import oscompat
import pc_control
import system_control

T = config.USER_TITLE
BATTERY_LEVELS = (5, 10, 20)
COOLDOWN = 600   # seconds between repeated CPU warnings
RAM_REPEAT_AFTER = 3600     # the same memory warning is repeated at most hourly...
RAM_WORSE_BY = 3            # ...unless memory use climbed this many points since the last warning
RAM_CALM = 85               # below this the memory warning is reset
FAN_WARM_FOR = 40           # that warm for this long (a moment of work doesn't change the fan)
# A fan set low by hand that isn't enough is raised a step at a time, each after FAN_WARM_FOR more of the warmth; automatic only after the last
# step. Straight to automatic, the fan went from 5 percent to full at once with the CPU already at 83-94 degrees: 14 times by 11 Nov
FAN_STEPS = (35, 55)
FAN_AUTO_CELSIUS = 90       # this hot with the fan at the last step: automatic


def fan_step(warm: float, target: float | None):
    """What to do with a fan set by hand while the CPU stays warm: ("up", percent), ("auto", None), or None (not set by hand)."""
    if target is None:
        return None
    step = next((s for s in FAN_STEPS if s > target + 1), None)
    if step is None:
        return ("auto", None) if warm >= FAN_AUTO_CELSIUS or target < FAN_STEPS[-1] else None
    return "up", step


def steady_cpu_temperature(reads: int = 3, gap: float = 0.5, *, stop_below: float | None = None) -> float | None:
    """The lowest of a few readings: the level the CPU stays at. One reading catches a second of boost (90 degrees, back to 50 the next
    second, measured 11 Nov), and the fan was changed for that."""
    seen = []
    for i in range(reads):
        if i:
            time.sleep(gap)
        value = system_control.temperatures(gpu=False).get("cpu")
        if value:
            seen.append(value)
            # A single cool reading already rules out sustained heat this tick.
            if stop_below is not None and value < stop_below:
                break
    return min(seen) if seen else None
HOT_FOR = 60                # the CPU has to stay at config.HEAT_ALERT_CELSIUS this long (a short peak is normal)...
HOT_COOLDOWN = 1800         # ...and the warning is repeated at most every half hour
MAX_ESTIMATE_HOURS = 12     # longer battery estimates are noise (right after unplugging): not said
BT_OFFER_COOLDOWN = 900     # at most once per 15 min when Bluetooth earbuds/headphones connect
_bt_state = {"initialized": False, "sink": "", "last_offer": 0.0}


def _connected_bt_audio() -> tuple[str, str] | None:
    """Return (sink_name, friendly_device_label) when a PipeWire/PulseAudio Bluetooth sink is active, else None."""
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return None
    import json
    import shutil
    import subprocess
    if not shutil.which("pactl"):
        return None
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", "sinks"], capture_output=True, text=True, timeout=2)
        sinks = json.loads(out.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    for sink in sinks:
        name = str(sink.get("name") or "")
        if name.startswith("bluez_output."):
            props = sink.get("properties") or {}
            label = str(props.get("device.alias") or props.get("device.description") or sink.get("description") or "Headset Bluetooth").strip()
            return name, label
    return None


def check_bluetooth_trigger(announce, current_bt="AUTO", state: dict | None = None) -> bool:
    """When a Bluetooth audio sink newly connects while the user is present and no media plays, offer to resume music."""
    st = _bt_state if state is None else state
    bt = _connected_bt_audio() if current_bt == "AUTO" else current_bt
    sink_id, label = bt if bt else ("", "")
    if not st.get("initialized"):
        st["initialized"] = True
        st["sink"] = sink_id
        return False
    prev = st.get("sink", "")
    st["sink"] = sink_id
    if not sink_id or sink_id == prev:
        return False
    now = time.time()
    if now - st.get("last_offer", 0.0) < BT_OFFER_COOLDOWN:
        return False
    try:
        import pc_control
        if now - getattr(pc_control, "_bt_command_at", 0.0) < 25.0:
            return False
    except Exception:
        pass
    try:
        import habits
        import media
        import persona
        import presence
        import safety
        import sleep_assistant
        if presence.is_away() or presence.busy_reason() or sleep_assistant.asleep() or safety.has_pending():
            return False
        snap = media.snapshot()
        if snap.get("playing"):
            return False
        has_music = bool(snap.get("title") or media._last_query() or habits.favourites("music"))
        if not has_music:
            return False
        asking = persona._pronouns(f"{label} tersambung, {T}. Mau sekalian saya lanjutkan musiknya?")
        decline = lambda: persona._pick([f"Baik, {T}.", f"Oke, tidak usah dulu, {T}."])

        def _resume_or_fav():
            if snap.get("title") or media._last_query():
                return media.media_control("play")
            favs = habits.favourites("music")
            return media.play_youtube(favs[0], mix=True) if favs else media.media_control("play")

        safety.guard(f"melanjutkan musik di {label}", _resume_or_fav, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        if announce(asking, "info", listen=config.FOLLOWUP_SECONDS, push=False):
            st["last_offer"] = now
            return True
        safety.cancel()
    except Exception:
        pass
    return False


def start(announce):
    """announce(text, level) is called for every alert (speaks + shows on the HUD)."""
    if not config.PROACTIVE_ALERTS:
        return
    import scheduler
    step = _make_step(announce)
    scheduler.every("system-monitor", config.MONITOR_INTERVAL, step, async_io=True, lane="fast")


def _top_process(by: str) -> str:
    procs = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            info = getattr(p, "info", None) or {}
            name = str(info.get("name") or "")
            mem = info.get("memory_info")
            if not name or name in ("System Idle Process", "System") or p.pid == os.getpid():
                continue
            if by == "cpu":
                p.cpu_percent(None)
            procs.append((p, name, mem))
        except (psutil.Error, KeyError):
            continue
    if by == "cpu":
        time.sleep(1.0)
        scored = []
        for p, name, _ in procs:
            try:
                scored.append((p.cpu_percent(None), name))
            except (psutil.Error, KeyError):
                continue
    else:
        scored = [(mem.rss, name) for _, name, mem in procs if mem is not None]
    return max(scored)[1].removesuffix(".exe") if scored else "tidak diketahui"


def _remaining(battery) -> str:
    secs = battery.secsleft
    if secs in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED) or secs <= 0 \
            or secs > MAX_ESTIMATE_HOURS * 3600:
        return ""
    hours, minutes = divmod(secs // 60, 60)
    return f", perkiraan sisa {hours} jam {minutes} menit" if hours else f", perkiraan sisa {minutes} menit"


def _make_step(announce):
    """Create a stateful single-tick monitor runner (shared by scheduler.every and legacy _loop)."""
    start_bat = psutil.sensors_battery()
    st = {
        "last_plugged": None,
        "alerted_levels": set(),
        # already plugged in and (almost) full when Digidaw starts: this charge was announced before
        "full_announced": bool(start_bat and start_bat.power_plugged and start_bat.percent >= 95),
        "cpu_high": 0,
        "ram_high": 0,
        "cpu_hot": 0,
        "fan_warm": 0,
        "last_cpu_alert": 0.0,
        "last_ram_alert": 0.0,
        "last_hot_alert": 0.0,
        "last_ram_level": 0.0,
        "disk_alerted": False,
    }
    psutil.cpu_percent(None)

    def _step():
        try:
            battery = psutil.sensors_battery()
            if battery:
                pct = battery.percent
                if st["last_plugged"] is not None and battery.power_plugged != st["last_plugged"]:
                    if battery.power_plugged:
                        announce(f"Pengisi daya terhubung. Baterai {pct:.0f} persen, {T}.", "info")
                        st["alerted_levels"].clear()
                        st["full_announced"] = pct >= 95       # plugged in when already full: nothing to announce
                    else:   # the estimate isn't settled yet at this moment ("968 jam"): only the percentage
                        announce(f"Pengisi daya dicabut. Baterai {pct:.0f} persen, {T}.", "info")
                        st["full_announced"] = False
                st["last_plugged"] = battery.power_plugged
                if not battery.power_plugged:
                    for level in BATTERY_LEVELS:
                        if pct <= level and level not in st["alerted_levels"]:
                            st["alerted_levels"].update(l for l in BATTERY_LEVELS if l >= level)
                            announce(f"Peringatan, {T}: baterai tinggal {pct:.0f} persen{_remaining(battery)}. "
                                     "Sebaiknya segera sambungkan pengisi daya.", "warning")
                            break
                elif pct >= 100 and not st["full_announced"]:
                    st["full_announced"] = True
                    announce(f"Baterai sudah terisi penuh, {T}.", "info")

            cpu = psutil.cpu_percent(None)
            st["cpu_high"] = st["cpu_high"] + 1 if cpu >= 90 else 0
            if st["cpu_high"] * config.MONITOR_INTERVAL >= 60 and time.time() - st["last_cpu_alert"] > COOLDOWN:
                st["last_cpu_alert"] = time.time()
                announce(f"{T}, CPU bekerja {cpu:.0f} persen lebih dari satu menit. "
                         f"Penyebab terbesar: {_top_process('cpu')}.", "warning")

            warm = config.FAN_SAFE_CELSIUS and steady_cpu_temperature(stop_below=config.FAN_SAFE_CELSIUS)
            st["fan_warm"] = st["fan_warm"] + 1 if warm and warm >= config.FAN_SAFE_CELSIUS else 0
            if st["fan_warm"] * config.MONITOR_INTERVAL >= FAN_WARM_FOR:
                target = pc_control.fan_target()
                step = fan_step(warm, target)
                if step:
                    st["fan_warm"] = 0                     # the next step only after as long again
                if step and step[0] == "up":
                    pc_control.fan_speed(step[1])
                    print(f"[kipas] CPU {warm:.0f} derajat dengan kipas {target:.0f} persen: dinaikkan ke {step[1]} persen")
                    if target < FAN_STEPS[0]:        # said once, at the first step; the rest goes on quietly
                        announce(f"{T}, CPU sudah {warm:.0f} derajat, jadi kipasnya saya naikkan pelan-pelan ke {step[1]} persen.", "info")
                elif step:
                    pc_control.fan_speed(auto=True)
                    announce(f"{T}, CPU masih {warm:.0f} derajat walau kipas {target:.0f} persen, jadi kipas saya kembalikan ke otomatis.", "warning")

            heat = config.HEAT_ALERT_CELSIUS and system_control.temperatures(gpu=False).get("cpu")
            st["cpu_hot"] = st["cpu_hot"] + 1 if heat and heat >= config.HEAT_ALERT_CELSIUS else 0
            if st["cpu_hot"] * config.MONITOR_INTERVAL >= HOT_FOR and time.time() - st["last_hot_alert"] > HOT_COOLDOWN:
                st["last_hot_alert"] = time.time()
                announce(f"{T}, CPU sudah {heat:.0f} derajat lebih dari semenit. Pemakai terbesar: "
                         f"{_top_process('cpu')}. Pastikan lubang ventilasi laptop tidak tertutup.", "warning")

            ram = psutil.virtual_memory().percent
            st["ram_high"] = st["ram_high"] + 1 if ram >= 92 else 0
            if ram < RAM_CALM:
                st["last_ram_level"] = 0.0                 # memory freed up: a new shortage will be announced again
            repeat_ok = time.time() - st["last_ram_alert"] > RAM_REPEAT_AFTER or ram >= st["last_ram_level"] + RAM_WORSE_BY
            if st["ram_high"] * config.MONITOR_INTERVAL >= 40 and (not st["last_ram_level"] or repeat_ok):
                st["last_ram_alert"], st["last_ram_level"] = time.time(), ram
                announce(f"{T}, memori hampir penuh ({ram:.0f} persen). "
                         f"Pemakai terbesar: {_top_process('ram')}.", "warning")

            # Decide whether to unload before considering a costly runner restart.
            local_llm.maybe_manage_vram()
            local_llm.tidy_runner()
            check_bluetooth_trigger(announce)

            if not st["disk_alerted"]:
                free_gb = psutil.disk_usage(oscompat.system_disk()).free / 1024 ** 3
                if free_gb < 5:
                    st["disk_alerted"] = True
                    announce(f"{T}, ruang {oscompat.SYSTEM_DISK_NAME} tinggal {free_gb:.1f} GB. "
                             "Saya sarankan menjalankan protokol bersih.", "warning")
        except Exception:
            pass

    return _step


def _loop(announce):
    step = _make_step(announce)
    while True:
        time.sleep(config.MONITOR_INTERVAL)
        step()
