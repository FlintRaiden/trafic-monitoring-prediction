"""Konfigurasi aplikasi Traffic Monitor — Simpang Lima, Jl. Asia Afrika, Bandung.

Mendukung arsitektur pemantauan real-time YOLO + prediksi XGBoost skala menit,
dengan sanitasi kredensial/token pada URL stream sebelum dikirim ke client.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
    load_dotenv(BASE_DIR.parent / ".env")
except ImportError:
    pass

# Parameter query sensitif yang wajib dihapus dari URL publik
SENSITIVE_QUERY_KEYS = {
    "token",
    "access_token",
    "key",
    "api_key",
    "apikey",
    "sig",
    "signature",
    "auth",
    "password",
    "passwd",
    "secret",
    "session",
    "bearer",
}


def sanitize_stream_url(raw_url: str | None) -> str:
    """Hapus kredensial (user:pass@) dan query param sensitif dari URL stream.

    Mengembalikan string kosong bila URL tidak valid atau kosong.
    """
    if not raw_url:
        return ""
    value = raw_url.strip()
    if not value:
        return ""

    try:
        parts = urlsplit(value)
    except ValueError:
        return ""

    if not parts.scheme or not parts.hostname:
        # Hindari mengembalikan string path/sumber mentah yang tidak tervalidasi
        return ""

    # Bangun ulang netloc tanpa username/password
    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host

    # Filter query string sensitif
    clean_query_items: list[tuple[str, str]] = []
    if parts.query:
        for k, v in parse_qsl(parts.query, keep_blank_values=True):
            k_low = k.strip().lower()
            if k_low in SENSITIVE_QUERY_KEYS:
                continue
            if any(
                sensitive in k_low
                for sensitive in ("token", "secret", "password", "passwd", "auth")
            ):
                continue
            clean_query_items.append((k, v))

    clean_query = urlencode(clean_query_items, doseq=True)
    return urlunsplit((parts.scheme, netloc, parts.path, clean_query, parts.fragment))


class Config:
    """Pengaturan server, database, sumber ATCS, YOLO, dan XGBoost."""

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

    # Polling frontend (10 detik agar server lokal ringan)
    REFRESH_INTERVAL_SEC: int = int(os.getenv("REFRESH_INTERVAL_SEC", "10"))

    # Agregasi per menit & horizon prediksi (menit)
    AGGREGATION_INTERVAL_SEC: int = int(os.getenv("AGGREGATION_INTERVAL_SEC", "60"))
    PREDICTION_HORIZONS: list[int] = [5, 10, 15]
    SEED_MINUTES: int = int(os.getenv("SEED_MINUTES", "180"))

    # Stream & ATCS Bandung (Simpang Lima — Jl. Asia Afrika)
    # STREAM_MODE: "auto" | "mjpeg_yolo" | "mjpeg" | "hls" | "youtube" | "simulasi" | "fallback"
    STREAM_MODE: str = os.getenv(
        "STREAM_MODE", os.getenv("CAMERA_MODE", "auto")
    ).lower()
    CAMERA_MODE: str = STREAM_MODE

    # Live CCTV ATCS Dishub Kota Bandung (telah diuji OpenCV: BUKA True, FRAME True)
    CAMERA_SOURCE_URL: str = os.getenv(
        "CAMERA_SOURCE_URL",
        "https://atcs-dishub.bandung.go.id:1990/SimpangLima/video1_stream.m3u8",
    )
    CAMERA_HLS_URL: str = os.getenv(
        "CAMERA_HLS_URL",
        "https://atcs-dishub.bandung.go.id:1990/SimpangLima/index.m3u8",
    )
    CAMERA_YOUTUBE_URL: str = os.getenv("CAMERA_YOUTUBE_URL", "")
    CAMERA_MJPEG_SOURCE: str = os.getenv("CAMERA_MJPEG_SOURCE", "")

    # Pengaturan ringan encoding MJPEG fallback (max lebar 640px, JPEG quality 65)
    MJPEG_MAX_WIDTH: int = int(os.getenv("MJPEG_MAX_WIDTH", "640"))
    MJPEG_JPEG_QUALITY: int = int(os.getenv("MJPEG_JPEG_QUALITY", "65"))
    MJPEG_TARGET_FPS: int = int(os.getenv("MJPEG_TARGET_FPS", "12"))

    # Rekaman lokal cadangan (relatif terhadap static/)
    FALLBACK_VIDEO_REL: str = "videos/asia_afrika_sample.mp4"
    FALLBACK_VIDEO_URL: str = os.getenv(
        "FALLBACK_VIDEO_URL", "/static/videos/asia_afrika_sample.mp4"
    )

    # Konfigurasi AI: YOLO (deteksi kendaraan) & XGBoost (prediksi jangka pendek)
    YOLO_MODEL_PATH: str = os.getenv("YOLO_MODEL_PATH", "models/best.pt")
    YOLO_CONFIDENCE: float = float(os.getenv("YOLO_CONFIDENCE", "0.35"))
    XGB_MODEL_PATH: str = os.getenv("XGB_MODEL_PATH", "models/xgb_traffic.json")
    USE_TRAINED_MODEL: bool = os.getenv("USE_TRAINED_MODEL", "false").lower() in {
        "1",
        "true",
        "yes",
    }

    # Metadata kamera Simpang Lima — Jl. Asia Afrika, Bandung
    CAMERA_ID: str = os.getenv("CAMERA_ID", "ATCS-BDG-SPLIMA")
    CAMERA_NAME: str = os.getenv(
        "CAMERA_NAME", "Simpang Lima — Jl. Asia Afrika, Bandung"
    )
    CAMERA_INFO: dict[str, str] = {
        "id": CAMERA_ID,
        "name": CAMERA_NAME,
        "location": os.getenv(
            "CAMERA_LOCATION",
            "Simpang Lima — Jl. Asia Afrika, Kec. Sumur Bandung, Kota Bandung",
        ),
        "direction": os.getenv(
            "CAMERA_DIRECTION",
            "Timur ↔ Barat (Koridor Asia Afrika / Gatot Subroto / Ahmad Yani)",
        ),
        "coordinates": os.getenv("CAMERA_COORDS", "-6.92190, 107.61942"),
        "resolution": os.getenv("CAMERA_RESOLUTION", "1280 × 720 (Adaptif)"),
        "provider": os.getenv(
            "CAMERA_PROVIDER", "ATCS Dishub Kota Bandung (atcs-dishub.bandung.go.id)"
        ),
    }

    # Ambang batas kepadatan per menit (kendaraan / menit)
    DENSITY_THRESHOLDS: dict[str, int] = {
        "lancar_max": int(os.getenv("THRESHOLD_LANCAR_MAX", "18")),  # < 18: Lancar
        "padat_max": int(os.getenv("THRESHOLD_PADAT_MAX", "32")),    # 18-31: Padat, >=32: Macet
    }


def classify_density(total: int) -> str:
    """Klasifikasikan kepadatan berdasarkan total kendaraan per menit."""
    if total < Config.DENSITY_THRESHOLDS["lancar_max"]:
        return "Lancar"
    if total < Config.DENSITY_THRESHOLDS["padat_max"]:
        return "Padat"
    return "Macet"


def get_public_camera_config() -> dict:
    """Kembalikan konfigurasi kamera yang aman (tanpa kredensial/token) ke client."""
    fallback_file = BASE_DIR / "static" / Config.FALLBACK_VIDEO_REL
    has_fallback_file = fallback_file.is_file()

    # Sanitasi seluruh URL stream eksternal sebelum diekspos
    safe_source_url = sanitize_stream_url(Config.CAMERA_SOURCE_URL)
    safe_hls_url = sanitize_stream_url(Config.CAMERA_HLS_URL) or safe_source_url
    safe_youtube_url = sanitize_stream_url(Config.CAMERA_YOUTUBE_URL)
    has_mjpeg_source = bool(Config.CAMERA_MJPEG_SOURCE or Config.CAMERA_SOURCE_URL)

    mode = Config.STREAM_MODE
    active_url = ""
    effective_mode = mode

    if mode in {"mjpeg", "mjpeg_yolo"}:
        active_url = "/video_feed" if has_mjpeg_source else ""
        effective_mode = "mjpeg" if active_url else "fallback"
    elif mode == "hls":
        active_url = safe_hls_url
        effective_mode = "hls" if active_url else "fallback"
    elif mode == "youtube":
        active_url = safe_youtube_url
        effective_mode = "youtube" if active_url else "fallback"
    elif mode == "auto":
        # Prioritaskan HLS (index.m3u8 via hls.js) karena decoding browser jauh lebih ringan;
        # frontend otomatis fallback ke /video_feed (MJPEG) bila HLS gagal/CORS,
        # atau memakai /video_feed saat model YOLO tersedia & Box Deteksi aktif.
        if safe_hls_url:
            active_url = safe_hls_url
            effective_mode = "hls"
        elif has_mjpeg_source:
            active_url = "/video_feed"
            effective_mode = "mjpeg"
        elif safe_youtube_url:
            active_url = safe_youtube_url
            effective_mode = "youtube"
        else:
            effective_mode = "fallback"
    else:
        effective_mode = "fallback"

    return {
        "stream_mode": mode,
        "mode": effective_mode,
        "camera_source_url": safe_source_url,
        "hls_url": safe_hls_url,
        "hls_proxy_url": "/hls_proxy/index.m3u8" if safe_hls_url else "",
        "youtube_url": safe_youtube_url,
        "mjpeg_url": "/video_feed" if has_mjpeg_source else "",
        "active_stream_url": (
            "/hls_proxy/index.m3u8"
            if effective_mode == "hls" and safe_hls_url
            else active_url
        ),
        "has_live_source": bool(active_url),
        "fallback_video_url": Config.FALLBACK_VIDEO_URL,
        "has_fallback_video": has_fallback_file,
        "refresh_interval_sec": Config.REFRESH_INTERVAL_SEC,
        "aggregation_interval_sec": Config.AGGREGATION_INTERVAL_SEC,
        "prediction_horizons": Config.PREDICTION_HORIZONS,
        "thresholds": Config.DENSITY_THRESHOLDS,
        "yolo": {
            "model_path": Config.YOLO_MODEL_PATH,
            "confidence": Config.YOLO_CONFIDENCE,
            "classes": ["motor", "mobil", "bus", "truk"],
        },
        "xgboost": {
            "model_path": Config.XGB_MODEL_PATH,
            "use_trained_model": Config.USE_TRAINED_MODEL,
        },
        "camera_info": Config.CAMERA_INFO,
    }
