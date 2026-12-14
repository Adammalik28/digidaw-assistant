"""
Shared constants and patterns used across routing and brain modules.
Decoupled to eliminate circular dependency between routes.py and brain.py.
"""

NUMBER_WORDS = {
    "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7, "delapan": 8,
    "sembilan": 9, "sepuluh": 10
}

# speech recognition often hears "workspace 4" as "word PS4" / "WordPress 4" / "works ps 2"
WORKSPACE = (
    r"(?:workspace|work space|workspes|wokspace|your ?space|space|spes|ruang kerja|desktop|"
    r"words? ?(?:ac|ace|pace|space|spes|spa|facebook|sp)|word'?s? ?ps|world ?ps|works? ?(?:ps|facebook)|"
    r"wars? ?(?:ps|sp)|wors? ?(?:ps|sp)|"
    r"keywords? ?ps|quotes ?ps|chords? ?ps|towers? ?ps|powers? ?(?:ps|sp)|for ps|"
    r"wordpres+|word press|work|ws|sp|es pe|we es|(?:kurs|kursus|course|kers) ?ps)"
)

WS_NUM = r"(?:ke-? ?|nomor |no )?(?:\d{1,2}|" + "|".join(NUMBER_WORDS) + ")"

FORECAST_WHEN = r"(?:besok|lusa|nanti(?: sore| malam| siang| pagi)?|hari ini|sore ini|malam ini|siang ini|sekarang)"
