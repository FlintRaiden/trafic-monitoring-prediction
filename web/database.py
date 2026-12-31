"""Layer akses database SQLite agregasi per menit (siap migrasi MySQL) + seeder."""

from __future__ import annotations

import math
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import Config, classify_density

ALLOWED_STATUSES = {"Lancar", "Padat", "Macet"}
ALLOWED_SOURCES = {"yolo", "simulasi"}
HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]

REQUIRED_COLUMNS = {
    "id",
    "timestamp",
    "motor",
    "mobil",
    "bus",
    "truk",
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
    """Buat/migrasi tabel traffic_logs agregasi per menit dan seed data bila kosong."""
    conn = get_connection(db_path)
    try:
        # Cek apakah tabel lama (skema per jam 3-kelas) ada — jika ya, recreate bersih
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(traffic_logs);").fetchall()
        }
        if existing_cols and not REQUIRED_COLUMNS.issubset(existing_cols):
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
                total INTEGER NOT NULL CHECK (total >= 0),
                kepadatan TEXT NOT NULL CHECK (kepadatan IN ('Lancar', 'Padat', 'Macet')),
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
            seed_dummy_data(conn, minutes=Config.SEED_MINUTES)
    finally:
        conn.close()


def _minute_base_volume(dt: datetime) -> tuple[float, str]:
    """Profil volume kendaraan/menit realistis di Simpang Lima — Jl. Asia Afrika."""
    hour = dt.hour
    minute = dt.minute
    is_weekend = dt.weekday() >= 5

    if 0 <= hour <= 4:
        base, note = 7.5, "Arus dini hari lengang"
    elif 5 <= hour <= 6:
        base, note = (12.0 if is_weekend else 17.5), "Arus pagi mulai meningkat"
    elif 7 <= hour <= 9:
        base, note = (19.0 if is_weekend else 31.0), "Puncak pagi menuju pusat kota"
    elif 10 <= hour <= 11:
        base, note = (23.0 if is_weekend else 22.0), "Aktivitas bisnis & perkantoran"
    elif 12 <= hour <= 13:
        base, note = (27.0 if is_weekend else 28.5), "Arus ramai jam makan siang"
    elif 14 <= hour <= 15:
        base, note = (25.0 if is_weekend else 24.0), "Arus siang cenderung stabil"
    elif 16 <= hour <= 18:
        base, note = (32.0 if is_weekend else 35.5), "Puncak sore Simpang Lima"
    elif 19 <= hour <= 20:
        base, note = (29.0 if is_weekend else 24.5), "Arus malam kawasan Asia Afrika"
    elif 21 <= hour <= 22:
        base, note = (19.0 if is_weekend else 15.0), "Kepadatan malam berangsur turun"
    else:
        base, note = 10.5, "Arus akhir malam lancar"

    # Gelombang siklus lampu merah Simpang Lima (~4-6 menit)
    signal_wave = 1.0 + 0.14 * math.sin((minute / 14.0) * math.pi * 2)
    return base * signal_wave, note


