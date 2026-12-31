"""Adapter deteksi kendaraan real-time YOLO + OpenCV LiveCameraReader (MJPEG).

Fitur utama:
- Background thread `LiveCameraReader` dengan `CAP_PROP_BUFFERSIZE = 1` agar
  selalu menyajikan frame terbaru tanpa menumpuk delay/buffer.
- Auto-reconnect ringan jika stream ATCS sempat terputus.
- Lazy-import `ultralytics` agar web tetap ringan berjalan dengan **video live asli
  SP Lima** walau file model `.pt` belum tersedia (status jujur `LIVE CCTV`).
- Saat model YOLO tersedia & `overlay=1`, menjalankan deteksi 4 kelas:
  `motorcycle -> motor`, `car -> mobil`, `bus -> bus`, `truck -> truk`.
- Encoding MJPEG ringan (maks lebar 960px, JPEG quality ~75, target ~12-15 FPS).
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Generator

from config import BASE_DIR, Config

logger = logging.getLogger(__name__)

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
_YOLO_LOAD_ATTEMPTED: bool = False
_YOLO_LOCK = threading.Lock()


def _resolve_model_path() -> Path:
    p = Path(Config.YOLO_MODEL_PATH)
    if not p.is_absolute():
        return (BASE_DIR / p).resolve()
    return p


def _load_yolo_model(force_retry: bool = False) -> Any:
    """Lazy-load model YOLO (`ultralytics`) sekali bila file `.pt` & paket tersedia."""
    global _CACHED_YOLO, _YOLO_LOAD_ERROR, _YOLO_LOAD_ATTEMPTED
    with _YOLO_LOCK:
        if _CACHED_YOLO is not None:
            return _CACHED_YOLO
        if _YOLO_LOAD_ATTEMPTED and not force_retry:
            return None

        _YOLO_LOAD_ATTEMPTED = True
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
    """Info ketersediaan OpenCV, status YOLO, dan label stream jujur."""
    model_path = _resolve_model_path()
    has_cv2 = False
    try:
        import cv2  # type: ignore  # noqa: F401

        has_cv2 = True
    except ImportError:
        has_cv2 = False

    yolo_loaded = _CACHED_YOLO is not None
    has_source = bool(Config.CAMERA_MJPEG_SOURCE or Config.CAMERA_SOURCE_URL)
    if yolo_loaded:
        stream_label = "YOLO LIVE"
    elif has_cv2 and has_source:
        stream_label = "LIVE CCTV"
    else:
        stream_label = "SIMULASI"

    return {
        "opencv_available": has_cv2,
        "model_file_exists": model_path.is_file(),
        "model_path": Config.YOLO_MODEL_PATH,
        "confidence": Config.YOLO_CONFIDENCE,
        "loaded": yolo_loaded,
        "stream_label": stream_label,
        "error": _YOLO_LOAD_ERROR,
    }


def open_video_capture(source: str) -> tuple[Any | None, Any | None, str | None]:
    """Buka `cv2.VideoCapture` dengan buffer minimal dan validasi `isOpened()`.

    Selalu dipanggil SEBELUM mengembalikan HTTP streaming Response agar
    kegagalan membuka sumber menghasilkan HTTP 503 JSON.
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
        # Minimalkan delay buffer OpenCV
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        return cap, cv2, None
    except Exception:
        logger.exception("Error saat membuka cv2.VideoCapture.")
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        return None, None, "Sumber stream kamera gagal dibuka."


