"""Konfigurasi aplikasi Traffic Monitor — Simpang Lima, Jl. Asia Afrika, Bandung.

Terintegrasi dengan:
- Model YOLO 5-kelas (`runs/detect/train/weights/best.pt`)
- Metrik training (`runs/detect/train/results.csv`)
- Model prediksi XGBoost 4-horizon (`xgb_lalin.joblib`: 0/15/30/60 menit)
- Proxy HLS pass-through & validasi URL SSRF-safe untuk multi-kamera dinamis
"""

from __future__ import annotations

import csv
import hashlib
import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
    load_dotenv(REPO_ROOT / ".env")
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

ALLOWED_STREAM_SCHEMES = {"http", "https", "rtsp", "rtsps"}

# Pemetaan 4 status Traffic.csv <-> label UI Bahasa Indonesia
STATUS_LABELS: dict[str, str] = {
    "low": "Sepi",
    "normal": "Lancar",
    "high": "Padat",
    "heavy": "Macet",
}

STATUS_ALIASES: dict[str, str] = {
    "low": "low",
    "sepi": "low",
    "normal": "normal",
    "lancar": "normal",
    "heavy": "heavy",
    "padat": "high",
    "high": "high",
    "macet": "heavy",
}

_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


def normalize_status_key(raw: str | None) -> str:
    """Normalisasi input status (English/Indonesia, bebas huruf besar/kecil)."""
    if not raw:
        return ""
    return STATUS_ALIASES.get(raw.strip().lower(), "")


def get_status_label(status_key: str) -> str:
    return STATUS_LABELS.get((status_key or "").strip().lower(), status_key)


def sanitize_stream_url(raw_url: str | None) -> str:
    """Hapus kredensial (user:pass@) dan query param sensitif dari URL stream."""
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
        return ""

    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host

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