def seed_dummy_data(conn: sqlite3.Connection, minutes: int = 180) -> int:
    """Isi data dummy realistis per menit (default 181 baris: 3 jam terakhir)."""
    rng = random.Random(20261231)
    now = datetime.now().replace(second=0, microsecond=0)
    total_minutes = max(180, minutes)
    start_dt = now - timedelta(minutes=total_minutes)

    rows: list[tuple[Any, ...]] = []
    current = start_dt
    idx = 0
    while current <= now:
        base, base_note = _minute_base_volume(current)
        # Variasi gelombang agar seluruh status Lancar, Padat, dan Macet muncul alami
        trend_wave = 1.0 + 0.34 * math.sin(idx * 0.085) + 0.16 * math.cos(idx * 0.21)
        jitter = rng.uniform(0.86, 1.15)
        total_est = max(4, int(round(base * trend_wave * jitter)))

        # Proporsi 4 kelas YOLO khas Kota Bandung
        motor_ratio = rng.uniform(0.54, 0.64)
        bus_ratio = rng.uniform(0.03, 0.07)
        truk_ratio = rng.uniform(0.03, 0.06)

        motor = max(2, int(round(total_est * motor_ratio)))
        bus = max(0, int(round(total_est * bus_ratio)))
        truk = max(0, int(round(total_est * truk_ratio)))
        mobil = max(1, total_est - motor - bus - truk)
        total = motor + mobil + bus + truk

        kepadatan = classify_density(total)
        fps = round(rng.uniform(16.4, 28.2) - (2.4 if kepadatan == "Macet" else 0.0), 1)
        avg_conf = round(rng.uniform(0.68, 0.89), 2)

        if kepadatan == "Macet":
            note = "Antrean padat di lengan Simpang Lima"
        elif kepadatan == "Lancar":
            note = "Aliran kendaraan terkendali lancar"
        else:
            note = base_note

        rows.append(
            (
                current.strftime("%Y-%m-%d %H:%M:%S"),
                motor,
                mobil,
                bus,
                truk,
                total,
                kepadatan,
                fps,
                avg_conf,
                "simulasi",
                note,
            )
        )
        current += timedelta(minutes=1)
        idx += 1

    conn.executemany(
        """
        INSERT OR IGNORE INTO traffic_logs
            (timestamp, motor, mobil, bus, truk, total, kepadatan, fps, avg_confidence, source, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def _format_row(row: sqlite3.Row) -> dict[str, Any]:
    ts_str = row["timestamp"]
    dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    kepadatan = row["kepadatan"]
    return {
        "id": int(row["id"]),
        "timestamp": ts_str,
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M"),
        "day_name": HARI_ID[dt.weekday()],
        "label_short": dt.strftime("%H:%M"),
        "label_full": f"{dt.strftime('%d/%m')} {dt.strftime('%H:%M')}",
        "motor": int(row["motor"]),
        "mobil": int(row["mobil"]),
        "bus": int(row["bus"]),
        "truk": int(row["truk"]),
        "total": int(row["total"]),
        "kepadatan": kepadatan,
        "status": kepadatan,
        "fps": round(float(row["fps"]), 1),
        "avg_confidence": round(float(row["avg_confidence"]), 2),
        "source": row["source"],
        "note": row["note"] or "",
    }


def get_current_traffic(db_path: Path | None = None) -> dict[str, Any]:
    """Ambil rekaman lalu lintas menit terbaru beserta delta dibanding menit sebelumnya."""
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
                "day_name": HARI_ID[now_dt.weekday()],
                "label_short": now_dt.strftime("%H:%M"),
                "label_full": f"{now_dt.strftime('%d/%m')} {now_dt.strftime('%H:%M')}",
                "motor": 0,
                "mobil": 0,
                "bus": 0,
                "truk": 0,
                "total": 0,
                "kepadatan": "Lancar",
                "status": "Lancar",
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
    range_str: str | None = "1h",
    status: str | None = None,
    source: str | None = None,
    sort_by: str | None = "timestamp_desc",
    search: str | None = None,
    page: int | None = None,
    per_page: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Query data historis per menit untuk grafik, tabel terpaginasi, dan export CSV."""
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

        norm_range = (range_str or "1h").strip().lower()
        range_minutes_map = {"15m": 14, "1h": 59, "3h": 179}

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

        # Normalisasi huruf status (mis. "macet" / "PADAT" -> "Macet" / "Padat")
        norm_status = status.strip().capitalize() if status and status.strip() else ""
        if norm_status in ALLOWED_STATUSES:
            where_clauses.append("kepadatan = ?")
            params.append(norm_status)

        # Filter opsional sumber data ("yolo" | "simulasi")
        norm_source = source.strip().lower() if source and source.strip() else ""
        if norm_source in ALLOWED_SOURCES:
            where_clauses.append("LOWER(source) = ?")
            params.append(norm_source)

        # Escape wildcard (\, %, _) pada LIKE agar pencarian akurat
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
    limit: int = 60, db_path: Path | None = None
) -> list[dict[str, Any]]:
    """Ambil N rekaman menit terakhir secara kronologis (lama -> baru) untuk XGBoost."""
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
