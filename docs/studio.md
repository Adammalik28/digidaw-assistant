# Studio Digidaw

Buka HUD desktop, pilih **Kesehatan → Studio**. Tombol **Ringkas** membuka jendela kecil untuk memantau mikrofon. Jika browser memblokir jendela baru, buka jalur `/studio` di alamat HUD desktop. Studio memakai server lokal dan token HUD yang sama. Halaman ini hanya tersedia lewat HUD desktop.

## Perintah yang bisa dicoba

| Ucapan | Hasil |
|---|---|
| “Siapkan sesi belajar 25 menit” | Menawarkan sesi tersimpan yang cocok atau Firefox, menyaring pesan biasa, dan memasang timer setelah konfirmasi. |
| “Siapkan semuanya untuk saya mengerjakan tugas kuliah” | Menawarkan sesi kuliah selama 25 menit dan menyebut agenda terdekat yang cocok untuk hari ini atau besok. |
| “Siapkan sesi ngoding 45 menit” | Menggunakan sesi ngoding atau membuka VS Code. Durasi yang diterima 1–180 menit. |
| “Ulangi langkah gagal” | Menawarkan langkah rencana yang gagal selama lima menit terakhir. Langkah yang berhasil tetap selesai. |
| “Lanjutkan sesi terakhir” | Meminta konfirmasi sebelum memulihkan sesi terbaru. Jendela lain tetap terbuka. |
| “Buka proyek yang kemarin saya kerjakan” | Menawarkan untuk membuka dan menjalankan proyek Digidaw berdasarkan tanggal pembaruan metadata lokal. |
| “Fokus pesan 30 menit” atau “Akhiri fokus pesan” | Mengatur penyaringan pengumuman pesan biasa. Panggilan dan kontak prioritas tetap mengikuti pengaturan yang ada. |
| “Simpan percakapan sebagai skripsi” | Meminta persetujuan untuk menyimpan pertanyaan dan jawaban terakhir di laptop. |
| “Lanjutkan percakapan skripsi” | Menghadirkan kembali kutipan percakapan ke percakapan aktif. |
| “Konteks skripsi” | Menyebut kecocokan kata di beberapa sumber lokal. |
| “Respons suara singkat”, “Respons suara lengkap” atau “Respons suara otomatis” | Menyimpan pilihan panjang jawaban di pengaturan suara. |
| “Riset tentang energi surya” | Mencari beberapa sumber. Lanjutkan dengan “Bacakan rinciannya” atau “Buka sumber kedua”. |
| “Saran kebiasaan hari ini” | Membacakan pola kebiasaan dan menawarkan makro untuk pasangan tindakan yang berulang. |

Pilih nama ruang kerja yang mudah dibedakan. Misalnya, simpan sesi bernama “Kuliah” saat editor dan bahan kuliah terbuka. Pemulihan mengikuti kemampuan sesi Hyprland yang sudah ada. Isi dokumen yang belum disimpan atau semua tab browser tidak selalu bisa dikembalikan.

## Respons dan bahasa pribadi

**Studio → Kinerja** menghitung berapa kali Digidaw bisa mengambil target langsung dari kalimat atau memakai hasil alat tanpa meminta model menyusun ulang jawaban. Misalnya, bila model lokal telah memilih alat untuk “tolong tampilkan folder Kuliah”, Digidaw bisa mengambil nama folder langsung. Permintaan seperti “putar lagu yang tadi” masih membutuhkan konteks. Penghitung ini menunjukkan pemakaian tiap jalur. Satu perintah dapat memakai beberapa jalur.

Di **Studio → Aktivitas → Koreksi kata**, periksa usulan setelah minimal dua koreksi yang konsisten untuk nama aplikasi, jendela atau situs. Contohnya, jika “buka firefoks” gagal menemukan aplikasi dan “buka firefox” langsung berhasil, pengulangan pola itu bisa memunculkan saran “firefoks → firefox”. Bukti dari pencarian gagal hanya disimpan selama sesi berjalan. Digidaw juga memeriksa koreksi kalimat yang sudah tersimpan di profil lokal. Bila ada dua maksud berbeda, Digidaw menahan saran.

Pilih **Ajarkan** untuk memakai kata itu di perintah lain, **Abaikan** untuk menutup usulan atau **Lupakan** untuk menghapus penggantian kata. Pengaturan ini terpisah dari ingatan atas kalimat utuh serta koreksi yang Anda ajarkan langsung. Hitungan berhasil dan gagal untuk penggantian kata berlaku selama sesi aktif.

