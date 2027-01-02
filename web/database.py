"""Layer akses database SQLite multi-kamera interval 15 menit (YOLO + XGBoost)."""

from __future__ import annotations

import math
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import (
    Config,
    classify_density,
    detect_stream_type,
    get_status_label,
    make_camera_id,
    normalize_status_key,
    sanitize_stream_url,
)

ALLOWED_STATUSES = {"low", "normal", "heavy", "high"}
ALLOWED_SOURCES = {"yolo", "simulasi"}
HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
DAY_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

REQUIRED_COLUMNS = {
    "id",
    "timestamp",
    "camera_id",
    "camera_url",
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


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
        return {row["name"] for row in rows}
    except sqlite3.Error:
        return set()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Buat koneksi SQLite dengan row_factory dict-like."""
    path = db_path or Config.SQLITE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db(db_path: Path | None = None) -> None:
    """Buat/migrasi tabel `traffic_logs` (multi-kamera) dan `cameras`."""
    conn = get_connection(db_path)
    try:
        # 1. Tabel cameras (daftar CCTV default + link custom user)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cameras (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                stream_type TEXT NOT NULL DEFAULT 'hls',
                location TEXT DEFAULT '',
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )

        # Pastikan kamera default Simpang Lima Asia Afrika selalu terdaftar
        default_url = Config.CAMERA_SOURCE_URL
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO cameras (id, name, url, stream_type, location, is_default, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                url = excluded.url,
                stream_type = excluded.stream_type,
                location = excluded.location,
                is_default = 1;
            """,
            (
                Config.CAMERA_ID,
                Config.CAMERA_NAME,
                default_url,
                detect_stream_type(default_url),
                Config.CAMERA_INFO.get("location", ""),
                now_str,
            ),
        )

        # 2. Tabel traffic_logs (migrasi aman mempertahankan data lama bila hanya tambah kolom kamera)
        existing_cols = _table_columns(conn, "traffic_logs")
        needs_rebuild = False
        preserve_old_rows: list[tuple[Any, ...]] = []

        if existing_cols:
            sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='traffic_logs';"
            ).fetchone()
            ddl = (sql_row["sql"] or "") if sql_row else ""
            if "'low'" not in ddl or "'heavy'" not in ddl:
                needs_rebuild = True
            elif not REQUIRED_COLUMNS.issubset(existing_cols):
                # Migrasi multi-kamera tanpa kehilangan data histori lama
                needs_rebuild = True
                old_rows = conn.execute("SELECT * FROM traffic_logs;").fetchall()
                for r in old_rows:
                    r_keys = set(r.keys())
                    preserve_old_rows.append(
                        (
                            r["timestamp"],
                            r["camera_id"] if "camera_id" in r_keys else Config.CAMERA_ID,
                            r["camera_url"] if "camera_url" in r_keys else default_url,
                            int(r["motor"]),
                            int(r["mobil"]),
                            int(r["bus"]),
                            int(r["truk"]),
                            int(r["ambulance"]) if "ambulance" in r_keys else 0,
                            int(r["total"]),
                            r["kepadatan"],
                            float(r["fps"]) if "fps" in r_keys else 0.0,
                            float(r["avg_confidence"]) if "avg_confidence" in r_keys else 0.0,
                            r["source"] if "source" in r_keys else "simulasi",
                            r["note"] if "note" in r_keys else "",
                        )
                    )
            elif "UNIQUE(camera_id, timestamp)" not in ddl.replace(" ", "").upper().replace("UNIQUE(CAMERA_ID,TIMESTAMP)", "UNIQUE(camera_id, timestamp)"):
                # Ganti UNIQUE(timestamp) lama -> UNIQUE(camera_id, timestamp)
                needs_rebuild = True
                old_rows = conn.execute("SELECT * FROM traffic_logs;").fetchall()
                for r in old_rows:
                    preserve_old_rows.append(
                        (
                            r["timestamp"],
                            r["camera_id"] or Config.CAMERA_ID,
                            r["camera_url"] or default_url,
                            int(r["motor"]),
                            int(r["mobil"]),
                            int(r["bus"]),
                            int(r["truk"]),
                            int(r["ambulance"]),
                            int(r["total"]),
                            r["kepadatan"],
                            float(r["fps"]),
                            float(r["avg_confidence"]),
                            r["source"],
                            r["note"] or "",
                        )
                    )

        if needs_rebuild:
            conn.execute("DROP TABLE IF EXISTS traffic_logs;")
            conn.commit()

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS traffic_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                camera_id TEXT NOT NULL DEFAULT 'ATCS-BDG-SPLIMA',
                camera_url TEXT NOT NULL DEFAULT '',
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
                note TEXT DEFAULT '',
                UNIQUE(camera_id, timestamp)
            );
            """
        )

        if preserve_old_rows:
            conn.executemany(
                """
                INSERT OR IGNORE INTO traffic_logs
                    (timestamp, camera_id, camera_url, motor, mobil, bus, truk, ambulance, total, kepadatan, fps, avg_confidence, source, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                preserve_old_rows,
            )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_timestamp ON traffic_logs(timestamp);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_camera_ts ON traffic_logs(camera_id, timestamp);"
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


