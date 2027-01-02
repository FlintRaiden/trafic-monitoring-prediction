"""Adapter prediksi lalu lintas XGBoost (`xgb_lalin.joblib`) untuk horizon 0/15/30/60 menit.

Struktur bundle `xgb_lalin.joblib`:
    - `models`: `{0: XGBClassifier, 15: XGBClassifier, 30: XGBClassifier, 60: XGBClassifier}`
    - `kolom` : 13 fitur dengan urutan eksak
    - `kelas` : urutan label kelas (digunakan langsung dari bundle)

Catatan:
- `Total = CarCount + BikeCount + BusCount + TruckCount` (`Ambulance` terpisah, tidak masuk XGBoost).
- `*_lag1` diambil dari baris 15 menit sebelumnya (`t - 15m`), bukan baris terbaru.
- Selalu mengembalikan `current_prediction` (horizon 0 / saat ini) agar dashboard dapat
  menampilkan klasifikasi kondisi **saat ini** sekaligus **beberapa menit ke depan**.
- Fallback jujur ke `"Baseline"` hanya jika file tidak ada, gagal dimuat, atau riwayat < 2 baris.
"""

from __future__ import annotations

import logging
import math
import threading
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import (
    REPO_ROOT,
    Config,
    classify_density,
    get_status_label,
    get_xgb_training_metrics,
)
from database import DAY_EN, HARI_ID, _interval_15m_base_volume, get_recent_records

logger = logging.getLogger(__name__)

VALID_HORIZONS = (0, 15, 30, 60)

USE_TRAINED_MODEL: bool = Config.USE_TRAINED_MODEL
MODEL_PATH: str = Config.XGB_MODEL_PATH
_CACHED_MODEL: dict[str, Any] | None = None
_MODEL_LOAD_ERROR: str | None = None
_MODEL_LOCK = threading.Lock()


def _resolve_model_path(path_str: str | None = None) -> Path:
    p = Path(path_str or MODEL_PATH)
    if not p.is_absolute():
        return (REPO_ROOT / p).resolve()
    return p


def _load_xgb_bundle() -> tuple[dict[str, Any] | None, str | None]:
    """Lazy-load & cache thread-safe `xgb_lalin.joblib` menggunakan joblib."""
    global _CACHED_MODEL, _MODEL_LOAD_ERROR
    with _MODEL_LOCK:
        if _CACHED_MODEL is not None:
            return _CACHED_MODEL, None

        model_path = _resolve_model_path()
        if not model_path.is_file():
            _MODEL_LOAD_ERROR = f"File model XGBoost tidak ditemukan ({model_path.name})."
            return None, _MODEL_LOAD_ERROR

        try:
            import joblib  # type: ignore

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                bundle = joblib.load(str(model_path))

            if (
                not isinstance(bundle, dict)
                or "models" not in bundle
                or "kolom" not in bundle
                or "kelas" not in bundle
            ):
                _MODEL_LOAD_ERROR = "Struktur bundle xgb_lalin.joblib tidak valid."
                return None, _MODEL_LOAD_ERROR

            _CACHED_MODEL = bundle
            _MODEL_LOAD_ERROR = None
            return _CACHED_MODEL, None
        except ImportError:
            _MODEL_LOAD_ERROR = "Paket joblib/xgboost belum terpasang."
            return None, _MODEL_LOAD_ERROR
        except Exception:
            logger.exception("Gagal memuat model XGBoost dari %s", model_path)
            _MODEL_LOAD_ERROR = "Model XGBoost gagal dimuat."
            return None, _MODEL_LOAD_ERROR


