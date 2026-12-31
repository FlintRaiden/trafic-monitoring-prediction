"""Unit tests untuk memverifikasi seluruh perbaikan Graphify PR #1 & skema YOLO+XGBoost."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

WEB_DIR = Path(__file__).resolve().parent.parent
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

import app as app_module  # noqa: E402
import config as config_module  # noqa: E402
import database as db_module  # noqa: E402
from services import model_service, yolo_service  # noqa: E402


class TestGraphifyBugfixes(unittest.TestCase):
    """Kumpulan pengujian regresi untuk semua temuan review PR #1."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.test_db = Path(self.tmp_dir.name) / "test_traffic.db"
        db_module.init_db(self.test_db)
        self.client = app_module.app.test_client()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_01_sanitize_stream_urls_in_config_and_api(self) -> None:
        """#1 [P1]: Kredensial & query token sensitif wajib dihapus dari /api/config."""
        dirty_hls = (
            "https://admin:supersecret@atcs-dishub.bandung.go.id:8443/live/stream.m3u8"
            "?quality=hd&token=abc123&key=k9&sig=xyz&auth=bearer&password=pw&secret=s1&access_token=at99"
        )
        dirty_yt = "https://www.youtube.com/embed/VIDEO123?mute=1&api_key=leakme&token=t1"
        with (
            patch.object(config_module.Config, "STREAM_MODE", "hls"),
            patch.object(config_module.Config, "CAMERA_SOURCE_URL", dirty_hls),
            patch.object(config_module.Config, "CAMERA_HLS_URL", dirty_hls),
            patch.object(config_module.Config, "CAMERA_YOUTUBE_URL", dirty_yt),
        ):
            cfg = config_module.get_public_camera_config()
            resp = self.client.get("/api/config")
            self.assertEqual(resp.status_code, 200)
            api_cfg = resp.get_json()

            for payload in (cfg, api_cfg):
                for field in ("camera_source_url", "hls_url", "active_stream_url"):
                    val = payload[field]
                    self.assertNotIn("admin:supersecret", val)
                    self.assertNotIn("supersecret", val)
                    for bad in ("token=", "key=", "sig=", "auth=", "password=", "secret=", "access_token="):
                        self.assertNotIn(bad, val.lower())
                    # Parameter non-sensitif harus tetap dipertahankan pada URL upstream
                    if field != "active_stream_url":
                        self.assertIn("quality=hd", val)
                self.assertEqual(payload["active_stream_url"], "/hls_proxy/index.m3u8")

                yt = payload["youtube_url"]
                self.assertIn("mute=1", yt)
                self.assertNotIn("api_key=", yt)
                self.assertNotIn("token=", yt)

    def test_02_empty_db_current_traffic_includes_daily_max(self) -> None:
        """#14 [P3]: get_current_traffic() pada DB kosong harus tetap punya daily_max=0."""
        empty_db = Path(self.tmp_dir.name) / "empty.db"
        conn = db_module.get_connection(empty_db)
        conn.execute(
            """
            CREATE TABLE traffic_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL UNIQUE,
                motor INTEGER NOT NULL,
                mobil INTEGER NOT NULL,
                bus INTEGER NOT NULL,
                truk INTEGER NOT NULL,
                total INTEGER NOT NULL,
                kepadatan TEXT NOT NULL,
                fps REAL NOT NULL DEFAULT 0.0,
                avg_confidence REAL NOT NULL DEFAULT 0.0,
                source TEXT NOT NULL DEFAULT 'simulasi',
                note TEXT DEFAULT ''
            );
            """
        )
        conn.commit()
        conn.close()

        cur = db_module.get_current_traffic(empty_db)
        self.assertIn("daily_max", cur)
        self.assertEqual(cur["daily_max"], 0)
        self.assertEqual(cur["daily_avg"], 0)
        self.assertEqual(cur["total"], 0)

    def test_03_history_status_case_normalization(self) -> None:
        """#8 [P2]: Filter status harus menormalisasi huruf besar/kecil."""
        res_lower = db_module.get_history_traffic(
            range_str="3h", status="macet", db_path=self.test_db
        )
        res_upper = db_module.get_history_traffic(
            range_str="3h", status="MACET", db_path=self.test_db
        )
        res_mixed = db_module.get_history_traffic(
            range_str="3h", status="  pAdAt ", db_path=self.test_db
        )

        self.assertEqual(
            res_lower["pagination"]["total_items"],
            res_upper["pagination"]["total_items"],
        )
        self.assertEqual(res_lower["filters"]["status"], "Macet")
        self.assertEqual(res_mixed["filters"]["status"], "Padat")
        for row in res_lower["data"]:
            self.assertEqual(row["kepadatan"], "Macet")
        for row in res_mixed["data"]:
            self.assertEqual(row["kepadatan"], "Padat")

    def test_04_history_search_escapes_like_wildcards(self) -> None:
        """#9 [P2]: Karakter \\, %, dan _ pada search tidak boleh menjadi wildcard SQL."""
        conn = db_module.get_connection(self.test_db)
        conn.execute(
            """
            INSERT INTO traffic_logs
                (timestamp, motor, mobil, bus, truk, total, kepadatan, fps, avg_confidence, source, note)
            VALUES
                ('2099-01-01 10:00:00', 5, 3, 0, 0, 8, 'Lancar', 20.0, 0.85, 'yolo', 'Ok 100% uji_khusus path\\a'),
                ('2099-01-01 10:01:00', 6, 4, 0, 0, 10, 'Lancar', 20.0, 0.85, 'yolo', 'Catatan normal tanpa simbol');
            """
        )
        conn.commit()
        conn.close()

        for needle in ("100%", "uji_khusus", "path\\a"):
            res = db_module.get_history_traffic(
                range_str="all", search=needle, db_path=self.test_db
            )
            self.assertEqual(
                res["pagination"]["total_items"],
                1,
                f"Wildcard escape gagal untuk query '{needle}'",
            )
            self.assertEqual(res["data"][0]["timestamp"], "2099-01-01 10:00:00")

        # Pencarian tunggal '%' tidak boleh mengembalikan seluruh tabel
        only_pct = db_module.get_history_traffic(
            range_str="all", search="%", db_path=self.test_db
        )
        self.assertEqual(only_pct["pagination"]["total_items"], 1)

        only_underscore = db_module.get_history_traffic(
            range_str="all", search="_", db_path=self.test_db
        )
        self.assertEqual(only_underscore["pagination"]["total_items"], 1)

    def test_05_video_feed_returns_503_when_capture_fails_to_open(self) -> None:
        """#10 [P2]: /video_feed wajib mengembalikan HTTP 503 & release cap saat gagal dibuka."""
        fake_cap = MagicMock()
        fake_cap.isOpened.return_value = False
        fake_cv2 = MagicMock()
        fake_cv2.VideoCapture.return_value = fake_cap

        with (
            patch.object(config_module.Config, "CAMERA_MJPEG_SOURCE", "rtsp://offline/cam"),
            patch.dict(sys.modules, {"cv2": fake_cv2}),
        ):
            resp = self.client.get("/video_feed?overlay=1")
            self.assertEqual(resp.status_code, 503)
            self.assertIn("error", resp.get_json())
            fake_cap.release.assert_called_once()

        # Uji langsung helper open_video_capture juga
        fake_cap.release.reset_mock()
        with patch.dict(sys.modules, {"cv2": fake_cv2}):
            cap, mod, err = yolo_service.open_video_capture("rtsp://offline/cam")
            self.assertIsNone(cap)
            self.assertIsNone(mod)
            self.assertTrue(bool(err))
            fake_cap.release.assert_called_once()

        # Uji LiveCameraReader saat gagal dibuka & get_yolo_status label jujur
        reader = yolo_service.LiveCameraReader("rtsp://offline/cam")
        with patch.dict(sys.modules, {"cv2": fake_cv2}):
            ok, err = reader.open()
            self.assertFalse(ok)
            self.assertFalse(reader.is_opened())
            self.assertTrue(bool(err))
        with patch.object(yolo_service, "_CACHED_YOLO", None):
            st = yolo_service.get_yolo_status()
            self.assertNotEqual(st["stream_label"], "YOLO LIVE")

    def test_06_api_errors_do_not_leak_raw_exception_text(self) -> None:
        """#11 [P2]: Error API harus mengembalikan pesan generik aman (tanpa {exc} mentah)."""
        secret_msg = "SUPER_SECRET_INTERNAL_SQL_STACK_TRACE_XYZ"

        with patch.object(app_module, "get_current_traffic", side_effect=RuntimeError(secret_msg)):
            r = self.client.get("/api/traffic/current")
            self.assertEqual(r.status_code, 500)
            self.assertNotIn(secret_msg, r.get_data(as_text=True))

        with patch.object(app_module, "get_history_traffic", side_effect=RuntimeError(secret_msg)):
            r = self.client.get("/api/traffic/history")
            self.assertEqual(r.status_code, 500)
            self.assertNotIn(secret_msg, r.get_data(as_text=True))

        with patch.object(app_module, "predict_traffic", side_effect=RuntimeError(secret_msg)):
            r = self.client.get("/api/traffic/predict?horizon=5")
            self.assertEqual(r.status_code, 500)
            self.assertNotIn(secret_msg, r.get_data(as_text=True))

        with patch.object(app_module, "get_history_traffic", side_effect=RuntimeError(secret_msg)):
            r = self.client.get("/api/traffic/export")
            self.assertEqual(r.status_code, 500)
            self.assertNotIn(secret_msg, r.get_data(as_text=True))

    def test_07_predict_never_claims_xgboost_when_model_unavailable(self) -> None:
        """#12 [P2]: Saat USE_TRAINED_MODEL=True tapi file model hilang, label wajib baseline."""
        with (
            patch.object(model_service, "USE_TRAINED_MODEL", True),
            patch.object(model_service, "MODEL_PATH", "models/tidak_ada_xgb.json"),
            patch.object(model_service, "_CACHED_MODEL", None),
        ):
            res = model_service.predict_traffic(horizon=10)
            self.assertEqual(res["model_status"], "baseline")
            self.assertEqual(res["model_info"]["mode"], "baseline")
            self.assertNotIn("xgboost", res["model_info"]["name"].lower())
            self.assertTrue(bool(res["model_info"]["fallback_reason"]))
            self.assertEqual(len(res["predictions"]), 2)  # +5 dan +10 menit

    def test_08_minute_level_schema_and_horizons(self) -> None:
        """Pastikan agregasi per menit >=180 baris, 4 kelas YOLO, & horizon 5/10/15."""
        stats = db_module.get_stats(self.test_db)
        self.assertGreaterEqual(stats["total_rows"], 180)

        cur = db_module.get_current_traffic(self.test_db)
        for col in ("motor", "mobil", "bus", "truk", "total", "kepadatan", "fps", "avg_confidence", "daily_max"):
            self.assertIn(col, cur)

        for hz in (5, 10, 15):
            r = self.client.get(f"/api/traffic/predict?horizon={hz}")
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertEqual(data["horizon_minutes"], hz)
            self.assertEqual(len(data["predictions"]), hz // 5)

        bad = self.client.get("/api/traffic/predict?horizon=7")
        self.assertEqual(bad.status_code, 400)

    def test_09_hls_proxy_rewrite_and_security(self) -> None:
        """Pastikan /hls_proxy rewrite fMP4 (#EXT-X-MAP), stream mp4, dan blok traversal."""
        # Tolak path traversal / ekstensi ilegal
        for bad_name in ("..index.m3u8", "secret.env", "evil.php", "a..b.mp4", "http://evil/x.m3u8"):
            resp = self.client.get(f"/hls_proxy/{bad_name}")
            self.assertIn(resp.status_code, (400, 404), f"Gagal menolak {bad_name}: {resp.status_code}")

        # Playlist rewriting termasuk #EXT-X-MAP:URI="..."
        sample_m3u8 = (
            "#EXTM3U\n"
            "#EXT-X-VERSION:7\n"
            '#EXT-X-MAP:URI="video1_init.mp4"\n'
            "#EXTINF:2.0,\n"
            "https://atcs-dishub.bandung.go.id:1990/SimpangLima/video1_seg100.mp4\n"
            "video1_seg101.mp4\n"
        )
        fake_pl_resp = MagicMock()
        fake_pl_resp.status_code = 200
        fake_pl_resp.text = sample_m3u8

        with patch.object(app_module._HLS_SESSION, "get", return_value=fake_pl_resp):
            r = self.client.get("/hls_proxy/video1_stream.m3u8")
            self.assertEqual(r.status_code, 200)
            self.assertIn("application/vnd.apple.mpegurl", r.content_type)
            self.assertEqual(r.headers.get("Cache-Control"), "no-store")
            body = r.get_data(as_text=True)
            self.assertIn('#EXT-X-MAP:URI="/hls_proxy/video1_init.mp4"', body)
            self.assertIn("/hls_proxy/video1_seg100.mp4", body)
            self.assertIn("/hls_proxy/video1_seg101.mp4", body)
            self.assertNotIn("https://atcs-dishub.bandung.go.id:1990", body)

        # Streaming pass-through mp4
        fake_seg_resp = MagicMock()
        fake_seg_resp.status_code = 200
        fake_seg_resp.headers = {"Content-Type": "video/mp4"}
        fake_seg_resp.iter_content.return_value = [b"\x00\x00\x00\x18ftyp", b"mp42data"]

        with patch.object(app_module._HLS_SESSION, "get", return_value=fake_seg_resp):
            r = self.client.get("/hls_proxy/video1_init.mp4")
            self.assertEqual(r.status_code, 200)
            self.assertIn("video/mp4", r.content_type)
            self.assertEqual(r.data, b"\x00\x00\x00\x18ftypmp42data")
            fake_seg_resp.close.assert_called_once()

        # Error upstream tidak boleh membocorkan teks exception mentah
        secret_err = "UPSTREAM_INTERNAL_TLS_SECRET_999"
        with patch.object(
            app_module._HLS_SESSION,
            "get",
            side_effect=app_module.requests.ConnectionError(secret_err),
        ):
            r = self.client.get("/hls_proxy/index.m3u8")
            self.assertEqual(r.status_code, 502)
            self.assertNotIn(secret_err, r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
