# 🤖 DIGIDAW - Personal AI Assistant

Asisten suara cerdas berbahasa Indonesia khusus untuk **Arch Linux (Hyprland)**, terinspirasi butler AI di
film Iron Man: cukup panggil *"Digidaw"* lalu bicara. Ia bisa mengendalikan PC, menjawab pertanyaan, memutar musik,
dan mengingat kebiasaan Anda.

**Sorotan**
- 🧠 **Otak hybrid**: model lokal **Qwen (Ollama)** menjawab obrolan & perintah sehari-hari dalam ±1 detik, gratis
  dan tetap jalan tanpa internet; **Gemini** dipakai untuk hal yang butuh internet, data terbaru, analisis layar,
  dokumen, dan pertanyaan kompleks.
- 🗣️ Wake word "Digidaw", mode percakapan, suara neural Indonesia yang natural (Microsoft Edge).
- 🖥️ Kendali PC: buka/tutup aplikasi (sekaligus beberapa), pindah workspace & pindahkan jendela, tab browser,
  volume, kecerahan, ketik teks, screenshot, file & folder, timer/alarm, kunci/matikan PC (dengan konfirmasi).
- 🎵 YouTube langsung terputar (Firefox / Chrome) tanpa klik, skip iklan, pause/lanjut/next dengan suara.
- 🧩 Belajar sendiri: mengingat fakta tentang Anda, aplikasi favorit, dan koreksi salah dengar
  (*"bukan itu, maksud saya …"*).
- 🛠️ Buat project, gambar & dokumen dengan suara, analisis keamanan sistem, HUD holografik.
- ⚡ **Klik instan** (*"klik tombol login"*) lewat pohon aksesibilitas AT-SPI2 + OCR lokal, tanpa menunggu AI Vision.
- 🖐️ **Mouse gestur kamera v3 & Studio Gestur (`/gesture`)** dengan kotak aktif elastis anti-lelah, *magnetic snap* AT-SPI2, auto-mengalah ke mouse/keyboard fisik, *zoom* cubit 2 tangan, kalibrasi 2-titik, area latihan interaktif, dan profil otomatis per-aplikasi.
- 🩺 **Kesehatan diri**: Digidaw memeriksa organ internalnya sendiri, memulihkan gangguan ringan, dan bisa meminta Antigravity menganalisis log error.
- 🌈 **Keyboard RGB Studio** (Acer Nitro 4 zona, 8 efek) dengan menu pengaturan lengkap.
- 📚 **Pencarian dokumen & catatan offline** (SQLite FTS5 + embedding Ollama lokal) lengkap dengan sitasi file/halaman.
- 🤝 **Persetujuan agen koding lewat suara**: *"setujui Antigravity"*, *"jalankan test di Antigravity"*.