Di **Control Panel → Suara → Panjang respons suara**, mode **Otomatis** dapat mempersingkat konfirmasi volume, kecerahan, workspace, aplikasi dan folder saat fokus pesan aktif atau saat perintah beruntun. Mode **Singkat** juga meminta model mengutamakan inti jawaban lisan. Ucapkan “jelaskan secara rinci” bila perlu. Mode **Lengkap** menonaktifkan pemendekan adaptif. Keluaran terminal yang panjang tetap diringkas untuk dibacakan. Teks jawaban tersedia di HUD.

## Meninjau sumber riset

Riset mendalam dapat menjalankan tiga kueri berbeda secara paralel. Digidaw menyelingi hasil dari beberapa kueri dan mesin pencari, memilih maksimal satu URL per host, lalu menghapus artikel dengan isi identik. Hingga lima halaman dipilih berdasarkan isi artikel, kecocokan kata kunci, judul, jenis domain dan panjang teks. Saat bukti belum cukup, model dapat meminta pencarian kedua.

HUD menampilkan daftar halaman bernomor mengikuti urutan rujukan yang diterima. Digidaw memberi tahu bila jawaban hanya mengutip satu halaman. Bila model lokal mengambil alih, daftar menunjukkan halaman yang dibaca. Validasi nomor sumber memeriksa keberadaan halaman dalam hasil, tanpa memverifikasi setiap klaim. Periksa tanggal dan isi sumber asli sebelum memakai informasi penting.

## Rekam dan periksa makro

1. Ucapkan “Rekam makro pagi”.
2. Berikan perintah seperti “Buka Firefox” dan “Atur volume 30 persen”. Perintah dijalankan saat perekaman.
3. Periksa hasilnya di **Aktivitas**. Ucapkan “Selesai rekam makro” lalu setujui langkah yang disebutkan. Gunakan “Batal rekam makro” untuk membuang rekamannya.
4. Ucapkan “Jalankan rutinitas pagi”.

Perekam menerima hingga sepuluh langkah selama lima menit. Tindakan yang didukung meliputi membuka aplikasi, berpindah workspace, mengatur volume dan kecerahan, membuat timer sederhana, serta mengatur lampu. Langkah dengan argumen tambahan, tombol, pesan, URL, rekaman mikrofon, dan rutinitas bersarang tidak ikut disimpan. Membatalkan perekaman tidak membatalkan tindakan yang sudah dijalankan.

## Pengaturan dan privasi

Di **Control Panel → Umum**, **Fokus otomatis** dan **Simpan sesi kerja otomatis** awalnya mati. Opsi fokus menyaring pengumuman pesan biasa saat editor kode atau aplikasi presentasi yang dikenali aktif. Pesan tetap bisa diperiksa. Setelah diaktifkan, penyimpanan sesi mengambil susunan jendela, judul, direktori dan lingkungan kerja setiap sepuluh menit saat pengguna hadir. Sesi “Lanjut otomatis” diperbarui bila ada jendela. Sesi manual dengan nama sama tidak ditimpa. Menonaktifkan fitur menghentikan pengambilan berikutnya. Hapus sesi lama lewat pengelola sesi.

Tiga penyesuaian awalnya aktif.

- **Pendengaran → Kalibrasi adaptif dan profil mikrofon** menyesuaikan ambang deteksi terhadap kebisingan dan memberi tambahan waktu untuk ucapan panjang atau berjeda. Di **Studio → Kinerja**, pilih Otomatis, Suara pelan, Ruang sunyi atau Ruang ramai. Profil mengikuti identitas sumber audio yang tersedia. Jika sistem hanya melaporkan perangkat generik, perangkat fisik dapat berbagi profil. Grafik berasal dari energi sinyal, ambang ruangan, dan perkiraan gema. Grafik utama memerlukan mode VAD dan grafik gema memerlukan AEC aktif.
- **Pendengaran → Jeda percakapan alami** menambah tiga detik waktu menjawab pertanyaan saat mode percakapan aktif. Edge menggunakan sedikit perubahan nada untuk pertanyaan dan tempo lebih lambat pada kalimat berisi banyak angka.
- **AI → Sesuaikan waktu tunggu** menyesuaikan percobaan ulang dan batas tunggu untuk permintaan singkat. Tiga respons Google STT lambat berturut-turut memicu pemakaian sementara Whisper jika pengenalan offline diizinkan dan model tersedia. Saat Gemini melambat, mode hibrida mengutamakan model lokal untuk permintaan yang sesuai. Pertanyaan yang membutuhkan data aktual tetap memakai jalur daring.