def get_xgb_status() -> dict[str, Any]:
    """Status ketersediaan & metadata model XGBoost untuk /api/health & Info Sistem."""
    model_path = _resolve_model_path()
    bundle = None
    load_err = None
    if USE_TRAINED_MODEL:
        bundle, load_err = _load_xgb_bundle()

    loaded = bundle is not None
    return {
        "model_path": "xgb_lalin.joblib",
        "model_file_exists": model_path.is_file(),
        "use_trained_model": USE_TRAINED_MODEL,
        "loaded": loaded,
        "model_source": "XGBoost" if loaded else "Baseline",
        "horizons": sorted(int(k) for k in bundle["models"].keys()) if loaded else list(VALID_HORIZONS),
        "classes": [str(c) for c in bundle["kelas"]] if loaded else [],
        "feature_count": len(bundle["kolom"]) if loaded else 13,
        "training_metrics": get_xgb_training_metrics(),
        "error": load_err,
    }


def _row_vehicle_counts(row: dict[str, Any]) -> tuple[int, int, int, int, int]:
    """Ambil (CarCount, BikeCount, BusCount, TruckCount, Total tanpa Ambulance)."""
    car = int(row.get("mobil", 0))
    bike = int(row.get("motor", 0))
    bus = int(row.get("bus", 0))
    truck = int(row.get("truk", 0))
    total = car + bike + bus + truck
    return car, bike, bus, truck, total


def build_xgb_features(
    recent_records: list[dict[str, Any]],
    target_dt: datetime,
    horizon_min: int = 15,
) -> dict[str, Any]:
    """Bangun 13 fitur eksak sesuai `xgboost.ipynb` / `xgb_lalin.joblib`."""
    latest = recent_records[-1] if recent_records else {}
    prev = recent_records[-2] if len(recent_records) >= 2 else latest

    car, bike, bus, truck, total = _row_vehicle_counts(latest)
    car_l1, bike_l1, bus_l1, truck_l1, total_l1 = _row_vehicle_counts(prev)

    jam = target_dt.hour + target_dt.minute / 60.0
    jam_sin = math.sin(2.0 * math.pi * jam / 24.0)
    jam_cos = math.cos(2.0 * math.pi * jam / 24.0)
    hari = int(target_dt.weekday())

    return {
        "CarCount": car,
        "BikeCount": bike,
        "BusCount": bus,
        "TruckCount": truck,
        "Total": total,
        "jam_sin": jam_sin,
        "jam_cos": jam_cos,
        "hari": hari,
        "CarCount_lag1": car_l1,
        "BikeCount_lag1": bike_l1,
        "BusCount_lag1": bus_l1,
        "TruckCount_lag1": truck_l1,
        "Total_lag1": total_l1,
        "Day of the week": DAY_EN[hari],
        "horizon_min": int(horizon_min),
    }


def _run_xgb_classification(
    bundle: dict[str, Any],
    recent_records: list[dict[str, Any]],
    base_dt: datetime,
    step_minutes: list[int],
) -> list[dict[str, Any]]:
    """Jalankan `model.predict(df)` & `model.predict_proba(df)` per horizon."""
    import pandas as pd  # type: ignore

    models: dict[int, Any] = bundle["models"]
    kolom: list[str] = list(bundle["kolom"])
    kelas: list[str] = [str(c) for c in bundle["kelas"]]

    results: list[dict[str, Any]] = []
    for step in step_minutes:
        model = models.get(step)
        if model is None:
            raise KeyError(f"Horizon {step} tidak ada di xgb_lalin.joblib")

        target_dt = base_dt + timedelta(minutes=step)
        feat = build_xgb_features(recent_records, base_dt, step)
        df = pd.DataFrame([[feat[col] for col in kolom]], columns=kolom)

        pred_idx = int(model.predict(df)[0])
        pred_label = kelas[pred_idx]

        probs_raw = model.predict_proba(df)[0]
        probabilities = {
            kelas[i]: round(float(probs_raw[i]), 4) for i in range(len(kelas))
        }
        confidence_pct = int(round(max(probabilities.values()) * 100))

        results.append(
            {
                "step_minutes": step,
                "target_dt": target_dt,
                "kepadatan": pred_label,
                "confidence": confidence_pct,
                "probabilities": probabilities,
            }
        )
    return results


