"""Layer akses database SQLite interval 15 menit (selaras Traffic.csv, 4 status & 5 kelas)."""

from __future__ import annotations

import math
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import Config, classify_density, get_status_label, normalize_status_key

ALLOWED_STATUSES = {"low", "normal", "heavy", "high"}
ALLOWED_SOURCES = {"yolo", "simulasi"}
HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
DAY_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

REQUIRED_COLUMNS = {
    "id",
    "timestamp",
    "motor",
    "mobil",
    "bus",
    "truk",
    "ambulance",
    "total",
    "kepadatan",
    "fps",
    "avg_confidence",
    "source",
    "note",
}


def _escape_like(term: str) -> str:
    """Escape karakter wildcard SQL LIKE (\\, %, _) agar pencarian aman & akurat."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Buat koneksi SQLite dengan row_factory dict-like."""
    path = db_path or Config.SQLITE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db(db_path: Path | None = None) -> None:
    """Buat/migrasi tabel traffic_logs 4-status & 5-kelas interval 15 menit."""
    conn = get_connection(db_path)
    try:
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(traffic_logs);").fetchall()
        }
        # Cek apakah CHECK constraint lama masih menolak status 'low'/'normal'/'heavy'/'high'
        needs_rebuild = False
        if existing_cols and not REQUIRED_COLUMNS.issubset(existing_cols):
            needs_rebuild = True
        elif existing_cols:
            sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='traffic_logs';"
            ).fetchone()
            ddl = (sql_row["sql"] or "") if sql_row else ""
            if "'low'" not in ddl or "'heavy'" not in ddl:
                needs_rebuild = True

        if needs_rebuild:
            conn.execute("DROP TABLE IF EXISTS traffic_logs;")
            conn.commit()

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS traffic_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL UNIQUE,
                motor INTEGER NOT NULL CHECK (motor >= 0),
                mobil INTEGER NOT NULL CHECK (mobil >= 0),
                bus INTEGER NOT NULL CHECK (bus >= 0),
                truk INTEGER NOT NULL CHECK (truk >= 0),
                ambulance INTEGER NOT NULL DEFAULT 0 CHECK (ambulance >= 0),
                total INTEGER NOT NULL CHECK (total >= 0),
                kepadatan TEXT NOT NULL CHECK (kepadatan IN ('low', 'normal', 'heavy', 'high')),
                fps REAL NOT NULL DEFAULT 0.0,
                avg_confidence REAL NOT NULL DEFAULT 0.0,
                source TEXT NOT NULL DEFAULT 'simulasi',
                note TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_timestamp ON traffic_logs(timestamp);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_kepadatan ON traffic_logs(kepadatan);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_source ON traffic_logs(source);"
        )
        conn.commit()

        count = conn.execute("SELECT COUNT(*) FROM traffic_logs;").fetchone()[0]
        if count == 0:
            seed_dummy_data(conn, intervals=Config.SEED_INTERVALS_15M)
    finally:
        conn.close()


def _interval_15m_base_volume(dt: datetime) -> tuple[float, str]:
    """Profil volume kendaraan per 15 menit realistis (skala Traffic.csv: ~25-240)."""
    hour = dt.hour
    is_weekend = dt.weekday() >= 5

    if 0 <= hour <= 4:
        base, note = 48.0, "Arus dini hari sangat lengang"
    elif 5 <= hour <= 6:
        base, note = (68.0 if is_weekend else 95.0), "Pergerakan pagi mulai meningkat"
    elif 7 <= hour <= 9:
        base, note = (115.0 if is_weekend else 178.0), "Puncak pagi menuju pusat kota"
    elif 10 <= hour <= 11:
        base, note = (132.0 if is_weekend else 124.0), "Arus siang ramai lancar"
    elif 12 <= hour <= 13:
        base, note = (158.0 if is_weekend else 166.0), "Aktivitas makan siang padat"
    elif 14 <= hour <= 15:
        base, note = (140.0 if is_weekend else 132.0), "Lalu lintas siang relatif stabil"
    elif 16 <= hour <= 18:
        base, note = (195.0 if is_weekend else 218.0), "Puncak sore Simpang Lima"
    elif 19 <= hour <= 20:
        base, note = (172.0 if is_weekend else 138.0), "Arus malam kawasan Asia Afrika"
    elif 21 <= hour <= 22:
        base, note = (108.0 if is_weekend else 88.0), "Kepadatan malam mulai menurun"
    else:
        base, note = 58.0, "Arus akhir malam sepi"

    wave = 1.0 + 0.14 * math.sin((dt.minute / 60.0) * math.pi * 2)
    return base * wave, note


