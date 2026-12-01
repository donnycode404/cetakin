<p align="center">
  <img src="docs/banner.svg" alt="CetakIn" width="100%">
</p>

<p align="center">
  <a href="https://donnycode404.github.io/cetakin/"><b>Coba demo interaktif</b></a> ·
  <a href="#pasang-di-casaos">Pasang di CasaOS</a> ·
  <a href="#environment">Environment</a> ·
  <a href="#keamanan">Keamanan</a>
</p>

<p align="center">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white">
  <img alt="CasaOS" src="https://img.shields.io/badge/CasaOS-siap%20pakai-2f5bea">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-Python%203.12-009688?logo=fastapi&logoColor=white">
  <img alt="Build" src="https://github.com/donnycode404/cetakin/actions/workflows/docker.yml/badge.svg">
</p>

**CetakIn** adalah aplikasi cetak berbasis web untuk mini PC atau home server (CasaOS, Docker). Printer cukup dicolok ke mini PC lewat USB, lalu cetak dokumen, resi marketplace, dan foto dari browser laptop atau HP di jaringan yang sama.

<p align="center">
  <img src="docs/cetak-dokumen.png" alt="Cetak dokumen" width="92%">
</p>

## Kenapa CetakIn

- **Satu tempat untuk semua printer.** Printer label thermal (TSPL, mis. Xprinter XP-420B) dan printer biasa lewat CUPS (mis. Epson L3210) dipakai dari satu antarmuka.
- **Printer dikenali otomatis dari USB.** Tidak perlu memilih jenis atau port. Aplikasi tetap jalan walau printer belum dicolok, dan cetakan menunggu di antrean.
- **Aman dibagikan.** Share link berkode acak dengan QR dan masa berlaku. Upload dari share link harus disetujui admin.
- **Ringan.** Satu container, UI HTML/JS tanpa proses build.

## Fitur

| | |
|---|---|
| **Upload & File** | Tarik file ke browser, kirim lewat QR dari HP, folder, tag, urutkan, ganti nama, pratinjau. |
| **Cetak Dokumen** | PDF, Word, Excel, PowerPoint. Atur salinan, halaman, ukuran kertas, margin, warna, kualitas. Beberapa dokumen dicetak berurutan. |
| **Cetak Resi** | Label thermal TSPL. Area kosong resi A4 dipotong otomatis, bisa diputar dan diskalakan. Bisa juga 4 resi per A4 di printer biasa. |
| **Foto** | Pas foto dan foto di kertas foto, susunan bisa digeser, bisa memakai sisa kertas. HEIC/HEIF/AVIF/WebP otomatis diubah saat upload. |
| **Antrean** | Animasi printer dengan halaman yang sedang dicetak, jeda semua, lewati istirahat. |
| **Template jeda** | Istirahat setiap N lembar supaya printer tidak panas. |
| **Template ukuran** | Tambah atau ubah ukuran kertas dokumen, label resi, dan kertas foto. |
| **Scan** | Epson L3210/L3211 lewat SANE. |
| **Share link** | Kode acak pendek di domain sendiri, QR, masa berlaku, bisa dimatikan. Link salah atau mati membuka halaman 404. |
| **Akun admin** | Satu akun. Ganti password berarti semua perangkat lain keluar. |

## Tampilan

| Antrean | Resi | Template |
|:---:|:---:|:---:|
| <img src="docs/antrean.png" width="260"> | <img src="docs/cetak-resi.png" width="260"> | <img src="docs/template.png" width="260"> |
| **Printer** | **Share link** | **Tampilan HP** |
| <img src="docs/printer.png" width="260"> | <img src="docs/share.png" width="260"> | <img src="docs/hp-cetak.png" width="140"> |

> Demo interaktif memakai data contoh dan alamat contoh `https://cetakin.example`. Tidak ada printer atau server sungguhan yang terhubung.

## Pasang di CasaOS

Image siap pakai: `ghcr.io/donnycode404/cetakin:latest` (amd64 dan arm64), dibangun otomatis oleh GitHub Actions setiap ada perubahan di `main`.

1. Buka CasaOS, pilih **App Store › Custom Install › Import**.
2. Tempel isi [`casaos/CetakIn.yaml`](casaos/CetakIn.yaml).
3. **Ganti `ADMIN_PASSWORD`**, lalu **Install**. `PUBLIC_BASE_URL` dan `LOCAL_BASE_URL` boleh dikosongkan: link share dan QR otomatis memakai alamat yang kamu buka di browser. Isi `PUBLIC_BASE_URL` hanya kalau punya domain (mis. lewat Cloudflare Tunnel).
4. Buka `http://IP-MINI-PC:8095`, masuk dengan `ADMIN_USER` / `ADMIN_PASSWORD`.
5. Colokkan printer. Printer muncul di **Pengaturan › Printer › Printer baru**. Tekan **Tambahkan**.