def _build_step_item(
    step: int,
    base_dt: datetime,
    recent: list[dict[str, Any]],
    avg_4: float,
    momentum: float,
    motor_share: float,
    bus_share: float,
    truk_share: float,
    xgb_result: dict[str, Any] | None,
) -> dict[str, Any]:
    target_dt = base_dt + timedelta(minutes=step)

    if step == 0 and recent:
        car, bike, bus, truck, pred_total = _row_vehicle_counts(recent[-1])
    else:
        profile_base, _ = _interval_15m_base_volume(target_dt)
        anchor = 0.60 * avg_4 + 0.40 * profile_base if recent else profile_base
        decay = 0.78 ** (step / 15.0)
        cycle_shift = 1.0 + 0.05 * math.sin((step / 60.0) * math.pi)
        est_total = max(
            10, int(round(anchor * (1.0 + (momentum - 1.0) * decay) * cycle_shift))
        )
        bike = max(2, int(round(est_total * motor_share)))
        bus = max(1, int(round(est_total * bus_share)))
        truck = max(1, int(round(est_total * truk_share)))
        car = max(2, est_total - bike - bus - truck)
        pred_total = bike + car + bus + truck

    if xgb_result is not None:
        kepadatan = xgb_result["kepadatan"]
        confidence = xgb_result["confidence"]
        probabilities = xgb_result["probabilities"]
    else:
        kepadatan = classify_density(pred_total)
        confidence = max(70, min(93, int(round(92 - step * 0.3))))
        probabilities = None

    return {
        "step_minutes": step,
        "timestamp": target_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "date": target_dt.strftime("%Y-%m-%d"),
        "time": target_dt.strftime("%H:%M"),
        "day_name": HARI_ID[target_dt.weekday()],
        "label_short": target_dt.strftime("%H:%M"),
        "label_full": f"{target_dt.strftime('%d/%m')} {target_dt.strftime('%H:%M')}",
        "motor": bike,
        "mobil": car,
        "bus": bus,
        "truk": truck,
        "ambulance": 0,
        "total": pred_total,
        "kepadatan": kepadatan,
        "status": kepadatan,
        "status_label": get_status_label(kepadatan),
        "confidence": confidence,
        "probabilities": probabilities,
    }