def seed_dummy_data(conn: sqlite3.Connection, intervals: int = 192) -> int:
    """Isi data dummy realistis interval 15 menit (default 192+ baris / 48 jam terakhir)."""
    rng = random.Random(20261231)
    now = datetime.now().replace(second=0, microsecond=0)
    # Bulatkan ke bawah ke kelipatan 15 menit terdekat
    now = now.replace(minute=(now.minute // 15) * 15)
    total_intervals = max(96, intervals)
    start_dt = now - timedelta(minutes=15 * total_intervals)

    rows: list[tuple[Any, ...]] = []
    current = start_dt
    idx = 0
    while current <= now:
        base, base_note = _interval_15m_base_volume(current)
        # Variasi gelombang halus agar keempat status (low/normal/heavy/high) terwakili
        trend_wave = 1.0 + 0.25 * math.sin(idx * 0.19) + 0.1 * math.cos(idx * 0.43)
        jitter = rng.uniform(0.86, 1.14)
        total_est = max(24, int(round(base * trend_wave * jitter)))

        # Proporsi 4 kelas utama Traffic.csv (Car, Bike/Motor, Bus, Truck) + Ambulance jarang
        mobil_ratio = rng.uniform(0.45, 0.56)
        motor_ratio = rng.uniform(0.24, 0.34)
        bus_ratio = rng.uniform(0.06, 0.12)
        ambulance = 1 if rng.random() < 0.06 else 0

        mobil = max(8, int(round(total_est * mobil_ratio)))
        motor = max(2, int(round(total_est * motor_ratio)))
        bus = max(1, int(round(total_est * bus_ratio)))
        truk = max(1, total_est - mobil - motor - bus - ambulance)
        total = motor + mobil + bus + truk + ambulance

        kepadatan = classify_density(total)
        fps = round(rng.uniform(19.5, 25.0) - (2.2 if kepadatan == "heavy" else 0.0), 1)
        avg_conf = round(rng.uniform(0.64, 0.86), 2)

        if ambulance > 0:
            note = "Terdeteksi 1 Ambulance melintas Simpang Lima"
        elif kepadatan == "heavy":
            note = "Antrean panjang di lengan Simpang Lima"
        elif kepadatan == "low":
            note = "Volume rendah, arus sangat lancar"
        else:
            note = base_note

        rows.append(
            (
                current.strftime("%Y-%m-%d %H:%M:%S"),
                motor,
                mobil,
                bus,
                truk,
                ambulance,
                total,
                kepadatan,
                fps,
                avg_conf,
                "simulasi",
                note,
            )
        )
        current += timedelta(minutes=15)
        idx += 1

    conn.executemany(
        """
        INSERT OR IGNORE INTO traffic_logs
            (timestamp, motor, mobil, bus, truk, ambulance, total, kepadatan, fps, avg_confidence, source, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def _format_row(row: sqlite3.Row) -> dict[str, Any]:
    ts_str = row["timestamp"]
    dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    kepadatan = row["kepadatan"]
    label = get_status_label(kepadatan)
    return {
        "id": int(row["id"]),
        "timestamp": ts_str,
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M"),
        "time_12h": dt.strftime("%I:%M:%S %p"),
        "day_name": HARI_ID[dt.weekday()],
        "day_of_week_en": DAY_EN[dt.weekday()],
        "label_short": dt.strftime("%H:%M"),
        "label_full": f"{dt.strftime('%d/%m')} {dt.strftime('%H:%M')}",
        "motor": int(row["motor"]),
        "mobil": int(row["mobil"]),
        "bus": int(row["bus"]),
        "truk": int(row["truk"]),
        "ambulance": int(row["ambulance"]),
        "total": int(row["total"]),
        "kepadatan": kepadatan,
        "status": kepadatan,
        "status_label": label,
        "fps": round(float(row["fps"]), 1),
        "avg_confidence": round(float(row["avg_confidence"]), 2),
        "source": row["source"],
        "note": row["note"] or "",
    }


def get_current_traffic(db_path: Path | None = None) -> dict[str, Any]:
    """Ambil rekaman interval 15 menit terbaru beserta delta dibanding interval sebelumnya."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM traffic_logs
            ORDER BY timestamp DESC
            LIMIT 2;
            """
        ).fetchall()

        if not rows:
            now_dt = datetime.now().replace(second=0, microsecond=0)
            now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
            return {
                "timestamp": now_str,
                "date": now_dt.strftime("%Y-%m-%d"),
                "time": now_dt.strftime("%H:%M"),
                "time_12h": now_dt.strftime("%I:%M:%S %p"),
                "day_name": HARI_ID[now_dt.weekday()],
                "day_of_week_en": DAY_EN[now_dt.weekday()],
                "label_short": now_dt.strftime("%H:%M"),
                "label_full": f"{now_dt.strftime('%d/%m')} {now_dt.strftime('%H:%M')}",
                "motor": 0,
                "mobil": 0,
                "bus": 0,
                "truk": 0,
                "ambulance": 0,
                "total": 0,
                "kepadatan": "low",
                "status": "low",
                "status_label": "Sepi",
                "delta_persen": 0.0,
                "prev_total": 0,
                "daily_avg": 0,
                "daily_max": 0,
                "fps": 0.0,
                "avg_confidence": 0.0,
                "source": "empty",
                "note": "Belum ada data",
            }

        latest = _format_row(rows[0])
        prev_total = int(rows[1]["total"]) if len(rows) > 1 else latest["total"]
        if prev_total > 0:
            delta_persen = round(((latest["total"] - prev_total) / prev_total) * 100, 1)
        else:
            delta_persen = 0.0

        agg_row = conn.execute(
            """
            SELECT AVG(total) AS avg_total, MAX(total) AS max_total
            FROM traffic_logs
            WHERE substr(timestamp, 1, 10) = ?;
            """,
            (latest["date"],),
        ).fetchone()

        latest["delta_persen"] = delta_persen
        latest["prev_total"] = prev_total
        latest["daily_avg"] = int(round(agg_row["avg_total"] or latest["total"]))
        latest["daily_max"] = int(agg_row["max_total"] or latest["total"])
        return latest
    finally:
        conn.close()


def _resolve_sort(sort_param: str | None) -> str:
    mapping = {
        "timestamp_desc": "timestamp DESC",
        "timestamp_asc": "timestamp ASC",
        "time_desc": "timestamp DESC",
        "time_asc": "timestamp ASC",
        "-timestamp": "timestamp DESC",
        "timestamp": "timestamp ASC",
        "total_desc": "total DESC, timestamp DESC",
        "total_asc": "total ASC, timestamp DESC",
        "-total": "total DESC, timestamp DESC",
        "total": "total ASC, timestamp DESC",
    }
    return mapping.get((sort_param or "").strip().lower(), "timestamp DESC")


def get_history_traffic(
    date_str: str | None = None,
    range_str: str | None = "24h",
    status: str | None = None,
    source: str | None = None,
    sort_by: str | None = "timestamp_desc",
    search: str | None = None,
    page: int | None = None,
    per_page: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Query data historis 15 menit untuk grafik, tabel terpaginasi, dan export CSV."""
    conn = get_connection(db_path)
    try:
        where_clauses: list[str] = []
        params: list[Any] = []

        target_date: datetime | None = None
        if date_str:
            try:
                target_date = datetime.strptime(date_str.strip(), "%Y-%m-%d")
            except ValueError:
                target_date = None

        norm_range = (range_str or "24h").strip().lower()
        range_minutes_map = {
            "3h": 180 - 15,
            "12h": 720 - 15,
            "24h": 1440 - 15,
            "15m": 15,
            "1h": 60 - 15,
        }

        if target_date is not None:
            if norm_range in range_minutes_map:
                end_row = conn.execute(
                    """
                    SELECT MAX(timestamp) AS max_ts FROM traffic_logs
                    WHERE substr(timestamp, 1, 10) = ?;
                    """,
                    (target_date.strftime("%Y-%m-%d"),),
                ).fetchone()
                if end_row and end_row["max_ts"]:
                    end_dt = datetime.strptime(end_row["max_ts"], "%Y-%m-%d %H:%M:%S")
                    start_dt = end_dt - timedelta(minutes=range_minutes_map[norm_range])
                    where_clauses.append("timestamp BETWEEN ? AND ?")
                    params.extend(
                        [
                            start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                            end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        ]
                    )
                else:
                    where_clauses.append("substr(timestamp, 1, 10) = ?")
                    params.append(target_date.strftime("%Y-%m-%d"))
            elif norm_range != "all":
                where_clauses.append("substr(timestamp, 1, 10) = ?")
                params.append(target_date.strftime("%Y-%m-%d"))
        else:
            latest_row = conn.execute(
                "SELECT MAX(timestamp) AS max_ts FROM traffic_logs;"
            ).fetchone()
            if latest_row and latest_row["max_ts"] and norm_range in range_minutes_map:
                end_dt = datetime.strptime(latest_row["max_ts"], "%Y-%m-%d %H:%M:%S")
                start_dt = end_dt - timedelta(minutes=range_minutes_map[norm_range])
                where_clauses.append("timestamp BETWEEN ? AND ?")
                params.extend(
                    [
                        start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    ]
                )

        # Normalisasi huruf & alias English/Indonesia ("LOW"/"sepi" -> "low", dll.)
        norm_status = normalize_status_key(status)
        if norm_status in ALLOWED_STATUSES:
            where_clauses.append("kepadatan = ?")
            params.append(norm_status)

        norm_source = source.strip().lower() if source and source.strip() else ""
        if norm_source in ALLOWED_SOURCES:
            where_clauses.append("LOWER(source) = ?")
            params.append(norm_source)

        # Escape wildcard (\, %, _) pada LIKE
        if search and search.strip():
            escaped = _escape_like(search.strip().lower())
            q = f"%{escaped}%"
            where_clauses.append(
                "(LOWER(timestamp) LIKE ? ESCAPE '\\' "
                "OR LOWER(kepadatan) LIKE ? ESCAPE '\\' "
                "OR LOWER(source) LIKE ? ESCAPE '\\' "
                "OR LOWER(note) LIKE ? ESCAPE '\\' "
                "OR CAST(total AS TEXT) LIKE ? ESCAPE '\\')"
            )
            params.extend([q, q, q, q, q])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        order_sql = _resolve_sort(sort_by)

        total_count = conn.execute(
            f"SELECT COUNT(*) FROM traffic_logs {where_sql};",
            params,
        ).fetchone()[0]

        summary_row = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(motor), 0) AS sum_motor,
                COALESCE(SUM(mobil), 0) AS sum_mobil,
                COALESCE(SUM(bus), 0) AS sum_bus,
                COALESCE(SUM(truk), 0) AS sum_truk,
                COALESCE(SUM(ambulance), 0) AS sum_ambulance,
                COALESCE(SUM(total), 0) AS sum_total,
                COALESCE(AVG(total), 0) AS avg_total,
                COALESCE(MAX(total), 0) AS max_total,
                COALESCE(MIN(total), 0) AS min_total,
                COALESCE(AVG(fps), 0) AS avg_fps,
                COALESCE(AVG(avg_confidence), 0) AS avg_conf
            FROM traffic_logs {where_sql};
            """,
            params,
        ).fetchone()

        query_sql = f"SELECT * FROM traffic_logs {where_sql} ORDER BY {order_sql}"
        query_params = list(params)
        current_page = 1
        effective_per_page = total_count or 1
        total_pages = 1

        if page is not None or per_page is not None:
            effective_per_page = max(1, min(100, int(per_page or 10)))
            current_page = max(1, int(page or 1))
            total_pages = max(1, math.ceil(total_count / effective_per_page))
            if current_page > total_pages:
                current_page = total_pages
            offset = (current_page - 1) * effective_per_page
            query_sql += " LIMIT ? OFFSET ?"
            query_params.extend([effective_per_page, offset])

        rows = conn.execute(query_sql, query_params).fetchall()
        records = [_format_row(r) for r in rows]

        bounds = conn.execute(
            "SELECT MIN(substr(timestamp,1,10)) AS min_date, MAX(substr(timestamp,1,10)) AS max_date FROM traffic_logs;"
        ).fetchone()

        return {
            "data": records,
            "summary": {
                "motor": int(summary_row["sum_motor"]),
                "mobil": int(summary_row["sum_mobil"]),
                "bus": int(summary_row["sum_bus"]),
                "truk": int(summary_row["sum_truk"]),
                "ambulance": int(summary_row["sum_ambulance"]),
                "total": int(summary_row["sum_total"]),
                "avg_total": round(float(summary_row["avg_total"]), 1),
                "max_total": int(summary_row["max_total"]),
                "min_total": int(summary_row["min_total"]),
                "avg_fps": round(float(summary_row["avg_fps"]), 1),
                "avg_confidence": round(float(summary_row["avg_conf"]), 2),
                "records_count": int(total_count),
            },
            "pagination": {
                "page": current_page,
                "per_page": effective_per_page,
                "total_items": int(total_count),
                "total_pages": total_pages,
            },
            "date_bounds": {
                "min": bounds["min_date"] if bounds else None,
                "max": bounds["max_date"] if bounds else None,
            },
            "filters": {
                "date": date_str or "",
                "range": norm_range,
                "status": norm_status if norm_status in ALLOWED_STATUSES else "",
                "source": norm_source if norm_source in ALLOWED_SOURCES else "",
                "sort": sort_by or "timestamp_desc",
                "search": search or "",
            },
        }
    finally:
        conn.close()


def get_recent_records(
    limit: int = 96, db_path: Path | None = None
) -> list[dict[str, Any]]:
    """Ambil N rekaman interval 15 menit terakhir secara kronologis (lama -> baru)."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM traffic_logs
            ORDER BY timestamp DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [_format_row(r) for r in reversed(rows)]
    finally:
        conn.close()


def get_stats(db_path: Path | None = None) -> dict[str, Any]:
    """Statistik ringkas kesehatan database."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt,
                   MIN(timestamp) AS min_ts,
                   MAX(timestamp) AS max_ts
            FROM traffic_logs;
            """
        ).fetchone()
        return {
            "total_rows": int(row["cnt"]),
            "earliest": row["min_ts"],
            "latest": row["max_ts"],
        }
    finally:
        conn.close()
