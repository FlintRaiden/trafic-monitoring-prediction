"""Konfigurasi aplikasi web Traffic Monitor — Jl. Asia Afrika, Bandung."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Muat file .env di web/.env atau root repo jika python-dotenv tersedia
try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
    load_dotenv(BASE_DIR.parent / ".env")
except ImportError:
    pass


class Config:
    """Pengaturan utama server, database, sumber CCTV, dan ambang kepadatan."""

    # Flask
    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-traffic-monitor-asia-afrika")
    DEBUG: bool = os.getenv("FLASK_DEBUG", "false").lower() in {"1", "true", "yes"}
    HOST: str = os.getenv("FLASK_HOST", "0.0.0.0")
    PORT: int = int(os.getenv("FLASK_PORT", "5000"))

    # Database (SQLite default; siap migrasi ke MySQL lewat DB_ENGINE/DATABASE_URL)
    DB_ENGINE: str = os.getenv("DB_ENGINE", "sqlite").lower()
    SQLITE_PATH: Path = Path(
        os.getenv("SQLITE_PATH", str(BASE_DIR / "data" / "traffic.db"))
    )
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")

    # Auto-refresh polling frontend (detik)
    REFRESH_INTERVAL_SEC: int = int(os.getenv("REFRESH_INTERVAL_SEC", "30"))

    # Sumber CCTV
    # Pilihan CAMERA_MODE: "hls" | "youtube" | "mjpeg" | "fallback"
    CAMERA_MODE: str = os.getenv("CAMERA_MODE", "hls").lower()

    # Isi salah satu URL sesuai CAMERA_MODE yang dipilih:
    # - HLS (.m3u8) Dishub / CCTV publik:
    CAMERA_HLS_URL: str = os.getenv("CAMERA_HLS_URL", "")
    # - YouTube Live Embed (contoh: https://www.youtube.com/embed/VIDEO_ID):
    CAMERA_YOUTUBE_URL: str = os.getenv("CAMERA_YOUTUBE_URL", "")
    # - RTSP / HTTP / indeks webcam untuk mode "mjpeg" (OpenCV):
    CAMERA_MJPEG_SOURCE: str = os.getenv("CAMERA_MJPEG_SOURCE", "")

    # Rekaman lokal cadangan (relatif terhadap static/)
    FALLBACK_VIDEO_REL: str = "videos/asia_afrika_sample.mp4"
    FALLBACK_VIDEO_URL: str = os.getenv(
        "FALLBACK_VIDEO_URL", "/static/videos/asia_afrika_sample.mp4"
    )

    # Metadata kamera untuk panel Info Kamera
    CAMERA_INFO: dict[str, str] = {
        "id": os.getenv("CAMERA_ID", "CAM-BDG-AA01"),
        "name": os.getenv("CAMERA_NAME", "Simpang Jl. Asia Afrika — Alun-Alun"),
        "location": os.getenv("CAMERA_LOCATION", "Jl. Asia Afrika, Kec. Regol / Sumur Bandung, Kota Bandung"),
        "direction": os.getenv("CAMERA_DIRECTION", "Timur → Barat (arah Simpang Braga / Alun-Alun)"),
        "coordinates": os.getenv("CAMERA_COORDS", "-6.92185, 107.60708"),
        "resolution": os.getenv("CAMERA_RESOLUTION", "1280 × 720 (Adaptif)"),
        "provider": os.getenv("CAMERA_PROVIDER", "CCTV Kota Bandung / Rekaman Lokal"),
    }

    # Ambang batas status kepadatan (kendaraan per jam)
    DENSITY_THRESHOLDS: dict[str, int] = {
        "lancar_max": int(os.getenv("THRESHOLD_LANCAR_MAX", "350")),  # < 350: Lancar
        "padat_max": int(os.getenv("THRESHOLD_PADAT_MAX", "650")),    # 350-649: Padat, >=650: Macet
    }

    # Seeder
    SEED_DAYS: int = int(os.getenv("SEED_DAYS", "7"))


def classify_density(total: int) -> str:
    """Klasifikasikan status kepadatan berdasarkan total kendaraan/jam."""
    if total < Config.DENSITY_THRESHOLDS["lancar_max"]:
        return "Lancar"
    if total < Config.DENSITY_THRESHOLDS["padat_max"]:
        return "Padat"
    return "Macet"


def get_public_camera_config() -> dict:
    """Kembalikan konfigurasi kamera yang aman untuk dikirim ke frontend."""
    fallback_file = BASE_DIR / "static" / Config.FALLBACK_VIDEO_REL
    has_fallback_file = fallback_file.is_file()

    mode = Config.CAMERA_MODE
    active_url = ""
    if mode == "hls":
        active_url = Config.CAMERA_HLS_URL
    elif mode == "youtube":
        active_url = Config.CAMERA_YOUTUBE_URL
    elif mode == "mjpeg":
        active_url = "/video_feed" if Config.CAMERA_MJPEG_SOURCE else ""

    return {
        "mode": mode,
        "hls_url": Config.CAMERA_HLS_URL,
        "youtube_url": Config.CAMERA_YOUTUBE_URL,
        "mjpeg_url": "/video_feed" if Config.CAMERA_MJPEG_SOURCE else "",
        "active_stream_url": active_url,
        "has_live_source": bool(active_url),
        "fallback_video_url": Config.FALLBACK_VIDEO_URL,
        "has_fallback_video": has_fallback_file,
        "refresh_interval_sec": Config.REFRESH_INTERVAL_SEC,
        "thresholds": Config.DENSITY_THRESHOLDS,
        "camera_info": Config.CAMERA_INFO,
    }
