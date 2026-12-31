"""Layer akses database SQLite (siap migrasi ke MySQL) + seeder realistis."""

from __future__ import annotations

import math
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import Config, classify_density

ALLOWED_STATUSES = {"Lancar", "Padat", "Macet"}

HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Buat koneksi SQLite dengan row_factory dict-like."""
    path = db_path or Config.SQLITE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db(db_path: Path | None = None) -> None:
    """Buat tabel traffic_logs jika belum ada dan seed data awal bila kosong.

    Catatan migrasi MySQL:
    - Ganti `INTEGER PRIMARY KEY AUTOINCREMENT` -> `INT AUTO_INCREMENT PRIMARY KEY`
    - Ganti `TEXT` timestamp -> `DATETIME` (indeks tetap sama)
    - Ganti placeholder `?` pada query -> `%s`
    """
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS traffic_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL UNIQUE,
                motor INTEGER NOT NULL CHECK (motor >= 0),
                mobil INTEGER NOT NULL CHECK (mobil >= 0),
                kendaraan_besar INTEGER NOT NULL CHECK (kendaraan_besar >= 0),
                total INTEGER NOT NULL CHECK (total >= 0),
                status TEXT NOT NULL CHECK (status IN ('Lancar', 'Padat', 'Macet')),
                source TEXT NOT NULL DEFAULT 'simulated',
                note TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_timestamp ON traffic_logs(timestamp);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_status ON traffic_logs(status);"
        )
        conn.commit()

        count = conn.execute("SELECT COUNT(*) FROM traffic_logs;").fetchone()[0]
        if count == 0:
            seed_dummy_data(conn, days=Config.SEED_DAYS)
    finally:
        conn.close()


def _hourly_base_volume(hour: int, weekday: int) -> tuple[float, str]:
    """Profil volume kendaraan/jam realistis di Jl. Asia Afrika, Bandung.

    weekday: 0=Senin .. 6=Minggu
    """
    is_weekend = weekday >= 5
    is_friday_or_sat = weekday in {4, 5}

    weekday_profile = {
        0: (140, "Arus dini hari lengang"),
        1: (100, "Arus dini hari sangat lengang"),
        2: (80, "Arus dini hari sangat lengang"),
        3: (90, "Arus menjelang subuh sepi"),
        4: (130, "Aktivitas pasar pagi mulai muncul"),
        5: (240, "Pergerakan awal pekerja & warga"),
        6: (420, "Arus berangkat kerja meningkat"),
        7: (640, "Puncak pagi menuju pusat kota"),
        8: (760, "Puncak jam kerja pagi"),
        9: (610, "Kepadatan pagi berangsur stabil"),
        10: (480, "Aktivitas bisnis & perkantoran"),
        11: (530, "Pergerakan menjelang jam makan siang"),
        12: (670, "Puncak aktivitas makan siang"),
        13: (590, "Arus kembali pasca istirahat siang"),
        14: (500, "Lalu lintas siang cenderung ramai lancar"),
        15: (560, "Arus sore mulai meningkat"),
        16: (720, "Puncak awal pulang kantor"),
        17: (870, "Puncak kemacetan pulang kerja"),
        18: (810, "Arus padat kawasan wisata Asia Afrika"),
        19: (660, "Ramai pengunjung kuliner & Alun-Alun"),
        20: (520, "Arus malam ramai lancar"),
        21: (410, "Pengunjung malam mulai berkurang"),
        22: (290, "Lalu lintas malam lengang"),
        23: (200, "Arus akhir malam lancar"),
    }

    weekend_profile = {
        0: (210, "Arus malam akhir pekan masih terlihat"),
        1: (140, "Arus dini hari akhir pekan"),
        2: (100, "Arus dini hari lengang"),
        3: (90, "Arus dini hari sepi"),
        4: (110, "Arus menjelang subuh sepi"),
        5: (170, "Aktivitas olahraga pagi"),
        6: (260, "Arus pagi akhir pekan santai"),
        7: (340, "Kunjungan wisata pagi mulai tiba"),
        8: (430, "Peningkatan arus wisata pusat kota"),
        9: (520, "Kawasan Braga & Asia Afrika ramai"),
        10: (610, "Wisatawan luar kota mulai padat"),
        11: (670, "Puncak siang akhir pekan"),
        12: (710, "Area kuliner & Alun-Alun padat"),
        13: (680, "Wisatawan siang tetap tinggi"),
        14: (640, "Arus siang padat"),
        15: (690, "Persiapan sore di koridor heritage"),
        16: (780, "Puncak sore akhir pekan"),
        17: (860, "Kemacetan sore kawasan wisata"),
        18: (910, "Puncak malam akhir pekan Asia Afrika"),
        19: (830, "Ramai pejalan kaki & kendaraan wisata"),
        20: (700, "Aktivitas malam minggu masih padat"),
        21: (540, "Arus malam berangsur terurai"),
        22: (360, "Pengunjung malam mulai pulang"),
        23: (250, "Arus akhir malam kembali lancar"),
    }

    base, note = (
        weekend_profile[hour] if is_weekend else weekday_profile[hour]
    )
    if is_friday_or_sat and 18 <= hour <= 22:
        base *= 1.09
    elif weekday == 0 and 7 <= hour <= 9:
        base *= 1.06
    return base, note


def seed_dummy_data(conn: sqlite3.Connection, days: int = 7) -> int:
    """Isi data dummy realistis lintas beberapa hari & jam puncak/sepi.

    Menghasilkan minimal 96 baris (default: 7 hari penuh sebelumnya + hari ini
    hingga jam sekarang, ~170-192 baris).
    """
    rng = random.Random(20260401)
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    # Minimal 7 hari penuh ke belakang hingga jam berjalan sekarang
    start_dt = (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)

    rows: list[tuple[Any, ...]] = []
    current = start_dt
    idx = 0
    while current <= now:
        base, note = _hourly_base_volume(current.hour, current.weekday())
        # Variasi halus berbasis gelombang + noise acak terkontrol
        wave = 1.0 + 0.08 * math.sin(idx * 0.45)
        jitter = rng.uniform(0.88, 1.13)
        total_est = max(45, int(round(base * wave * jitter)))

        # Komposisi realistis Kota Bandung: mayoritas motor
        motor_ratio = rng.uniform(0.57, 0.65)
        besar_ratio = rng.uniform(0.05, 0.09)
        if 0 <= current.hour <= 5:
            besar_ratio = rng.uniform(0.08, 0.14)  # lebih banyak truk logistik dini hari

        motor = max(20, int(round(total_est * motor_ratio)))
        kendaraan_besar = max(2, int(round(total_est * besar_ratio)))
        mobil = max(15, total_est - motor - kendaraan_besar)
        total = motor + mobil + kendaraan_besar
        status = classify_density(total)

        rows.append(
            (
                current.strftime("%Y-%m-%d %H:%M:%S"),
                motor,
                mobil,
                kendaraan_besar,
                total,
                status,
                "seed_dummy",
                note,
            )
        )
        current += timedelta(hours=1)
        idx += 1

    conn.executemany(
        """
        INSERT OR IGNORE INTO traffic_logs
            (timestamp, motor, mobil, kendaraan_besar, total, status, source, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?);
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def _format_row(row: sqlite3.Row) -> dict[str, Any]:
    ts_str = row["timestamp"]
    dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    return {
        "id": row["id"],
        "timestamp": ts_str,
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M"),
        "day_name": HARI_ID[dt.weekday()],
        "label_short": f"{dt.strftime('%H:%M')}",
        "label_full": f"{dt.strftime('%d/%m')} {dt.strftime('%H:%M')}",
        "motor": int(row["motor"]),
        "mobil": int(row["mobil"]),
        "kendaraan_besar": int(row["kendaraan_besar"]),
        "total": int(row["total"]),
        "status": row["status"],
        "source": row["source"],
        "note": row["note"] or "",
    }