class LiveCameraReader:
    """Pembaca kamera background thread dengan buffer 1 frame & auto-reconnect."""

    def __init__(self, source: str, reconnect_delay: float = 2.0) -> None:
        self.source = (source or "").strip()
        self.reconnect_delay = reconnect_delay
        self._cap: Any | None = None
        self._cv2: Any | None = None
        self._lock = threading.Lock()
        self._latest_frame: Any | None = None
        self._frame_id: int = 0
        self._latest_ts: float = 0.0
        self._fps: float = 0.0
        self._running = False
        self._thread: threading.Thread | None = None
        self._error: str | None = None
        self._opened = False

    def open(self) -> tuple[bool, str | None]:
        """Buka koneksi awal dan cek `isOpened()` secara sinkron sebelum streaming."""
        cap, cv2_mod, err = open_video_capture(self.source)
        if cap is None or cv2_mod is None:
            self._opened = False
            self._error = err or "Sumber stream kamera gagal dibuka."
            return False, self._error

        with self._lock:
            self._cap = cap
            self._cv2 = cv2_mod
            self._opened = True
            self._error = None

        # Ambil 1 frame awal bila tersedia agar respons pertama langsung berisi gambar
        try:
            ok, first_frame = cap.read()
            if ok and first_frame is not None:
                with self._lock:
                    self._latest_frame = first_frame
                    self._frame_id += 1
                    self._latest_ts = time.perf_counter()
        except Exception:
            pass

        self._running = True
        self._thread = threading.Thread(
            target=self._reader_loop, name="LiveCameraReader", daemon=True
        )
        self._thread.start()
        return True, None

    def is_opened(self) -> bool:
        with self._lock:
            return bool(self._opened and self._cap is not None)

    def get_error(self) -> str | None:
        with self._lock:
            return self._error

    def get_fps(self) -> float:
        with self._lock:
            return self._fps

    def get_latest_frame(self) -> Any | None:
        with self._lock:
            return self._latest_frame.copy() if self._latest_frame is not None else None

    def get_latest_frame_with_id(self) -> tuple[Any | None, int]:
        """Kembalikan (frame_copy, frame_id) agar encoder MJPEG tidak mengirim duplikat."""
        with self._lock:
            if self._latest_frame is None:
                return None, self._frame_id
            return self._latest_frame.copy(), self._frame_id

    def _reader_loop(self) -> None:
        consecutive_failures = 0
        last_frame_ts = time.perf_counter()

        while self._running:
            with self._lock:
                cap = self._cap

            if cap is None or not cap.isOpened():
                if not self._attempt_reconnect():
                    time.sleep(self.reconnect_delay)
                continue

            try:
                ok, frame = cap.read()
            except Exception:
                ok, frame = False, None

            if not ok or frame is None:
                consecutive_failures += 1
                if consecutive_failures >= 15:
                    logger.warning(
                        "Stream CCTV terputus (%d gagal baca); mencoba reconnect...",
                        consecutive_failures,
                    )
                    consecutive_failures = 0
                    self._attempt_reconnect()
                else:
                    time.sleep(0.1)
                continue

            consecutive_failures = 0
            now_ts = time.perf_counter()
            dt = now_ts - last_frame_ts
            last_frame_ts = now_ts
            inst_fps = (1.0 / dt) if dt > 0 else 0.0

            with self._lock:
                self._latest_frame = frame
                self._frame_id += 1
                self._latest_ts = now_ts
                self._fps = (
                    0.85 * self._fps + 0.15 * inst_fps if self._fps > 0 else inst_fps
                )

    def _attempt_reconnect(self) -> bool:
        if not self._running:
            return False
        self._release_cap_only()
        time.sleep(self.reconnect_delay)
        if not self._running:
            return False
        cap, cv2_mod, err = open_video_capture(self.source)
        if cap is None or cv2_mod is None:
            with self._lock:
                self._error = err
                self._opened = False
            return False
        with self._lock:
            self._cap = cap
            self._cv2 = cv2_mod
            self._error = None
            self._opened = True
        return True

    def _release_cap_only(self) -> None:
        with self._lock:
            cap = self._cap
            self._cap = None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                logger.exception("Gagal me-release cv2.VideoCapture.")

    def release(self) -> None:
        """Hentikan background thread dan release resource OpenCV."""
        self._running = False
        thread = self._thread
        self._thread = None
        self._release_cap_only()
        with self._lock:
            self._opened = False
            self._latest_frame = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)


def _resize_for_mjpeg(frame: Any, cv2_mod: Any, max_width: int) -> Any:
    """Perkecil lebar frame agar ringan di CPU & bandwidth."""
    h, w = frame.shape[:2]
    if max_width > 0 and w > max_width:
        scale = max_width / float(w)
        new_h = max(1, int(round(h * scale)))
        return cv2_mod.resize(frame, (max_width, new_h), interpolation=cv2_mod.INTER_AREA)
    return frame


def _annotate_frame(frame: Any, cv2_mod: Any, model: Any, fps: float) -> Any:
    """Jalankan inferensi YOLO pada frame dan gambar bounding box bila aktif."""
    if model is None:
        return frame

    # TODO: tambahkan ROI polygon / tracking / line counter Simpang Lima dari teman di sini.
    results = model.predict(frame, conf=Config.YOLO_CONFIDENCE, verbose=False)
    counts = {"motor": 0, "mobil": 0, "bus": 0, "truk": 0}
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
            counts[mapped] += 1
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

    summary_text = f"YOLO {fps:.1f} FPS | M:{counts['motor']} C:{counts['mobil']} B:{counts['bus']} T:{counts['truk']}"
    cv2_mod.putText(
        frame,
        summary_text,
        (12, 26),
        cv2_mod.FONT_HERSHEY_SIMPLEX,
        0.55,
        (241, 245, 246),
        2,
        cv2_mod.LINE_AA,
    )
    return frame


# Shared reader manager per source URL agar tidak membuka banyak koneksi ATCS
_READER_LOCK = threading.Lock()
_SHARED_READER: LiveCameraReader | None = None
_SHARED_SOURCE: str = ""
_SHARED_REFCOUNT: int = 0