# =============================================================================
# CRUD Kamera (Simpang Lima Default + Custom CCTV URL)
# =============================================================================
def _format_camera_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "url": sanitize_stream_url(row["url"]) or row["url"],
        "raw_url": row["url"],
        "stream_type": row["stream_type"],
        "location": row["location"] or "",
        "is_default": bool(row["is_default"]),
        "created_at": row["created_at"],
    }


def list_cameras(db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM traffic_logs t WHERE t.camera_id = c.id) AS total_logs,
                   (SELECT COUNT(*) FROM traffic_logs t WHERE t.camera_id = c.id AND t.source = 'yolo') AS yolo_logs
            FROM cameras c
            ORDER BY c.is_default DESC, c.created_at ASC;
            """
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = _format_camera_row(r)
            item.pop("raw_url", None)
            item["total_logs"] = int(r["total_logs"] or 0)
            item["yolo_logs"] = int(r["yolo_logs"] or 0)
            out.append(item)
        return out
    finally:
        conn.close()


def get_camera(camera_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM cameras WHERE id = ?;", (camera_id.strip(),)
        ).fetchone()
        return _format_camera_row(row) if row else None
    finally:
        conn.close()


def upsert_camera(
    *,
    url: str,
    name: str | None = None,
    location: str = "",
    camera_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_url = url.strip()
    cam_id = make_camera_id(clean_url, preferred=camera_id)
    stream_type = detect_stream_type(clean_url)
    cam_name = (name or "").strip() or f"CCTV {cam_id}"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_connection(db_path)
    try:
        existing = conn.execute(
            "SELECT * FROM cameras WHERE url = ?;", (clean_url,)
        ).fetchone()
        if existing:
            cam_id = existing["id"]
            if name and name.strip():
                conn.execute(
                    "UPDATE cameras SET name = ?, location = ?, stream_type = ? WHERE id = ?;",
                    (cam_name, location.strip(), stream_type, cam_id),
                )
                conn.commit()
            row = conn.execute("SELECT * FROM cameras WHERE id = ?;", (cam_id,)).fetchone()
            return _format_camera_row(row)

        conn.execute(
            """
            INSERT INTO cameras (id, name, url, stream_type, location, is_default, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                url = excluded.url,
                stream_type = excluded.stream_type,
                location = excluded.location;
            """,
            (cam_id, cam_name, clean_url, stream_type, location.strip(), now_str),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM cameras WHERE id = ?;", (cam_id,)).fetchone()
        return _format_camera_row(row)
    finally:
        conn.close()


def delete_camera(camera_id: str, db_path: Path | None = None) -> tuple[bool, str]:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT id, is_default FROM cameras WHERE id = ?;", (camera_id.strip(),)
        ).fetchone()
        if not row:
            return False, "Kamera tidak ditemukan."
        if row["is_default"]:
            return False, "Kamera default Simpang Lima tidak dapat dihapus."
        conn.execute("DELETE FROM cameras WHERE id = ?;", (row["id"],))
        conn.commit()
        return True, "Kamera berhasil dihapus."
    finally:
        conn.close()


# =============================================================================
# Penyimpanan Data YOLO Real-Time ke SQLite
# =============================================================================
def save_traffic_log(
    *,
    camera_id: str,
    camera_url: str = "",
    timestamp: str,
    motor: int,
    mobil: int,
    bus: int,
    truk: int,
    ambulance: int = 0,
    fps: float = 0.0,
    avg_confidence: float = 0.0,
    source: str = "yolo",
    note: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Simpan atau perbarui satu baris agregasi kendaraan ke `traffic_logs`."""
    m = max(0, int(motor))
    c = max(0, int(mobil))
    b = max(0, int(bus))
    t = max(0, int(truk))
    a = max(0, int(ambulance))
    total = m + c + b + t + a
    kepadatan = classify_density(m + c + b + t)
    safe_source = source if source in ALLOWED_SOURCES else "yolo"
    safe_url = sanitize_stream_url(camera_url) or camera_url
    clean_note = (note or "").strip()
    if a > 0 and "ambulance" not in clean_note.lower():
        clean_note = f"{clean_note} | {a} Ambulance terdeteksi".strip(" |")

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO traffic_logs
                (timestamp, camera_id, camera_url, motor, mobil, bus, truk, ambulance, total, kepadatan, fps, avg_confidence, source, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(camera_id, timestamp) DO UPDATE SET
                camera_url = excluded.camera_url,
                motor = excluded.motor,
                mobil = excluded.mobil,
                bus = excluded.bus,
                truk = excluded.truk,
                ambulance = excluded.ambulance,
                total = excluded.total,
                kepadatan = excluded.kepadatan,
                fps = excluded.fps,
                avg_confidence = excluded.avg_confidence,
                source = excluded.source,
                note = excluded.note;
            """,
            (
                timestamp,
                camera_id.strip() or Config.CAMERA_ID,
                safe_url,
                m,
                c,
                b,
                t,
                a,
                total,
                kepadatan,
                round(float(fps), 2),
                round(float(avg_confidence), 3),
                safe_source,
                clean_note,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM traffic_logs WHERE camera_id = ? AND timestamp = ?;",
            (camera_id.strip() or Config.CAMERA_ID, timestamp),
        ).fetchone()
        return _format_row(row)
    finally:
        conn.close()


# =============================================================================
# Seeder Dummy Baseline (hanya untuk kamera default saat DB masih kosong)
# =============================================================================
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
    now = now.replace(minute=(now.minute // 15) * 15)
    total_intervals = max(96, intervals)
    start_dt = now - timedelta(minutes=15 * total_intervals)
    default_url = sanitize_stream_url(Config.CAMERA_SOURCE_URL)

    rows: list[tuple[Any, ...]] = []
    current = start_dt
    idx = 0
    while current <= now:
        base, base_note = _interval_15m_base_volume(current)
        trend_wave = 1.0 + 0.25 * math.sin(idx * 0.19) + 0.1 * math.cos(idx * 0.43)
        jitter = rng.uniform(0.86, 1.14)
        total_est = max(24, int(round(base * trend_wave * jitter)))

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
                Config.CAMERA_ID,
                default_url,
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
            (timestamp, camera_id, camera_url, motor, mobil, bus, truk, ambulance, total, kepadatan, fps, avg_confidence, source, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def _format_row(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    ts_str = row["timestamp"]
    dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    kepadatan = row["kepadatan"]
    label = get_status_label(kepadatan)
    return {
        "id": int(row["id"]),
        "timestamp": ts_str,
        "camera_id": row["camera_id"] if "camera_id" in keys else Config.CAMERA_ID,
        "camera_url": row["camera_url"] if "camera_url" in keys else "",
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


def get_current_traffic(
    db_path: Path | None = None,
    camera_id: str | None = None,
) -> dict[str, Any]:
    """Ambil rekaman interval terbaru beserta delta dibanding interval sebelumnya."""
    conn = get_connection(db_path)
    try:
        cols = _table_columns(conn, "traffic_logs")
        use_cam = bool(camera_id and camera_id.strip() and "camera_id" in cols)
        cam_val = camera_id.strip() if use_cam else None

        if use_cam:
            rows = conn.execute(
                """
                SELECT * FROM traffic_logs
                WHERE camera_id = ?
                ORDER BY timestamp DESC
                LIMIT 2;
                """,
                (cam_val,),
            ).fetchall()
        else:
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
                "camera_id": cam_val or Config.CAMERA_ID,
                "camera_url": "",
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
                "note": "Belum ada data untuk kamera ini — aktifkan YOLO untuk mulai merekam.",
            }

        latest = _format_row(rows[0])
        prev_total = int(rows[1]["total"]) if len(rows) > 1 else latest["total"]
        if prev_total > 0:
            delta_persen = round(((latest["total"] - prev_total) / prev_total) * 100, 1)
        else:
            delta_persen = 0.0

        if use_cam:
            agg_row = conn.execute(
                """
                SELECT AVG(total) AS avg_total, MAX(total) AS max_total
                FROM traffic_logs
                WHERE camera_id = ? AND substr(timestamp, 1, 10) = ?;
                """,
                (cam_val, latest["date"]),
            ).fetchone()
        else:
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
    camera_id: str | None = None,
    page: int | None = None,
    per_page: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Query data historis 15 menit untuk grafik, tabel terpaginasi, dan export CSV."""
    conn = get_connection(db_path)
    try:
        cols = _table_columns(conn, "traffic_logs")
        where_clauses: list[str] = []
        params: list[Any] = []

        use_cam = bool(camera_id and camera_id.strip() and "camera_id" in cols)
        cam_val = camera_id.strip() if use_cam else ""
        if use_cam:
            where_clauses.append("camera_id = ?")
            params.append(cam_val)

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

        cam_where_only = "WHERE camera_id = ?" if use_cam else ""
        cam_params_only: list[Any] = [cam_val] if use_cam else []

        if target_date is not None:
            if norm_range in range_minutes_map:
                if use_cam:
                    end_row = conn.execute(
                        """
                        SELECT MAX(timestamp) AS max_ts FROM traffic_logs
                        WHERE camera_id = ? AND substr(timestamp, 1, 10) = ?;
                        """,
                        (cam_val, target_date.strftime("%Y-%m-%d")),
                    ).fetchone()
                else:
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
                f"SELECT MAX(timestamp) AS max_ts FROM traffic_logs {cam_where_only};",
                cam_params_only,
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

        norm_status = normalize_status_key(status)
        if norm_status in ALLOWED_STATUSES:
            where_clauses.append("kepadatan = ?")
            params.append(norm_status)

        norm_source = source.strip().lower() if source and source.strip() else ""
        if norm_source in ALLOWED_SOURCES:
            where_clauses.append("LOWER(source) = ?")
            params.append(norm_source)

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
            f"SELECT MIN(substr(timestamp,1,10)) AS min_date, MAX(substr(timestamp,1,10)) AS max_date FROM traffic_logs {cam_where_only};",
            cam_params_only,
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
                "camera_id": cam_val,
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
    limit: int = 96,
    db_path: Path | None = None,
    camera_id: str | None = None,
) -> list[dict[str, Any]]:
    """Ambil N rekaman interval 15 menit terakhir secara kronologis (lama -> baru)."""
    conn = get_connection(db_path)
    try:
        cols = _table_columns(conn, "traffic_logs")
        use_cam = bool(camera_id and camera_id.strip() and "camera_id" in cols)
        if use_cam:
            rows = conn.execute(
                """
                SELECT * FROM traffic_logs
                WHERE camera_id = ?
                ORDER BY timestamp DESC
                LIMIT ?;
                """,
                (camera_id.strip(), limit),
            ).fetchall()
        else:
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


def get_stats(
    db_path: Path | None = None,
    camera_id: str | None = None,
) -> dict[str, Any]:
    """Statistik ringkas kesehatan database."""
    conn = get_connection(db_path)
    try:
        cols = _table_columns(conn, "traffic_logs")
        use_cam = bool(camera_id and camera_id.strip() and "camera_id" in cols)
        if use_cam:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt,
                       SUM(CASE WHEN source = 'yolo' THEN 1 ELSE 0 END) AS yolo_cnt,
                       MIN(timestamp) AS min_ts,
                       MAX(timestamp) AS max_ts
                FROM traffic_logs
                WHERE camera_id = ?;
                """,
                (camera_id.strip(),),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt,
                       SUM(CASE WHEN source = 'yolo' THEN 1 ELSE 0 END) AS yolo_cnt,
                       MIN(timestamp) AS min_ts,
                       MAX(timestamp) AS max_ts
                FROM traffic_logs;
                """
            ).fetchone()
        return {
            "total_rows": int(row["cnt"] or 0),
            "yolo_rows": int(row["yolo_cnt"] or 0),
            "earliest": row["min_ts"],
            "latest": row["max_ts"],
        }
    finally:
        conn.close()