def get_current_traffic(db_path: Path | None = None) -> dict[str, Any]:
    """Ambil rekaman lalu lintas terbaru beserta delta dibanding jam sebelumnya."""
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
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return {
                "timestamp": now_str,
                "date": now_str[:10],
                "time": now_str[11:16],
                "day_name": HARI_ID[datetime.now().weekday()],
                "motor": 0,
                "mobil": 0,
                "kendaraan_besar": 0,
                "total": 0,
                "status": "Lancar",
                "delta_persen": 0.0,
                "prev_total": 0,
                "daily_avg": 0,
                "source": "empty",
                "note": "Belum ada data",
            }

        latest = _format_row(rows[0])
        prev_total = int(rows[1]["total"]) if len(rows) > 1 else latest["total"]
        if prev_total > 0:
            delta_persen = round(((latest["total"] - prev_total) / prev_total) * 100, 1)
        else:
            delta_persen = 0.0

        # Rata-rata hari yang sama untuk konteks modal/panel
        avg_row = conn.execute(
            """
            SELECT AVG(total) AS avg_total, MAX(total) AS max_total
            FROM traffic_logs
            WHERE substr(timestamp, 1, 10) = ?;
            """,
            (latest["date"],),
        ).fetchone()

        latest["delta_persen"] = delta_persen
        latest["prev_total"] = prev_total
        latest["daily_avg"] = int(round(avg_row["avg_total"] or latest["total"]))
        latest["daily_max"] = int(avg_row["max_total"] or latest["total"])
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
    sort_by: str | None = "timestamp_desc",
    search: str | None = None,
    page: int | None = None,
    per_page: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Query data historis fleksibel untuk grafik, tabel terpaginasi, dan export CSV."""
    conn = get_connection(db_path)
    try:
        where_clauses: list[str] = []
        params: list[Any] = []

        # Validasi tanggal bila diberikan
        target_date: datetime | None = None
        if date_str:
            try:
                target_date = datetime.strptime(date_str.strip(), "%Y-%m-%d")
            except ValueError:
                target_date = None

        norm_range = (range_str or "24h").strip().lower()

        if target_date is not None:
            if norm_range == "6h":
                # Ambil titik terakhir pada tanggal tersebut lalu mundur 6 jam
                end_row = conn.execute(
                    """
                    SELECT MAX(timestamp) AS max_ts FROM traffic_logs
                    WHERE substr(timestamp, 1, 10) = ?;
                    """,
                    (target_date.strftime("%Y-%m-%d"),),
                ).fetchone()
                if end_row and end_row["max_ts"]:
                    end_dt = datetime.strptime(end_row["max_ts"], "%Y-%m-%d %H:%M:%S")
                    start_dt = end_dt - timedelta(hours=5)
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
            elif norm_range == "7d":
                end_dt = target_date.replace(hour=23, minute=59, second=59)
                start_dt = (target_date - timedelta(days=6)).replace(
                    hour=0, minute=0, second=0
                )
                where_clauses.append("timestamp BETWEEN ? AND ?")
                params.extend(
                    [
                        start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    ]
                )
            elif norm_range == "all":
                pass
            else:  # 24h
                where_clauses.append("substr(timestamp, 1, 10) = ?")
                params.append(target_date.strftime("%Y-%m-%d"))
        else:
            latest_row = conn.execute(
                "SELECT MAX(timestamp) AS max_ts FROM traffic_logs;"
            ).fetchone()
            if latest_row and latest_row["max_ts"]:
                end_dt = datetime.strptime(latest_row["max_ts"], "%Y-%m-%d %H:%M:%S")
                if norm_range == "6h":
                    start_dt = end_dt - timedelta(hours=5)
                    where_clauses.append("timestamp BETWEEN ? AND ?")
                    params.extend(
                        [
                            start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                            end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        ]
                    )
                elif norm_range == "24h":
                    start_dt = end_dt - timedelta(hours=23)
                    where_clauses.append("timestamp BETWEEN ? AND ?")
                    params.extend(
                        [
                            start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                            end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        ]
                    )
                elif norm_range == "7d":
                    start_dt = end_dt - timedelta(days=7)
                    where_clauses.append("timestamp BETWEEN ? AND ?")
                    params.extend(
                        [
                            start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                            end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        ]
                    )

        if status and status.strip() in ALLOWED_STATUSES:
            where_clauses.append("status = ?")
            params.append(status.strip())

        if search and search.strip():
            q = f"%{search.strip().lower()}%"
            where_clauses.append(
                "(LOWER(timestamp) LIKE ? OR LOWER(status) LIKE ? OR LOWER(note) LIKE ? "
                "OR CAST(total AS TEXT) LIKE ?)"
            )
            params.extend([q, q, q, q])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        order_sql = _resolve_sort(sort_by)

        # Total keseluruhan sebelum paginasi
        total_count = conn.execute(
            f"SELECT COUNT(*) FROM traffic_logs {where_sql};",
            params,
        ).fetchone()[0]

        # Ringkasan agregat untuk komposisi kendaraan & statistik
        summary_row = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(motor), 0) AS sum_motor,
                COALESCE(SUM(mobil), 0) AS sum_mobil,
                COALESCE(SUM(kendaraan_besar), 0) AS sum_besar,
                COALESCE(SUM(total), 0) AS sum_total,
                COALESCE(AVG(total), 0) AS avg_total,
                COALESCE(MAX(total), 0) AS max_total,
                COALESCE(MIN(total), 0) AS min_total
            FROM traffic_logs {where_sql};
            """,
            params,
        ).fetchone()

        # Ambil data sesuai paginasi (opsional)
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

        # Cari juga batas tanggal tersedia untuk UX date picker
        bounds = conn.execute(
            "SELECT MIN(substr(timestamp,1,10)) AS min_date, MAX(substr(timestamp,1,10)) AS max_date FROM traffic_logs;"
        ).fetchone()

        return {
            "data": records,
            "summary": {
                "motor": int(summary_row["sum_motor"]),
                "mobil": int(summary_row["sum_mobil"]),
                "kendaraan_besar": int(summary_row["sum_besar"]),
                "total": int(summary_row["sum_total"]),
                "avg_total": int(round(summary_row["avg_total"])),
                "max_total": int(summary_row["max_total"]),
                "min_total": int(summary_row["min_total"]),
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
                "status": status or "",
                "sort": sort_by or "timestamp_desc",
                "search": search or "",
            },
        }
    finally:
        conn.close()


def get_recent_records(limit: int = 48, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Ambil N rekaman terakhir secara kronologis (lama -> baru) untuk model prediksi."""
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