**Privasi** menampilkan jumlah upaya pada jalur layanan yang diukur selama proses aktif, termasuk percobaan ulang dan pemanasan. Angka ini tidak menunjukkan jumlah perintah, ukuran data, atau seluruh lalu lintas jaringan. Mode privat tetap memeriksa panggilan secara lokal saat siaga. Audio perintah atau interupsi, teks keluaran, isi dokumen dan konteks percakapan dapat diproses penyedia daring sesuai perintah dan konfigurasi.

**Memori** menampilkan fakta, sesi dan penanda pilihan. Gunakan **Edit** atau **Hapus** pada satu fakta. Pencocokan antartopik mencari kata yang sama sepanjang minimal empat huruf pada jenis sumber berbeda, termasuk judul agenda 30 hari, nama proyek dan nama dokumen yang dihasilkan. Kecocokan bisa keliru. Penanda menyimpan hingga 30 pasangan, masing-masing maksimal 400 karakter pertanyaan dan 1.000 karakter jawaban. Menyimpan nama yang sama mengganti penanda lama. Hapus lewat **Memori**. Menghapus fakta atau penanda tidak membersihkan salinan lama pada log, cadangan atau konteks percakapan aktif.

## Membaca kinerja dan memulihkan preferensi

**Kinerja** menampilkan median, P95 dan sampel terbaru hingga 120 pengukuran per tahap selama proses berjalan. Antrean, respons model, aliran suara dan pemutaran dapat tumpang tindih. Hindari menjumlahkan angka tersebut. “Awal jawaban utama” dihitung sejak permintaan ke mesin suara sampai audio siap diputar, terpisah dari “Sebentar”. Durasi pemutaran dapat mencakup jeda. Aktivitas menampilkan 50 perintah terakhir yang melalui mesin utama, tanpa teks dan argumen. Status langkah diperkirakan dari hasil alat. Indikator kenaikan memori dan jumlah thread menjadi alasan untuk memeriksa lebih lanjut.

Untuk perintah mikrofon PC, baris **Akhir ucapan** mencakup pengenalan suara, waktu antre, dan pemrosesan. Dengan deteksi aktivitas suara (VAD), titik awal diperkirakan dari bingkai bersuara terakhir. Jika informasi itu tidak tersedia, pengukuran dimulai saat rekaman frasa berakhir.

- **Hasil alat** dihitung saat alat pertama mengembalikan hasil yang tampak berhasil. Alat yang hanya memulai tugas latar bisa melapor sebelum tugasnya selesai.
- **Suara jawaban** dihitung saat mesin suara mulai memutar jawaban utama. Bunyi tanda dan kata pengisi seperti “Sebentar” diabaikan. Jeda perangkat audio setelah pemutaran dimulai tidak terukur.
- **Respons pertama** memakai kejadian paling awal dari keduanya, sekali per perintah. Perintah tanpa salah satu kejadian tersebut tidak menambah sampel.

**Pemulihan** memeriksa JSON dan SQLite setiap 30 menit. Perbedaan ditampilkan tanpa memilih atau menimpa salah satu salinan. Tombol **Pulihkan layanan** menggunakan pemulihan bawaan Digidaw. **Simpan versi** menyimpan preferensi suara, pendengaran, waktu respons dan gestur tertentu. Versi identik berurutan dilewati. Tujuh versi terbaru berada di `data/preferences/`. Tanda “Pernah dipakai” berarti sebuah tindakan dilaporkan selesai dengan preferensi tersebut. Tanda itu tidak menjamin semua perangkat berfungsi. Pemulihan memvalidasi isi, menyimpan preferensi aktif lebih dulu, dan memberitahukan jika aplikasi perlu dimulai ulang. PIN, kunci API, izin dan memori tidak masuk ke versi ini.

## Verifikasi pengembang

Dari direktori proyek, gunakan lingkungan Python Digidaw.

```bash
bash tests/run_all.sh tests/test_studio.py
PY="${DIGIDAW_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/digidaw/venv}/bin/python"
"$PY" tests/check_studio_browser.py
"$PY" tests/soak_studio.py
"$PY" tests/soak_studio.py --hours 8 --realtime
```

Uji browser menjalankan Chrome atau Chromium dengan profil sementara dan server HTTP lokal. Uji ketahanan bawaan mempercepat 24 jam jadwal dengan masukan PCM dan perintah sintetis. Opsi `--realtime` memberi jeda waktu nyata untuk skenario sintetis yang sama. Pengukuran ujung ke ujung memerlukan mikrofon, speaker, aplikasi desktop dan layanan AI nyata.
