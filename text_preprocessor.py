"""
Text Normalization & Preprocessing for Digidaw NLP.
Handles sentence cleaning, title corrections, and Indonesian slang / compound command splitting.
"""
import re
import config

OTHER_TITLES = r"sir|tuan|king|bos|boss|master|kak|mas|pak|madam|nyonya|tuanku"

# Compound commands in one sentence ("buka firefox dan cari instagram")
COMPOUND_JOINED = (
    r"\s+(?:dan|lalu|terus|kemudian|habis itu|setelah itu|sesudah itu|and then|then)\s+"
    r"(?=(?:buka|tutup|putar|putarkan|mainkan|setel|cari|carikan|search|atur|set|naikkan|turunkan|"
    r"kecilkan|besarkan|keraskan|pelankan|matikan|nyalakan|hidupkan|aktifkan|nonaktifkan|redupkan|"
    r"terangkan|gelapkan|ubah|ganti|jalankan|jalanin|bisukan|rapikan|susun|sambungkan|hubungkan|"
    r"putuskan|ambil|tangkap|ketik|ketikkan|ketikin|tulis|catat|kunci|pindah|pindahkan|pindahin|minimize|"
    r"maximize|screenshot|jeda|pause|lanjutkan|stop|hentikan|kirim|mute|unmute|simpan|salin|"
    r"pasang|ingatkan|ingetin|kabari|kabarin|tempel|paste|(?:mode )?jangan ganggu|"
    r"(?:volume|suara|kecerahan|brightness|kipas)(?: layar)? (?:ke |jadi |di )?\d+|"
    r"timer \d+|alarm (?:jam|pukul))\b)"
)

COMPOUND_BARE = (
    r"(?:buka|tutup) \S|(?:lanjutkan|lanjut|jeda|pause|hentikan|putar|putarkan|setel) "
    r"(?:musik|musiknya|lagu|lagunya|video|videonya|pemutaran)\b|"
    r"(?:matikan|nyalakan|hidupkan) (?:lampu|musik|lagu|bluetooth|wi ?fi|(?:mode )?jangan ganggu)\b|"
    r"pindah ke (?:workspace|ws)\b"
)

# Shared with the clock and agenda. Treat a spoken percentage as one number,
# so "tiga puluh lima" never becomes three separate arguments.
_UNITS = {"nol": 0, "satu": 1, "se": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7,
          "delapan": 8, "sembilan": 9, "sepuluh": 10, "sebelas": 11, "seratus": 100}
_DIGIT = r"(?:satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan)"
NUMBER_WORDS_PATTERN = (rf"(?:{_DIGIT} puluh(?: {_DIGIT})?|(?:dua|tiga|empat|lima|enam|tujuh|delapan|sembilan) belas|"
                        rf"sepuluh|sebelas|nol|{_DIGIT})")


def parse_number(text: str) -> float:
    text = text.strip().lower().replace(",", ".")
    try:
        return float(text)
    except ValueError:
        pass
    m = re.fullmatch(r"(\w+) puluh(?: (\w+))?", text)
    if m:
        return _UNITS.get(m[1], 0) * 10 + _UNITS.get(m[2] or "nol", 0)
    m = re.fullmatch(r"(\w+) belas", text)
    if m:
        return 10 + _UNITS.get(m[1], 0)
    return _UNITS.get(text, 0)


_LEVEL = re.compile(
    r"(?P<prefix>(?:(?:atur|set|setel|ubah|naikkan|naikan|nai kan|turunkan|kecilkan|besarkan|keraskan|pelankan|"
    r"kurangi|tambah|redupkan|terangkan) )?"
    r"(?:(?:vol|volume|suara)(?: mikrofon| mic| mike)?|(?:kecerahan|terang|brightness)(?: layar| lampu keyboard)?|"
    r"kipas|fan|lampu|layar)(?:nya)? (?:ke |jadi |menjadi |sampai |hingga |di |pada |sebanyak |sebesar )?)?"
    rf"(?P<number>seratus|{NUMBER_WORDS_PATTERN}|\d+(?:[.,]\d+)?) ?(?P<unit>persen|%)"
)
# Keep the decimal separator in a percentage until the whole value is known.
# Otherwise "5.0%" becomes "5 0%" and the split-digit correction turns it into 50%.
_PUNCTUATION = re.compile(r"(?<=\d)([.,])(?=\d+\s*(?:%|persen\b))|[.,!?;:]+")


def invalid_level(normalized: str) -> bool:
    """The hardware controls accept whole percentages from 0 through 100."""
    match = _LEVEL.fullmatch(normalized)
    if not match:
        return False
    value = parse_number(match["number"])
    return not (0 <= value <= 100 and value == int(value))


def _normalize_level(text: str) -> str:
    """Only rewrite complete level commands or a bare percentage, leaving notes and search terms alone."""
    if not text.endswith(("persen", "%")):
        return text
    match = _LEVEL.fullmatch(text)
    if not match:
        return text
    prefix = re.sub(r"^(?:nai kan|naikan) ", "naikkan ", match["prefix"] or "")
    prefix = re.sub(r"\bvol\b", "volume", prefix)
    number = parse_number(match["number"])
    if not (0 <= number <= 100 and number == int(number)):
        return text
    unit = " persen" if match["unit"] == "persen" else "%"
    return f"{prefix}{int(number)}{unit}"


def normalize_command(text: str, user_title: str | None = None) -> str:
    """Normalize user command: lowercase, clean punctuation, normalize numbers and verbal fillers."""
    t_title = user_title or config.USER_TITLE
    t = _PUNCTUATION.sub(lambda m: m[1] or " ", text.lower())
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\b([1-9])-0\b", r"\g<1>0", t)
    t = re.sub(r"\b([1-9])\s+0(?:\b|%|\s+persen)", r"\g<1>0", t)
    t = re.sub(r"^(?:tolong|coba|mohon|bisa|bisakah|please|dong|deh|nih)\s+", "", t)
    t = re.sub(r"^(?:bukakan|buka kan)\b", "buka", t)
    t = re.sub(r"^(?:tutupkan|tutup kan)\b", "tutup", t)
    t = re.sub(r"\b(hidup|nyala|mati|padam|putar|tutup|buka|kirim|atur|setel)\s+kan\b", r"\1kan", t)
    t = re.sub(r"\b(?:isi hsg|i ?h ?s ?g|ih sg|ihs g|ihsk)\b", "ihsg", t)
    t = t.replace("lampu kamera", "lampu ke merah")
    t = re.sub(rf"\s+(?:dong|ya|yah|deh|please|{OTHER_TITLES}|{re.escape(t_title.lower())})$", "", t)
    return _normalize_level(t)


def fix_title(text: str, user_title: str | None = None) -> str:
    """'Baik, Sir.' / 'Maaf, King,' -> the configured user title."""
    t_title = user_title or config.USER_TITLE
    pattern = rf"(?<=[,] )(?:{OTHER_TITLES}|{re.escape(t_title)})(?=[.!?,;:]|\s*$)"
    text = re.sub(pattern, t_title, text, flags=re.IGNORECASE)
    return re.sub(rf"^(?:{OTHER_TITLES})(?=, )", t_title, text, flags=re.IGNORECASE)
