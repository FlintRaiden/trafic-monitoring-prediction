"""Adapter deteksi kendaraan real-time berbasis YOLO + OpenCV MJPEG streaming.

Menggunakan lazy-import agar aplikasi web tetap ringan berjalan dalam mode simulasi
tanpa memaksa instalasi PyTorch / CUDA / ultralytics sebelum model `.pt` siap.

Kelas kendaraan target (4 kelas):
    - motorcycle -> motor
    - car        -> mobil
    - bus        -> bus
    - truck      -> truk
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Generator

from config import BASE_DIR, Config

logger = logging.getLogger(__name__)

# Mapping nama kelas standar YOLO / COCO ke skema database internal.
# TODO: sesuaikan nama/indeks kelas ini jika model `best.pt` teman memakai label custom.
YOLO_CLASS_MAP: dict[str, str] = {
    "motorcycle": "motor",
    "motorbike": "motor",
    "motor": "motor",
    "car": "mobil",
    "mobil": "mobil",
    "bus": "bus",
    "truck": "truk",
    "truk": "truk",
}

# Warna bounding box BGR (selaras palet Warm Daylight Civic)
BOX_COLORS_BGR: dict[str, tuple[int, int, int]] = {
    "motor": (110, 118, 15),   # #0F766E deep teal
    "mobil": (85, 65, 51),     # #334155 slate
    "bus": (6, 119, 217),      # #D97706 amber
    "truk": (18, 45, 124),     # #7C2D12 burnt umber
}

_CACHED_YOLO: Any = None
_YOLO_LOAD_ERROR: str | None = None


def _resolve_model_path() -> Path:
    p = Path(Config.YOLO_MODEL_PATH)
    if not p.is_absolute():
        return (BASE_DIR / p).resolve()
    return p


def _load_yolo_model() -> Any:
    """Lazy-load model YOLO (`ultralytics`) sekali bila tersedia."""
    global _CACHED_YOLO, _YOLO_LOAD_ERROR
    if _CACHED_YOLO is not None:
        return _CACHED_YOLO

    model_path = _resolve_model_path()
    if not model_path.is_file():
        _YOLO_LOAD_ERROR = f"Model YOLO tidak ditemukan di {model_path.name}"
        return None

    try:
        from ultralytics import YOLO  # type: ignore

        _CACHED_YOLO = YOLO(str(model_path))
        _YOLO_LOAD_ERROR = None
        return _CACHED_YOLO
    except ImportError:
        _YOLO_LOAD_ERROR = "Paket ultralytics belum terpasang"
        return None
    except Exception:
        logger.exception("Gagal memuat model YOLO dari %s", model_path)
        _YOLO_LOAD_ERROR = "Gagal memuat model YOLO"
        return None


def get_yolo_status() -> dict[str, Any]:
    """Info ketersediaan YOLO & OpenCV tanpa memicu error."""
    model_path = _resolve_model_path()
    has_cv2 = False
    try:
        import cv2  # type: ignore  # noqa: F401

        has_cv2 = True
    except ImportError:
        has_cv2 = False

    return {
        "opencv_available": has_cv2,
        "model_file_exists": model_path.is_file(),
        "model_path": Config.YOLO_MODEL_PATH,
        "confidence": Config.YOLO_CONFIDENCE,
        "loaded": _CACHED_YOLO is not None,
        "error": _YOLO_LOAD_ERROR,
    }


def open_video_capture(source: str) -> tuple[Any | None, Any | None, str | None]:
    """Buka `cv2.VideoCapture` dan validasi `isOpened()` SEBELUM streaming HTTP.

    Returns:
        (cap, cv2_module, error_message)
        Jika gagal, `cap` selalu `None` dan sudah dipastikan di-release.
    """
    clean_source = (source or "").strip()
    if not clean_source:
        return None, None, "Sumber video kamera belum dikonfigurasi."

    try:
        import cv2  # type: ignore
    except ImportError:
        return None, None, "OpenCV belum terpasang di server."

    cap_source: int | str = int(clean_source) if clean_source.isdigit() else clean_source
    cap = None
    try:
        cap = cv2.VideoCapture(cap_source)
        if cap is None or not cap.isOpened():
            if cap is not None:
                cap.release()
            return None, None, "Sumber stream kamera gagal dibuka atau sedang offline."
        return cap, cv2, None
    except Exception:
        logger.exception("Error saat membuka cv2.VideoCapture untuk sumber kamera.")
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        return None, None, "Sumber stream kamera gagal dibuka."


def _annotate_frame(frame: Any, cv2_mod: Any, model: Any, fps: float) -> Any:
    """Jalankan inferensi YOLO pada frame dan gambar bounding box bila aktif."""
    if model is None:
        return frame

    # TODO: tambahkan ROI polygon / garis hitung (counting line) Simpang Lima di sini
    results = model.predict(frame, conf=Config.YOLO_CONFIDENCE, verbose=False)
    for res in results:
        names = res.names or {}
        boxes = getattr(res, "boxes", None)
        if boxes is None:
            continue
        for box in boxes:
            cls_id = int(box.cls[0])
            raw_name = str(names.get(cls_id, "")).lower()
            mapped = YOLO_CLASS_MAP.get(raw_name)
            if not mapped:
                continue
            conf = float(box.conf[0])
            x1, y1, x2, y2 = (int(v) for v in box.xyxy[0].tolist())
            color = BOX_COLORS_BGR.get(mapped, (110, 118, 15))
            cv2_mod.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            label = f"{mapped} {conf:.2f}"
            cv2_mod.putText(
                frame,
                label,
                (x1, max(16, y1 - 6)),
                cv2_mod.FONT_HERSHEY_SIMPLEX,
                0.5,
                color,
                1,
                cv2_mod.LINE_AA,
            )

    cv2_mod.putText(
        frame,
        f"YOLO {fps:.1f} FPS",
        (12, 26),
        cv2_mod.FONT_HERSHEY_SIMPLEX,
        0.65,
        (241, 245, 246),
        2,
        cv2_mod.LINE_AA,
    )
    return frame


def generate_mjpeg_stream(
    cap: Any, cv2_mod: Any, overlay: bool = True
) -> Generator[bytes, None, None]:
    """Generator MJPEG dari `cap` yang SUDAH terbuka; selalu release di finally."""
    model = _load_yolo_model() if overlay else None
    last_ts = time.perf_counter()
    fps = 0.0

    try:
        while cap.isOpened():
            ok, frame = cap.read()
            if not ok:
                break

            now_ts = time.perf_counter()
            dt = now_ts - last_ts
            if dt > 0:
                fps = 0.85 * fps + 0.15 * (1.0 / dt) if fps > 0 else (1.0 / dt)
            last_ts = now_ts

            if overlay and model is not None:
                frame = _annotate_frame(frame, cv2_mod, model, fps)

            ok_enc, buf = cv2_mod.imencode(".jpg", frame)
            if not ok_enc:
                continue

            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n"
                + buf.tobytes()
                + b"\r\n"
            )
    finally:
        try:
            cap.release()
        except Exception:
            logger.exception("Gagal me-release cv2.VideoCapture.")
