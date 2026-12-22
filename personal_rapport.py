"""
Personal Rapport & Emotional Empathy Module for Digidaw ("Memori Personal & Emosional").
Provides human-like empathy, comfort actions, contextual memory, and proactive note deadline tracking.
"""
import datetime
import os
import re
from pathlib import Path

import config
import media
import memory
import persona
import safety
import smarthome

T = config.USER_TITLE


# ───────────────────────────── 1. EMOTIONAL EMPATHY ─────────────────────────────

def _get_favorite_music() -> str | None:
    """Check memory for favorite band, artist, or music genre."""
    try:
        facts = memory.all_facts()
        for f in facts:
            low = f.lower()
            m = re.search(r"(?:lagu|musik|band|artis|penyanyi)\s+(?:favorit|kesukaan|yang disukai)(?:ku| saya)?\s+(?:adalah\s+)?([^\n.,;]+)", low)
            if m:
                return m.group(1).strip()
            m2 = re.search(r"(?:suka|senang)\s+(?:lagu|musik|dengar)\s+([^\n.,;]+)", low)
            if m2 and not any(neg in low for neg in ("tidak", "nggak", "gak", "bukan")):
                return m2.group(1).strip()
    except Exception:
        pass
    return None


def handle_emotion(text: str) -> str:
    """Provide warm, human-like empathy and offer real relaxation actions when the user shares their feeling."""
    low = text.lower().strip()
    fav_music = _get_favorite_music()
    music_query = fav_music if fav_music else "relaxing acoustic guitar instrumental"
    music_name = f"lagu {fav_music}" if fav_music else "musik akustik santai"

    # 1. FATIGUE / CAPEK / LELAH
    if re.search(r"\b(?:capek|lelah|letih|penat|cape)\b", low):
        def _relax_fatigue():
            actions = []
            try:
                if smarthome.has_lamps():
                    smarthome.handle_action("scene", "santai")
                    actions.append("lampu kamar diatur ke mode santai")
            except Exception:
                pass
            try:
                media.play_youtube(music_query)
                actions.append(f"{music_name} mulai diputar")
            except Exception:
                pass
            act_str = f"{', '.join(actions)}. " if actions else ""
            return f"{act_str}Silakan istirahat sejenak, {T}. Tubuh Anda butuh jeda."

        asking = persona._pick([
            f"Hari ini memang terasa capek ya, {T}. Mau lampu aku redupkan ke mode santai dan putarkan {music_name}?",
            f"Kalau lagi lelah, jangan dipaksa terus ya, {T}. Mau aku nyalakan suasana santai sambil memutar {music_name}?",
            f"Capek ya, {T}? Mau kubikinkan suasana santai dengan lampu redup dan {music_name}?"
        ])
        decline = lambda: persona._pick([
            f"Oke, nggak apa-apa, {T}. Istirahat sebentar aja kalau sempat ya.",
            f"Baik, aku biarkan dulu. Pelan-pelan saja ngerjainnya ya, {T}.",
        ])
        safety.guard("suasana santai & musik relaksasi", _relax_fatigue, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        return persona.speak(safety.question())

    # 2. HEADACHE / PUSING
    if re.search(r"\b(?:pusing|mumet|sakit kepala|migrain)\b", low):
        def _relax_headache():
            actions = []
            try:
                if smarthome.has_lamps():
                    smarthome.handle_action("scene", "santai")
                    actions.append("lampu kamar diredupkan")
            except Exception:
                pass
            try:
                if media.is_playing():
                    media.media_control("pause")
                    actions.append("musik dihentikan")
            except Exception:
                pass
            act_str = f"{', '.join(actions)}. " if actions else ""
            return f"{act_str}Silakan pejamkan mata sejenak, {T}. Jangan menatap layar dulu."

        asking = persona._pick([
            f"Pusing ya, {T}? Jangan terlalu memaksakan diri di depan layar. Mau aku redupkan lampu dan hentikan suara biar bisa istirahat sebentar?",
            f"Wah, kalau kepala lagi pusing sebaiknya rehat sebentar, {T}. Mau kubuatkan suasana hening dan lampu redup buat istirahat?",
            f"Jangan menatap layar kelamaan kalau lagi pusing, {T}. Mau aku redupkan lampu dan jeda suara biar lebih tenang untuk istirahat?"
        ])
        decline = lambda: persona._pick([
            f"Baik, aku biarkan dulu, {T}. Jangan lupa jauhkan mata dari layar sebentar ya.",
            f"Oke, nggak usah diubah dulu. Kurangi cahaya layarnya kalau masih terasa berat ya, {T}.",
        ])
        safety.guard("suasana hening untuk istirahat pusing", _relax_headache, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        return persona.speak(safety.question())

    # 3. STRESS / TERTEKAN / BEBAN
    if re.search(r"\b(?:stres|stress|beban|tertekan)\b", low):
        def _relax_stress():
            try:
                if smarthome.has_lamps():
                    smarthome.handle_action("color", "putih hangat")
                    smarthome.handle_action("brightness", "40")
            except Exception:
                pass
            try:
                media.play_youtube("lofi hip hop radio beats to relax study to")
            except Exception:
                pass
            return f"Alunan musik lofi santai sudah saya putarkan, {T}. Luangkan waktu sejenak untuk menenangkan pikiran."

        asking = persona._pick([
            f"Tarik napas pelan dulu, {T}. Bebannya nggak harus selesai semuanya hari ini kok. Mau aku putarkan musik relaksasi dan bikin lampu lebih hangat?",
            f"Kalau lagi stres, berhenti sejenak dan tarik napas dalam dulu ya, {T}. Mau aku putarkan lofi tenang dan redupkan lampunya?",
            f"Kedengarannya hari ini lagi berat banget ya, {T}. Tarik napas sebentar—mau aku bantu atur lampu hangat dan putar musik santai?"
        ])
        decline = lambda: persona._pick([
            f"Oke, nggak apa-apa, {T}. Tarik napas sebentar ya, nggak usah buru-buru.",
            f"Baik, nggak aku ubah dulu. Pelan-pelan saja satu per satu ya, {T}.",
        ])
        safety.guard("musik relaksasi anti stres", _relax_stress, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        return persona.speak(safety.question())

    # 4. SADNESS / GALAU / BAD MOOD / KECEWA
    if re.search(r"\b(?:sedih|galau|bad mood|down|kecewa|patah hati)\b", low):
        def _comfort_sadness():
            try:
                media.play_youtube(music_query)
            except Exception:
                pass
            return f"Musik yang menenangkan sudah saya putarkan, {T}. Jika butuh teman bicara, katakan saja."

        asking = persona._pick([
            f"Saya di sini kalau {T} lagi pengen cerita atau sekadar ditemani. Mau aku putarkan {music_name}?",
            f"Ikut sedih dengarnya, {T}. Kalau mau cerita boleh banget, atau mau aku putarkan {music_name} biar lebih tenang?",
            f"Hari yang berat ya, {T}? Mau aku temani dengan {music_name} atau kamu lebih suka mengobrol dulu?"
        ])
        decline = lambda: persona._pick([
            f"Nggak apa-apa, aku tetap di sini kalau butuh teman ngobrol, {T}.",
            f"Baik, aku temani diam-diam saja di sini ya, {T}.",
        ])
        safety.guard("musik penenang suasana hati", _comfort_sadness, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        return persona.speak(safety.question())

    # 5. BOREDOM / GABUT / JENUH
    if re.search(r"\b(?:bosan|bosen|gabut|jenuh|mager)\b", low):
        asking = persona._pick([
            f"Lagi jenuh ya, {T}? Mau dibacakan berita teknologi, disetel lagu seru, atau ngobrol santai aja?",
            f"Gabut nih ceritanya, {T}? Mau coba dengar musik, cek kabar hari ini, atau diskusi hal ringan?",
            f"Kalau lagi bosan, mau aku putarkan playlist seru atau kita cari tontonan menarik, {T}?",
            f"Lagi mager banget ya, {T}? Santai saja dulu — mau ditemani musik ringan atau ngobrol santai?",
        ])
        return persona.speak(asking)

    # 6. JOY / ACCOMPLISHMENT / RELIEF ("akhirnya selesai", "berhasil", "senang banget", "lega")
    if re.search(r"\b(?:senang|bahagia|lega|berhasil|sukses|lulus|kelar|beres|selesai|ketemu)\b", low):
        return persona.speak(persona._pick([
            f"Wah, ikut senang dengarnya, {T}! Pasti lega sekali rasanya setelah diusahakan. Jangan lupa istirahat sebentar ya.",
            f"Mantap sekali, {T}! Satu beban sudah tuntas — kerja bagus hari ini.",
            f"Syukurlah sudah beres, {T}! Rasanya pasti plong banget, waktunya tarik napas santai.",
            f"Keren, {T}! Hasil kerja keras memang tidak bohong. Mau lanjut santai dulu sekarang?",
        ]))

    # 7. INSOMNIA / CAN'T SLEEP ("saya tidak bisa tidur", "susah tidur", "insomnia")
    if re.search(r"\b(?:(?:tidak|nggak|enggak|gak|ga|belum)\s+bisa\s+tidur|(?:susah|sulit)\s+tidur|insomnia)\b", low):
        def _calm_insomnia():
            actions = []
            try:
                if smarthome.has_lamps():
                    smarthome.handle_action("scene", "tidur")
                    actions.append("lampu kamar sudah diredupkan")
            except Exception:
                pass
            try:
                media.play_youtube("gentle rain ambient sleep sound")
                actions.append("suara hujan lembut mulai diputar")
            except Exception:
                pass
            act_str = f"{', '.join(actions).capitalize()}. " if actions else ""
            return f"{act_str}Coba pejamkan mata santai tanpa dipaksa, {T}."

        asking = persona._pick([
            f"Belum bisa tidur ya, {T}? Jangan dipaksa—coba jauhkan layar dulu dan tarik napas pelan. Mau aku redupkan lampu lalu putarkan suara hujan lembut?",
            f"Susah tidur memang nggak enak ya, {T}. Mau kubuatkan suasana tenang dengan lampu redup dan suara hujan pelan biar tubuh lebih rileks?",
            f"Pikiran masih jalan terus ya, {T}? Tarik napas empat detik lalu embuskan perlahan—mau aku bantu redupkan lampu dan putar pengantar tidur yang tenang?",
        ])
        decline = lambda: persona._pick([
            f"Oke, nggak apa-apa, {T}. Istirahatkan mata dari layar dulu saja ya, aku tetap di sini kalau butuh sesuatu.",
            f"Baik, aku biarkan seperti sekarang, {T}. Rebahan santai saja dulu, nanti kantuknya datang pelan-pelan.",
        ])
        safety.guard("suasana tenang pengantar tidur", _calm_insomnia, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        return persona.speak(safety.question())

    # 8. SLEEPINESS ("ngantuk banget", "mata berat")
    if re.search(r"\b(?:ngantuk|mengantuk|mata berat)\b", low):
        hour = datetime.datetime.now().hour
        if hour >= 21 or hour < 5:
            return persona.speak(persona._pick([
                f"Kalau mata sudah berat di jam segini, jangan dipaksa lagi ya, {T}. Tinggal bilang 'saya ingin tidur' kalau mau aku matikan lampu dan layarnya.",
                f"Badan sudah minta istirahat tuh, {T}. Kalau tidak ada yang mendesak, yuk istirahat saja — bilang 'saya ingin tidur' nanti aku siapkan kamarnya.",
                f"Sudah malam juga, {T}, wajar sekali kalau mengantuk. Simpan dulu kerjaannya biar besok lanjut dalam keadaan segar.",
            ]))
        return persona.speak(persona._pick([
            f"Jam segini memang jam rawan ngantuk, {T}. Coba berdiri sebentar, cuci muka, atau minum air dingin biar segar lagi.",
            f"Kalau mata mulai berat, istirahatkan pandangan dari layar 5 menit dulu ya, {T}. Regangkan bahu sedikit lumayan membantu.",
        ]))

    # 8. HUNGER / THIRST ("lapar", "laper", "belum makan", "haus")
    if re.search(r"\b(?:lapar|laper|keroncongan|belum makan|haus)\b", low):
        hour = datetime.datetime.now().hour
        meal = "sarapan" if 5 <= hour < 10 else "makan siang" if 11 <= hour < 15 else "makan malam" if 17 <= hour < 21 else "cari camilan hangat"
        if "haus" in low and "lapar" not in low and "laper" not in low:
            return persona.speak(persona._pick([
                f"Jangan ditahan hausnya, {T}. Ambil minum dulu sebentar biar tenggorokan dan fokusnya segar lagi.",
                f"Yuk minum air putih dulu sebentar, {T}, kerjaannya tidak bakal lari kok.",
            ]))
        return persona.speak(persona._pick([
            f"Jangan ditahan laparnya, {T} — waktunya {meal} dulu biar tenaganya balik lagi.",
            f"Perut kosong bikin susah fokus lho, {T}. Yuk {meal} dulu sebentar, nanti kita lanjut lagi.",
            f"Istirahat buat {meal} dulu saja, {T}. Aku tungguin di sini sampai selesai makan.",
        ]))

    # 9. FRUSTRATION / ANNOYANCE ("kesal", "sebel", "jengkel", "bete")
    if re.search(r"\b(?:kesal|kesel|sebel|jengkel|emosi|bete|bt)\b", low):
        return persona.speak(persona._pick([
            f"Tarik napas pelan dulu, {T}. Wajar banget kok kalau kesal — menjauh sebentar dari layar kadang bikin kepala jauh lebih adem.",
            f"Kedengarannya ada yang bikin jengkel banget ya, {T}. Kalau mau cerita atau numpahin unek-unek, aku dengerin.",
            f"Tenang dulu sebentar ya, {T}. Minum air seteguk dulu, jangan biarkan mood hari ini rusak terus.",
        ]))

    # 10. ANXIETY / NERVOUSNESS / OVERTHINKING ("gugup", "deg-degan", "cemas", "overthinking")
    if re.search(r"\b(?:gugup|deg[- ]?degan|grogi|cemas|khawatir|overthinking)\b", low):
        return persona.speak(persona._pick([
            f"Tarik napas dalam pelan-pelan ya, {T}. Rasa gugup itu wajar karena {T} peduli — fokus ke satu langkah paling dekat saja dulu.",
            f"Tenang, {T}, tidak perlu dipikirkan semuanya sekaligus. Ambil satu hal yang bisa dikendalikan sekarang, sisanya pelan-pelan.",
            f"Aku yakin {T} sudah menyiapkan sebaik mungkin. Tarik napas tenang, jalani satu per satu ya.",
        ]))

    return persona.speak(persona._pick([
        f"Saya mengerti, {T}. Kabari aja kalau ada yang bisa bikin kamu lebih nyaman.",
        f"Kedengarannya lagi nggak enteng ya, {T}. Bilang saja kalau ada yang bisa kubantu."
    ]))


# ───────────────────────────── 2. NOTE DEADLINE & CONTEXT TRACKER ─────────────────────────────

def _notes_dir() -> Path:
    import system_control
    return system_control._notes_dir()


def extract_note_deadlines() -> list[dict]:
    """Scan all note text files for deadlines and upcoming task dates."""
    import agenda
    folder = _notes_dir()
    if not folder.is_dir():
        return []

    results = []
    today = datetime.date.today()

    for path in sorted(folder.glob("*.txt"), key=os.path.getmtime, reverse=True):
        title = path.stem.replace("_", " ")
        try:
            content = path.read_text(encoding="utf-8")
        except Exception:
            continue

        for line in content.splitlines():
            line_str = line.strip()
            if not line_str:
                continue

            # Check if line mentions task/deadline keywords
            if re.search(r"\b(?:deadline|tugas|kumpul(?:kan)?|ujian|kuis|pr|project|proyek|laporan|bayar|sidang|presentasi)\b",
                         line_str, re.IGNORECASE):
                # Search for Indonesian date phrases
                m = re.search(r"(?:tanggal|tgl)\s+\d+(?:\s+[a-zA-Z]+)?|\d+\s+(?:januari|februari|maret|april|mei|juni|juli|agustus|september|oktober|november|desember)|\bbesok\b|\blusa\b",
                              line_str, re.IGNORECASE)
                if m:
                    parsed_date, _ = agenda.parse_date(m.group(0))
                    if parsed_date:
                        days_left = (parsed_date - today).days
                        # Only care about current or upcoming deadlines (-1 means yesterday, 0 today, >0 future)
                        if -1 <= days_left <= 60:
                            clean_task = re.sub(r"^(?:[-*•]\s*|\d+[.)]\s*)", "", line_str).strip()
                            results.append({
                                "task": clean_task,
                                "date": parsed_date,
                                "date_str": m.group(0),
                                "days_left": days_left,
                                "note": title,
                                "path": str(path)
                            })

    # Sort by urgency (soonest deadline first)
    results.sort(key=lambda x: x["days_left"])
    return results


def check_deadlines() -> str:
    """User asks "ada deadline apa saja", "cek deadline saya", "ingatkan tugas dari catatan"."""
    import hud_server
    deadlines = extract_note_deadlines()

    if not deadlines:
        return persona.speak(f"Saya tidak menemukan tenggat tugas di catatan Anda, {T}.")

    today_items = [d for d in deadlines if d["days_left"] == 0]
    soon_items = [d for d in deadlines if 1 <= d["days_left"] <= 3]
    later_items = [d for d in deadlines if d["days_left"] > 3]

    parts = []
    if today_items:
        t_tasks = "; ".join(f"'{item['task']}'" for item in today_items)
        parts.append(f"Perhatian: Hari ini ada deadline untuk {t_tasks}.")

    if soon_items:
        for item in soon_items:
            days = item["days_left"]
            left_str = "besok" if days == 1 else "lusa" if days == 2 else f"{days} hari lagi"
            parts.append(f"Di catatan '{item['note']}', ada '{item['task']}' yang tinggal {left_str} ({item['date'].strftime('%d %B')}).")

    if later_items and not today_items and not soon_items:
        first = later_items[0]
        parts.append(f"Deadline terdekat berikutnya adalah '{first['task']}' dalam {first['days_left']} hari ({first['date'].strftime('%d %B')}).")

    # If there are items soon, offer to open the note manager
    if soon_items or today_items:
        def _open_notes_act():
            hud_server.open_notes()
            return f"Pengelola catatan sudah saya buka, {T}."

        asking = " ".join(parts) + f" Mau saya buka jendela pengelola catatan sekarang, {T}?"
        decline = lambda: persona._pick([
            f"Oke, pengelola catatannya belum aku buka dulu, {T}.",
            f"Baik, nanti bisa bilang lagi kalau mau dibuka ya, {T}.",
        ])
        safety.guard("buka pengelola catatan", _open_notes_act, always=True, proactive_offer=True, asking=asking, on_cancel=decline)
        return persona.speak(safety.question())

    return persona.speak(" ".join(parts))


def urgent_deadline_alert() -> str | None:
    """Returns a short proactive alert line if there's an urgent deadline (0-3 days left) for briefings."""
    try:
        deadlines = extract_note_deadlines()
        urgent = [d for d in deadlines if 0 <= d["days_left"] <= 3]
        if urgent:
            item = urgent[0]
            days = item["days_left"]
            left_str = "hari ini" if days == 0 else "besok" if days == 1 else f"{days} hari lagi"
            return f"Pengingat catatan: Ada '{item['task']}' yang deadlinenya {left_str}!"
    except Exception:
        pass
    return None