def predict_traffic(
    horizon: int = 15,
    camera_id: str | None = None,
) -> dict[str, Any]:
    """Prediksi lalu lintas untuk horizon `0`, `15`, `30`, atau `60` menit.

    Selalu menyertakan `current_prediction` (horizon 0 / saat ini) agar UI
    bisa menampilkan kondisi saat ini + proyeksi ke depan secara bersamaan.
    """
    horizon_min = horizon if horizon in VALID_HORIZONS else 15
    if horizon_min == 0:
        step_minutes = [0]
    else:
        step_minutes = [h for h in (15, 30, 60) if h <= horizon_min]

    all_steps = [0] + [s for s in step_minutes if s != 0]

    recent = get_recent_records(limit=96, camera_id=camera_id)
    now_dt = datetime.now().replace(second=0, microsecond=0)
    if recent:
        last_record = recent[-1]
        db_dt = datetime.strptime(last_record["timestamp"], "%Y-%m-%d %H:%M:%S")
        is_dummy = last_record.get("source") in {"simulasi", "seed_dummy", "empty"}
        base_dt = now_dt if is_dummy else db_dt
        _, _, _, _, current_total = _row_vehicle_counts(last_record)
        last_source = last_record.get("source", "simulasi")
    else:
        base_dt = now_dt
        current_total = 0
        last_source = "empty"

    tail_16 = recent[-16:] if recent else []
    sum_total = sum(_row_vehicle_counts(r)[4] for r in tail_16)
    if sum_total > 0:
        motor_share = sum(r["motor"] for r in tail_16) / sum_total
        bus_share = sum(r["bus"] for r in tail_16) / sum_total
        truk_share = sum(r["truk"] for r in tail_16) / sum_total
    else:
        motor_share, bus_share, truk_share = 0.29, 0.09, 0.11

    tail_4 = [_row_vehicle_counts(r)[4] for r in recent[-4:]] if recent else []
    tail_12 = [_row_vehicle_counts(r)[4] for r in recent[-12:]] if recent else []
    avg_4 = (sum(tail_4) / len(tail_4)) if tail_4 else current_total
    avg_12 = (sum(tail_12) / len(tail_12)) if tail_12 else max(1, current_total)
    momentum = max(0.76, min(1.28, avg_4 / avg_12 if avg_12 > 0 else 1.0))

    used_trained_model = False
    fallback_reason: str | None = None
    xgb_map: dict[int, dict[str, Any]] = {}
    bundle_classes: list[str] = []
    bundle_cols: list[str] = []

    if not USE_TRAINED_MODEL:
        fallback_reason = "Mode baseline aktif (USE_TRAINED_MODEL=False)."
    elif len(recent) < 2:
        fallback_reason = "Riwayat data < 2 slot 15 menit (lag1 belum tersedia)."
    else:
        bundle, load_err = _load_xgb_bundle()
        if bundle is None:
            fallback_reason = load_err or "Model XGBoost tidak tersedia."
        else:
            bundle_classes = [str(c) for c in bundle["kelas"]]
            bundle_cols = [str(c) for c in bundle["kolom"]]
            try:
                raw_results = _run_xgb_classification(
                    bundle, recent, base_dt, all_steps
                )
                xgb_map = {r["step_minutes"]: r for r in raw_results}
                used_trained_model = len(xgb_map) == len(all_steps)
            except Exception:
                logger.exception("Inferensi XGBoost gagal; fallback ke baseline.")
                fallback_reason = "Inferensi XGBoost gagal dijalankan."
                used_trained_model = False
                xgb_map = {}

    current_prediction = _build_step_item(
        0,
        base_dt,
        recent,
        avg_4,
        momentum,
        motor_share,
        bus_share,
        truk_share,
        xgb_map.get(0) if used_trained_model else None,
    )

    predictions: list[dict[str, Any]] = []
    for step in step_minutes:
        if step == 0:
            predictions.append(current_prediction)
        else:
            predictions.append(
                _build_step_item(
                    step,
                    base_dt,
                    recent,
                    avg_4,
                    momentum,
                    motor_share,
                    bus_share,
                    truk_share,
                    xgb_map.get(step) if used_trained_model else None,
                )
            )

    target = predictions[-1]
    if current_total > 0:
        delta_persen = round(
            ((target["total"] - current_total) / current_total) * 100, 1
        )
    else:
        delta_persen = 0.0

    model_status = "xgboost" if used_trained_model else "baseline"
    model_source = "XGBoost" if used_trained_model else "Baseline"
    sample_features = build_xgb_features(recent, base_dt, horizon_min)

    return {
        "camera_id": camera_id or Config.CAMERA_ID,
        "data_source": last_source,
        "horizon_minutes": horizon_min,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_timestamp": base_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "current_total": current_total,
        "model_status": model_status,
        "model_source": model_source,
        "model_info": {
            "name": model_source,
            "mode": model_status,
            "model_source": model_source,
            "fallback_reason": None if used_trained_model else fallback_reason,
            "classes": bundle_classes,
            "feature_columns": bundle_cols or list(sample_features.keys()),
            "training_metrics": get_xgb_training_metrics(),
            "dataset_schema": "Traffic.csv (15m, lag1)",
        },
        "current_prediction": current_prediction,
        "target": {
            **target,
            "delta_persen": delta_persen,
        },
        "predictions": predictions,
    }