def _is_blocked_host(hostname: str) -> bool:
    """Blokir loopback, private, link-local, dan metadata IP untuk mencegah SSRF."""
    host_low = hostname.strip().lower().rstrip(".")
    if not host_low:
        return True
    if host_low in {"localhost", "localhost.localdomain", "metadata.google.internal"}:
        return True
    if host_low.endswith(".local") or host_low.endswith(".internal"):
        return True

    try:
        ip = ipaddress.ip_address(host_low)
        return bool(
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        # Hostname DNS biasa (bukan IP literal) diizinkan
        return False


def to_youtube_embed_url(raw_url: str) -> str | None:
    """Ubah link YouTube watch/live/youtu.be ke URL embed jika valid."""
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    video_id = ""
    if host in {"youtu.be", "www.youtu.be"}:
        video_id = parts.path.strip("/").split("/")[0]
    elif host.endswith("youtube.com"):
        path = parts.path.strip("/")
        if path.startswith("embed/"):
            video_id = path.split("/", 1)[1].split("/")[0]
        elif path.startswith("live/"):
            video_id = path.split("/", 1)[1].split("/")[0]
        elif path == "watch":
            qs = dict(parse_qsl(parts.query))
            video_id = qs.get("v", "")
    if video_id and _YOUTUBE_ID_RE.match(video_id):
        return f"https://www.youtube.com/embed/{video_id}"
    return None


def detect_stream_type(raw_url: str) -> str:
    """Deteksi jenis stream dari URL CCTV (`hls` | `rtsp` | `youtube` | `video` | `mjpeg`)."""
    low = (raw_url or "").strip().lower()
    parsed_path = urlsplit(low).path
    if to_youtube_embed_url(raw_url):
        return "youtube"
    if low.startswith(("rtsp://", "rtsps://")):
        return "rtsp"
    if parsed_path.endswith(".m3u8") or ".m3u8" in low:
        return "hls"
    if parsed_path.endswith((".mp4", ".webm", ".mkv", ".avi")):
        return "video"
    return "mjpeg"


def validate_stream_url(
    raw_url: str | None,
    *,
    allow_schemes: set[str] | None = None,
    allow_private: bool | None = None,
) -> tuple[bool, str, str]:
    """Validasi URL CCTV yang dimasukkan user.

    Return: `(is_valid, cleaned_url_or_empty, error_message)`
    """
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return False, "", "URL CCTV tidak boleh kosong."
    if len(cleaned) > 1024:
        return False, "", "URL CCTV terlalu panjang (maks. 1024 karakter)."
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        return False, "", "URL CCTV mengandung karakter tidak valid."

    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return False, "", "Format URL CCTV tidak valid."

    scheme = (parts.scheme or "").lower()
    allowed = allow_schemes or ALLOWED_STREAM_SCHEMES
    if scheme not in allowed:
        return (
            False,
            "",
            f"Protokol '{scheme or '-'}' tidak didukung. Gunakan http, https, atau rtsp.",
        )

    if not parts.hostname:
        return False, "", "URL CCTV harus memiliki hostname yang valid."

    private_ok = (
        Config.ALLOW_PRIVATE_CCTV_URLS if allow_private is None else allow_private
    )
    if not private_ok and _is_blocked_host(parts.hostname):
        return (
            False,
            "",
            "Alamat IP lokal/privat diblokir demi keamanan. Gunakan URL CCTV publik.",
        )

    return True, cleaned, ""


def make_camera_id(url: str, preferred: str | None = None) -> str:
    """Buat ID kamera deterministik dari URL CCTV."""
    if preferred and re.match(r"^[A-Za-z0-9_-]{3,40}$", preferred.strip()):
        return preferred.strip().upper()
    digest = hashlib.sha1((url or "").strip().encode("utf-8")).hexdigest()[:8].upper()
    return f"CAM-{digest}"


class Config:
    """Pengaturan server, database, ATCS SP Lima, YOLO, dan XGBoost."""

    # Flask
    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-traffic-monitor-asia-afrika")
    DEBUG: bool = os.getenv("FLASK_DEBUG", "false").lower() in {"1", "true", "yes"}
    HOST: str = os.getenv("FLASK_HOST", "0.0.0.0")
    PORT: int = int(os.getenv("FLASK_PORT", "5000"))

    # Keamanan proxy dinamis multi-CCTV
    ALLOW_PRIVATE_CCTV_URLS: bool = os.getenv(
        "ALLOW_PRIVATE_CCTV_URLS", "false"
    ).lower() in {"1", "true", "yes"}

    # Database SQLite (siap migrasi ke MySQL)
    DB_ENGINE: str = os.getenv("DB_ENGINE", "sqlite").lower()
    SQLITE_PATH: Path = Path(
        os.getenv("SQLITE_PATH", str(BASE_DIR / "data" / "traffic.db"))
    )
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")

    # Polling frontend (10 detik agar ringan)
    REFRESH_INTERVAL_SEC: int = int(os.getenv("REFRESH_INTERVAL_SEC", "10"))

    # Agregasi per 15 menit & horizon prediksi (0, 15, 30, 60 menit) sesuai xgb_lalin.joblib
    AGGREGATION_INTERVAL_SEC: int = int(os.getenv("AGGREGATION_INTERVAL_SEC", "900"))
    PREDICTION_HORIZONS: list[int] = [0, 15, 30, 60]
    SEED_INTERVALS_15M: int = int(os.getenv("SEED_INTERVALS_15M", "192"))

    # Stream & ATCS Bandung (Simpang Lima — Jl. Asia Afrika)
    STREAM_MODE: str = os.getenv(
        "STREAM_MODE", os.getenv("CAMERA_MODE", "auto")
    ).lower()
    CAMERA_MODE: str = STREAM_MODE

    CAMERA_SOURCE_URL: str = os.getenv(
        "CAMERA_SOURCE_URL",
        "https://atcs-dishub.bandung.go.id:1990/SimpangLima/video1_stream.m3u8",
    )
    CAMERA_HLS_URL: str = os.getenv(
        "CAMERA_HLS_URL",
        "https://atcs-dishub.bandung.go.id:1990/SimpangLima/video1_stream.m3u8",
    )
    CAMERA_YOUTUBE_URL: str = os.getenv("CAMERA_YOUTUBE_URL", "")
    CAMERA_MJPEG_SOURCE: str = os.getenv("CAMERA_MJPEG_SOURCE", "")

    # Encoding MJPEG ringan saat Box Deteksi / YOLO aktif
    MJPEG_MAX_WIDTH: int = int(os.getenv("MJPEG_MAX_WIDTH", "800"))
    MJPEG_JPEG_QUALITY: int = int(os.getenv("MJPEG_JPEG_QUALITY", "70"))
    MJPEG_TARGET_FPS: int = int(os.getenv("MJPEG_TARGET_FPS", "25"))

    # Rekaman lokal cadangan
    FALLBACK_VIDEO_REL: str = "videos/asia_afrika_sample.mp4"
    FALLBACK_VIDEO_URL: str = os.getenv(
        "FALLBACK_VIDEO_URL", "/static/videos/asia_afrika_sample.mp4"
    )

    # Model YOLO terlatih (relatif terhadap root repo) & hasil evaluasi training
    YOLO_MODEL_PATH: str = os.getenv(
        "YOLO_MODEL_PATH",
        str(REPO_ROOT / "runs" / "detect" / "train" / "weights" / "best.pt"),
    )
    YOLO_RESULTS_CSV_PATH: str = os.getenv(
        "YOLO_RESULTS_CSV_PATH",
        str(REPO_ROOT / "runs" / "detect" / "train" / "results.csv"),
    )
    YOLO_CONFIDENCE: float = float(os.getenv("YOLO_CONFIDENCE", "0.20"))
    YOLO_IMGSZ: int = int(os.getenv("YOLO_IMGSZ", "640"))

    # Model XGBoost terlatih (xgb_lalin.joblib di root repo)
    XGB_MODEL_PATH: str = os.getenv(
        "XGB_MODEL_PATH",
        str(REPO_ROOT / "xgb_lalin.joblib"),
    )
    USE_TRAINED_MODEL: bool = os.getenv("USE_TRAINED_MODEL", "true").lower() in {
        "1",
        "true",
        "yes",
    }

    # Metadata kamera default: Simpang Lima — Jl. Asia Afrika, Bandung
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
        "resolution": os.getenv("CAMERA_RESOLUTION", "640 × 480 (25 FPS Native)"),
        "provider": os.getenv(
            "CAMERA_PROVIDER", "ATCS Dishub Kota Bandung (atcs-dishub.bandung.go.id)"
        ),
    }

    # Ambang batas 4 status kepadatan per 15 menit (selaras distribusi Traffic.csv)
    DENSITY_THRESHOLDS: dict[str, int] = {
        "low_max": int(os.getenv("THRESHOLD_LOW_MAX", "70")),         # < 70: low (Sepi)
        "normal_max": int(os.getenv("THRESHOLD_NORMAL_MAX", "140")),  # 70-139: normal (Lancar)
        "high_max": int(os.getenv("THRESHOLD_HIGH_MAX", "200")),      # 140-199: high (Padat), >=200: heavy (Macet)
    }


