"""Adapter prediksi lalu lintas — Baseline sementara & titik integrasi model ML.

Cara mengintegrasikan model ML dari teman (mis. RandomForest / XGBoost / LSTM / Prophet):
1. Simpan artefak model di folder yang disepakati, misalnya `models/traffic_model.pkl`
   atau `models/traffic_lstm.pt`.
2. Di dalam fungsi `_load_ml_model()`, muat model tersebut sekali (lazy-load / cache)
   menggunakan `joblib.load`, `pickle.load`, atau framework terkait.
3. Di dalam `predict_traffic()`, siapkan fitur input dari `recent_records`
   (lag volume 1-24 jam, jam, hari dalam minggu, status akhir pekan, dll.),
   lalu panggil `model.predict(...)` untuk menggantikan perhitungan baseline.
4. Pastikan format output dictionary tetap sama agar frontend & grafik tidak perlu diubah.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from config import classify_density
from database import HARI_ID, _hourly_base_volume, get_recent_records

# =========================================================================
# TITIK INTEGRASI MODEL ML:
# Ubah menjadi True dan lengkapi _load_ml_model() saat file model sudah siap.
# =========================================================================
USE_TRAINED_MODEL = False
MODEL_PATH = "../models/traffic_model.pkl"
_CACHED_MODEL: Any = None


def _load_ml_model() -> Any:
    """Placeholder lazy-loader untuk model ML yang telah ditraining.

    Contoh implementasi nanti:
        import joblib
        global _CACHED_MODEL
        if _CACHED_MODEL is None:
            _CACHED_MODEL = joblib.load(MODEL_PATH)
        return _CACHED_MODEL
    """
    return _CACHED_MODEL


def predict_traffic(hours: int = 1) -> dict[str, Any]:
    """Hasilkan prediksi lalu lintas per jam untuk horizon +1, +3, atau +6 jam.

    Baseline sementara menggunakan kombinasi rata-rata historis jam yang sama
    dengan penyesuaian tren momentum 3 jam terakhir relatif terhadap pola dasar.
    """
    horizon = hours if hours in {1, 3, 6} else 1
    recent = get_recent_records(limit=168)

    if recent:
        last_record = recent[-1]
        base_dt = datetime.strptime(last_record["timestamp"], "%Y-%m-%d %H:%M:%S")
        current_total = int(last_record["total"])
    else:
        base_dt = datetime.now().replace(minute=0, second=0, microsecond=0)
        last_record = None
        current_total = 0

    # Hitung rasio momentum jangka pendek (3 jam terakhir vs pola dasar normal)
    ratios: list[float] = []
    for rec in recent[-3:]:
        dt = datetime.strptime(rec["timestamp"], "%Y-%m-%d %H:%M:%S")
        expected, _ = _hourly_base_volume(dt.hour, dt.weekday())
        if expected > 0:
            ratios.append(rec["total"] / expected)
    momentum = sum(ratios) / len(ratios) if ratios else 1.0
    # Batasi momentum agar prediksi tetap realistis
    momentum = max(0.75, min(1.30, momentum))

    # Hitung proporsi kendaraan dari 24 jam terakhir
    tail_24 = recent[-24:] if recent else []
    sum_total_24 = sum(r["total"] for r in tail_24)
    if sum_total_24 > 0:
        motor_share = sum(r["motor"] for r in tail_24) / sum_total_24
        mobil_share = sum(r["mobil"] for r in tail_24) / sum_total_24
        besar_share = sum(r["kendaraan_besar"] for r in tail_24) / sum_total_24
    else:
        motor_share, mobil_share, besar_share = 0.61, 0.32, 0.07

    # Kelompokkan rata-rata historis per jam (dari SQLite jika tersedia)
    hourly_buckets: dict[int, list[int]] = {}
    for rec in recent:
        dt = datetime.strptime(rec["timestamp"], "%Y-%m-%d %H:%M:%S")
        hourly_buckets.setdefault(dt.hour, []).append(rec["total"])

    # Jika model ML asli sudah diaktifkan, gunakan cabangnya di sini:
    if USE_TRAINED_MODEL:
        model = _load_ml_model()
        if model is not None:
            # TODO: bangun fitur input & panggil model.predict() di sini
            pass

    predictions: list[dict[str, Any]] = []
    for step in range(1, horizon + 1):
        target_dt = base_dt + timedelta(hours=step)
        profile_base, _ = _hourly_base_volume(target_dt.hour, target_dt.weekday())

        hist_vals = hourly_buckets.get(target_dt.hour, [])
        if hist_vals:
            hist_mean = sum(hist_vals) / len(hist_vals)
            blended_base = 0.55 * profile_base + 0.45 * hist_mean
        else:
            blended_base = profile_base

        # Pengaruh momentum meluruh seiring bertambahnya horizon waktu
        decay = 0.72 ** step
        adjusted_factor = 1.0 + (momentum - 1.0) * decay
        pred_total = max(40, int(round(blended_base * adjusted_factor)))

        # Sedikit penyesuaian proporsi kendaraan besar pada dini hari
        b_share = besar_share * (1.45 if 0 <= target_dt.hour <= 5 else 1.0)
        m_share = motor_share * (0.94 if 0 <= target_dt.hour <= 5 else 1.0)
        c_share = max(0.20, 1.0 - m_share - b_share)

        motor = int(round(pred_total * m_share))
        besar = max(2, int(round(pred_total * b_share)))
        mobil = max(10, pred_total - motor - besar)
        pred_total = motor + mobil + besar

        # Estimasi confidence menurun bertahap untuk horizon yang lebih jauh
        confidence = max(68, min(94, int(round(93 - step * 3.8))))

        predictions.append(
            {
                "step_hours": step,
                "timestamp": target_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "date": target_dt.strftime("%Y-%m-%d"),
                "time": target_dt.strftime("%H:%M"),
                "day_name": HARI_ID[target_dt.weekday()],
                "label_short": target_dt.strftime("%H:%M"),
                "label_full": f"{target_dt.strftime('%d/%m')} {target_dt.strftime('%H:%M')}",
                "motor": motor,
                "mobil": mobil,
                "kendaraan_besar": besar,
                "total": pred_total,
                "status": classify_density(pred_total),
                "confidence": confidence,
            }
        )

    target = predictions[-1]
    if current_total > 0:
        delta_vs_current = round(
            ((target["total"] - current_total) / current_total) * 100, 1
        )
    else:
        delta_vs_current = 0.0

    return {
        "horizon_hours": horizon,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_timestamp": base_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "current_total": current_total,
        "model_info": {
            "name": "ML Model" if USE_TRAINED_MODEL else "Baseline Heuristik + Tren",
            "mode": "ml" if USE_TRAINED_MODEL else "baseline",
            "note": (
                "Menggunakan model terlatih."
                if USE_TRAINED_MODEL
                else "Adapter baseline sementara — siap diganti model ML di web/services/model_service.py."
            ),
        },
        "target": {
            **target,
            "delta_persen": delta_vs_current,
        },
        "predictions": predictions,
    }