def acquire_camera_reader(source: str) -> tuple[LiveCameraReader | None, str | None]:
    """Dapatkan `LiveCameraReader` yang sudah terbuka SEBELUM HTTP streaming.

    Jika gagal dibuka, mengembalikan `(None, err_msg)` dan memastikan resource di-release.
    """
    global _SHARED_READER, _SHARED_SOURCE, _SHARED_REFCOUNT
    clean_src = (source or "").strip()
    if not clean_src:
        return None, "Sumber video kamera belum dikonfigurasi."

    with _READER_LOCK:
        if (
            _SHARED_READER is not None
            and _SHARED_SOURCE == clean_src
            and _SHARED_READER.is_opened()
        ):
            _SHARED_REFCOUNT += 1
            return _SHARED_READER, None

        # Jika sumber berubah atau mati, release reader lama
        if _SHARED_READER is not None:
            try:
                _SHARED_READER.release()
            except Exception:
                pass
            _SHARED_READER = None
            _SHARED_SOURCE = ""
            _SHARED_REFCOUNT = 0

        reader = LiveCameraReader(clean_src)
        ok, err = reader.open()
        if not ok:
            reader.release()
            return None, err or "Sumber stream kamera gagal dibuka."

        _SHARED_READER = reader
        _SHARED_SOURCE = clean_src
        _SHARED_REFCOUNT = 1
        return reader, None


def release_camera_reader(reader: LiveCameraReader) -> None:
    """Kurangi refcount dan release `LiveCameraReader` bila tidak ada viewer tersisa."""
    global _SHARED_READER, _SHARED_SOURCE, _SHARED_REFCOUNT
    with _READER_LOCK:
        if _SHARED_READER is not reader:
            try:
                reader.release()
            except Exception:
                pass
            return
        _SHARED_REFCOUNT = max(0, _SHARED_REFCOUNT - 1)
        if _SHARED_REFCOUNT == 0:
            try:
                reader.release()
            except Exception:
                pass
            _SHARED_READER = None
            _SHARED_SOURCE = ""


def generate_mjpeg_from_reader(
    reader: LiveCameraReader, overlay: bool = True
) -> Generator[bytes, None, None]:
    """Generator MJPEG ringan dari `LiveCameraReader` yang sudah terbuka."""
    import cv2  # type: ignore

    model = _load_yolo_model() if overlay else None
    max_width = Config.MJPEG_MAX_WIDTH
    jpeg_quality = max(40, min(95, Config.MJPEG_JPEG_QUALITY))
    target_fps = max(5, min(25, Config.MJPEG_TARGET_FPS))
    min_interval = 1.0 / float(target_fps)
    encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality]

    try:
        last_sent_id = -1
        while reader.is_opened():
            loop_start = time.perf_counter()
            frame, frame_id = reader.get_latest_frame_with_id()
            # Lewati frame duplikat agar tidak memboroskan CPU & bandwidth
            if frame is None or frame_id == last_sent_id:
                time.sleep(0.025)
                continue
            last_sent_id = frame_id

            frame = _resize_for_mjpeg(frame, cv2, max_width)
            if overlay and model is not None:
                frame = _annotate_frame(frame, cv2, model, reader.get_fps())

            ok_enc, buf = cv2.imencode(".jpg", frame, encode_params)
            if ok_enc:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + buf.tobytes()
                    + b"\r\n"
                )

            elapsed = time.perf_counter() - loop_start
            sleep_for = min_interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
    finally:
        release_camera_reader(reader)


def generate_mjpeg_stream(
    cap: Any, cv2_mod: Any, overlay: bool = True
) -> Generator[bytes, None, None]:
    """Generator MJPEG langsung dari `cv2.VideoCapture` (kompatibilitas helper)."""
    model = _load_yolo_model() if overlay else None
    max_width = Config.MJPEG_MAX_WIDTH
    jpeg_quality = max(40, min(95, Config.MJPEG_JPEG_QUALITY))
    target_fps = max(5, min(25, Config.MJPEG_TARGET_FPS))
    min_interval = 1.0 / float(target_fps)
    encode_params = [int(cv2_mod.IMWRITE_JPEG_QUALITY), jpeg_quality]
    last_ts = time.perf_counter()
    fps = 0.0

    try:
        while cap.isOpened():
            loop_start = time.perf_counter()
            ok, frame = cap.read()
            if not ok:
                break

            now_ts = time.perf_counter()
            dt = now_ts - last_ts
            if dt > 0:
                fps = 0.85 * fps + 0.15 * (1.0 / dt) if fps > 0 else (1.0 / dt)
            last_ts = now_ts

            frame = _resize_for_mjpeg(frame, cv2_mod, max_width)
            if overlay and model is not None:
                frame = _annotate_frame(frame, cv2_mod, model, fps)

            ok_enc, buf = cv2_mod.imencode(".jpg", frame, encode_params)
            if ok_enc:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + buf.tobytes()
                    + b"\r\n"
                )

            elapsed = time.perf_counter() - loop_start
            sleep_for = min_interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
    finally:
        try:
            cap.release()
        except Exception:
            logger.exception("Gagal me-release cv2.VideoCapture.")