def classify_density(total: int) -> str:
    """Klasifikasikan kepadatan 4-level (`low` | `normal` | `high` | `heavy`)."""
    if total < Config.DENSITY_THRESHOLDS["low_max"]:
        return "low"
    if total < Config.DENSITY_THRESHOLDS["normal_max"]:
        return "normal"
    if total < Config.DENSITY_THRESHOLDS["high_max"]:
        return "high"
    return "heavy"


def get_yolo_training_metrics() -> dict | None:
    """Baca baris terakhir `runs/detect/train/results.csv` untuk Info Sistem."""
    csv_path = Path(Config.YOLO_RESULTS_CSV_PATH)
    if not csv_path.is_file():
        return None
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        if not rows:
            return None
        last = {k.strip(): (v or "").strip() for k, v in rows[-1].items() if k}

        def to_float(key: str) -> float | None:
            raw = last.get(key, "")
            try:
                return round(float(raw), 4)
            except ValueError:
                return None

        best_map50 = None
        best_epoch = None
        for r in rows:
            clean = {k.strip(): (v or "").strip() for k, v in r.items() if k}
            try:
                val = float(clean.get("metrics/mAP50(B)", ""))
                ep = int(float(clean.get("epoch", "0")))
                if best_map50 is None or val > best_map50:
                    best_map50 = round(val, 4)
                    best_epoch = ep
            except ValueError:
                continue

        epoch_raw = last.get("epoch", "")
        epoch = int(float(epoch_raw)) if epoch_raw else len(rows)

        return {
            "epoch": epoch,
            "precision": to_float("metrics/precision(B)"),
            "recall": to_float("metrics/recall(B)"),
            "map50": to_float("metrics/mAP50(B)"),
            "map50_95": to_float("metrics/mAP50-95(B)"),
            "best_map50": best_map50,
            "best_epoch": best_epoch,
            "source_file": "runs/detect/train/results.csv",
        }
    except Exception:
        return None


def get_xgb_training_metrics() -> dict:
    """Metrik evaluasi asli XGBoost dari xgboost.ipynb (split kronologis 80/20 Traffic.csv)."""
    return {
        "source_file": "xgboost.ipynb",
        "dataset": "Traffic.csv (80/20 kronologis, balanced sample weight)",
        "horizons": {
            "0": {"accuracy": 0.997, "f1": 0.997, "baseline_accuracy": None, "baseline_f1": None},
            "15": {"accuracy": 0.719, "f1": 0.607, "baseline_accuracy": 0.681, "baseline_f1": 0.529},
            "30": {"accuracy": 0.704, "f1": 0.583, "baseline_accuracy": 0.623, "baseline_f1": 0.464},
            "60": {"accuracy": 0.721, "f1": 0.609, "baseline_accuracy": 0.564, "baseline_f1": 0.392},
        },
    }


def get_public_camera_config() -> dict:
    """Kembalikan konfigurasi kamera aman (tanpa kredensial/token) ke client."""
    fallback_file = BASE_DIR / "static" / Config.FALLBACK_VIDEO_REL
    has_fallback_file = fallback_file.is_file()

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
        "status_labels": STATUS_LABELS,
        "yolo": {
            "model_path": "runs/detect/train/weights/best.pt",
            "confidence": Config.YOLO_CONFIDENCE,
            "imgsz": Config.YOLO_IMGSZ,
            "classes": ["Ambulance", "Bus", "Car", "Motorcycle", "Truck"],
            "training_metrics": get_yolo_training_metrics(),
        },
        "xgboost": {
            "model_path": "xgb_lalin.joblib",
            "use_trained_model": Config.USE_TRAINED_MODEL,
            "horizons": [0, 15, 30, 60],
            "training_metrics": get_xgb_training_metrics(),
        },
        "camera_info": Config.CAMERA_INFO,
    }