Mau build sendiri?

```bash
git clone https://github.com/donnycode404/cetakin.git
cd cetakin
docker build -t cetakin:latest .
```

Lalu di YAML pakai `image: cetakin:latest` dan `pull_policy: never`.

Bukan CasaOS? Pakai `docker compose up -d --build` dengan [`docker-compose.yml`](docker-compose.yml).

### Environment

| Variabel | Bawaan | Fungsi |
|---|---|---|
| `ADMIN_USER` | `admin` | Username admin |
| `ADMIN_PASSWORD` | acak, tampil di log | Password admin. Kalau diubah di environment, langsung berlaku saat container dimulai |
| `RESET_PASSWORD` | `0` | Isi `1` lalu restart untuk mengembalikan password ke `ADMIN_PASSWORD` |
| `PUBLIC_BASE_URL` | kosong | Domain untuk link share dan QR, mis. `https://cetak.domainmu.com`. Kosong = alamat yang dipakai di browser |
| `LOCAL_BASE_URL` | kosong | Alamat lokal, mis. `http://192.168.1.10:8095` |
| `MAX_UPLOAD_MB` | `25` | Batas ukuran file |
| `RETENTION_DAYS` | `0` | Hapus otomatis file lama di Inbox (hari). `0` = tidak pernah |
| `SHARE_CODE_LENGTH` | `10` | Panjang kode link share (8 sampai 32) |
| `SESSION_DAYS` | `30` | Lama sesi login |
| `USB_SCAN_INTERVAL` | `3` | Seberapa sering cek printer dicolok/dicabut (detik) |
| `THERMAL_DPI` | `203` | Resolusi printer label |
| `TZ` | `Asia/Jakarta` | Zona waktu |

Alamat, domain, dan password **tidak ditanam di kode**. Semuanya lewat environment di atas.

### Printer USB tanpa `devices:`

YAML tidak memakai `devices: /dev/usb/lp0`, karena container gagal jalan kalau printer belum dicolok. Sebagai gantinya, `/dev/bus/usb` di-mount dan izin `device_cgroup_rules` diberikan, jadi printer boleh dicolok atau dicabut kapan saja di port mana pun.

Kalau printer tetap tidak terdeteksi, ubah `privileged: false` menjadi `true` di YAML.

## Printer yang didukung

| Printer | Jenis | Cara cetak |
|---|---|---|
| Xprinter XP-420B | Label thermal 203 DPI, lebar 108 mm | Dokumen dirender ke bitmap 1-bit, dikirim sebagai perintah TSPL `BITMAP` lewat USB |
| Epson L3210 / L3211 | Inkjet dan scanner | Dokumen dikonversi ke PDF, dikirim lewat CUPS (`lp`). Driver resmi Epson x86 dijalankan lewat qemu di host ARM |

Printer lain yang dikenali CUPS biasanya juga bisa dipakai, tetapi belum diuji.

### Driver Epson resmi (opsional)

Driver bawaan (`printer-driver-escpr`) sudah mendukung banyak seri Epson, dan image sudah memuat driver resmi 202101w. Untuk driver tambahan atau Epson Scan 2, taruh file `.deb` di `/DATA/AppData/CetakIn/data/drivers/` lalu restart aplikasi. File itu dipasang otomatis saat container mulai.

## Keamanan

- **Jangan buka port 8095 langsung ke internet.** Pakai Cloudflare Tunnel atau Tailscale ke `http://IP-MINI-PC:8095`, lalu isi `PUBLIC_BASE_URL` dengan domain tunnel.
- Ganti `ADMIN_PASSWORD` bawaan sebelum dipakai. Nilai contoh di YAML hanya penanda.
- Upload dari share link menunggu persetujuan admin.

## Pengembangan

```bash
pip install -r requirements.txt
DATA_DIR=./data ADMIN_PASSWORD=passwordku uvicorn app.main:app --port 8095
```

Uji tanpa printer: `CETAKIN_FAKE_USB='[...]'` (daftar perangkat palsu) dan `THERMAL_DEVICE=/tmp/label.bin` (data TSPL ditulis ke file).

Struktur: `app/main.py` (API dan halaman publik), `printing.py`, `files.py`, `usb.py`, `store.py` (state dan SSE), `auth.py`, `config.py`, `app/static/index.html` (seluruh UI).

Teknologi: FastAPI, PyMuPDF, Pillow, pyusb, LibreOffice (konversi Office), CUPS, SANE. UI HTML/JS tanpa proses build. Image dibangun untuk `amd64` dan `arm64`.
