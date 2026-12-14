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


def normalize_command(text: str, user_title: str | None = None) -> str:
    """Normalize user command: lowercase, clean punctuation, normalize numbers and verbal fillers."""
    t_title = user_title or config.USER_TITLE
    t = re.sub(r"[.,!?;:]+", " ", text.lower())
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\b([1-9])-0\b", r"\g<1>0", t)
    t = re.sub(r"\b([1-9])\s+0(?:\b|%|\s+persen)", r"\g<1>0", t)
    t = re.sub(r"^(?:tolong|coba|mohon|bisa|bisakah|please|dong|deh|nih)\s+", "", t)
    t = re.sub(r"^(?:bukakan|buka kan)\b", "buka", t)
    t = re.sub(r"^(?:tutupkan|tutup kan)\b", "tutup", t)
    t = re.sub(r"\b(hidup|nyala|mati|padam|putar|tutup|buka|kirim|atur|setel)\s+kan\b", r"\1kan", t)
    t = re.sub(r"\b(?:isi hsg|i ?h ?s ?g|ih sg|ihs g|ihsk)\b", "ihsg", t)
    t = t.replace("lampu kamera", "lampu ke merah")
    return re.sub(rf"\s+(?:dong|ya|yah|deh|please|{OTHER_TITLES}|{re.escape(t_title.lower())})$", "", t)


def fix_title(text: str, user_title: str | None = None) -> str:
    """'Baik, Sir.' / 'Maaf, King,' -> the configured user title."""
    t_title = user_title or config.USER_TITLE
    pattern = rf"(?<=[,] )(?:{OTHER_TITLES}|{re.escape(t_title)})(?=[.!?,;:]|\s*$)"
    text = re.sub(pattern, t_title, text, flags=re.IGNORECASE)
    return re.sub(rf"^(?:{OTHER_TITLES})(?=, )", t_title, text, flags=re.IGNORECASE)