Saat ini ada **344 skill** suara. Lihat bagian [Pengujian](#-pengujian) untuk menjalankan tes otomatis.

---

## 📋 Persyaratan

| | Minimum | Disarankan |
| :--- | :--- | :--- |
| **OS** | Arch Linux dengan PipeWire | Arch Linux + **Hyprland** (semua fitur jendela, workspace & hotkey) |
| **Perangkat** | Mikrofon & speaker, RAM 8 GB | RAM 16 GB + GPU ≥ 4 GB VRAM (untuk otak lokal Qwen) |
| **Internet** | Untuk suara neural & Gemini | — |
| **Akun** | [Gemini API key](https://aistudio.google.com/apikey) gratis | + [Ollama](https://ollama.com) untuk otak lokal |

Gemini API key dan Ollama sama-sama opsional, tapi minimal salah satu harus ada agar Digidaw bisa berpikir.
Tanpa keduanya, hanya perintah dasar (buka aplikasi, volume, alarm, dll.) yang jalan.

---

## 🚀 Instalasi (Arch Linux)

```bash
git clone https://github.com/Adammalik28/digidaw-assistant.git
cd digidaw-assistant
./setup_digidaw.sh
```

Script setup akan:
1. memasang program sistem yang dibutuhkan lewat `pacman` (minta password sudo),
2. menyiapkan Python 3.12 + semua modul di `~/.local/share/digidaw/venv` (lewat [uv](https://docs.astral.sh/uv/)),
3. mengunduh model pengenal suara lokal (Whisper, ±220 MB),
4. menawarkan pemasangan **Ollama + qwen3:4b-instruct** (±2,5 GB, otak lokal),
5. menjalankan **wizard konfigurasi interaktif** (`setup_wizard.py`) untuk mengisi & langsung menguji **Gemini API key** (`.env` berizin `0600`), memilih mode otak & model Ollama, sapaan, kota cuaca, suara, folder kerja, serta integrasi opsional (HUD HP, Google Calendar, lampu Tuya/Bardi),
6. menambahkan **Digidaw** ke menu aplikasi (dan opsional: jalan otomatis saat login via systemd user service),
7. menjalankan **pemeriksaan setup** yang menjelaskan apa yang sudah siap dan apa yang perlu diperbaiki.

Opsi cepat:
- `./setup_digidaw.sh --config` — buka wizard pengaturan saja kapan pun (ubah API key, profil, suara, integrasi tanpa install ulang)
- `./setup_digidaw.sh --status` — tampilkan tabel ringkasan kesiapan konfigurasi
- `--yes` (tanpa tanya, pakai pilihan yang disarankan) · `--autostart` · `--no-ollama`
Jalankan lagi kapan saja untuk memperbarui.

### Menjalankan

Buka **Digidaw** dari menu aplikasi, atau lewat terminal:
- `./start_digidaw.sh` (tanpa terminal, log di `logs/digidaw.log`)
- `./start_digidaw_console.sh` (log langsung di terminal)
- `./start_digidaw_text.sh` (mode ketik, Digidaw tidak membuka mikrofon laptop untuk mendengarkan)
- Atau via systemd user service: `systemctl --user start digidaw.service`
- Atau lewat skrip kontrol di bawah (`~/myskrip/digidaw.sh`).

#### Skrip kontrol hidup / mati (`digidaw.sh`)

Skrip pribadi `~/myskrip/digidaw.sh` (juga muncul di launcher `atur.sh`, Super+S) adalah satu tombol untuk Digidaw:

| Perintah | Fungsi |
| :--- | :--- |
| `digidaw.sh` | Digidaw mati: langsung dihidupkan. Hidup: menu *matikan total / mulai ulang / status / autostart* |
| `digidaw.sh hidup` | Hidupkan Ollama lalu Digidaw, kembalikan autostart seperti sebelum dimatikan |
| `digidaw.sh mati` | **Mati total**: service systemd, proses utama, worker (`atspi_bridge`, `hud_server`, `mobile_server`), semua jendela panel Digidaw (HUD, Agenda, Catatan, Daftar Perintah, Keyboard, Gestur), pemutar musik, dan model Ollama. Port `8765` dan `8766` diperiksa benar-benar tertutup |
| `digidaw.sh restart` | Mulai ulang Digidaw saja |
| `digidaw.sh status` | Status Digidaw, worker, HUD, HUD HP, pemutar musik, Ollama, VRAM, dan autostart |

Karena `digidaw.service` memakai `KillMode=process` (agar aplikasi yang dibuka Digidaw tidak ikut tertutup), skrip ini membersihkan worker anak secara eksplisit. Menghentikan service Ollama butuh `sudo`; tanpa terminal, modelnya tetap dilepas dari VRAM.

Lalu ucapkan: ***"Digidaw, jam berapa sekarang?"*** HUD tampil di browser; tutup HUD tidak mematikan Digidaw.
Untuk menampilkan HUD lagi, tekan **Ctrl+Alt+H** atau ucapkan *"Digidaw, tampilkan HUD"*.
Untuk mematikannya, pilih **⋯ → Matikan Digidaw** di HUD atau ucapkan *"Digidaw, keluar"*.

### Ada masalah?

Jalankan pemeriksaan setup. Ia memeriksa modul, program sistem, mikrofon, suara, Gemini, Ollama, model Whisper,
dan browser, lalu menjelaskan cara memperbaiki yang belum siap:

```bash
~/.local/share/digidaw/venv/bin/python check_setup.py
```

Sertakan hasilnya (dan potongan `logs/digidaw.log`) saat membuat *issue*.

---

## 🧠 Otak Hybrid: Qwen (lokal) + Gemini (online)

| Permintaan | Ditangani oleh |
| :--- | :--- |
| Perintah jelas: *buka/tutup aplikasi, workspace, volume, alarm, ketik, putar lagu* | Langsung dijalankan, tanpa AI (instan) |
| Obrolan, perintah yang perlu dipahami, kalimat yang memuat kata seperti *layar* atau *sekarang* tapi jelas perintah biasa | **Qwen** lokal: memilih satu tindakan dari daftar tetap (±1 dtk) |
| Pengetahuan umum: *"ibu kota kanada apa"*, *"apa itu inflasi"*, *"siapa presiden ketiga"* | **Qwen** lokal, kalau jawabannya bisa dipercaya (±0,5 dtk) |
| Butuh internet / data terbaru (berita, harga, skor), kompleks (analisis, bandingkan, kode), layar, dokumen, karangan | **Qwen** menilai dulu (0,3 dtk), lalu **Gemini** |
| Beberapa perintah sekaligus, atau kalimat sangat panjang | **Gemini** |
| Qwen ragu, tidak punya tool yang cocok, atau mengaku beraksi tanpa benar-benar beraksi | Otomatis diteruskan ke **Gemini** |
| Gemini tidak tersedia (kuota habis / offline) | **Qwen** menjawab sebisanya |

Di mode gabungan, **Sesuaikan waktu tunggu dengan kinerja layanan** memakai lima sampel dalam lima menit.
Jika empat respons pendek Qwen memerlukan lebih dari tiga detik masing-masing, Digidaw mencoba Gemini
untuk pertanyaan singkat selama Gemini tersedia. Bila empat respons awal Gemini melebihi enam detik,
Digidaw mengutamakan Qwen. Setelah satu menit tanpa sampel baru dari layanan yang lambat, Digidaw
mencobanya lagi sesuai jenis pertanyaan. Perintah langsung dan izin pengiriman isi layar tetap berlaku.

Untuk mengukur sendiri, jalankan `python scripts/benchmark_ai.py qwen qwen-ui piper` di lingkungan Python Digidaw.
Opsi `qwen` menguji instruksi umum dan `qwen-ui` memakai penerjemah Point & Speak. Piper membuat audio sementara
tanpa memutarnya. Tambahkan `gemini`, `hermes`, atau `agy` untuk menguji penyedia yang sudah dikonfigurasi.
Opsi `agy-low` memakai penalaran rendah untuk sesi uji. Jika Hermes memakai proksi lokal, jalankan proksinya dahulu.
Uji ini memakai tiga frasa buatan dan dapat memakai kuota. Waktu respons lengkap mencakup pembukaan CLI
untuk Hermes dan Antigravity. Kecocokan dengan terjemahan acuan hanya mengukur tiga contoh ini.

Atur di **Control Panel → AI**: *Otak utama* (gabungan / selalu Gemini / utamakan lokal), *Model lokal*, dan
*Gaya bicara* (saya/Anda atau aku/kamu). Log mencatat otak yang menjawab (`🧠 lokal` / `🧠 gemini`).
Model lain bisa dipakai: `ollama pull <model>` lalu isi namanya di Control Panel. Hindari model *thinking*
karena 10–50 detik per jawaban.

**Bagaimana Qwen memilih** (`local_router.py`): model kecil tidak dibiarkan menulis bebas. Ollama memaksa jawabannya
menjadi salah satu nama di daftar (skema JSON), lalu argumennya diisi terpisah; kata yang tidak Anda ucapkan tidak
dipakai, dan kalau ragu Gemini yang mengambil alih. **Belajar dari Gemini** (`experience.py`): setiap perintah yang
berhasil lewat Gemini dicatat di `logs/experience.json` dan dipakai sebagai contoh untuk kalimat serupa, jadi Qwen
makin jarang perlu bantuan; *"bukan, maksudnya …"* menghapus contoh yang salah.

**Cerita, pantun, puisi, lelucon** langsung diucapkan oleh AI online (*"coba buat cerita"*, *"berikan saya pantun"*), sekitar 6 kalimat paling banyak; baru menjadi file kalau Anda menyebut file, dokumen, surat, atau sejenisnya.

**Mengukur kecerdasannya:** `tests/exam_brain.py [model] [holdout|real|memory]` memberi nilai tanpa menjalankan alat apa
pun, jadi model baru bisa dibandingkan secara adil sebelum dipakai. Saat pertama dijalankan (4 Nov 2026) pada soal yang
belum pernah dipakai menyetel (`holdout`): 32 dari 40 benar, 7 diserahkan ke Gemini, 1 salah alat; cara lama: 19 benar,
11 diserahkan, 10 salah. Soal `real` berisi kalimat asli seperti yang tertulis oleh pengenal suara, termasuk yang rusak.

**Mengenal Anda:** kalau Anda bercerita (*"aku alergi kacang"*, *"kopi favoritku americano"*, *"rina itu adikku"*), Digidaw
bertanya *"Boleh saya ingat?"*; hanya *"ya"* yang menyimpannya, diam atau *"tidak"* tidak menyimpan apa-apa, dan kata
sandi tidak pernah disimpan. *"Apa yang kamu ingat tentang aku"*, *"lupakan kopi"*, *"lupakan yang tadi"*. Dari kebiasaan:
*"putar lagu kesukaanku"*. Fakta tersimpan di komputer Anda (`memory_semantic.json`), tetapi ikut terkirim ke Gemini saat
menyimpan dan saat Gemini menjawab. Matikan dengan `LEARN_FACTS = False`.

---

## ⚙️ Control Panel & Setup Cepat

Tombol ⚙ di HUD (atau ucapkan *"Digidaw, buka setup cepat"* / *"atur API key"*) membuka Control Panel lengkap dengan **kotak pencarian pengaturan** di bagian atas. Semua perubahan tersimpan di `settings.json` (kunci rahasia tetap di `.env` berizin `0600`), dan sebagian besar langsung aktif tanpa restart.

| Bagian | Isi |
| :--- | :--- |
| **Setup Cepat** | Panduan 4 langkah untuk setup pertama kali: kartu kesiapan sistem, **Gemini API key** (lihat/sembunyi, **Uji Koneksi**, tambah key cadangan, link buat key gratis), deteksi & pilih model **Ollama**, profil & tes suara, folder kerja, **HUD HP + PIN**, upload OAuth **Google Calendar**, dan scan/tambah **Lampu Bardi/Tuya** |
| **Umum** | Sapaan untuk Anda, kota cuaca, jalankan otomatis saat login, buka HUD saat mulai |
| **Folder & Project** | **Folder project fokus**: dipakai saat Anda bilang *"buka project"*, *"cari file …"*, *"buat folder …"*. Juga editor project (VS Code / Explorer / Terminal), folder catatan, folder screenshot |
| **Pendengaran** | Mode percakapan & durasinya, wajib wake word, filter kebisingan, jeda akhir kalimat, hotkey |
| **Suara** | Mesin suara, suara Indonesia (Ardi/Gadis + suara multibahasa Florian, William, Brian, Emma, Ava) & Inggris, kecepatan bicara, "Sebentar, Sir." |
| **Media** | Browser pemutar YouTube, skip iklan, pause musik lain, pengecilan musik saat Digidaw bicara |
| **AI** | Gemini API key (disimpan di `.env`), prioritas model cepat/pintar |
| **HUD di HP** | Kolom PIN kosong mempertahankan PIN lama. Pilih **Hapus** lalu **Simpan** untuk menghapusnya. Mengganti atau menghapus PIN mengeluarkan semua HP. |
| **Keamanan & Sistem** | Konfirmasi aksi berbahaya, peringatan otomatis |
| **Tentang & Daya** | Tes suara, buka folder log, restart, matikan |

---

## 🗣️ Cara Berbicara dengan DIGIDAW

- **Wake word**: awali perintah dengan *"Digidaw, …"* (juga *"Hei Digidaw"*, *"Oke Digidaw"*).
  Google sering menulis nama ini sebagai "digital", jadi "digital" di **awal** kalimat juga dianggap panggilan.
- **Mode percakapan**: setelah Digidaw menjawab, ia **tetap mendengarkan ±10 detik** (bilah di bawah
  arc reactor menghitung mundur). Anda bisa langsung membalas tanpa menyebut "Digidaw", bahkan saat musik
  diputar, karena musiknya dikecilkan selama itu. Ucapkan *"terima kasih"* / *"sudah"* / *"cukup"* untuk menutup percakapan.
- **Boleh berjeda**: *"Digidaw … putar lagu Coldplay"* tetap tertangkap. Kalau Anda hanya bilang "Digidaw",
  terdengar bunyi *ting* dan kalimat berikutnya (dalam 8 detik) langsung dianggap perintah.
- Dalam **mode suara**, Digidaw mendengarkan lewat mikrofon laptop. HUD menampilkan jika mikrofon dibisukan,
  volumenya 0%, atau pengenalan suara beralih ke Whisper lokal. Jalankan dengan `--text` untuk memakai masukan teks saja.
- **Deteksi suara WebRTC VAD**: mengenali pola suara manusia, jadi suara pelan tetap tertangkap, bising
  ruangan diabaikan, dan akhir kalimat terdeteksi ±0.5 detik setelah Anda berhenti bicara.
- **Tanda respons**: bunyi *tik* begitu perintah dipahami; bila jawaban belum siap setelah sekitar 1 detik, atau suaranya belum
  terdengar setelah 2 detik, Digidaw bilang "Sebentar." dengan suaranya sendiri (dari cache).
- **Suara jawaban** memakai Ardi secara bawaan. Jika koneksi terputus atau Edge gagal sebelum suara mulai,
  Digidaw bisa memakai audio yang sudah tersimpan atau Piper lokal. Ucapkan *"ulangi"* untuk mendengarkan kembali jawaban terpotong.
- **Ctrl+Alt+D** atau tombol mikrofon di HUD memulai sesi bicara dan bisa membuka mikrofon yang dibisukan.
  Gestur kamera dan `Esc` tetap menghormati status bisu. Jika volume mikrofon 0%, ketik *"volume mikrofon 80 persen"* dulu.
- **Ketik** di kolom perintah HUD (tekan `/` untuk fokus, `Esc` untuk menyela). Jika pengiriman gagal, teks tetap di kolom.
- **Persentase** bisa diucapkan dengan kata. *"Atur volume ke tujuh puluh persen"* menetapkan 70%,
  sedangkan *"turunkan volume sepuluh persen"* mengurangi volume 10 poin. Untuk nilai tanpa tujuan,
  Digidaw memakai konteks perintah terakhir yang sesuai atau menanyakan apa yang perlu diatur.

### ⚡ Kecepatan Respons
- **Bunyi *ting* tanpa menunggu Google**: pengenal suara di laptop (Whisper) sudah mendengar "Digidaw" ±0,1 detik
  setelah Anda diam, jadi *ting* langsung berbunyi dan suara Digidaw mulai disiapkan. Google tetap memastikan; kalau
  tidak mendengar namanya, *ting* tetap berlaku sampai 8 detik, tetapi hanya kalimat yang terdengar seperti perintah
  yang diterima. Jadi Anda tidak perlu memanggil ulang, dan lagu atau obrolan tidak dijalankan.
- **Hitungan tanpa AI**: *"berapa 20 kali 30"*, *"25 persen dari 80"*, *"akar 144"*, *"2 pangkat 10"* dijawab langsung.
- **Tahan jaringan lambat**: alamat server disimpan di memori (cache DNS) dan koneksi ke Google (pengenalan suara,
  Gemini) tetap terbuka. Di jaringan yang sering kehilangan paket (hotspot HP), satu paket DNS yang hilang dulu membuat
  Digidaw diam 5 detik sebelum memahami perintah; sekarang tidak lagi (uji 20×: p90 6,2 → 0,8 detik).
- **Jalur cepat**: perintah sederhana dan jelas (jam, tanggal, volume, pause/lanjut/next, "putar lagu X",
  screenshot, kunci layar, buka/tutup aplikasi umum, "buka project", status sistem) dijalankan tanpa menunggu AI.
- **Satu panggilan AI**: untuk perintah aksi lain, Gemini hanya dipanggil sekali.
- **Suara streaming**: suara mulai diputar begitu potongan audio pertama tiba; frasa yang sering dipakai disimpan di cache.
- **Jawaban diucapkan sambil ditulis**: untuk pertanyaan yang dijawab Gemini, kalimat pertama sudah terdengar
  sementara sisa jawaban masih ditulis (Control Panel → Suara). Ini juga berlaku untuk analisis layar, ringkasan halaman web,
  makna lagu, analisis dokumen (bagian *lisan* dialirkan, rincian lengkapnya menyusul sebagai catatan), penjelasan error,
  dan pencarian dokumen offline. Kalimat berikutnya diunduh paralel (maksimal dua di depan) agar jeda antarkalimat kecil.
  Jawaban otak lokal yang ragu tetap dibatalkan dan diteruskan ke Gemini bila perlu.
- **Bisa disela**: saat Digidaw bicara, ucapkan *"cukup"*, *"stop"*, atau langsung *"Digidaw, putar musik"* dengan suara jelas
  (`aec.py`, Control Panel → Pendengaran). Digidaw menahan suaranya begitu mendengar suara orang di atas gema suaranya sendiri,
  lalu membaca kata itu: kata henti atau namanya menghentikan ucapan, kata lain membuatnya melanjutkan dari titik tertahan, dan
  suara pendek yang tak terbaca dianggap *"stop"* kalau Whisper di laptop menemukan orang bicara di dalamnya (batuk, ketukan, dan gema suara Digidaw sendiri tidak). Mikrofon sehari-hari, suara Digidaw, dan suara aplikasi lain tidak diubah.
  Saat Digidaw bicara, ucapan yang cukup keras untuk menyela juga bisa dikirim ke Google tanpa menyebut nama.
  Batas: semakin keras speaker dibanding suara Anda, semakin keras Anda perlu bicara. Dengan speaker 90%, uji langsung (kata dari speaker kedua)
  menangkap semua kata mulai level mikrofon ±6000 dan separuh pada ±4000.
- Ukuran tipikal (selesai bicara → jawaban siap): jalur cepat ±0.8 detik, via AI ±2–3.5 detik. Suara lalu mulai: kalimat yang sudah
  tersimpan langsung, kalimat baru ±2 detik (terlama ±4 detik; server suara Edge butuh ±1 detik + 20 ms per huruf, jadi kalimat panjang
  mulai dari anak kalimat pertamanya).

---

## 📄 Analisis File yang Sedang Dibuka

Buka dokumen apa saja, lalu tanya Digidaw tanpa menyebut nama file:
- *"file apa ini?"*: jenis, jumlah halaman/slide/sheet, ukuran, penulis, dan isinya secara singkat
- *"rangkum dokumen ini"*, *"apa kesimpulan PDF ini"*, *"siapa penulisnya"*, *"di halaman berapa membahas X"*,
  *"berapa total di sheet penjualan"*, *"terjemahkan slide ini"*, dan pertanyaan lanjutan lainnya
- *"simpan hasil analisis"*: jawaban lengkapnya (poin-poin, nomor halaman) disimpan sebagai catatan dan dibuka

Digidaw menemukan file-nya dengan tepat: **Word/Excel/PowerPoint** ditanya langsung ke aplikasinya (termasuk dokumen
yang belum disimpan), **PDF di browser** lewat alamat tab, viewer lain (Acrobat, Foxit, Notepad, VS Code…) lewat
program atau daftar *Recent files*. Bisa juga menyebut nama: *"rangkum file laporan.pdf"*.
Format: PDF (termasuk hasil scan), Word, Excel, PowerPoint, CSV, teks, kode, dan gambar.

*"Diagnosa sistem"* membaca `journalctl`, mengelompokkan error penting (crash aplikasi, mati mendadak, disk, driver,
perangkat keras), lalu menjelaskannya dalam bahasa sehari-hari.

## 💡 Lampu Pintar (Bardi / Tuya)

*"nyalakan lampu"*, *"matikan lampu kamar"*, *"redupkan lampu 30 persen"*, *"lampu lebih terang"*, *"lampu warna merah"*,
*"lampu putih hangat"*, *"lampu mode santai"* / *"suasana film"* (baca, kerja, fokus, santai, malam, tidur, film,
romantis, pesta), *"status lampu"*, *"kapan matahari terbenam"*. Dikendalikan langsung lewat Wi-Fi rumah (tanpa cloud):
satu koneksi dibiarkan terbuka, jadi perintah sampai dalam ±0,05 detik; setiap perubahan dikirim sebagai satu pesan.
Perangkat ada di `smarthome.json` (nama, nama lain, Device ID, IP, versi protokol); **Local Key** tiap lampu disimpan di
`.env` sebagai `TUYA_KEY_<device id>` (platform.tuya.com → tautkan akun Smart Life → API Explorer → Query Devices in
Project, kolom `localKey`). Kalau router memberi lampu IP baru, Digidaw mencarinya lagi lewat Device ID.

- **HUD & HP**: panel *Lampu* (nyala/mati, kecerahan, warna, suasana) di HUD dan di Beranda pada HUD HP.
- **Lampu otomatis** (Control Panel → Rumah): menyala putih hangat 15 menit sebelum matahari terbenam bila Anda di
  depan laptop (jam terbenam dihitung dari kota cuaca, tanpa internet), menyala saat Anda kembali setelah gelap
  (sebelum tengah malam, dan tidak bila Anda sendiri mematikannya malam itu), diredupkan mulai jam 22.00, dan
  diredupkan saat Anda pergi lebih dari 30 menit (kembali = kecerahan semula).
- **Ikut alarm & pengingat**: alarm membuat lampu menyala perlahan seperti matahari terbit; timer/pengingat membuat
  lampu berkedip (hanya kalau sedang menyala).
- **Protokol**: kerja (terang), santai (hangat), fokus (putih terang), tidur (lampu mati sebelum laptop tidur), pesta
  (efek warna-warni bawaan lampu).

## ⏰ Timer, Alarm & Pengingat

- *"timer 10 menit"*, *"timer 1 jam 30 menit untuk masak"*, *"timer setengah jam"*
- *"alarm jam 6 pagi"*, *"bangunkan saya jam 5.45"*, *"alarm jam setengah 7 setiap hari kerja"*,
  *"alarm setiap senin dan kamis jam 7 pagi olahraga"*
- *"ingatkan saya 20 menit lagi untuk angkat jemuran"*, *"ingatkan besok jam 8 rapat"*, *"ingatkan jam 7 malam telepon ibu"*
- *"alarm apa saja"*, *"batalkan alarm jam 6"*, *"batalkan semua timer"*
- Saat berbunyi: suara alarm berulang dan HUD menampilkan tombol **STOP / TUNDA**. Cukup ucapkan *"stop"* atau
  *"tunda"* tanpa "Digidaw", tekan **Esc** di HUD, atau **Ctrl+Alt+D**. Alarm berhenti sendiri setelah 60 detik.
- Tersimpan walau Digidaw di-restart. Pengingat yang terlewat saat Digidaw mati diberitahukan saat menyala.
  Lama bunyi dan durasi tunda bisa diatur di Control Panel → Umum.

Aplikasi yang dibuka Digidaw (Notepad, folder, file, catatan, browser) kini langsung **tampil di depan**.

---

### Menyusun jendela
- *"Buka sistem"* (atau *"buka HUD"*) membuka HUD, *"tutup sistem"* menyembunyikannya; Digidaw tetap mendengar.
- *"Bagi layar Firefox dan terminal"*, *"Firefox kiri terminal kanan"*: berdampingan (kalau di workspace ini ada jendela lain, keduanya pindah ke workspace kosong).
- *"Taruh Firefox di kiri"*, *"buka terminal di kanan"*, *"geser ke kanan"*, *"tukar posisi jendela"*, *"rapikan jendela"*.
- *"Buka Firefox di workspace 3"*, *"pindahkan semua ke workspace 2"*, *"kembali ke aplikasi tadi"*, *"buka terminal di folder project"*.
- *"Tutup semua kecuali Firefox dan terminal"* menunggu "ya", dan HUD serta pemutar musik tidak ikut tertutup.

### Cara Qwen belajar
Bobot model Qwen tidak bisa dilatih di laptop ini (pelatihan LoRA butuh sekitar 10 GB memori video, laptop ini 4 GB). Yang dilatih adalah cara memakainya: kalimat nyata yang pernah sampai ke Qwen diberi label di `teaching.py` dan diperlihatkan sebagai contoh saat ada kalimat yang mirip. Pilihan Qwen hanya dijalankan kalau cocok dengan kalimatnya (`local_router.settle`).

- `tests/teach_eval.py`: nilai pilihan alat pada kalimat yang tidak ikut diajarkan. `tests/talk_exam.py`: nilai cara bicaranya. `tests/know_exam.py`: nilai pengetahuannya. `tests/follow_exam.py`: nilai kalimat lanjutan. Semuanya butuh Ollama dan tidak menjalankan apa pun.
- `scripts/teach_review.py`: kalimat baru yang sampai ke Qwen dan belum diberi label, untuk putaran belajar berikutnya.

### Pengetahuan umum tanpa menunggu internet
Model kecil yakin saat salah ("ibu kota Kalimantan Barat: Samarinda"), jadi jawabannya melewati tiga jalur (`knowledge.py`, `brain._know_answer`):

1. **Lembar fakta:** sekitar 500 fakta (presiden, ibu kota, hari nasional, singkatan, sains dasar). Dipakai hanya kalau semua kata pertanyaannya ada di fakta itu, jadi "gunung tertinggi kedua" tidak dijawab dengan Everest.
2. **Penjelasan** (*apa itu, kenapa, bedanya*): dijawab langsung, paling banyak dua kalimat, karena kalimat ketiga sering mengarang.
3. **Lainnya:** Qwen ditanya tiga kali, lalu diminta memeriksa jawabannya sendiri. Kalau tidak sepakat, Gemini yang menjawab. Pertanyaan paling-paling (*terbesar, tertinggi*) dan bahasa daerah langsung ke Gemini, karena di sini Qwen sepakat dengan jawaban yang salah.

Pada 71 soal yang ditulis terakhir dan dijalankan sekali (`tests/know_exam.py akhir`): 56 dijawab sendiri, median 0,5 dtk, semuanya lolos pola jawaban, 15 ke Gemini; cara lama 54 dari 71 benar. Dibaca satu per satu pada putaran berikutnya tetap ada yang keliru, jadi perkirakan sekitar 90–95% benar, bukan 100%.

Kalimat lanjutan seperti *"kalau besok"* atau *"mata uangnya apa"* ditulis ulang menjadi kalimat lengkap dulu (`local_router.expand`), lalu dibaca aturan dan Qwen seperti biasa. Nilainya di `tests/follow_exam.py`.

Web search + Qwen tetap hanya cadangan: dari 14 pertanyaan data terbaru banyak yang "belum ketemu", jadi Gemini tetap jalur utamanya.

### Mengajari Digidaw suara panggilan Anda
*"Latih panggilan"*: sekitar semenit, ucapkan "Digidaw" setelah bunyi ting, lalu beberapa kalimat biasa. Digidaw lalu melatih pendeteksi namanya di laptop ini (sekitar satu menit, sambil tetap bisa dipakai). Rekamannya hanya tersimpan di `models/wake/`; *"hapus latihan panggilan"* menghapusnya. Sebelum dilatih, pendeteksi hanya mengamati. Sesudahnya, frasa yang terdengar berisi nama diteruskan ke Google walau pengenal lokal salah baca; Google tetap yang memastikan perintahnya.

### Mengenal kebiasaan Anda
Digidaw mencatat jenis hal yang dikerjakan beserta waktunya (`mind.py`; hanya jenisnya, misalnya "lampu merah" atau "buka Discord", tidak pernah isi pesan, catatan, atau pencarian; tersimpan di `data/mind/`). Dari situ ia membaca dua macam kebiasaan: menurut jam ("sekitar jam 8 malam lampu merah") dan menurut urutan ("sesudah Discord dibuka, Discord dipindah ke workspace 1").

Ia tidak pernah bicara tiba-tiba. Setelah menjawab sebuah perintah, kalau kebiasaan menunjukkan langkah berikutnya, ia menawarkannya dalam satu kalimat: *"Discord mau aku pindahkan ke workspace 1 seperti biasa?"*. "Ya" menjalankannya. "Tidak" membuat tawaran itu diam seminggu, dan sebulan kalau ditolak lagi. Diterima tiga kali berturut-turut, ia melakukannya sendiri mulai saat itu; *"jangan otomatis"*, *"kembalikan"*, atau mengubahnya lagi menghentikannya. *"Apa kebiasaanku"* menyebutkan apa yang ia perhatikan, dan *"lampu seperti biasa"* menjalankan kebiasaan jam itu.

### Mengerti maksud, dan menarik kembali
- *"Terlalu terang"*, *"silau"*, *"gelap banget"*, *"berisik"*, *"kekecilan"*: Digidaw menyesuaikan lampu, layar, atau suara dan menyebut apa yang ia ubah. *"Layarnya"* atau *"lampunya"* sesudah itu berarti yang satunya.
- *"Kembalikan"*, *"batalkan yang tadi"*, atau *"tidak jadi"* sesaat setelah sebuah aksi: lampu, volume, kecerahan, kipas, lagu, aplikasi, dan workspace dikembalikan seperti sebelumnya.
- *"Aku pergi"*, *"saya ingin keluar"*, *"saya ingin pergi keluar"*, *"aku berangkat kuliah"*, *"aku mau ke warung dulu"*, *"aku otw"*:
  musik dijeda, lampu dan layar dimatikan (layar setelah salam selesai diucapkan); semuanya kembali saat Anda kembali, lewat keyboard,
  mouse, atau suara. Salamnya menyesuaikan tujuan (*"Semangat kuliahnya"*) dan mengingatkan payung bila prakiraan menyebut hujan dalam
  tiga jam. Layar yang tersentuh menyala saat berjalan keluar dimatikan lagi. *"Tidak jadi"* sesaat setelahnya mengembalikan semuanya.
  *"Aku pulang"* disambut.
- Jawaban menyesuaikan situasi: singkat saat perintah datang beruntun, "seperti biasa" untuk hal yang memang kebiasaan jam itu, dan *"status sistem"* hanya menyebut yang penting (*"status lengkap"* untuk semuanya).

### Sidik suara: hanya menuruti suara Anda saat ragu
Digidaw menilai suara siapa yang bicara di setiap frasa (`voiceprint.py`, jaringan kecil 28 MB di laptop, sekitar 50 ms per frasa). Suara Anda dipelajari dari rekaman *"latih panggilan"*, lalu dari setiap perintah yang diawali nama dengan jelas. Yang disimpan hanya angka ciri suara (`models/speaker/voice.npz`), bukan rekaman.

Panggilan yang jelas ("Digidaw" terbaca) tetap dituruti siapa pun yang mengucapkannya. Sidik suara hanya dipakai di tempat Digidaw sudah ragu: nama yang terdengar mirip, kalimat setelah panggilan yang belum pasti, dan kalimat tanpa nama saat percakapan masih terbuka. Di situ suara yang jelas bukan suara Anda diabaikan.

Awalnya ia hanya mengamati. Setelah menilai 40 perintah Anda dan 40 suara lain (apa yang diputar speaker laptop), ia menarik batas sendiri, tepat di bawah hampir semua nilai suara Anda, dan hanya aktif kalau batas itu memang menyingkirkan sebagian besar suara lain. *"Hapus latihan panggilan"* ikut menghapusnya. Matikan dengan `VOICEPRINT = False` di `config.py`.

Jaringannya tidak ikut di repo. Unduh `3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx` dari rilis `speaker-recongition-models` proyek sherpa-onnx ke `models/speaker/` (sha256 `aa3cfc16963a10586a9393f5035d6d6b57e98d358b347f80c2a30bf4f00ceba2`). Tanpa berkas itu fitur ini diam saja.

### Laporan mutu
*"Laporan mutu"* membandingkan 7 hari terakhir dengan 7 hari sebelumnya: berapa panggilan yang berujung perintah, berapa perintah yang tidak dipahami atau terpotong, seberapa lambat suara dikenali dan jawaban mulai terdengar, dan seberapa sering suara cadangan dipakai. Yang memburuk juga muncul di HUD (▲ MEMBURUK) dan disebut sekali seminggu bersama rangkuman malam.

### Hal-hal kecil sehari-hari
Semua ini dijawab langsung, tanpa menunggu AI:
- **Musik:** *"volume berapa"*, *"ini lagu siapa"*, *"mundur 10 detik"*, *"maju 1 menit"*, *"putar dari awal"*, *"ulang terus"*, *"simpan lagu ini"* (masuk favorit), *"putar lagu terakhir"*, *"layar penuh"*.
- **Timer:** *"tambah 5 menit"* (menambah timer yang berjalan), *"sisa timer berapa"*, *"stopwatch"*, *"stopwatch berapa"*, *"hentikan stopwatch"*.
- **Catatan:** *"catat beli susu"* (tersimpan tanpa membuka jendela), *"tambahkan ke catatan beli gula"*, *"baca catatan"*, *"catatan saya apa saja"*, *"buka catatan"*, *"hapus catatan terakhir"* (bertanya dulu).
- **Laptop:** *"sisa penyimpanan"*, *"aplikasi apa yang berat"*, *"tutup aplikasi yang berat"* (bertanya dulu), *"berapa lama laptop menyala"*, *"kecerahan berapa"*, *"layar lebih redup"*, *"mode gelap"*, *"kosongkan sampah"*, *"cek update"*, *"update sistem"* (membuka terminal).
- **Internet:** *"tes kecepatan internet"*, *"ip saya berapa"*, *"wifi apa"*, *"bluetooth nyala gak"*.
- **Mengedit:** *"salin"*, *"tempel"*, *"potong"*, *"undo"*, *"simpan"*, *"pilih semua"*, *"hapus teks"*, *"ctrl s"*: tombolnya mengikuti jendela yang aktif (di terminal *"salin"* tidak menghentikan program). *"Baca clipboard"*, *"baca yang saya pilih"*.
- **Tanggal:** *"hari apa besok"*, *"tanggal berapa lusa"*, *"berapa hari lagi tanggal 10 Desember"*, *"besok ada apa"*, *"jadwal saya hari senin"*.
- **Percakapan:** *"tadi kamu bilang apa"*, *"ulangi"*, *"kamu bisa apa"*, *"batal"*, *"tutup itu"* (aplikasi yang baru dibuka), *"buka lagi"* (yang baru ditutup), *"ingat nama kucing saya Mochi"*.
- *"Rekam layar"* perlu `wf-recorder`.

Pilihan otak lokal hanya dijalankan kalau cocok dengan kalimatnya: kata yang salah dengar tidak lagi mengubah lampu atau menutup tab.

### Membuka dan berpindah aplikasi
- *"Buka Firefox"* atau *"pindah ke WhatsApp"* saat aplikasinya sudah terbuka: jendelanya ditampilkan, tidak membuka salinan baru. Terminal,
  file manager, dan editor teks tetap membuka jendela baru. Rutinitas tidak memindahkan layar: aplikasi masuk ke workspace-nya sendiri.
- *"Buka folder skripsi"*: dicari sampai beberapa tingkat di folder home. *"Buka folder"* membuka home, *"tutup folder"* menutup file manager.
- *"Buka situs medanpedia"*: alamatnya dicari dari riwayat browser, nama domain, lalu hasil pertama Google kalau alamatnya memang mirip namanya.
  *"Cari LMS kampus"* … *"buka yang pertama"* membuka hasil teratas.
- *"Pindahkan WhatsApp ke workspace"* tanpa nomor: Digidaw bertanya workspace berapa.

### Rutinitas & kata buatan sendiri
- *"Buat rutinitas kuliah"*, lalu sebutkan langkahnya satu per satu (*"buka Firefox"*, *"lampu warna putih"*, *"tunggu 3 detik"*), lalu *"selesai"*.
  Bisa juga sekaligus: *"buat rutinitas pagi buka firefox lalu volume 20"*. *"Hapus yang tadi"* membatalkan langkah terakhir.
- Langkah bisa memilih workspace dan membuka situs: *"buka WhatsApp di workspace 1"*, *"Firefox di workspace 2"*, *"buka situs medanpedia"*, *"buka youtube di workspace 3"*.
  Alamat situs yang belum dikenal dicari dari riwayat browser Anda (di laptop ini saja), lalu dari domain umum; alamatnya diulang supaya bisa Anda periksa.
- *"Mode kuliah"* menjalankannya, tanpa AI, jadi langsung dan selalu sama. Langkah yang butuh "ya" ditanyakan di akhir. Pesan dan tugas di
  layar tidak bisa masuk rutinitas. *"Apa isi mode kuliah"*, *"rutinitas saya apa saja"*, *"hapus rutinitas kuliah"*.
- *"Kalau aku bilang ruang dua maksudnya pindah ke workspace 2"* mengajarkan kata. *"Lupakan kata ruang dua"* membatalkannya.
- Semua ini juga ada di Control Panel → Rutinitas, dan rutinitas Anda muncul di HP.

### Jadwal kuliah & menambah acara lewat suara
- Jadwal mingguan dibaca dari skrip Anda sendiri (`~/.local/share/jadwal-kuliah/jadwal.tsv`, milik `pengingat_jadwal.sh`), tidak disalin:
  ubah di skrip, Digidaw langsung ikut. *"Besok kuliah apa"*, *"kuliah berikutnya"*, *"Pancasila jam berapa"*, *"jadwal kuliah"*.
- Digidaw mengingatkan 30 menit sebelum kuliah, lewat suara dan HP (Control Panel → Asisten Proaktif; jam 06.00 sampai 22.00).
  *"Cek jadwal"*, ringkasan pagi, dan halaman Agenda ikut menampilkannya.
- **"Besok" setelah tengah malam**: sampai pukul 04.00 *"besok"* berarti pagi nanti, sebelum Anda tidur (juga untuk alarm, cuaca, dan jadwal), dan acara yang disimpan selalu disebut lengkap dengan hari dan tanggalnya: *"…saya catat besok, Jumat, 6 November, jam 09.00"*.
- *"Tambah agenda"*: Digidaw bertanya acaranya apa dan kapan, jadi boleh dijawab bertahap. Nama, tanggal, dan jam diambil dari
  kalimat Anda dengan aturan tetap, tidak ditebak. Tanggal yang tidak disebut akan ditanyakan.

### Halaman Agenda & suara alarm sendiri
- *"Buka agenda"*, *"tampilkan jadwal saya"*: jendela khusus berisi semua acara dengan hari, tanggal, jam, dan sisa waktunya,
  dikelompokkan (hari ini, besok, minggu ini, ...). Ada kalender, pencarian, formulir tambah, ubah, hapus, serta daftar alarm dan
  pengingat. Perubahan lewat suara atau HP langsung terlihat. *"Tutup agenda"* menutupnya. *"Agenda minggu ini"* tetap dijawab lisan.
- Suara pilihan dipakai alarm, timer, dan pengingat; di Control Panel bisa dibatasi untuk alarm saja.
- *"Jadikan lagu ini alarm"* (lagu yang sedang diputar) atau *"jadikan Be My Baby sebagai alarm"*: lagunya diambil dari
  YouTube dengan `yt-dlp` di latar belakang, lalu langsung dipakai; Digidaw memberi tahu kalau sudah. Maksimal 15 menit.
- Alarm atau timer yang jatuh tempo saat Digidaw restart atau PC baru menyala (sampai 15 menit lalu) tetap berbunyi, sebentar setelah Digidaw siap.
- **Control Panel → Alarm** atau *"ganti suara alarm"*: tambahkan audio sendiri (MP3, WAV, OGG, FLAC, M4A, maks 40 MB; disimpan di
  `alarm_sounds/`), coba putar, pilih, atau hapus. File yang rusak atau hilang digantikan bunyi bawaan, jadi alarm tetap terdengar.
- *"Tes alarm"* membunyikan uji 20 detik. Alarm mulai pelan lalu naik sampai volume penuh (bisa diatur atau dimatikan).

## 🔒 Mode Privat & Tanpa Internet

- **Mode privat** aktif secara bawaan. Saat siaga, Whisper dan pendeteksi nama pribadi memeriksa panggilan di laptop.
  Jika pemeriksaan lokal gagal dan tidak ada panggilan yang terdeteksi, Digidaw tidak meneruskan audio itu ke Google.
  Selama musik diputar, perintah singkat seperti *"pause"* dan *"next"* bisa dikenali secara lokal.
- **Kapan audio bisa dikirim ke Google?** Saat panggilan terdeteksi, setelah tombol bicara ditekan, selama percakapan
  lanjutan, atau ketika Anda menyela jawaban. Pendeteksi nama bisa keliru. Gunakan mode teks jika tidak ingin
  Digidaw mendengarkan mikrofon laptop. Mode privat tetap memungkinkan layanan daring untuk menjawab perintah.
- **Tanpa internet**, Whisper *base* bisa mengenali perintah dasar jika model tersedia dan `OFFLINE_STT` aktif.
  Jika model belum tersedia, perintah ketik tetap bisa dipakai. Periksa angka yang muncul di HUD karena hasil
  transkripsi lokal bisa keliru.
- Model tersimpan di `models/` (±220 MB) dan diunduh otomatis bila belum ada. Atur di Control Panel → Pendengaran.

## 🌅 Ringkasan Pagi & Perintah Setengah

- Saat Digidaw **pertama kali menyala hari itu** (termasuk saat ikut menyala otomatis saat login), ia menyapa dengan tanggal,
  cuaca, pengingat, dan catatan keamanan. Atur kotanya di Control Panel → Umum.
- Ucapkan perintah setengah seperti *"Digidaw, buka"*, maka Digidaw bertanya *"Buka apa?"*. Jawab *"Firefox"* saja.
  Ini juga berlaku untuk *putar*, *pindah ke*, *cari*, *tutup*, dan lainnya.
- Setelah memulai pekerjaan latar (gambar, file, scan), Digidaw tidak membuka jendela percakapan, supaya kata yang
  kebetulan terdengar tidak dianggap permintaan baru.
- "Baterai sudah terisi penuh" hanya diucapkan sekali per pengisian, bukan setiap kali Digidaw menyala.

## 🧭 Asisten Proaktif (ala Jarvis)

Digidaw memperhatikan keadaan tanpa diminta, seperti butler yang tahu kapan harus bicara:

- **Pesan masuk**: *"Tuan, ada pesan WhatsApp dari Rina. Mau saya bacakan?"* Jawab **"ya"** (tanpa "Digidaw")
  untuk mendengar isinya. Yang diucapkan hanya nama pengirim, bukan isinya. Pesan beruntun digabung, chat yang sama
  diumumkan paling sering sekali per 5 menit, dan grup hanya bila dipilih. Digidaw diam saat **Do Not Disturb**
  (swaync / mako / dunst), saat ada aplikasi **layar penuh** (game, film), saat aplikasi chat-nya sedang Anda buka,
  dan menunggu jeda kalau Anda sedang bicara dengannya.
- **Tahu Anda pergi & kembali**: tanpa keyboard, mouse, atau perintah selama 10 menit, Anda dianggap pergi. Kabar
  kecil (gambar selesai, baterai penuh, pesan) disimpan, lalu saat Anda kembali: *"Selamat datang kembali, Tuan.
  Selama 40 menit tadi: gambar sudah jadi. Juga ada 3 pesan baru, dari Rina dan grup Kelas TI. Mau saya bacakan?"*
  Peringatan dan pengingat tetap diucapkan langsung. Kembali setelah semalaman (≥ 3 jam) dan ringkasan hari ini
  belum diberikan (sebelum jam 12): langsung ringkasan pagi. Mengetik password di layar kunci belum dihitung kembali.
  Di Linux, Digidaw hanya mencatat *bahwa* ada input dari keyboard/mouse (butuh grup `input`), tidak pernah tombol apa.
- **Peringatan sebelum hujan**: *"Tuan, sekitar jam 14.00 kemungkinan hujan di Bantargebang, peluangnya 80 persen.
  Kalau ada jemuran, sebaiknya diangkat."* Paling banyak sekali per 3 jam, jam 06.00–21.00.
  Pertanyaan *"besok hujan nggak?"*, *"nanti sore hujan?"*, *"prakiraan cuaca lusa"* dijawab dari prakiraan nyata
  ([Open-Meteo](https://open-meteo.com), gratis tanpa API key), bukan tebakan AI. Ringkasan pagi menyebut peluang
  hujan hari itu bila tinggi.
- **Suhu laptop**: *"suhu laptop berapa"*, *"laptop panas nggak"*: suhu CPU, GPU, SSD, dan kecepatan kipas.
  Digidaw memperingatkan bila CPU bertahan ≥ 95 °C lebih dari semenit (atur di Control Panel → Keamanan & Sistem). Antara pukul 23.00 dan 06.00 (`QUIET_WELCOME_HOURS`), menyentuh laptop tidak memancing suara: tidak ada sapaan, kabar kecil menunggu sampai pagi, hanya pesan yang belum dibaca yang tetap disampaikan.

- **"Kabari saya kalau …"**: *"kabari saya kalau unduhan selesai"*, *"kabari kalau Rina membalas"*,
  *"kabari kalau hujan reda"* / *"kalau mau hujan"*, *"kabari kalau baterai penuh"* / *"di bawah 20 persen"*,
  *"kabari kalau ffmpeg selesai"*, *"kabari kalau internet nyala lagi"*, *"kabari kalau situs kampus.ac.id bisa
  dibuka"*. Sekali terjadi, Digidaw bilang (juga ke HP) lalu berhenti memantau. *"apa saja yang sedang kamu pantau"*,
  *"batalkan pantauan hujan"*. Pantauan hilang saat Digidaw dimulai ulang.
- **Membalas WhatsApp dengan suara**: setelah *"ada pesan WhatsApp dari Rina"* atau dibacakan, ucapkan *"balas oke
  saya otw"*, atau *"kirim WhatsApp ke Budi isinya nanti malam jadi"*. Digidaw **selalu** bertanya dulu (*"Apakah Anda
  yakin ingin mengirim WhatsApp ke Rina: "oke saya otw"?"*), lalu di aplikasi Whatsie membuka chat itu, memastikan
  nama chat-nya benar, mengetik, Enter, dan memastikan terkirim; kalau ada langkah yang janggal ia berhenti sebelum
  mengirim. Pertama kali, Whatsie dibuka ulang sekali dengan DevTools (hanya 127.0.0.1, port 9230); login WhatsApp
  tetap.
- **Rangkuman hari**: jam 21.00 (sekali, saat Anda di depan laptop) atau *"rangkuman hari ini"*: lama aktif di laptop
  dan aplikasi yang paling lama dipakai, jumlah perintah, pesan masuk, lalu agenda, alarm, dan cuaca besok.
  *"berapa lama saya di depan laptop hari ini"*. Yang disimpan hanya nama aplikasi dan menitnya
  (`logs/daily/`, 14 hari), bukan judul jendela atau isi.

Atur semuanya di **Control Panel → Asisten Proaktif** (dan **Rumah** untuk lampu).

---

## ⏸️ Jeda Digidaw & Kontrol Musik Cepat

- **Tombol Esc (di jendela HUD)**: saat jendela HUD aktif, tekan **Esc** untuk langsung bicara tanpa memanggil
  "Digidaw", dan **Esc** lagi untuk membatalkan (berhenti mendengarkan atau memotong jawaban). Di aplikasi lain Esc
  berfungsi normal. Dari aplikasi lain, gunakan **Ctrl+Alt+D**. Bisa diubah ke *tekan dua kali* atau dimatikan
  (Control Panel → Pendengaran).
- **Buka HUD dengan suara**: *"Digidaw, buka HUD"* / *"tampilkan dashboard"* membuka atau memunculkan jendela HUD, berguna
  saat Digidaw berjalan otomatis sejak login. *"Digidaw, sembunyikan HUD"* meminimalkannya, dan Digidaw
  tetap mendengarkan.
- **Mode Tanpa Suara (Eksekusi Langsung)**: *"Digidaw, mode tanpa suara"* / *"mode bisu"* / *"mode eksekusi langsung"* — Digidaw tetap mendengar dan menjalankan semua perintah, tetapi **tidak berbicara (TTS senyap)** dan **langsung mengeksekusi perintah yang biasanya meminta persetujuan** tanpa bertanya *"ya/tidak"* (tawaran proaktif latar belakang tetap tidak dijalankan otomatis). Kembalikan dengan *"Digidaw, matikan mode tanpa suara"* / *"mode bersuara"*, tombol speaker di HUD, atau Control Panel → Keamanan & Sistem.
- **Jeda pendengaran** (misalnya saat ngobrol dengan teman): *"Digidaw, istirahat dulu"*, *"Digidaw, jangan dengarkan
  dulu"*, *"Digidaw, mode senyap"*, atau dengan durasi: *"… selama 30 menit"*. Bisa juga lewat tombol ⏸ di HUD.
  Selama dijeda, obrolan diabaikan dan tidak dicatat. Kalimat panjang bahkan tidak dikirim ke Google.
  Aktifkan lagi dengan *"Digidaw, aktif"*, **Ctrl+Alt+D**, atau tombol ▶.
- **Musik tanpa menyebut "Digidaw"** saat lagu diputar: cukup *"pause"*, *"stop"*, *"next"*, *"skip"*, lalu
  *"play"* untuk melanjutkan (bisa dimatikan di Control Panel → Pendengaran).
- **Sleep timer**: *"matikan musik dalam 30 menit"*, *"matikan laptop dalam 15 menit"* (dengan konfirmasi).
- **Navigasi halaman**: *"scroll ke bawah"*, *"scroll ke atas 3 kali"*, *"kembali"*, *"refresh halaman"*, *"tab baru"*,
  *"tab berikutnya"*, *"buka lagi tab yang tadi ditutup"*.
- Obrolan orang lain yang terdengar **tidak ditulis ke file log** (hanya jumlah katanya). Nama mirip "Digidaw" di akhir
  kalimat obrolan tidak lagi dianggap perintah.

---

## 🎨 Generate Gambar & File (Antigravity)

- **Gambar**: *"Digidaw, buatkan gambar kucing astronot"*, *"bikin 3 logo kedai kopi"*, *"generate wallpaper
  pemandangan gunung"*. Antigravity memakai alat `generate_image`-nya, dan hasilnya dibuka otomatis.
- **File**: *"buatkan file Excel anggaran bulanan"*, *"bikin presentasi tentang AI 5 slide"*, *"buat surat lamaran
  kerja dalam Word"*, *"buat PDF jadwal belajar"*. Hasilnya berupa file .docx / .xlsx / .pptx / .pdf sungguhan.
- Hasil disimpan di **Control Panel → Folder & Project → Folder hasil generate** (default
  `~/Documents/Digidaw Generated`), dipisah ke subfolder `Gambar` dan `File`. File kerja sementara agen tidak ikut.
- *"buka gambar tadi"*, *"buka folder generate"*, *"status pembuatan gambar"*, *"batalkan pembuatan gambar"*.
- Di HUD: tab **Generate** menampilkan progres serta galeri hasil. Klik untuk membuka; klik kanan untuk menampilkan di folder.

---

## 🏗️ Buat Project dengan Suara

1. Ucapkan *"Digidaw, buat project website toko kue"* (atau *bikin aplikasi / website / game …*).
2. Digidaw masuk **mode brief**: ceritakan project selengkap mungkin: tujuan, fitur, tampilan.
   Anda tidak perlu menyebut "Digidaw" di tengah penjelasan, dan transkripnya tampil di HUD.
   Ucapkan **"selesai"** (atau diam 20 detik) kalau sudah; **"batal"** untuk membatalkan. Bisa juga diketik di HUD.
3. Kalau deskripsinya masih kurang jelas (misalnya hanya *"buat aplikasi catatan"*), Digidaw mengajukan
   **maksimal dua pertanyaan** dulu (platform? fitur inti?). Jawab lalu ucapkan "selesai", atau bilang
   **"terserah"** / **"lanjut saja"** agar Digidaw memilih sendiri. Bisa dimatikan di Control Panel → Project Builder.
4. Digidaw merangkum project-nya lalu bertanya *"Mulai sekarang?"*, jawab **ya**.
5. Project dibuat di latar belakang oleh **Antigravity CLI** (default) atau **Claude Code**
   (sebut *"… pakai Claude Code"*, atau ubah default di Control Panel → Project Builder), di folder baru
   `~/Projects/<nama-project>`. Progresnya tampil di panel **Pembuatan Project** di HUD; Digidaw tetap bisa dipakai.
6. Setelah selesai, Digidaw menjalankan project di jendela terminal, mengecek bahwa aplikasinya merespons,
   membuka browser, dan mengumumkan *"… sudah selesai dan berjalan"*. **Screenshot tampilannya** muncul di panel
   Pembuatan Project (klik untuk memperbesar).

**Riwayat versi (backup lokal, tanpa git)**: setiap kali project selesai dibuat atau diubah, Digidaw menyimpan
versinya di `<folder project>/.digidaw/versions` (file yang sama hanya disimpan sekali; `node_modules`, `venv`,
`dist` dll. tidak ikut, dan diinstall ulang otomatis saat perlu). Edit manual Anda juga tersimpan sebelum agen
mengubah project.
- *"riwayat versi project kalkulator"*: daftar versi
- *"apa saja yang diubah di project kalkulator"*: file yang berubah pada perubahan terakhir + laporan agen
- *"kembalikan project kalkulator ke versi sebelumnya"* / *"… ke versi 2"* / *"batalkan perubahan terakhir"*:
  file dikembalikan (dengan konfirmasi), lalu project dijalankan ulang. Pemulihan juga tercatat sebagai versi,
  jadi bisa dibatalkan lagi. Kalau perubahan gagal, Digidaw langsung menyarankan perintah ini.

**Beberapa project sekaligus**: minta project baru walau yang lain masih dikerjakan. Maksimal 2 dikerjakan
bersamaan (ubah di Control Panel); sisanya masuk **antrean** dan dimulai otomatis. Setiap project mendapat
port sendiri (3100, 3101, …) supaya tidak bentrok.

**Ubah project dengan suara**: *"Digidaw, tambahkan fitur riwayat perhitungan ke kalkulator"*,
*"ubah warna project-nya jadi biru"*, *"perbaiki error di project kalkulator"*. Agen melanjutkan percakapan
yang sama (jadi ingat konteks project-nya), lalu Digidaw menjalankan ulang dan mengecek project-nya lagi.

Perintah lain: *"status project"* (atau *"status project kalkulator"*), *"batalkan pembuatan project todo"*, *"buka project kalkulator"* (membuka editor
dan menjalankannya; kalau sudah berjalan tidak dijalankan dua kali), *"hentikan project"*, *"project apa saja"*.
Semua project diingat walau Digidaw di-restart (`<folder project>/.digidaw/project.json`).
Log agen ada di `<folder project>/.digidaw/build.log`; brief lengkap di `BRIEF.md`.

> Agen berjalan dengan izin otomatis (bisa menginstall paket dan menjalankan perintah tanpa bertanya)
> agar project bisa selesai tanpa ditunggui. Itu bisa dimatikan di Control Panel, tetapi agen lalu bisa berhenti
> di tengah jalan saat butuh izin.

---

## ⚙️ Analisis Sistem dengan Antigravity AI Agent

Kalau Antigravity tidak bisa dipakai (misalnya kuotanya habis), Digidaw mengatakannya dan kapan pulih, lalu menyebut angka dasar dari laptop sendiri; tidak ada laporan atau jendela browser yang dibuka.

Ucapkan *"Digidaw, analisis sistem"* (juga: *"analisis seluruh sistem"*, *"analisis sistem dengan antigravity"*, *"cek sistem"*, atau tombol **ANALISIS SISTEM** di HUD).

Digidaw akan langsung menyambungkan ke **Antigravity AI Agent** (`agy`) untuk memeriksa dan mendiagnosis seluruh kondisi sistem komputer Anda secara cerdas dan mendalam:
- **OS & Kernel & Uptime**: Versi distro, kernel, dan lama waktu berjalan (*uptime*).
- **Resource Hardware**: Beban CPU (load average), penggunaan memori RAM & Swap, serta ruang kosong partisi root (`/`).
- **Proses Dominan**: Mendeteksi aplikasi/proses yang paling banyak memakan CPU dan RAM.
- **Kesehatan Layanan**: Memeriksa kegagalan layanan (*systemd failed units*) dan catatan error log kritis terbaru (*journalctl*).
- **Jaringan & Keamanan**: Koneksi jaringan, port yang sedang mendengarkan, serta status keamanan dasar.

**Penyampaian Hasil:**
1. **Ringkasan Suara**: Digidaw membacakan ringkasan kesehatan sistem secara jelas dan padat melalui suara (TTS) serta menampilkannya di konsol.
2. **Laporan Visual Futuristik (HTML & Markdown)**: Laporan analisis komprehensif otomatis dibuat dan dibuka di peramban (tersimpan di `Documents/Digidaw Reports/`).
3. Ucapkan *"buka laporan analisis sistem"* untuk membuka kembali laporan analisis sistem terakhir kapan saja.

---

## 🛡️ Analisis Keamanan Sistem

Ucapkan *"Digidaw, analisis keamanan"* (juga: *"cek virus"*, *"apakah laptop saya aman"*,
atau tombol **SCAN KEAMANAN** di HUD). Dalam ±10–60 detik Digidaw memeriksa:

- **Firewall, pembaruan paket Arch (`pacman`), & file hosts**: status firewall (`ufw`/`firewalld`/`nftables`), paket yang belum diperbarui, dan deteksi pembajakan DNS/hosts
- **Antivirus (ClamAV)** (bila terpasang): status database definisi dan pemindaian file mencurigakan
- **Autostart & systemd user units / cron**: layanan, timer, dan entri startup mencurigakan atau yatim
- **Proses & jaringan**: proses yang berjalan dari folder rawan (`/tmp`, `Downloads`), port yang terbuka ke jaringan, serta aplikasi remote access (TeamViewer, AnyDesk, …)
- **File & izin**: file mencurigakan di Downloads, skrip/eksekutabel baru, dan izin file penting

Hasilnya: skor 0–100 yang dibacakan, notifikasi di HUD, dan **laporan lengkap beserta saran** yang dibuka di browser
(tersimpan di `Documents/Digidaw Reports`). *"Buka laporan keamanan"* membuka laporan terakhir.
Analisis ini **hanya membaca**: tidak ada file yang dihapus atau diubah. *"Status sistem"* tetap untuk ringkasan
CPU/RAM/baterai.

---

**Tindak lanjut** (selalu minta konfirmasi dulu):
- *"bersihkan startup yatim"*: hapus entri startup yang programnya sudah tidak ada (cadangan JSON disimpan di `Digidaw Reports`)
- *"tutup aplikasi remote"*: tutup TeamViewer/AnyDesk/… beserta layanan latarnya
- *"scan file itu"* / *"hapus file itu"*: untuk file yang baru saja diperingatkan (hapus = ke Tempat Sampah / Trash)

**Otomatis di latar belakang** (atur di Control Panel → Keamanan & Sistem):
- Scan keamanan tiap 7 hari. Digidaw **hanya bersuara kalau ada temuan baru** dibanding scan sebelumnya.
- **Penjaga Downloads**: begitu unduhan selesai, Digidaw memperingatkan program tanpa tanda tangan digital, skrip,
  file image disk (.iso/.img), dan file menyamar (`invoice.pdf.exe`), lengkap dengan situs asalnya.
  Installer yang ditandatangani resmi hanya muncul sebagai notifikasi kecil di HUD.

---

## 👁️ Tahu Apa yang Sedang Anda Lihat

Digidaw mengingat jendela/tab yang terakhir Anda pakai (klik HUD tidak mengubahnya) dan membaca alamat tab
browser (Chrome, Edge, Firefox, Brave, Opera):
- *"ringkas halaman ini"*, *"artikel ini tentang apa"*: isi halaman diringkas; untuk halaman yang butuh login,
  video, atau aplikasi web, Digidaw membaca layarnya
- *"tutup tab ini"*, *"simpan link ini"* (ke `Link Tersimpan.md` di folder catatan), *"salin link ini"*
- *"jelaskan / terjemahkan teks yang saya blok"*: blok teks di aplikasi apa pun, lalu minta
- *"saya sedang buka apa"*

**Perintah gabungan**: *"buka Firefox dan cari Instagram"*, *"buka notepad lalu putar lagu Hindia"* dijalankan
berurutan; langkah web mengikuti browser yang Anda sebut.

---

## 🩺 Kalau Digidaw Lambat atau Tidak Merespons

Periksa status mikrofon di HUD. Di **Control Panel → Pendengaran**, pemulihan volume otomatis aktif secara bawaan.
Di luar panggilan yang terdeteksi, Digidaw bisa mengembalikan volume mikrofon 1–54% ke 80%. Volume 0%, mikrofon bisu,
dan volume rendah yang diatur lewat Digidaw selama sesi berjalan tetap dipertahankan. Jika Anda biasa mengatur
volume rendah dari pengaturan sistem, matikan opsi *Pulihkan volume mikrofon yang terlalu rendah*.

Mikrofon laptop bisa menangkap dengung rendah terus-menerus, yang lalu terbaca sebagai ucapan tanpa henti. Suara di bawah 200 Hz sudah
disaring (`STT_HIGHPASS_HZ`). Kalau masih sulit, nyalakan sementara *Catat obrolan yang diabaikan* di Control Panel → Pendengaran untuk
melihat di `logs/digidaw.log` apa yang sebenarnya terdengar, lalu matikan lagi.

**Indikator AI** di bagian atas HUD menunjukkan kondisi AI yang sebenarnya, bukan selalu "kuota":
🟢 normal (model & pemakaian per menit) · 🟡 *KUOTA PENUH · 40 dtk* (hitung mundur) / *SERVER SIBUK* ·
🔴 *OFFLINE* (internet), *API KEY DITOLAK*, *BELUM DIATUR*, atau *ERROR* (masalah di dalam Digidaw; arahkan
mouse untuk melihat detailnya). Klik indikator, atau ucapkan *"Digidaw, cek koneksi AI"*, untuk memeriksa ulang.
Setiap kali menyala, Digidaw menguji AI sekali dengan semua fiturnya dan memberi tahu kalau ada masalah.
Kalau AI gagal, jawaban suaranya menyebut penyebab yang sebenarnya.

Untuk memulai ulang Digidaw, pilih **⋯ → Mulai ulang Digidaw** di HUD atau ucapkan *"Digidaw, restart Digidaw"* /
*"restart dirimu"*. *"Restart"* saja tetap berarti restart laptop (dengan konfirmasi).

- **Kuota AI gratis**: setiap model Gemini gratis dibatasi ±15 permintaan per menit. Digidaw
  menghitungnya sendiri dan berpindah antar beberapa model sebelum kena batas, lalu kembali ke
  model tercepat. Pemakaian per menit terlihat di bagian **AI** pada status bar HUD. Kalau semua
  model sedang penuh, Digidaw memberi tahu berapa detik lagi; perintah dasar (volume, musik, buka
  aplikasi) tetap jalan tanpa AI.
- **Nama tidak terdengar**: Google sering menulis "Digidaw" sebagai kata lain ("digital", "didi",
  "lagi dong"…). Ucapan yang diabaikan muncul di log HUD dengan tombol **+ "…" = Digidaw**; klik
  sekali agar lain kali dikenali. Daftarnya bisa diatur di Control Panel → Pendengaran.
- **Tidak pernah macet total**: setiap perintah dibatasi 40 detik dan setiap permintaan AI 20 detik.
- **Diagnosis**: `logs/digidaw.log` mencatat waktu setiap perintah (⏱) dan laporan kesehatan tiap
  10 menit (♥: thread, RAM, antrean suara, pemakaian AI per model).

---

## 🖐️ Kendali Penuh PC

| Kemampuan | Contoh |
| :--- | :--- |
| **Mengerjakan tugas di layar** | *"Buka Firefox, cari harga RTX 4060, buka hasil pertama"*, *"Ubah tema VS Code jadi gelap"* |
| **Klik instan** | *"Klik tombol Download"*, *"Klik dua kali ikon Steam"*, *"Klik kanan folder ini"*, *"Klik"* (di posisi penunjuk). Lihat [Klik Instan](#-klik-instan-at-spi2--ocr-lokal) |
| **Mouse gestur** | *"Mode gestur"*, *"buka menu perintah gestur"*, *"profil gestur presentasi"*, *"naikkan sensitivitas gestur"*, *"kalibrasi gestur"*. Lihat [Mouse Gestur](#️-mouse-gestur-kamera) |
| **Pengaturan** | *"Matikan wifi"*, *"Sambungkan wifi ke Kantor"*, *"Sambungkan bluetooth ke Sony"*, *"Mode hemat baterai"*, *"Jangan ganggu"*, *"Suara ke HDMI"*, *"Matikan layar"* |
| **File** | *"Isi folder Unduhan"*, *"Baca file catatan.txt di Dokumen"*, *"Pindahkan foto.jpg ke Dokumen"*, *"Salin ..."*, *"Ganti nama ..."* |

Tugas di layar berjalan di latar: lihat layar → satu langkah → lihat lagi (`screen_agent.py`). Sebelum setiap klik ada
"lihat dekat": potongan di sekitar sasaran diperbesar lalu diperiksa lagi, dan tulisan di titik itu ikut dinilai.

- **Esc** atau *"hentikan tugas"* menghentikannya saat itu juga.
- **Anda yang didahulukan:** perintah baru yang mengubah layar menghentikan tugas, tugas baru menggantikan yang lama, dan
  selama Anda memegang keyboard atau mouse tugas menunggu. Langkah dibatalkan kalau layar sudah berubah sejak gambarnya diambil.
- Langkah yang tidak bisa dibatalkan (mengirim, membayar, menghapus, memasang, masuk akun …) menunggu *"ya"* Anda.
- Kata sandi, PIN, dan OTP tidak pernah diketik Digidaw: ia meminta Anda mengisinya, lalu lanjut setelah Anda bilang *"sudah"*.
- Tulisan di layar dianggap data, bukan perintah.
- Berhenti sendiri kalau macet, layar terkunci, atau melewati 30 langkah / 7 menit.
- File: tidak pernah menimpa; `.env`, `.ssh`, dan kunci tidak dibaca; folder sistem dan folder Digidaw tidak diubah.
- **Privasi:** setiap langkah mengirim gambar layar dan judul jendela yang terbuka ke Google (Gemini), hanya saat tugas berjalan.

`tests/e2e_hands.py` memeriksa tangannya di desktop sungguhan (jendela uji kecil, tanpa AI). Jalankan setelah Hyprland
diperbarui.

---

## ⚡ Klik Instan (AT-SPI2 + OCR Lokal)

*"Klik tombol login"*, *"klik tombol mulai"*, *"klik kanan tombol mulai"*, *"klik dua kali tombol skip iklan"* diselesaikan secara lokal
dalam ±0,01–0,4 detik lewat beberapa lapis berurutan (`fast_click.py`, `atspi_bridge.py`):

| Lapis | Cara | Kecepatan |
| :--- | :--- | :--- |
| 0 | Pintasan semantik (layar penuh, pause, play, mute, skip iklan) | ±20 ms |
| 0.5 | **Pohon aksesibilitas AT-SPI2** (nama, peran, dan posisi tombol/ikon/tab dari GTK, Qt, Firefox, Chromium/Electron, Waybar); ikon tanpa teks tetap bisa diklik lewat label ARIA | ±8–25 ms |
| 1 | Cache piksel: posisi tombol yang pernah ditemukan, diverifikasi sidik pikselnya | ±35 ms |
| 2 | RapidOCR dwibahasa (Indonesia/Inggris), cadangan Tesseract | ±250–600 ms |
| 3 | AI Vision (Gemini), hanya untuk ikon tanpa teks yang tidak ketemu lokal | detik |

AT-SPI2 dibaca oleh worker kecil di Python sistem (`/usr/bin/python3` + `gi.repository.Atspi`), jadi venv Digidaw tidak perlu dependensi baru. Bila
AT-SPI2 tidak tersedia, Digidaw otomatis turun ke lapis berikutnya. Klik yang destruktif (hapus, bayar, keluar akun …) tetap menunggu *"ya"*,
dan sebelum dieksekusi jendela depan serta piksel di sekitar target diperiksa ulang. Agen layar (`screen_agent.py`) juga memakai hasil lokal ini untuk
memverifikasi bidikan sehingga tidak perlu panggilan AI Vision kedua.

> Sebagian aplikasi baru mengekspos pohon aksesibilitasnya setelah dinyalakan: `gsettings set org.gnome.desktop.interface toolkit-accessibility true`.

## 🖐️ Mouse Gestur Kamera

*"Nyalakan mode gestur"* (atau **Ctrl+Alt+G**) mengendalikan kursor lewat kamera (`gesture_mouse.py`, MediaPipe + `/dev/uinput`). Kamera **mati secara
bawaan**, berhenti otomatis saat layar terkunci, ada panggilan, kamera dipakai aplikasi lain, atau tidak ada tangan 5 menit, dan turun ke ±2,5 FPS bila
tangan tidak terlihat lebih dari 45 detik untuk menghemat baterai.

Jika kursor diam, ucapkan *"status gestur"* atau lihat indikator HUD. **Jeda: mouse/keyboard** berakhir sekitar satu detik setelah
Anda berhenti memakai perangkat fisik. **Jeda: agen layar** berakhir saat agen selesai. Untuk **Jeda: layar penuh**, keluar dari
layar penuh atau pilih profil gestur secara manual. **CARI TANGAN** berarti kamera belum mendeteksi tangan.

| Gestur | Aksi |
| :--- | :--- |
| Telunjuk / tangan rileks | Gerakkan kursor (*floating ergonomic pad* — siku santai di meja, kotak elastis ikut menggeser) |
| Cubit telunjuk + jempol | Klik kiri (*magnetic snap* AT-SPI2 + anti-recoil) · 2× cepat = klik dua kali · tahan = seret (drag) |
| Buka tengah → cubit tengah + jempol | Klik kanan |
| Buka manis → cubit manis + jempol | Klik tengah (`BTN_MIDDLE` — buka tautan di tab baru / tutup tab) |
| Dua jari rapat | Scroll vertikal & horizontal + momentum inersia |
| Peace (V) ditahan | Play/Pause, atau layar penuh slide pada profil presentasi |
| Telapak terbuka, kelima jari direntangkan | Geser cepat ke kanan atau kiri untuk pindah satu workspace sesuai arah tangan di semua aplikasi. Beri jeda satu detik sebelum menggeser lagi. |
| Tiga jari menggeser (4 arah) | Kiri/Kanan & Atas/Bawah sesuai profil aplikasi aktif (lihat bawah) |
| Cubit 2 tangan bersamaan | *Pinch-to-Zoom* (`Ctrl+Scroll`) |
| Shaka (jempol + kelingking) | Volume naik / turun |
| Telapak terbuka diam / kepal | Jeda kursor. Kepalkan tangan untuk mengatur ulang posisi tanpa berpindah workspace. |

**Profil per-aplikasi** (otomatis mengikuti jendela aktif Hyprland, atau paksa lewat *"profil gestur presentasi / media / browser / desktop / otomatis"*):

| Profil | Terdeteksi dari | 3 Jari Kiri / Kanan | 3 Jari Atas / Bawah |
| :--- | :--- | :--- | :--- |
| Presentasi | LibreOffice Impress, Okular, Evince, Google Slides, PDF | Slide berikutnya / sebelumnya | Layar penuh (`F5`/`F`) / `Esc` |
| Media | mpv, VLC, Spotify, YouTube, Netflix | Maju/mundur video atau lagu | Layar penuh (`F`) / `Esc` |
| Browser | Firefox, Chromium, Chrome, Brave, … | Tab berikutnya / sebelumnya | Maksimalkan / Kembali (`Alt+Left`) |
| Desktop | lainnya | Workspace berikutnya / sebelumnya | Maksimalkan / Minimalkan |

**Menu Perintah Gestur (`/gesture`)**: ucapkan *"buka menu perintah gestur"* (atau klik kanan ikon tangan di HUD / tombol **Menu** di PiP pojok) untuk membuka Studio Gestur lengkap berisi panduan pose dengan sorotan real-time, **Area Latihan Interaktif** (tes klik, drag, scroll, zoom), **visualisasi kotak aktif**, **4 preset kenyamanan** (*Santai Meja*, *Presisi Halus*, *Super Ringan*, *Trackpad*), **kalibrasi 2-titik**, dan semua sakelar fitur v3. Kontrol gestur juga tersedia langsung di **HUD HP** (`mobile.html`) dan lencana status di **Waybar**.

Perintah lain: *"mode gestur trackpad / absolut"*, *"naikkan / turunkan sensitivitas gestur"*, *"sensitivitas gestur 24"*, *"kalibrasi gestur"*, *"reset kalibrasi gestur"*, *"status gestur"*, *"buka / tutup pratinjau gestur"*, *"tutup menu gestur"*. Pengaturan ada di Menu Gestur & Control Panel (`GESTURE_*` di `config.py`).
Klik kecil berbunyi lewat `pw-play`/`paplay`, bukan `pygame.mixer`, supaya tidak mengganggu suara Digidaw.

### Point & Speak

Arahkan kursor ke objek di **jendela aktif di luar HUD**. Gunakan mouse biasa atau telunjuk dalam mode gestur.
Tahan posisi, panggil Digidaw, lalu ucapkan perintah. Digidaw membaca posisi kursor saat memproses perintah.
Panduan juga tersedia di **Menu Perintah Gestur → Profil & Suara**.

| Ucapan | Hasil |
|---|---|
| “Apa ini?” atau “Bacakan yang saya tunjuk” | Membacakan label tombol, tautan, atau teks di bawah kursor. “Jelaskan apa ini” dan “Jelaskan bagian ini” meminta penjelasan tentang sasaran yang sama. |
| “Buka yang ini” atau “Klik ini” | Menyebut sasaran dan menunggu “ya”. Pertahankan posisi sampai klik selesai. Untuk membuka berkas di pengelola berkas yang dikenali, Digidaw dapat menawarkan klik dua kali. |
| “Terjemahkan bagian ini” | Menerjemahkan label atau baris yang ditunjuk ke bahasa Indonesia. |
| “Apa artinya?” atau “Apa maksudnya?” | Setelah “Apa ini?”, terjemahkan atau jelaskan teks terakhir tanpa membaca layar lagi. Kursor boleh berpindah. |
| “Terjemahkan yang tadi dengan Gemini” | Meminta izin untuk mengirim teks sebelumnya ke Gemini jika tersedia. |
| “Kenapa error ini?” | Menjelaskan pesan yang ditunjuk dan menyarankan langkah perbaikan. “Jelaskan error ini” tetap merujuk ke kesalahan terakhir Digidaw. |
| “Bandingkan ini dengan yang tadi” | Setelah “apa ini”, tunjuk objek kedua dalam 90 detik. Perbandingan memakai deskripsi yang terakhir dibaca. “Lupakan percakapan” menghapus acuan itu. |
| “Pindahkan ini ke workspace dua” | Memindahkan jendela aktif di bawah kursor ke workspace 2. “Kembalikan” mengurungkan perpindahan. |

**Pengenalan dan izin.** Digidaw memeriksa label aksesibilitas (AT-SPI) lalu, bila perlu, membaca area hingga
640 × 180 piksel logis untuk teks dan klik atau 480 × 360 untuk identifikasi, penjelasan, dan perbandingan dengan OCR lokal.
Qwen dapat menjelaskan, menerjemahkan, dan membandingkan teks. Pertanyaan lanjutan memakai acuan hingga
90 detik sejak pembacaan. Jika topik berganti, tunjuk lagi dan katakan “Apa ini?”.
Dalam mode gabungan dengan waktu tunggu adaptif, Digidaw memberi Qwen waktu lima detik per permintaan
Point & Speak bila Gemini tersedia sebagai cadangan.
Jika perlu bantuan Gemini, Digidaw meminta izin untuk mengirim teks atau, bila label tidak terbaca, potongan layar.
Pada potongan layar, lingkaran merah muda menandai sasaran tanpa menutupi titik tengahnya. Gambar diambil saat perintah diproses.
Mode otak lokal menonaktifkan langkah Gemini ini. Pengaturan layanan pengenal suara dan pembaca jawaban tetap berlaku.
Klik selalu perlu konfirmasi, termasuk dalam mode tanpa suara, dan dibatalkan bila sasaran berubah atau kursor bergeser terlalu jauh.
Jika label tidak jelas, perbesar tampilan dan coba lagi. Gunakan perintah penunjuk satu per satu.

**Sorotan dan kalibrasi.** Sakelar **Notifikasi OSD** mengatur bingkai biru sementara di sekitar sasaran.
Pada Arch, bingkai memakai `gtk-layer-shell`, `python-gobject` dan `python-cairo` melalui Python sistem.
Jika bingkai tidak tersedia, Digidaw mencoba menampilkan notifikasi Hyprland.
Saat tangan berada di jarak yang nyaman, ucapkan “kalibrasi gestur” untuk mengatur pusat dan acuan jarak selama sesi kamera.
Kompensasi jarak menyaring perubahan mendadak dan merespons lebih pelan di ruangan redup.
“Reset kalibrasi gestur” mengembalikan acuan awal.

## 🩺 Kesehatan Diri Digidaw

`self_health.py` memeriksa organ internal Digidaw setiap beberapa menit: Gemini, Ollama, suara (TTS), pendengaran (STT), notifikasi D-Bus, lampu keyboard,
desktop Hyprland, mode gestur, dan server HUD. Hasilnya tampil di tab **Kesehatan** pada HUD (skor 0–100) dan `GET /api/self-health`.

- **Tingkat 1 – senyap**: gangguan ringan (misalnya D-Bus notifikasi terputus) dipulihkan otomatis tanpa bicara.
- **Tingkat 2 – sopan**: temuan yang mengganggu disampaikan sekali, dengan jeda, dan tidak saat Anda sedang bicara, mode senyap, atau menunggu "ya".
- **Tingkat 3 – suara**: *"cek kesehatan digidaw"*, *"kamu baik-baik aja?"*, *"kenapa tadi error"*, *"pulihkan digidaw"*, dan *"analisis masalah digidaw"*
  (mengirim log yang sudah disamarkan dari kunci/token/PIN ke Antigravity di folder sementara terisolasi; laporan HTML dibuka di browser).

Insiden tercatat terstruktur di `logs/health_incidents.json`, riwayat hidup/mati di `logs/lifecycle.json`, termasuk deteksi crash (mis. *segmentation fault*)
dari `logs/digidaw.log`.

## 🌈 Keyboard RGB Studio

Untuk Acer Nitro (driver `acer-wmi`): *"buka menu keyboard"* membuka jendela pengaturan lengkap (juga lewat **⋯ → Lampu keyboard** di HUD): pratinjau animasi
4 zona, kecerahan 0–100%, warna tiap zona (atau disinkronkan), 8 efek perangkat keras (kecepatan 0–9, arah, warna efek), dan 8 preset sekali klik.
Perintah cepat: *"ubah lampu keyboard ke warna merah"*, *"lampu keyboard mode pelangi"*, *"kecerahan lampu keyboard 50 persen"*, *"matikan lampu keyboard"*,
*"tutup menu keyboard"*. Mode RGB terakhir diingat saat lampu dimatikan lalu dinyalakan lagi (`logs/keyboard_light_pref.json`). Izin tulis ke
`acer-wmi` disiapkan oleh `scripts/keyboard-light-permission.sh`.

## 📚 Pencarian Dokumen & Catatan Offline

`local_rag.py` mengindeks memori jangka panjang, catatan Digidaw, dan dokumen di folder Dokumen (PDF, Word, PowerPoint, Excel, Markdown, TXT, CSV) ke
SQLite FTS5 (BM25) dengan peringkat n-gram bahasa Indonesia, plus vektor lokal bila model embedding Ollama terpasang (`nomic-embed-text`,
`mxbai-embed-large`, `all-minilm`, atau `bge-*`). Semuanya berjalan di laptop Anda (`knowledge_index.db`), tanpa internet.

- *"Indeks dokumen saya"* (atau *"indeks folder kuliah"*), *"status indeks dokumen"*
- *"Cari di dokumen saya tentang TCP dan UDP"*, *"di catatan saya kapan jadwal bimbingan"*
- Jawaban memakai Qwen lokal bila ada (cadangan Gemini, lalu kutipan langsung), menyebut nama file dan halaman/bagian sumbernya, dan bisa disimpan lewat *"simpan hasil analisis"*.

## 🤝 Agen Koding Terminal & Persetujuan Suara

Digidaw memantau Antigravity (`agy`), Claude Code, Gemini CLI, Codex, Aider, OpenCode, dan Goose di terminal (`agent_monitor.py`): *"status agen"*,
*"pindah ke terminal Antigravity"*, *"ringkas perubahan agen"*, *"ketik ke Antigravity jalankan pytest"*, dan kabar saat agen atau build panjang selesai.
Agen atau skrip dapat mengirim kejadian lewat `scripts/digidaw_agent_event.py` atau `POST /api/agent-event`. Status `waiting` / `approval` / `question`
membuat Digidaw menyampaikan pertanyaan agen (atau Web Push ke HP bila Anda pergi), lalu Anda menjawab:

- *"setujui Antigravity"* / *"tolak Claude"* — mengirim jawaban ke terminal agen itu
- *"jalankan test di Antigravity"* — mengirim perintah tes proyek (`tests/run_all.sh`, `pytest`, `cargo test`, `go test`, atau `npm test`, sesuai proyek)
- *"balas ke agen lanjutkan ke tahap 2"* — mengirim balasan bebas

Clipboard Anda dipulihkan setelah menempel, dan langkah yang butuh *"ya"* tetap lewat konfirmasi keamanan.

---

## 🧰 Skrip buatan sendiri & kipas (Arch Linux)
- *"Buka skrip"*: membuka pengelola skrip yang sama dengan Super+S (`~/myskrip/atur.sh`, fzf).
- *"Jalankan skrip cek cpu"*, *"jalankan backup"*: menjalankan skrip di `~/myskrip` menurut namanya, di jendela terminal
  yang terlihat, sehingga menu, pertanyaan, dan kata sandi sudo tetap Anda yang menjawab. Skrip baru langsung dikenal.
  Nama yang kurang pasti ditanyakan dulu; kalimat Anda sendiri tidak pernah dijalankan sebagai perintah.
- *"Tutup skrip"*: menutup jendela pengelola atau skrip yang dibuka Digidaw, tidak yang lain.
- *"Kipas 50 persen"*, *"fanset 70"*, *"kipas maksimal"*, *"kipas otomatis"*, *"kipas berapa persen"*: lewat `nbfc`.
  *"Matikan kipas"* menunggu "ya". Di laptop ini kipas tidak bisa benar-benar berhenti: nilai 0 tetap sekitar 2480 RPM.
  Kipas yang diatur manual tidak mengikuti suhu, jadi kalau CPU bertahan di 75°C (`FAN_SAFE_CELSIUS`) kipas kembali otomatis dan Digidaw memberi tahu.

## 💱 Harga dan waktu, langsung dari sumbernya

*"Harga emas hari ini"*, *"harga bitcoin"*, *"kurs dolar"*, *"100 dolar berapa rupiah"*, *"jam berapa di Tokyo"* dijawab dalam sekejap dari sumber publik, tanpa lewat pencarian dan AI.
Harga emas adalah harga dunia per gram; emas Antam biasanya sedikit lebih mahal. Kalau sumbernya tak terjangkau, Digidaw mengatakannya, bukan menebak.

## 🔐 Update Arch dan perintah sudo

- *"Update sistem"*: Digidaw menyebut jumlah paketnya dan bertanya dulu. Setelah *"ya"*, ketik kata sandi di jendela sistem yang muncul di laptop. Update berjalan di latar
  belakang sebagai unit sistem (tetap selesai walau Digidaw atau sesi desktop mati; Digidaw yang menyala lagi meneruskan pemantauannya), laptop tidak tidur selama itu, dan hasilnya
  dikabarkan, juga ke HP. Mirror yang lambat tidak lagi membatalkan update; unduhan yang gagal dicoba lagi sampai 3 kali tanpa kata sandi
  baru (paket yang sudah terunduh tidak diunduh ulang). *"Status update"* atau *"sudah berapa persen update"* menyebut progresnya, dan HUD PC serta HP menampilkannya. Log lengkapnya di `/var/log/digidaw-update.log`. Dengan baterai di bawah 30 persen tanpa charger, update tidak dimulai.
- *"Update AUR"* dan *"update lewat terminal"* membuka terminal, supaya isi paket AUR bisa dibaca sebelum dibangun.
- *"Sudo systemctl restart bluetooth"*: perintahnya dibacakan persis, ditanya, lalu kata sandi di jendela sistem. Bisa juga dengan kalimat biasa (*"pasang paket htop"*), AI yang menyusun
  perintahnya dan Digidaw tetap membacakannya dulu. Perintah yang menghapus atau memformat disk ditolak; pakai terminal untuk itu.
- Kata sandi tidak pernah sampai ke Digidaw dan tidak disimpan. Karena jendelanya di laptop, dari HP kata sandinya tetap harus diketik di laptop.

## 🖥️ HUD Holografik

Buka **Kesehatan → Studio** untuk memeriksa waktu respons, profil mikrofon, aktivitas layanan,
memori dan riwayat preferensi. Coba *“siapkan sesi belajar 25 menit”* atau *“rekam makro pagi”*.
Fokus otomatis dan penyimpanan sesi otomatis tersedia di **Control Panel → Umum** dan awalnya mati.
Lihat [panduan Studio, perintah, privasi dan pengujian](docs/studio.md).

**Di PC**, HUD menampilkan tiga kolom. Kolom kiri memuat pintasan **Jaringan Otak** dan **Papan Tugas**,
agenda, cuaca, status sistem, dan kontrol lampu. Di tengah ada indikator suara, percakapan terakhir, kolom perintah,
serta tab **Koneksi AI**, **Agen**, **Ingatan**, dan **Kesehatan**. Kolom kanan memuat riwayat percakapan,
kontrol media, **Project**, dan **Generate**. Pada jendela sempit, kolom perintah muncul lebih dulu.

- Tekan **/** untuk mengetik perintah. Saat percakapan masih kosong, pilih contoh untuk mengisi kolom, lalu tekan **Enter** untuk mengirim.
- Klik kaca pembesar di **Percakapan** untuk menyaring pesan yang tampil. Tekan **Esc** saat mengetik di kotak pencarian untuk menampilkan semua pesan lagi.
- Klik **Mode fokus** di sebelah ikon pengaturan untuk menyembunyikan panel tambahan. Klik lagi untuk mengembalikannya.

**Koneksi AI** menampilkan setiap AI yang dipakai Digidaw dan keadaannya saat ini, diperbarui setiap 10 detik: Gemini (otak
online), Qwen (otak lokal), Antigravity dan Claude Code (agen koding), Google Speech dan Whisper (pengenal suara), suara Ardi
dan Piper (suara), sidik suara, dan pembuat gambar. Hijau = tersambung, jingga = terbatas (misalnya batas per menit penuh),
merah = terputus (tidak ada internet, kunci ditolak, kuota habis), abu-abu = tidak dipakai di laptop ini. Yang terputus juga
diberitahukan lewat notifikasi. Klik sebuah kartu untuk rinciannya. Untuk Gemini, rinciannya berupa tabel per model: dipakai berapa kali
menit ini dan hari ini, berapa token, dan sisa kuota harian bila batasnya diketahui. Google tidak memberi tahu sisa kuota gratis,
jadi angka ini dihitung Digidaw sendiri. Kuota harian Google pulih pukul 15.00 WIB, dan batas sebuah model dipelajari dari
jawaban Google saat kuotanya habis (`config.GEMINI_DAILY_LIMITS` untuk yang sudah diketahui). Kunci API tidak pernah
ditampilkan. **Agen** menunjukkan apa yang sedang dikerjakan Digidaw (mendengarkan, riset web, tugas di layar, membangun
project, pemantauan, pengingat). **Ingatan** menampilkan fakta yang diingat, kebiasaan yang dikenali, koreksi yang dipelajari, dan cara
perintah hari ini dijawab (langsung, Qwen, atau Gemini).

**Di HP**, seperti aplikasi: tombol **mic di tengah** tersedia di setiap halaman (ketuk lalu bicara, atau tahan seperti
walkie-talkie), jawabannya muncul di kotak tepat di atasnya.
- **Beranda**: sapaan, cuaca, baterai, volume, *Berikutnya* (alarm dan agenda terdekat), percakapan, musik, lampu.
- **Kendali**: workspace, jendela terbuka (ketuk untuk menampilkan, ⋯ untuk memindah atau menutup), buka cepat, berbagi dengan PC.
- **Layar**: gambar PC (*Perbesar* memutarnya memenuhi layar HP), lalu pilih *Touchpad* atau *Keyboard*.
- **Agenda**: alarm & timer (pasang alarm tanpa suara dengan *+ Alarm*), agenda per *Hari ini / Besok / Minggu ini / Nanti*.
- **Pengaturan** (ikon gerigi) dan tombol **Dengar** untuk mode tanpa sentuh ada di bagian atas.

Membatalkan alarm atau pengingat lewat HUD selalu ditanya dulu, dan pembatalannya tercatat di log. Saat alarm berbunyi,
layar HP penuh dengan jam, tombol **BERHENTI** dan **Tunda**. Halaman HUD dibaca ulang setiap dibuka, jadi perubahan tampilan
cukup dimuat ulang (Ctrl+R di PC, tutup lalu buka di HP) tanpa me-restart Digidaw.

Indikator suara di [HUD lokal](http://127.0.0.1:8765/) mengikuti status Digidaw. Biru berarti siaga,
hijau berarti mendengarkan, dan jingga berarti memproses. Periksa teks di bawah indikator untuk melihat
status mikrofon. Jika jendela tertutup, tekan **Ctrl+Alt+H** atau ucapkan *"Digidaw, tampilkan HUD"*.

Keamanan: server HUD hanya menerima koneksi dari PC ini dan setiap perintah butuh token sesi acak,
sehingga website lain yang terbuka di browser tidak bisa mengirim perintah ke Digidaw.

---

## 🎙️ Contoh Perintah

DIGIDAW berjalan dalam **Agent Mode**: Gemini AI memahami maksud Anda lalu menjalankan
*skill* yang dibutuhkan (bisa beberapa sekaligus). Bicara saja secara natural.

| Kategori | Contoh Perintah |
| :--- | :--- |
| **Musik & Video** | *"Putar lagu Coldplay Yellow"* (langsung terputar, tanpa klik), *"Putar playlist lagu galau"* (YouTube Mix non-stop), *"Pause"*, *"Lanjutkan"*, *"Lagu berikutnya"*, *"Lagu apa ini?"*, *"Maju 30 detik"*, *"Ulangi lagu ini"*, *"Layar penuh"*, *"Tutup pemutar YouTube"* |
| **Vision & Point & Speak** | *"Lihat layar saya, ini error apa?"*, *"Bantu debug kode ini"*, *"Apa yang saya tunjuk?"*, *"Jelaskan ini"*, *"Terjemahkan ini"*, *"Kenapa error ini?"*, *"Bandingkan ini dengan yang tadi"*, *"Klik ini"*, *"Pindahkan ini ke workspace 3"* |
| **Studio & Makro** | *"Siapkan sesi belajar 25 menit"*, *"Rekam makro pagi"* → *"Selesai rekam makro"*, *"Fokus pesan 30 menit"*, *"Simpan percakapan sebagai skripsi"*, *"Respons suara singkat / lengkap / otomatis"*, *"Saran kebiasaan hari ini"* |
| **Info Real-time** | *"Harga emas Antam hari ini?"*, *"Persib kemarin menang?"*, *"Berita teknologi hari ini"*, *"Briefing harian"* |
| **Protokol** | *"House Party Protocol"*, *"Aktifkan protokol kerja / santai / fokus / tidur"*, *"Clean Slate Protocol"*, *"Buat protokol baru bernama gaming: buka Steam dan volume 60"* |
| **Catatan & Dikte** | *"Buka notepad dan catat berikut: rapat jam 3"*, *"Tambahkan ke catatan tadi: bawa laptop"*, *"Mulai dikte"* → semua ucapan diketik ke aplikasi aktif, *"Selesai dikte"* |
| **Aplikasi & Jendela** | *"Buka Steam"*, *"Tutup Chrome"* (ditutup normal, seperti klik X), *"Paksa tutup Spotify"*, *"Pindah ke WhatsApp"*, *"Maksimalkan jendela ini"*, *"Taruh Chrome di kiri layar"*, *"Jendela apa saja yang terbuka?"* |
| **Website** | *"Buka Instagram"*, *"Buka detik.com"*, *"Googling resep nasi goreng"* |
| **Kendali PC** | *"Klik tombol Download"*, *"Buka Firefox lalu cari harga RTX 4060"*, *"Matikan wifi"*, *"Mode hemat baterai"* — lihat [Kendali Penuh PC](#️-kendali-penuh-pc) |
| **File & Folder** | *"Buka folder Downloads"*, *"Cari file skripsi"*, *"Buat folder Proyek di desktop"*, *"Hapus file X"* (masuk Tempat Sampah) |
| **Pembersihan** | *"Bersihkan penyimpanan"*, *"Cek sampah penyimpanan"*, *"Bersihkan cache AUR"*, *"Kosongkan tempat sampah"* |
| **Volume & Layar** | *"Volume 40"*, *"Keraskan suara"*, *"Mute"*, *"Kecerahan 70"*, *"Screenshot"* (tersimpan + disalin ke clipboard) |
| **Keyboard & Clipboard** | *"Ketik halo semuanya"* (selalu huruf kecil), *"ketik enter"*, *"tekan enter 3 kali"*, *"Tekan ctrl+s"*, *"Ringkas teks yang saya copy"*, *"Salin hasilnya ke clipboard"* |
| **Lampu Keyboard** | *"Buka menu keyboard"*, *"lampu keyboard mode pelangi"*, *"kecerahan lampu keyboard 50 persen"* |
| **Kesehatan Digidaw** | *"Cek kesehatan digidaw"*, *"pulihkan digidaw"*, *"analisis masalah digidaw"* |
| **Dokumen Lokal** | *"Indeks dokumen saya"*, *"cari di dokumen saya tentang jaringan komputer"* |
| **Obsidian** | *"Catat skill Python: ..."* (auto-`[[wikilink]]`), *"Hubungkan catatan Python ke Digidaw"*, *"Naikkan level skill Python ke mahir"*, *"Tambah target skill Python: ..."*, *"Tandai selesai X di obsidian"*, *"Simpan hasil analisis/riset ke obsidian"*, *"Catat progres koding ke obsidian"*, *"Rekap hari ini ke obsidian"*, *"Uji skill Python saya"*, *"Audit vault obsidian"*, *"Buka semua isi catatan digidaw di obsidian"*, *"Buka jaringan otak"* |
| **Papan Tugas Obsidian** | *"Buka papan tugas Obsidian"*, *"Tugas Obsidian hari ini"*, *"Tugas terlambat di Obsidian"* |
| **Otak Digidaw (Obsidian)** | *"Buka otak digidaw di obsidian"*, *"Buka canvas otak digidaw"*, *"Sinkronkan otak digidaw ke obsidian"*, *"Buka instruksi digidaw"*, *"Muat ulang instruksi obsidian"*, *"Jalankan playbook Mode Fokus Kerja"*, *"Buat review mingguan di obsidian"* |
| **Dev & Mode Kuliah** | *"Daftar proyek"*, *"Status proyek digidaw"*, *"Buka proyek hyprland"*, *"Mode kuliah"* |
| **Agen Koding** | *"Status agen"*, *"setujui Antigravity"*, *"jalankan test di Antigravity"* |
| **Timer, Alarm & Agenda** | *"Ingatkan saya 10 menit lagi angkat jemuran"*, *"Ingatkan jam 15:30 meeting"*, *"Volume alarm 100 persen"*, *"Volume alarm ikuti volume laptop"*, *"Masukkan jadwal di layar ke agenda"*, *"Batalkan semua timer"* |
| **Mode Tanpa Suara & Pengaturan** | *"Mode tanpa suara"* / *"Mode bersuara"*, *"Buka pengaturan"* (HyprControl), *"Buka pengaturan digidaw"* / *"Buka setup cepat"* |
| **Sistem** | *"Status sistem"*, *"Cuaca hari ini"*, *"Cek jaringan"*, *"Kunci komputer"*, *"Matikan komputer"*, *"Batalkan shutdown"* |
| **Memori** | *"Ingat bahwa nama panggilan saya King"*, *"Apa yang kamu ingat tentang saya?"* |
| **Perintah bebas** | *"Jalankan perintah lsblk"* — perintah bash apa saja, untuk hal yang belum ada skill-nya |
| **Keluar** | *"Keluar"*, *"Exit"*, *"Shutdown Digidaw"* |

### 🎵 Tentang Pemutar YouTube
Lagu/video diputar di jendela browser khusus DIGIDAW (profil terpisah, tidak menyentuh browser Anda) sehingga
video **langsung terputar tanpa klik**, iklan dilewati, dan bisa di-pause/lanjut/skip/seek dengan tepat. Satu tab
dipakai ulang untuk setiap lagu. Browser mengikuti browser default Anda (**Firefox** dikendalikan lewat WebDriver
BiDi; **Chrome/Edge/Brave/Chromium** lewat DevTools); ubah di Control Panel → Media. Anda boleh login YouTube
sekali di jendela itu; login-nya tersimpan. Perintah *pause / lanjutkan / berikutnya / lagu apa ini* juga
berlaku untuk Spotify dan pemutar lain lewat MPRIS (`playerctl`).
Catatan: jendela khusus ini membuka port kendali lokal (hanya dari PC ini), jadi gunakan untuk media saja,
jangan untuk login bank/email.

### Jaringan Otak Digidaw

Pilih **Jaringan Otak** di HUD atau buka [graf lokal](http://127.0.0.1:8765/graph). Tekan **/** untuk
membuka pencarian, ketik judul, tag, atau potongan isi dalam pratinjau, lalu pilih hasil dengan **↑**, **↓**, dan **Enter**.
Tombol panel di kiri atas membuka atau menyembunyikan daftar. Angka di kanan setiap judul menunjukkan jumlah koneksi.

- **Tugas aktif** dan **Yatim** menyaring daftar sekaligus menyorot hasil di graf. Klik nama kategori untuk menyembunyikannya. **Atur ulang** menghapus pencarian dan filter.
- Pilih simpul lalu klik **Fokus** untuk melihat koneksi langsung. Klik tautan biru di pratinjau untuk berpindah catatan. **Esc** keluar dari fokus dan **R** memusatkan graf saat kursor berada di luar kolom teks.
- Klik **Hubungkan**, lalu pilih catatan sumber dan tujuan di daftar atau graf untuk menambahkan tautan ke catatan sumber. Tekan **Esc** sebelum memilih tujuan untuk membatalkan.
- Gunakan **Catatan baru** untuk mencatat, **Edit** untuk menyunting Markdown, atau **⋯** untuk audit, sinkronisasi, dan membuka Obsidian.

### Papan Tugas Obsidian

Ucapkan **“Buka papan tugas Obsidian”** atau pilih **Papan Tugas** langsung di HUD.
Tombol yang sama tersedia di **Jaringan Otak**. Bila vault belum ditemukan, pilih foldernya di
**Control Panel → Folder & Project → Folder Vault Obsidian**.

| Ucapan | Hasil |
|---|---|
| “Tambah tugas Obsidian kirim laporan tenggat besok” | Menambah satu checklist di Daily Note hari ini. |
| “Tambah target proyek Digidaw tentang uji mikrofon tenggat Jumat” | Memasukkan target ke catatan proyek Digidaw. |
| “Tugas Obsidian hari ini” atau “Tugas Obsidian besok” | Membacakan tugas aktif sesuai tanggal tenggat. |
| “Tugas terlambat di Obsidian” atau “Tugas Obsidian tanpa tenggat” | Membacakan jumlah dan hingga empat tugas yang sesuai. |
| “Tunda tugas laporan di Obsidian sampai lusa” | Mengganti tenggat jika tugasnya dapat dikenali. |
| “Tandai selesai laporan di Obsidian” | Mencentang tugas dan mencatat tanggal penyelesaian. Jika ada beberapa kecocokan, pilih satu di papan. |

Pilih hari di deretan tujuh tanggal untuk melihat tugas yang jatuh tempo. Kotak pencarian menyaring
tugas dan nama catatan dalam tampilan aktif. Klik tanggal di samping tugas untuk mengubah atau
menghapus tenggat. Klik nama catatan untuk membuka berkas aslinya. Untuk membatalkan centang,
buka **Selesai** lalu klik kembali tanda centang.

Papan membaca checklist Markdown langsung dari vault. Tenggat ditulis sebagai `📅 YYYY-MM-DD`
dan tanggal selesai sebagai `✅ YYYY-MM-DD`. Tugas tanpa tanggal tetap masuk **Tanpa tenggat**,
termasuk tugas di Daily Note. Tenggat tidak membuat alarm atau acara kalender.
Folder tersembunyi, templat, lampiran, salinan Digidaw Notes, symlink, dan berkas di atas 2 MiB dilewati.
Jika berkas berubah sejak dibuka, muat ulang sebelum menyimpan. Salin dahulu suntingan yang belum tersimpan
dari editor grafik. Untuk isi catatan di atas 200.000 byte, gunakan editor Obsidian.

### 🛡️ Safety Protocol
Aksi berbahaya/tidak bisa dibatalkan (shutdown, restart, sleep, sign out, kosongkan Tempat Sampah,
hapus file temp, jalankan perintah bash) selalu ditanyakan dulu, jawab **"ya"** atau **"tidak"**.
Ini mencegah salah dengar mikrofon berakibat fatal. Bisa dimatikan lewat
`CONFIRM_DANGEROUS_ACTIONS = False` di `config.py` (tidak disarankan).

### 🔔 Peringatan Proaktif
Tanpa diminta, Digidaw akan bicara saat baterai tinggal 20/10/5%, charger dicolok/dicabut,
baterai penuh, CPU > 90% lebih dari 1 menit, CPU terlalu panas, RAM hampir penuh, disk root < 5 GB,
ada pesan masuk, atau sebentar lagi hujan (lihat *Asisten Proaktif*).

### 📴 Mode Offline
Jika internet/Gemini tidak tersedia, DIGIDAW otomatis memakai pencocokan kata kunci lokal
untuk perintah-perintah dasar di atas.

---

## ⚙️ Pengaturan Penting (`config.py`)

| Pengaturan | Fungsi |
| :--- | :--- |
| `REQUIRE_WAKE_WORD`, `FOLLOWUP_SECONDS` | Wajib sebut "Digidaw" / lama jendela percakapan lanjutan |
| `PUSH_TO_TALK_HOTKEY` | Hotkey bicara/menyela (default `ctrl+alt+d`) |
| `STT_PRIVACY_MODE`, `OFFLINE_STT` | Pemeriksaan panggilan di laptop dan pengenalan perintah tanpa internet |
| `MIC_AUTO_RESTORE` | Pulihkan volume mikrofon yang rendah di luar panggilan |
| `TTS_ENGINE`, `EDGE_VOICE_ID`, `EDGE_VOICE_EN` | Mesin & karakter suara (default: Ardi untuk Indonesia, Ryan British untuk Inggris) |
| `MEDIA_BROWSER`, `MEDIA_BRING_TO_FRONT`, `YOUTUBE_AUTO_SKIP_ADS` | Perilaku pemutar YouTube |
| `DUCK_MEDIA`, `DUCK_LEVEL` | Kecilkan musik saat Digidaw bicara |
| `HUD_ENABLED`, `HUD_AUTO_OPEN`, `HUD_PORT` | HUD holografik |
| `PROACTIVE_ALERTS` | Peringatan baterai/CPU/RAM/disk |
| `USER_TITLE` | Sapaan untuk Anda (default "Sir") |
| `GESTURE_*` | Mode gestur kamera: hotkey, gaya kursor, kehalusan, sensitivitas, batas diam, bunyi umpan balik |
| `STREAM_REPLIES` | Ucapkan jawaban AI kalimat demi kalimat sambil ditulis |
| `BRAIN_MODE`, `LOCAL_MODEL`, `ADDRESS_STYLE` | Otak hybrid, model Ollama, gaya bicara saya/Anda atau aku/kamu |

Pengaturan dari Control Panel tersimpan di `settings.json` dan menimpa nilai di `config.py`.
Protokol tersimpan di `protocols.json` (bisa diedit manual), memori di `memory_semantic.json`,
catatan di folder Documents/Digidaw Notes, screenshot di Pictures/Screenshots.

Jika `DIGIDAW_RUNTIME_DIR` diatur, Digidaw memakai `.env`, `settings.json`, kebiasaan, log, dan audio sementara
di folder tersebut. Profil baru tidak menyalin pengaturan atau kunci dari folder proyek. Variabel lingkungan
yang sudah diekspor tetap berlaku. Model di `models/` tetap dipakai bersama.

---

## 🧩 Struktur Kode & Menambah Skill

| File | Isi |
| :--- | :--- |
| `main.py` | Titik masuk, dashboard, cek dependency |
| `core.py` | Orkestrator: antrean perintah, wake word, follow-up, dikte, push-to-talk |
| `brain.py` | Router perintah cepat, otak hybrid (Qwen lokal + Gemini agent), koreksi & penjaga klaim palsu |
| `local_llm.py` · `llm.py` | Klien Ollama · klien & rotasi model Gemini |
| `alarm_sounds.py` · `hud/agenda.html` · `jadwal_kuliah.py` | Suara alarm milik pengguna · halaman agenda · jadwal mingguan |
| `hearing.py` | Memilih tebakan Google yang paling dipahami |
| `site_finder.py` | Mencari alamat situs dari namanya |
| `name_spotter.py` · `scripts/train_wake.py` | Mendengar nama dari suaranya (openWakeWord) · melatihnya, termasuk dengan suara pengguna |
| `teaching.py` | Contoh dari pemakaian nyata untuk otak lokal |
| `everyday.py` | Hal kecil sehari-hari: volume, kecerahan, penyimpanan, aplikasi berat, kecepatan internet, salin-tempel, stopwatch, catatan |
| `routines.py` · `protocols.py` | Mengajarkan rutinitas dan kata lewat percakapan · menyimpan dan menjalankannya |
| `local_router.py` · `experience.py` | Pilihan paksa otak lokal (daftar alat, argumen) · belajar dari Gemini |
| `screen_agent.py` · `pc_control.py` · `file_tools.py` | Tugas di layar · mouse, tangkapan layar, Wi-Fi/Bluetooth/daya/audio · file |
| `persona.py` · `habits.py` · `memory.py` | Gaya bicara natural · kebiasaan & koreksi salah dengar · memori jangka panjang |
| `system_control.py` | Skill sistem: aplikasi, file, volume, catatan, timer, power, dll |
| `media.py` · `firefox_player.py` | Pemutar YouTube (DevTools / WebDriver BiDi), media session, ducking |
| `window_manager.py` · `window_manager_linux.py` | Jendela & workspace (Arch Linux / Hyprland) |
| `linux_desktop.py` · `oscompat.py` | Lapisan sistem Arch Linux (hyprctl, PipeWire, XDG, pembantu OS) |
| `ai_skills.py` · `screen_context.py` | Vision layar, pencarian web, berita · konteks jendela & tab yang aktif |
| `protocols.py` · `alarms.py` · `monitor.py` | Protokol multi-langkah · timer/alarm · peringatan proaktif |
| `presence.py` · `notifications.py` · `weather.py` | Tahu Anda pergi/kembali · pesan masuk · prakiraan & peringatan hujan |
| `smarthome.py` · `home_auto.py` | Lampu Bardi/Tuya (koneksi tetap, suasana, kedip, fajar) · lampu otomatis ikut matahari & Anda |
| `watchers.py` · `daily.py` · `whatsapp.py` | "Kabari saya kalau …" · waktu layar & rangkuman hari · balas WhatsApp (Whatsie) |
| `aec.py` | Peredam gema sendiri: Digidaw bisa disela saat bicara |
| `fast_click.py` · `atspi_bridge.py` | Klik instan (semantik, AT-SPI2, cache piksel, OCR lokal) · jembatan pohon aksesibilitas |
| `gesture_mouse.py` · `hud/gesture_pip.html` | Mouse gestur kamera dengan profil per-aplikasi · pratinjau PiP |
| `self_health.py` · `diag.py` · `antigravity_analysis.py` | Kesehatan diri & pemulihan · insiden & crash · analisis ke Antigravity |
| `keyboard_light.py` · `hud/keyboard.html` | Lampu keyboard RGB Acer Nitro · jendela Keyboard RGB Studio |
| `local_rag.py` · `rag_skills.py` · `memory.py` | Pencarian dokumen & catatan offline · analisis dokumen terbuka · memori semantik |
| `agent_monitor.py` | Pantau agen koding terminal, persetujuan & balasan lewat suara |
| `tests/` · `scripts/pre-commit` | Tes otomatis (`tests/run_all.sh`) · hook yang menjalankannya sebelum commit |
| `sysadmin.py` · `quick_facts.py` | Perintah sudo dan update Arch · harga kripto, emas, kurs, jam di kota lain |
| `hud_server.py` · `hud/index.html` | Server & tampilan HUD |
| `project_builder.py` · `generator.py` | Buat project · gambar & dokumen dengan suara |
| `settings.py` | Skema & penyimpanan Control Panel (`settings.json`), autostart, pemilih folder |
| `tts.py` · `stt.py` · `local_stt.py` | Suara keluar (Edge neural, cache) · pengenalan suara (Google + Whisper lokal) |
| `dnscache.py` | Cache DNS di dalam Digidaw (jaringan yang sering kehilangan paket tidak lagi membuat jeda 5 detik) |
| `check_setup.py` · `setup_digidaw.sh` | Pemeriksaan & instalasi |

### 🧪 Pengujian

```bash
bash tests/run_all.sh                                       # semua suite, paralel
DIGIDAW_TEST_JOBS=1 bash tests/run_all.sh                   # berurutan
bash tests/run_all.sh tests/test_voice_resilience.py tests/test_hud.py
scripts/install-hooks.sh                                    # jalankan semua tes sebelum git commit
```

Setiap suite mendapat `HOME`, folder runtime dan `TMPDIR` sementara serta audio dummy. Sebagian tes membutuhkan
soket lokal. Gunakan `DIGIDAW_VENV` jika lingkungan Python ada di luar lokasi bawaan. Bila tes kecepatan gagal
saat mesin sibuk, jalankan lagi suite tersebut sendiri.

Uji tampilan HUD opsional membutuhkan Chromium atau Google Chrome. Tes ini memakai profil browser sementara
dan data simulasi atau vault sementara pada beberapa ukuran jendela. Dua skrip pertama menerima opsi
`--screenshots /tmp/digidaw-hud` untuk menyimpan hasilnya. Skrip terakhir menerima langsung lokasi folder.

```bash
"${DIGIDAW_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/digidaw/venv}/bin/python" tests/check_hud_browser.py
"${DIGIDAW_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/digidaw/venv}/bin/python" tests/check_graph_browser.py
"${DIGIDAW_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/digidaw/venv}/bin/python" tests/check_obsidian_browser.py /tmp/digidaw-hud
```

Menambah skill: tulis fungsi Python (dengan type hint + docstring yang jelas) di modul yang sesuai,
lalu masukkan ke daftar `AI_TOOLS` modul itu. Gemini otomatis bisa memakainya, dan skill itu juga
bisa dipakai di dalam protokol. Agar Qwen juga bisa memakainya, tambahkan nama dan keterangannya ke `CATALOG`
(`local_router.py`).

---

## 🔐 Data Pribadi

Daftar `.gitignore` mengecualikan berkas lokal berikut dari Git secara bawaan.
`.env` (API key), `settings.json` (pengaturan Control Panel), `memory_semantic.json` (memori),
`habits.json` (kebiasaan & koreksi), `alarms.json`, `logs/`, model di `models/`, dan profil browser pemutar
`browser_profile*/`. Layanan daring yang Anda gunakan tetap dapat menerima data untuk menjalankan perintah,
misalnya audio untuk pengenalan suara, teks untuk sintesis suara, atau permintaan ke Gemini.
