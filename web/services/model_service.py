"""Adapter prediksi jangka pendek interval 15 menit (+15, +30, +45 menit) — XGBoost.

Kompatibel dengan struktur fitur `Traffic.csv` / `TrafficTwoMonth.csv`:
    Time, Date, Day of the week, CarCount, BikeCount, BusCount, TruckCount, Total
    -> target `Traffic Situation` (`low` | `normal` | `heavy` | `high`)

Aturan kejujuran label:
- Karena file model XGBoost belum tersedia di repo, `USE_TRAINED_MODEL = False`
  dan output tetap berlabel `"baseline"`.
- Bahkan jika `USE_TRAINED_MODEL = True`, status HANYA berubah menjadi `"xgboost"`
  bila file model benar-benar berhasil dimuat & menghasilkan prediksi.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import REPO_ROOT, Config, classify_density, get_status_label
from database import DAY_EN, HARI_ID, _interval_15m_base_volume, get_recent_records

logger = logging.getLogger(__name__)

USE_TRAINED_MODEL: bool = Config.USE_TRAINED_MODEL
MODEL_PATH: str = Config.XGB_MODEL_PATH
_CACHED_MODEL: Any = None


def _resolve_model_path(path_str: str | None = None) -> Path:
    p = Path(path_str or MODEL_PATH)
    if not p.is_absolute():
        return (REPO_ROOT / p).resolve()
    return p


def _load_xgb_model() -> tuple[Any | None, str | None]:
    """Lazy-load model XGBoost (`.json` / `.pkl` / `.joblib`)."""
    global _CACHED_MODEL
    if _CACHED_MODEL is not None:
        return _CACHED_MODEL, None

    model_path = _resolve_model_path()
    if not model_path.is_file():
        return None, "File model XGBoost belum tersedia."

    suffix = model_path.suffix.lower()
    try:
        if suffix == ".json":
            import xgboost as xgb  # type: ignore

            booster = xgb.XGBRegressor()
            booster.load_model(str(model_path))
            _CACHED_MODEL = booster
            return _CACHED_MODEL, None
        if suffix in {".pkl", ".joblib"}:
            import joblib  # type: ignore

            _CACHED_MODEL = joblib.load(str(model_path))
            return _CACHED_MODEL, None
        return None, f"Format model '{suffix}' belum didukung."
    except ImportError:
        return None, "Paket xgboost/joblib belum terpasang."
    except Exception:
        logger.exception("Gagal memuat model XGBoost dari %s", model_path)
        return None, "Model XGBoost gagal dimuat."


def build_xgb_features(
    recent_records: list[dict[str, Any]],
    target_dt: datetime,
    horizon_min: int,
) -> dict[str, Any]:
    """Bangun fitur kompatibel `Traffic.csv` / `TrafficTwoMonth.csv` + lag 15-menit."""
    latest = recent_records[-1] if recent_records else {}
    totals = [float(r["total"]) for r in recent_records]
    last_val = totals[-1] if totals else 0.0

    def lag(k: int) -> float:
        return totals[-k] if len(totals) >= k else last_val

    window_4 = totals[-4:] if totals else [0.0]   # 1 jam (4 × 15m)
    window_12 = totals[-12:] if totals else [0.0] # 3 jam (12 × 15m)
    mean_4 = sum(window_4) / len(window_4)
    mean_12 = sum(window_12) / len(window_12)

    return {
        # Kolom inti Traffic.csv / TrafficTwoMonth.csv
        "Time": target_dt.strftime("%I:%M:%S %p"),
        "Date": int(target_dt.day),
        "Day of the week": DAY_EN[target_dt.weekday()],
        "CarCount": int(latest.get("mobil", 0)),
        "BikeCount": int(latest.get("motor", 0)),
        "BusCount": int(latest.get("bus", 0)),
        "TruckCount": int(latest.get("truk", 0)),
        "Total": int(latest.get("total", 0)),
        # Fitur deret waktu tambahan untuk prediksi multi-horizon
        "hour": int(target_dt.hour),
        "minute": int(target_dt.minute),
        "weekday": int(target_dt.weekday()),
        "is_weekend": 1 if target_dt.weekday() >= 5 else 0,
        "lag_1": lag(1),
        "lag_2": lag(2),
        "lag_3": lag(3),
        "lag_4": lag(4),
        "rolling_mean_4": round(mean_4, 2),
        "rolling_mean_12": round(mean_12, 2),
        "horizon_min": int(horizon_min),
    }


def _run_xgb_inference(
    model: Any,
    recent_records: list[dict[str, Any]],
    base_dt: datetime,
    step_minutes: list[int],
) -> list[int]:
    """Jalankan inferensi numeric features ke model XGBoost."""
    numeric_cols = [
        "Date",
        "CarCount",
        "BikeCount",
        "BusCount",
        "TruckCount",
        "Total",
        "hour",
        "minute",
        "weekday",
        "is_weekend",
        "lag_1",
        "lag_2",
        "lag_3",
        "lag_4",
        "rolling_mean_4",
        "rolling_mean_12",
        "horizon_min",
    ]
    rows = []
    for step in step_minutes:
        target_dt = base_dt + timedelta(minutes=step)
        feat = build_xgb_features(recent_records, target_dt, step)
        rows.append([float(feat[c]) for c in numeric_cols])

    preds = model.predict(rows)
    return [max(1, int(round(float(v)))) for v in preds]


def predict_traffic(horizon: int = 15) -> dict[str, Any]:
    """Prediksi lalu lintas jangka pendek +15, +30, atau +45 menit."""
    valid_horizons = {15, 30, 45}
    horizon_min = horizon if horizon in valid_horizons else 15
    step_minutes = list(range(15, horizon_min + 1, 15))

    recent = get_recent_records(limit=96)
    now_dt = datetime.now().replace(second=0, microsecond=0)
    if recent:
        last_record = recent[-1]
        db_dt = datetime.strptime(last_record["timestamp"], "%Y-%m-%d %H:%M:%S")
        is_dummy = last_record.get("source") in {"simulasi", "seed_dummy", "empty"}
        base_dt = now_dt if is_dummy else db_dt
        current_total = int(last_record["total"])
    else:
        base_dt = now_dt
        current_total = 0

    tail_16 = recent[-16:] if recent else []
    sum_total = sum(r["total"] for r in tail_16)
    if sum_total > 0:
        motor_share = sum(r["motor"] for r in tail_16) / sum_total
        bus_share = sum(r["bus"] for r in tail_16) / sum_total
        truk_share = sum(r["truk"] for r in tail_16) / sum_total
    else:
        motor_share, bus_share, truk_share = 0.29, 0.09, 0.11

    tail_4 = [r["total"] for r in recent[-4:]] if recent else []
    tail_12 = [r["total"] for r in recent[-12:]] if recent else []
    avg_4 = (sum(tail_4) / len(tail_4)) if tail_4 else current_total
    avg_12 = (sum(tail_12) / len(tail_12)) if tail_12 else max(1, current_total)
    momentum = max(0.76, min(1.28, avg_4 / avg_12 if avg_12 > 0 else 1.0))

    used_trained_model = False
    fallback_reason: str | None = None
    xgb_totals: list[int] | None = None

    if USE_TRAINED_MODEL:
        model, load_err = _load_xgb_model()
        if model is None:
            fallback_reason = load_err or "Model XGBoost tidak tersedia."
        else:
            try:
                xgb_totals = _run_xgb_inference(model, recent, base_dt, step_minutes)
                used_trained_model = len(xgb_totals) == len(step_minutes)
            except Exception:
                logger.exception("Inferensi XGBoost gagal; fallback ke baseline.")
                fallback_reason = "Inferensi XGBoost gagal dijalankan."
                used_trained_model = False
                xgb_totals = None
    else:
        fallback_reason = "File model XGBoost belum tersedia di repo."

    predictions: list[dict[str, Any]] = []
    for idx, step in enumerate(step_minutes):
        target_dt = base_dt + timedelta(minutes=step)

        if used_trained_model and xgb_totals is not None:
            pred_total = xgb_totals[idx]
        else:
            profile_base, _ = _interval_15m_base_volume(target_dt)
            anchor = 0.60 * avg_4 + 0.40 * profile_base if tail_4 else profile_base
            decay = 0.78 ** (step / 15.0)
            cycle_shift = 1.0 + 0.05 * math.sin((step / 45.0) * math.pi)
            pred_total = max(
                10, int(round(anchor * (1.0 + (momentum - 1.0) * decay) * cycle_shift))
            )

        motor = max(2, int(round(pred_total * motor_share)))
        bus = max(1, int(round(pred_total * bus_share)))
        truk = max(1, int(round(pred_total * truk_share)))
        mobil = max(2, pred_total - motor - bus - truk)
        pred_total = motor + mobil + bus + truk

        confidence = max(72, min(93, int(round(92 - step * 0.35))))
        kepadatan = classify_density(pred_total)

        predictions.append(
            {
                "step_minutes": step,
                "timestamp": target_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "date": target_dt.strftime("%Y-%m-%d"),
                "time": target_dt.strftime("%H:%M"),
                "day_name": HARI_ID[target_dt.weekday()],
                "label_short": target_dt.strftime("%H:%M"),
                "label_full": f"{target_dt.strftime('%d/%m')} {target_dt.strftime('%H:%M')}",
                "motor": motor,
                "mobil": mobil,
                "bus": bus,
                "truk": truk,
                "ambulance": 0,
                "total": pred_total,
                "kepadatan": kepadatan,
                "status": kepadatan,
                "status_label": get_status_label(kepadatan),
                "confidence": confidence,
            }
        )

    target = predictions[-1]
    if current_total > 0:
        delta_persen = round(
            ((target["total"] - current_total) / current_total) * 100, 1
        )
    else:
        delta_persen = 0.0

    model_status = "xgboost" if used_trained_model else "baseline"
    model_name = "XGBoost Regressor" if used_trained_model else "Baseline"
    sample_features = build_xgb_features(
        recent, base_dt + timedelta(minutes=horizon_min), horizon_min
    )

    return {
        "horizon_minutes": horizon_min,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_timestamp": base_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "current_total": current_total,
        "model_status": model_status,
        "model_info": {
            "name": model_name,
            "mode": model_status,
            "fallback_reason": None if used_trained_model else fallback_reason,
            "feature_columns": list(sample_features.keys()),
            "dataset_schema": "Traffic.csv / TrafficTwoMonth.csv (15m)",
        },
        "target": {
            **target,
            "delta_persen": delta_persen,
        },
        "predictions": predictions,
    }
