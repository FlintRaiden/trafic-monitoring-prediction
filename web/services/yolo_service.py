"""Adapter deteksi & tracking YOLO 5-kelas (`best.pt`) + agregasi otomatis ke SQLite.

Fitur utama:
- Cocokkan 5 kelas sesuai `data.yaml` (case-insensitive):
  `Ambulance`, `Bus`, `Car`, `Motorcycle`, `Truck`.
- Menghitung `Ambulance` terpisah untuk indikator/badge darurat di UI.
- Inferensi YOLO berjalan di background thread khusus pada **frame terbaru saja**
  (frame skipping) dengan `imgsz=Config.YOLO_IMGSZ` (default 640).
- Menggunakan `model.track(persist=True)` agar setiap kendaraan mendapat ID unik
  sehingga tidak dihitung dua kali dalam satu slot agregasi (fallback otomatis ke
  `model.predict()` jika tracker gagal).
- Otomatis menyimpan slot yang selesai (dan menyediakan flush manual) ke tabel
  `traffic_logs` di SQLite dengan `source='yolo'` & `camera_id` aktif.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Generator

from config import (
    REPO_ROOT,
    Config,
    classify_density,
    get_status_label,
    get_yolo_training_metrics,
)
from database import save_traffic_log

logger = logging.getLogger(__name__)

# 5 kelas sesuai data.yaml (case-insensitive lookup via .lower())
YOLO_CLASS_MAP: dict[str, str] = {
    "ambulance": "ambulance",
    "bus": "bus",
    "car": "mobil",
    "mobil": "mobil",
    "motorcycle": "motor",
    "motorbike": "motor",
    "motor": "motor",
    "truck": "truk",
    "truk": "truk",
}

DISPLAY_CLASS_NAME: dict[str, str] = {
    "ambulance": "Ambulance",
    "bus": "Bus",
    "mobil": "Car",
    "motor": "Motorcycle",
    "truk": "Truck",
}

# Warna bounding box BGR (selaras palet traffic ops / editorial + darurat merah Ambulance)
BOX_COLORS_BGR: dict[str, tuple[int, int, int]] = {
    "ambulance": (42, 42, 192),   # brake red
    "motor": (92, 110, 31),       # pine green
    "mobil": (71, 58, 44),        # slate graphite
    "bus": (14, 109, 194),        # transit amber
    "truk": (43, 58, 139),        # rust terracotta
}

_CACHED_YOLO: Any = None
_YOLO_LOAD_ERROR: str | None = None
_YOLO_LOAD_ATTEMPTED: bool = False
_YOLO_LOCK = threading.Lock()


def _resolve_model_path() -> Path:
    p = Path(Config.YOLO_MODEL_PATH)
    if not p.is_absolute():
        return (REPO_ROOT / p).resolve()
    return p


def _load_yolo_model(force_retry: bool = False) -> Any:
    """Lazy-load model YOLO (`ultralytics`) sekali bila file `best.pt` & paket tersedia."""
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


def _empty_counts() -> dict[str, int]:
    return {"motor": 0, "mobil": 0, "bus": 0, "truk": 0, "ambulance": 0}


def _floor_slot_dt(dt: datetime, interval_sec: int) -> datetime:
    """Bulatkan waktu ke bawah ke awal slot agregasi."""
    epoch = int(dt.timestamp())
    floored = epoch - (epoch % max(60, interval_sec))
    return datetime.fromtimestamp(floored)


def get_yolo_status() -> dict[str, Any]:
    """Info ketersediaan OpenCV, status YOLO, kelas 5-item, dan metrik training."""
    model_path = _resolve_model_path()
    has_cv2 = False
    try:
        import cv2  # type: ignore  # noqa: F401

        has_cv2 = True
    except ImportError:
        has_cv2 = False

    has_ultralytics = False
    try:
        import importlib.util

        has_ultralytics = importlib.util.find_spec("ultralytics") is not None
    except Exception:
        has_ultralytics = False

    yolo_loaded = _CACHED_YOLO is not None
    has_source = bool(Config.CAMERA_MJPEG_SOURCE or Config.CAMERA_SOURCE_URL)
    if yolo_loaded:
        stream_label = "YOLO LIVE"
    elif has_source:
        stream_label = "LIVE CCTV"
    else:
        stream_label = "SIMULASI"

    analysis = get_live_analysis()
    return {
        "opencv_available": has_cv2,
        "ultralytics_available": has_ultralytics,
        "model_file_exists": model_path.is_file(),
        "model_path": "runs/detect/train/weights/best.pt",
        "confidence": Config.YOLO_CONFIDENCE,
        "imgsz": Config.YOLO_IMGSZ,
        "classes": ["Ambulance", "Bus", "Car", "Motorcycle", "Truck"],
        "loaded": yolo_loaded,
        "can_enable_box": bool(model_path.is_file() and has_ultralytics and has_cv2),
        "stream_label": stream_label,
        "live_counts": analysis["live_counts"],
        "slot_counts": analysis["slot_counts"],
        "ambulance_detected": analysis["live_counts"]["ambulance"] > 0,
        "yolo_fps": analysis["yolo_fps"],
        "tracking_active": analysis["tracking_active"],
        "analyzer_running": analysis["running"],
        "training_metrics": get_yolo_training_metrics(),
        "error": _YOLO_LOAD_ERROR,
    }


def open_video_capture(source: str) -> tuple[Any | None, Any | None, str | None]:
    """Buka `cv2.VideoCapture` dengan buffer minimal dan validasi `isOpened()`."""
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


def _resize_for_mjpeg(frame: Any, cv2_mod: Any, max_width: int) -> Any:
    """Perkecil lebar frame agar ringan di CPU & bandwidth."""
    h, w = frame.shape[:2]
    if max_width > 0 and w > max_width:
        scale = max_width / float(w)
        new_h = max(1, int(round(h * scale)))
        return cv2_mod.resize(frame, (max_width, new_h), interpolation=cv2_mod.INTER_AREA)
    return frame


def _run_yolo_and_draw(
    frame: Any,
    cv2_mod: Any,
    model: Any,
    fps: float,
    *,
    use_tracking: bool = True,
) -> tuple[Any, dict[str, int], dict[int, str], float, int, bool]:
    """Jalankan inferensi YOLO (track atau predict) & gambar bounding box."""
    counts = _empty_counts()
    tracked_ids: dict[int, str] = {}
    conf_sum = 0.0
    conf_count = 0
    tracking_ok = False

    if model is None:
        return frame, counts, tracked_ids, conf_sum, conf_count, tracking_ok

    if use_tracking:
        try:
            results = model.track(
                frame,
                persist=True,
                imgsz=Config.YOLO_IMGSZ,
                conf=Config.YOLO_CONFIDENCE,
                verbose=False,
            )
            tracking_ok = True
        except Exception:
            logger.debug("model.track() gagal; fallback ke model.predict()")
            results = model.predict(
                frame,
                imgsz=Config.YOLO_IMGSZ,
                conf=Config.YOLO_CONFIDENCE,
                verbose=False,
            )
    else:
        results = model.predict(
            frame,
            imgsz=Config.YOLO_IMGSZ,
            conf=Config.YOLO_CONFIDENCE,
            verbose=False,
        )

    for res in results:
        names = res.names or {}
        boxes = getattr(res, "boxes", None)
        if boxes is None:
            continue
        ids_tensor = getattr(boxes, "id", None)
        ids_list = (
            ids_tensor.int().tolist()
            if ids_tensor is not None
            else [None] * len(boxes)
        )
        for box, tid in zip(boxes, ids_list):
            cls_id = int(box.cls[0])
            raw_name = str(names.get(cls_id, "")).strip().lower()
            mapped = YOLO_CLASS_MAP.get(raw_name)
            if not mapped:
                continue
            counts[mapped] += 1
            if tid is not None:
                tracked_ids[int(tid)] = mapped
            conf = float(box.conf[0])
            conf_sum += conf
            conf_count += 1
            x1, y1, x2, y2 = (int(v) for v in box.xyxy[0].tolist())
            color = BOX_COLORS_BGR.get(mapped, (92, 110, 31))
            thickness = 3 if mapped == "ambulance" else 2
            cv2_mod.rectangle(frame, (x1, y1), (x2, y2), color, thickness)
            id_prefix = f"#{int(tid)} " if tid is not None else ""
            label = f"{id_prefix}{DISPLAY_CLASS_NAME[mapped]} {conf:.2f}"
            cv2_mod.putText(
                frame,
                label,
                (x1, max(16, y1 - 6)),
                cv2_mod.FONT_HERSHEY_SIMPLEX,
                0.45,
                color,
                1,
                cv2_mod.LINE_AA,
            )

    mode_tag = "TRK" if (tracking_ok and tracked_ids) else "DET"
    summary = (
        f"YOLO {mode_tag} {fps:.1f} FPS | M:{counts['motor']} C:{counts['mobil']} "
        f"B:{counts['bus']} T:{counts['truk']} A:{counts['ambulance']}"
    )
    cv2_mod.rectangle(frame, (6, 6), (min(frame.shape[1] - 6, 470), 30), (20, 20, 19), -1)
    cv2_mod.putText(
        frame,
        summary,
        (12, 22),
        cv2_mod.FONT_HERSHEY_SIMPLEX,
        0.46,
        (236, 234, 226),
        1,
        cv2_mod.LINE_AA,
    )
    return frame, counts, tracked_ids, conf_sum, conf_count, tracking_ok


class LiveCameraReader:
    """Reader background thread (buffer=1) + thread tracking YOLO + auto-save SQLite."""

    def __init__(
        self,
        source: str,
        camera_id: str | None = None,
        reconnect_delay: float = 2.0,
        interval_sec: int | None = None,
    ) -> None:
        self.source = (source or "").strip()
        self.camera_id = (camera_id or Config.CAMERA_ID).strip()
        self.reconnect_delay = reconnect_delay
        self.interval_sec = max(60, int(interval_sec or Config.AGGREGATION_INTERVAL_SEC))

        self._cap: Any | None = None
        self._cv2: Any | None = None
        self._lock = threading.Lock()
        self._latest_frame: Any | None = None
        self._frame_id: int = 0
        self._annotated_frame: Any | None = None
        self._annotated_id: int = 0

        self._latest_counts: dict[str, int] = _empty_counts()
        self._fps: float = 0.0
        self._yolo_fps: float = 0.0
        self._running = False
        self._yolo_enabled = False
        self._tracking_active = False
        self._reader_thread: threading.Thread | None = None
        self._yolo_thread: threading.Thread | None = None
        self._error: str | None = None
        self._opened = False

        # Akumulator slot aktif (persisten ke traffic_logs ketika slot berganti / flush)
        self._slot_start: datetime = _floor_slot_dt(datetime.now(), self.interval_sec)
        self._slot_unique_ids: dict[int, str] = {}
        self._slot_peak_counts: dict[str, int] = _empty_counts()
        self._slot_conf_sum: float = 0.0
        self._slot_conf_count: int = 0
        self._slot_frames: int = 0
        self._saved_slots_count: int = 0
        self._last_saved_ts: str | None = None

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

        try:
            ok, first_frame = cap.read()
            if ok and first_frame is not None:
                with self._lock:
                    self._latest_frame = first_frame
                    self._frame_id += 1
        except Exception:
            pass

        self._running = True
        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="LiveCameraReader", daemon=True
        )
        self._reader_thread.start()
        return True, None

    def ensure_yolo_worker(self) -> bool:
        """Aktifkan thread deteksi/tracking YOLO frame-skipping jika model tersedia."""
        model = _load_yolo_model()
        if model is None:
            return False
        with self._lock:
            if (
                self._yolo_enabled
                and self._yolo_thread is not None
                and self._yolo_thread.is_alive()
            ):
                return True
            self._yolo_enabled = True
            self._yolo_thread = threading.Thread(
                target=self._yolo_loop,
                args=(model,),
                name="YoloInferenceWorker",
                daemon=True,
            )
            self._yolo_thread.start()
        return True

    def is_opened(self) -> bool:
        with self._lock:
            return bool(self._opened and self._cap is not None)

    def get_error(self) -> str | None:
        with self._lock:
            return self._error

    def get_fps(self) -> float:
        with self._lock:
            return self._fps

    def get_yolo_fps(self) -> float:
        with self._lock:
            return self._yolo_fps

    def get_latest_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._latest_counts)

    def _compute_slot_counts_locked(self) -> dict[str, int]:
        """Hitung akumulasi kendaraan unik pada slot aktif (fallback peak bila tanpa ID)."""
        if self._slot_unique_ids:
            acc = _empty_counts()
            for cls_key in self._slot_unique_ids.values():
                if cls_key in acc:
                    acc[cls_key] += 1
            return acc
        return dict(self._slot_peak_counts)

    def get_analysis_snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = datetime.now()
            slot_counts = self._compute_slot_counts_locked()
            slot_total = sum(
                slot_counts[k] for k in ("motor", "mobil", "bus", "truk")
            )
            elapsed = max(0, int((now - self._slot_start).total_seconds()))
            avg_conf = (
                round(self._slot_conf_sum / self._slot_conf_count, 3)
                if self._slot_conf_count > 0
                else 0.0
            )
            status_key = classify_density(slot_total)
            return {
                "running": bool(self._running and self._opened),
                "yolo_enabled": self._yolo_enabled,
                "tracking_active": self._tracking_active,
                "camera_id": self.camera_id,
                "live_counts": dict(self._latest_counts),
                "live_total": sum(self._latest_counts.values()),
                "slot_counts": slot_counts,
                "slot_total": slot_total + slot_counts.get("ambulance", 0),
                "slot_density": status_key,
                "slot_density_label": get_status_label(status_key),
                "slot_start": self._slot_start.strftime("%Y-%m-%d %H:%M:%S"),
                "slot_elapsed_sec": elapsed,
                "slot_interval_sec": self.interval_sec,
                "slot_progress_pct": min(
                    100, int(round((elapsed / max(1, self.interval_sec)) * 100))
                ),
                "slot_frames": self._slot_frames,
                "avg_confidence": avg_conf,
                "yolo_fps": round(self._yolo_fps, 1),
                "stream_fps": round(self._fps, 1),
                "saved_slots_count": self._saved_slots_count,
                "last_saved_ts": self._last_saved_ts,
                "error": self._error,
            }

    def flush_slot(self, *, partial: bool = False, reason: str = "") -> dict[str, Any] | None:
        """Simpan akumulasi slot aktif ke `traffic_logs` SQLite."""
        with self._lock:
            if self._slot_frames <= 0:
                return None
            counts = self._compute_slot_counts_locked()
            slot_dt = self._slot_start
            avg_conf = (
                self._slot_conf_sum / self._slot_conf_count
                if self._slot_conf_count > 0
                else 0.0
            )
            fps = self._yolo_fps or self._fps
            used_tracking = bool(self._slot_unique_ids)

            # Reset akumulator untuk slot berikutnya
            self._slot_start = _floor_slot_dt(datetime.now(), self.interval_sec)
            self._slot_unique_ids.clear()
            self._slot_peak_counts = _empty_counts()
            self._slot_conf_sum = 0.0
            self._slot_conf_count = 0
            self._slot_frames = 0

        note_parts = [
            "YOLO tracking ID unik" if used_tracking else "YOLO deteksi puncak frame"
        ]
        if partial:
            note_parts.append("slot parsial")
        if reason:
            note_parts.append(reason)

        ts_str = slot_dt.strftime("%Y-%m-%d %H:%M:%S")
        try:
            saved = save_traffic_log(
                camera_id=self.camera_id,
                camera_url=self.source,
                timestamp=ts_str,
                motor=counts["motor"],
                mobil=counts["mobil"],
                bus=counts["bus"],
                truk=counts["truk"],
                ambulance=counts["ambulance"],
                fps=fps,
                avg_confidence=avg_conf,
                source="yolo",
                note=" · ".join(note_parts),
            )
            with self._lock:
                self._saved_slots_count += 1
                self._last_saved_ts = ts_str
            return saved
        except Exception:
            logger.exception("Gagal menyimpan slot YOLO ke database.")
            return None

    def get_latest_frame(self) -> Any | None:
        with self._lock:
            return self._latest_frame.copy() if self._latest_frame is not None else None

    def get_latest_frame_with_id(self, prefer_annotated: bool = False) -> tuple[Any | None, int]:
        """Kembalikan (frame_copy, frame_id) agar encoder MJPEG tidak mengirim duplikat."""
        with self._lock:
            if prefer_annotated and self._annotated_frame is not None:
                return self._annotated_frame.copy(), self._annotated_id
            if self._latest_frame is None:
                return None, self._frame_id
            return self._latest_frame.copy(), self._frame_id

    def _reader_loop(self) -> None:
        consecutive_failures = 0
        last_frame_ts = time.perf_counter()
        last_cap: Any | None = None
        src_fps = 25.0
        frame_interval = 1.0 / src_fps
        next_deadline = time.perf_counter()

        while self._running:
            with self._lock:
                cap = self._cap
                cv2_mod = self._cv2

            if cap is None or not cap.isOpened():
                last_cap = None
                if not self._attempt_reconnect():
                    time.sleep(self.reconnect_delay)
                next_deadline = time.perf_counter()
                continue

            if cap is not last_cap:
                raw_fps = 0.0
                if cv2_mod is not None:
                    try:
                        raw_fps = float(cap.get(cv2_mod.CAP_PROP_FPS))
                    except Exception:
                        raw_fps = 0.0
                src_fps = raw_fps if 5.0 <= raw_fps <= 60.0 else 25.0
                frame_interval = 1.0 / src_fps
                last_cap = cap
                next_deadline = time.perf_counter()

            try:
                ok, frame = cap.read()
            except Exception:
                ok, frame = False, None

            if not ok or frame is None:
                consecutive_failures += 1
                next_deadline = time.perf_counter()
                if consecutive_failures >= 15:
                    logger.warning("Stream CCTV terputus; mencoba reconnect...")
                    consecutive_failures = 0
                    last_cap = None
                    self._attempt_reconnect()
                    next_deadline = time.perf_counter()
                else:
                    time.sleep(0.08)
                continue

            consecutive_failures = 0
            now_ts = time.perf_counter()
            dt = now_ts - last_frame_ts
            last_frame_ts = now_ts
            inst_fps = (1.0 / dt) if dt > 0 else 0.0

            with self._lock:
                self._latest_frame = frame
                self._frame_id += 1
                self._fps = (
                    0.85 * self._fps + 0.15 * inst_fps if self._fps > 0 else inst_fps
                )

            next_deadline += frame_interval
            now_after = time.perf_counter()
            if next_deadline < now_after - frame_interval:
                next_deadline = now_after
            else:
                sleep_for = next_deadline - now_after
                if sleep_for > 0:
                    time.sleep(sleep_for)

    def _yolo_loop(self, model: Any) -> None:
        """Inferensi/tracking YOLO pada frame terbaru + auto-save slot selesai."""
        last_processed_id = -1
        last_ts = time.perf_counter()

        while self._running and self._yolo_enabled:
            with self._lock:
                frame = self._latest_frame.copy() if self._latest_frame is not None else None
                fid = self._frame_id
                cv2_mod = self._cv2

            if frame is None or cv2_mod is None or fid == last_processed_id:
                time.sleep(0.025)
                continue

            last_processed_id = fid
            try:
                resized = _resize_for_mjpeg(frame, cv2_mod, Config.MJPEG_MAX_WIDTH)
                annotated, counts, tracked_ids, c_sum, c_cnt, tracking_ok = (
                    _run_yolo_and_draw(
                        resized, cv2_mod, model, self.get_yolo_fps(), use_tracking=True
                    )
                )
                now_dt = datetime.now()
                current_slot = _floor_slot_dt(now_dt, self.interval_sec)

                should_flush = False
                with self._lock:
                    if current_slot > self._slot_start and self._slot_frames > 0:
                        should_flush = True

                if should_flush:
                    self.flush_slot(partial=False, reason="agregasi otomatis")

                now_ts = time.perf_counter()
                dt = now_ts - last_ts
                last_ts = now_ts
                inst_fps = (1.0 / dt) if dt > 0 else 0.0

                with self._lock:
                    self._annotated_frame = annotated
                    self._annotated_id += 1
                    self._latest_counts = counts
                    self._tracking_active = bool(tracking_ok and tracked_ids)
                    self._slot_frames += 1
                    self._slot_conf_sum += c_sum
                    self._slot_conf_count += c_cnt
                    for tid, cls_key in tracked_ids.items():
                        self._slot_unique_ids[tid] = cls_key
                    for cls_key, val in counts.items():
                        if val > self._slot_peak_counts[cls_key]:
                            self._slot_peak_counts[cls_key] = val
                    self._yolo_fps = (
                        0.8 * self._yolo_fps + 0.2 * inst_fps
                        if self._yolo_fps > 0
                        else inst_fps
                    )
            except Exception:
                logger.exception("Error inferensi frame YOLO; lanjut ke frame berikutnya.")
                time.sleep(0.1)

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
        """Hentikan seluruh thread dan release resource OpenCV."""
        self._running = False
        self._yolo_enabled = False
        r_thread = self._reader_thread
        y_thread = self._yolo_thread
        self._reader_thread = None
        self._yolo_thread = None
        self._release_cap_only()
        with self._lock:
            self._opened = False
            self._latest_frame = None
            self._annotated_frame = None
        for t in (r_thread, y_thread):
            if t is not None and t.is_alive():
                t.join(timeout=1.5)


_READER_LOCK = threading.Lock()
_SHARED_READER: LiveCameraReader | None = None
_SHARED_SOURCE: str = ""
_SHARED_CAMERA_ID: str = ""
_SHARED_REFCOUNT: int = 0
_BG_ANALYSIS_ACTIVE: bool = False


def get_live_analysis() -> dict[str, Any]:
    """Ambil snapshot akumulasi YOLO real-time untuk ditampilkan di dashboard."""
    with _READER_LOCK:
        reader = _SHARED_READER
        bg_active = _BG_ANALYSIS_ACTIVE
    if reader is None or not reader.is_opened():
        return {
            "running": False,
            "background_active": bg_active,
            "yolo_enabled": False,
            "tracking_active": False,
            "camera_id": Config.CAMERA_ID,
            "live_counts": _empty_counts(),
            "live_total": 0,
            "slot_counts": _empty_counts(),
            "slot_total": 0,
            "slot_density": "low",
            "slot_density_label": "Sepi",
            "slot_start": None,
            "slot_elapsed_sec": 0,
            "slot_interval_sec": Config.AGGREGATION_INTERVAL_SEC,
            "slot_progress_pct": 0,
            "slot_frames": 0,
            "avg_confidence": 0.0,
            "yolo_fps": 0.0,
            "stream_fps": 0.0,
            "saved_slots_count": 0,
            "last_saved_ts": None,
            "error": _YOLO_LOAD_ERROR,
        }
    snap = reader.get_analysis_snapshot()
    snap["background_active"] = bg_active
    return snap


def acquire_camera_reader(
    source: str,
    camera_id: str | None = None,
) -> tuple[LiveCameraReader | None, str | None]:
    """Dapatkan `LiveCameraReader` yang sudah terbuka SEBELUM HTTP streaming."""
    global _SHARED_READER, _SHARED_SOURCE, _SHARED_CAMERA_ID, _SHARED_REFCOUNT, _BG_ANALYSIS_ACTIVE
    clean_src = (source or "").strip()
    clean_cid = (camera_id or Config.CAMERA_ID).strip()
    if not clean_src:
        return None, "Sumber video kamera belum dikonfigurasi."

    with _READER_LOCK:
        if (
            _SHARED_READER is not None
            and _SHARED_SOURCE == clean_src
            and _SHARED_READER.is_opened()
        ):
            _SHARED_CAMERA_ID = clean_cid
            _SHARED_READER.camera_id = clean_cid
            _SHARED_REFCOUNT += 1
            return _SHARED_READER, None

        if _SHARED_READER is not None:
            try:
                _SHARED_READER.release()
            except Exception:
                pass
            _SHARED_READER = None
            _SHARED_SOURCE = ""
            _SHARED_CAMERA_ID = ""
            _SHARED_REFCOUNT = 0
            _BG_ANALYSIS_ACTIVE = False

        reader = LiveCameraReader(clean_src, camera_id=clean_cid)
        ok, err = reader.open()
        if not ok:
            reader.release()
            return None, err or "Sumber stream kamera gagal dibuka."

        _SHARED_READER = reader
        _SHARED_SOURCE = clean_src
        _SHARED_CAMERA_ID = clean_cid
        _SHARED_REFCOUNT = 1
        return reader, None


def start_background_analysis(
    source: str,
    camera_id: str | None = None,
) -> tuple[bool, str | None]:
    """Jalankan tracking YOLO background tanpa harus membuka tab /video_feed."""
    global _BG_ANALYSIS_ACTIVE
    reader, err = acquire_camera_reader(source, camera_id=camera_id)
    if reader is None:
        return False, err or "Stream kamera gagal dibuka."
    started = reader.ensure_yolo_worker()
    if not started:
        release_camera_reader(reader)
        return False, _YOLO_LOAD_ERROR or "Model YOLO tidak tersedia di server."
    with _READER_LOCK:
        _BG_ANALYSIS_ACTIVE = True
    return True, None


def stop_background_analysis(*, flush_partial: bool = True) -> dict[str, Any] | None:
    """Hentikan background analyzer & opsional simpan slot parsial ke SQLite."""
    global _SHARED_READER, _SHARED_SOURCE, _SHARED_CAMERA_ID, _SHARED_REFCOUNT, _BG_ANALYSIS_ACTIVE
    saved = None
    with _READER_LOCK:
        reader = _SHARED_READER
        _BG_ANALYSIS_ACTIVE = False
    if reader is not None and flush_partial:
        snap = reader.get_analysis_snapshot()
        if snap["slot_frames"] > 0 and snap["slot_elapsed_sec"] >= 30:
            saved = reader.flush_slot(partial=True, reason="berhenti analisis")
    with _READER_LOCK:
        if _SHARED_READER is not None and _SHARED_REFCOUNT <= 1:
            try:
                _SHARED_READER.release()
            except Exception:
                pass
            _SHARED_READER = None
            _SHARED_SOURCE = ""
            _SHARED_CAMERA_ID = ""
            _SHARED_REFCOUNT = 0
        elif _SHARED_REFCOUNT > 1:
            _SHARED_REFCOUNT -= 1
    return saved


def flush_active_slot() -> dict[str, Any] | None:
    """Simpan slot YOLO aktif sekarang (berguna untuk demo real-time)."""
    with _READER_LOCK:
        reader = _SHARED_READER
    if reader is None or not reader.is_opened():
        return None
    return reader.flush_slot(partial=True, reason="simpan manual")


def release_camera_reader(reader: LiveCameraReader) -> None:
    """Kurangi refcount dan release `LiveCameraReader` bila tidak ada viewer tersisa."""
    global _SHARED_READER, _SHARED_SOURCE, _SHARED_CAMERA_ID, _SHARED_REFCOUNT, _BG_ANALYSIS_ACTIVE
    with _READER_LOCK:
        if _SHARED_READER is not reader:
            try:
                reader.release()
            except Exception:
                pass
            return
        _SHARED_REFCOUNT = max(0, _SHARED_REFCOUNT - 1)
        if _SHARED_REFCOUNT == 0 and not _BG_ANALYSIS_ACTIVE:
            try:
                reader.release()
            except Exception:
                pass
            _SHARED_READER = None
            _SHARED_SOURCE = ""
            _SHARED_CAMERA_ID = ""


def generate_mjpeg_from_reader(
    reader: LiveCameraReader, overlay: bool = True
) -> Generator[bytes, None, None]:
    """Generator MJPEG ringan dari `LiveCameraReader` (YOLO berjalan terpisah)."""
    import cv2  # type: ignore

    use_yolo = reader.ensure_yolo_worker() if overlay else False
    max_width = Config.MJPEG_MAX_WIDTH
    jpeg_quality = max(40, min(95, Config.MJPEG_JPEG_QUALITY))
    target_fps = max(5, min(25, Config.MJPEG_TARGET_FPS))
    min_interval = 1.0 / float(target_fps)
    encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality]

    try:
        last_sent_id = -1
        while reader.is_opened():
            loop_start = time.perf_counter()
            frame, frame_id = reader.get_latest_frame_with_id(prefer_annotated=use_yolo)
            if frame is None or frame_id == last_sent_id:
                time.sleep(0.025)
                continue
            last_sent_id = frame_id

            if not use_yolo:
                frame = _resize_for_mjpeg(frame, cv2, max_width)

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
