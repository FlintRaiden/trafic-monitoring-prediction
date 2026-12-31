# Traffic Monitor — Jl. Asia Afrika, Bandung (Web Dashboard)

Aplikasi web ringan untuk monitoring CCTV dan prediksi kepadatan lalu lintas **Jl. Asia Afrika, Bandung** berbasis **Flask + Tailwind CSS (CDN) + Vanilla JS + Chart.js + SQLite**.

Seluruh file web ditempatkan di dalam folder `web/` agar tidak bentrok dengan folder training model, notebook, maupun dataset pada branch kolaborasi lainnya.

---

## Struktur Folder `web/`

```text
web/
├── app.py                   # Server Flask, routing halaman, & REST API
├── config.py                # Konfigurasi DB, mode/URL CCTV, threshold kepadatan
├── database.py              # Schema SQLite + seeder data dummy realistis (>168 baris)
├── requirements.txt         # Dependensi Python ringan
├── README.md                # Dokumentasi ini
├── services/
│   ├── __init__.py
│   └── model_service.py     # Adapter prediksi baseline + titik integrasi model ML
├── templates/
│   └── dashboard.html       # Tampilan dashboard responsif (desktop & mobile-first)
├── static/
│   ├── css/
│   │   └── custom.css       # Tema dark navy flat & animasi GPU-accelerated
│   ├── js/
│   │   └── app.js           # Logika player CCTV, Chart.js, filter, modal, toast
│   └── videos/
│       └── .gitkeep         # Taruh asia_afrika_sample.mp4 di sini (diabaikan git)
└── data/                    # Dibuat otomatis saat run (traffic.db, diabaikan git)
```

---

## Menjalankan di Lokal

### 1. Buat Virtual Environment & Install Dependensi

**Windows (PowerShell):**
```powershell
cd web
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
cd web
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

> Jika menggunakan `uv`:
> ```powershell
> cd web
> uv venv
> uv pip install -r requirements.txt
> ```

### 2. Jalankan Server Flask

```powershell
python app.py
```

Saat pertama kali dijalankan, `database.py` otomatis membuat `web/data/traffic.db` dan mengisi data dummy realistis 7 hari penuh + jam hari ini (~170–192 baris).

Terminal akan menampilkan:
- URL Lokal: `http://127.0.0.1:5000`
- URL LAN / HP: `http://<IP-LOKAL-LAPTOP>:5000` (buka dari HP yang terhubung WiFi yang sama)

---

## Mengganti Sumber CCTV Live

Semua pengaturan kamera ada di [`config.py`](./config.py) dan mendukung *override* melalui file `web/.env`.

| Mode (`CAMERA_MODE`) | Variabel URL | Keterangan |
|---|---|---|
| `hls` *(default)* | `CAMERA_HLS_URL` | Stream `.m3u8` (diputar via `hls.js`) |
| `youtube` | `CAMERA_YOUTUBE_URL` | URL embed YouTube Live (`https://www.youtube.com/embed/VIDEO_ID`) |
| `mjpeg` | `CAMERA_MJPEG_SOURCE` | Sumber RTSP / HTTP / indeks webcam (`0`) melalui `/video_feed` (butuh `opencv-python-headless`) |
| `fallback` | — | Langsung menggunakan rekaman lokal / simulasi visual |

Contoh file `web/.env`:
```env
CAMERA_MODE=hls
CAMERA_HLS_URL=https://contoh-cctv-bandung/asia-afrika/index.m3u8
REFRESH_INTERVAL_SEC=30
```

### Video Rekaman Cadangan
Taruh file rekaman lokal bernama `asia_afrika_sample.mp4` di `web/static/videos/`.
- File `*.mp4` sudah diabaikan oleh `.gitignore` agar push ke GitHub tidak gagal.
- Jika URL CCTV kosong/error **dan** `asia_afrika_sample.mp4` belum tersedia, dashboard otomatis menampilkan **Simulasi Visual Lalu Lintas 60 FPS (Canvas)** yang menyesuaikan kepadatan terkini.

---

## Menyambungkan Model ML Teman

Buka [`services/model_service.py`](./services/model_service.py):
1. Simpan file model terlatih (mis. `models/traffic_model.pkl` atau `.pt`).
2. Install library ML yang dibutuhkan (uncomment di `requirements.txt`).
3. Ubah `USE_TRAINED_MODEL = True` dan sesuaikan `MODEL_PATH`.
4. Implementasikan `_load_ml_model()` dan ganti logika baseline di `predict_traffic(hours)` menggunakan data historis dari `get_recent_records()`.
5. Pertahankan format JSON output agar grafik & kartu prediksi frontend langsung terhubung tanpa perubahan.

---

## Kontrak REST API

| Endpoint | Fungsi |
|---|---|
| `GET /api/traffic/current` | Data terbaru (`timestamp`, `motor`, `mobil`, `kendaraan_besar`, `total`, `status`, `delta_persen`) |
| `GET /api/traffic/history?date=YYYY-MM-DD&range=6h\|24h\|7d&status=...&sort=...&search=...&page=...&per_page=...` | Data historis dari SQLite + ringkasan komposisi & paginasi |
| `GET /api/traffic/predict?hours=1\|3\|6` | Prediksi lalu lintas dari `services/model_service.py` |
| `GET /api/traffic/export?date=...&range=...&status=...&search=...&sort=...` | Download CSV sesuai filter aktif (UTF-8 BOM untuk Excel) |
| `GET /api/config` | Konfigurasi kamera publik & ambang kepadatan |
| `GET /api/health` | Status server & jumlah baris database |
| `GET /video_feed` | Stream MJPEG OpenCV (jika diaktifkan) |

---

## Catatan Migrasi SQLite → MySQL

Schema di `database.py` menggunakan 1 tabel utama `traffic_logs`. Saat migrasi ke MySQL:
1. Install `PyMySQL` (uncomment di `requirements.txt`).
2. Ubah `INTEGER PRIMARY KEY AUTOINCREMENT` menjadi `INT AUTO_INCREMENT PRIMARY KEY`.
3. Ubah tipe `timestamp` dari `TEXT` ke `DATETIME` dan placeholder query `?` menjadi `%s`.
