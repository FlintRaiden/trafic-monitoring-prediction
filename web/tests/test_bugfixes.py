"""Unit tests untuk seluruh perbaikan Graphify PR #1, HLS proxy, YOLO 5-kelas, & 4-status 15m."""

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
    """Kumpulan pengujian regresi & integrasi YOLO best.pt + Traffic.csv 4-status."""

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
                ambulance INTEGER NOT NULL DEFAULT 0,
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
        self.assertEqual(cur["ambulance"], 0)
        self.assertEqual(cur["kepadatan"], "low")

    def test_03_history_status_case_and_alias_normalization(self) -> None:
        """#8 [P2]: Filter status menormalisasi huruf besar/kecil & alias ID/EN."""
        r_low = db_module.get_history_traffic(range_str="all", status="HIGH", db_path=self.test_db)
        r_alias = db_module.get_history_traffic(range_str="all", status="  Padat ", db_path=self.test_db)
        r_heavy = db_module.get_history_traffic(range_str="all", status="Macet", db_path=self.test_db)
        r_low2 = db_module.get_history_traffic(range_str="all", status="SEPI", db_path=self.test_db)
        r_norm = db_module.get_history_traffic(range_str="all", status="lancar", db_path=self.test_db)

        self.assertEqual(r_low["pagination"]["total_items"], r_alias["pagination"]["total_items"])
        self.assertEqual(r_low["filters"]["status"], "high")
        self.assertEqual(r_heavy["filters"]["status"], "heavy")
        self.assertEqual(r_low2["filters"]["status"], "low")
        self.assertEqual(r_norm["filters"]["status"], "normal")
        for row in r_low["data"]:
            self.assertEqual(row["kepadatan"], "high")
        for row in r_heavy["data"]:
            self.assertEqual(row["kepadatan"], "heavy")

    def test_04_history_search_escapes_like_wildcards(self) -> None:
        """#9 [P2]: Karakter \\, %, dan _ pada search tidak boleh menjadi wildcard SQL."""
        conn = db_module.get_connection(self.test_db)
        conn.execute(
            """
            INSERT INTO traffic_logs
                (timestamp, motor, mobil, bus, truk, ambulance, total, kepadatan, fps, avg_confidence, source, note)
            VALUES
                ('2099-01-01 10:00:00', 10, 20, 4, 2, 1, 37, 'low', 22.0, 0.85, 'yolo', 'Ok 100% uji_khusus path\\a'),
                ('2099-01-01 10:15:00', 12, 22, 4, 2, 0, 40, 'low', 22.0, 0.85, 'yolo', 'Catatan normal tanpa simbol');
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

        self.assertEqual(
            db_module.get_history_traffic(range_str="all", search="%", db_path=self.test_db)["pagination"]["total_items"],
            1,
        )
        self.assertEqual(
            db_module.get_history_traffic(range_str="all", search="_", db_path=self.test_db)["pagination"]["total_items"],
            1,
        )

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

        reader = yolo_service.LiveCameraReader("rtsp://offline/cam")
        with patch.dict(sys.modules, {"cv2": fake_cv2}):
            ok, err = reader.open()
            self.assertFalse(ok)
            self.assertFalse(reader.is_opened())
            self.assertTrue(bool(err))

        with patch.object(yolo_service, "_CACHED_YOLO", None):
            st = yolo_service.get_yolo_status()
            self.assertNotEqual(st["stream_label"], "YOLO LIVE")
            self.assertEqual(len(st["classes"]), 5)
            self.assertIn("Ambulance", st["classes"])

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
            r = self.client.get("/api/traffic/predict?horizon=15")
            self.assertEqual(r.status_code, 500)
            self.assertNotIn(secret_msg, r.get_data(as_text=True))

        with patch.object(app_module, "get_history_traffic", side_effect=RuntimeError(secret_msg)):
            r = self.client.get("/api/traffic/export")
            self.assertEqual(r.status_code, 500)
            self.assertNotIn(secret_msg, r.get_data(as_text=True))

    def test_07_predict_never_claims_xgboost_when_model_unavailable(self) -> None:
        """#12 [P2]: Saat USE_TRAINED_MODEL=True tapi model hilang, label wajib baseline."""
        with (
            patch.object(model_service, "USE_TRAINED_MODEL", True),
            patch.object(model_service, "MODEL_PATH", "models/tidak_ada_xgb.json"),
            patch.object(model_service, "_CACHED_MODEL", None),
        ):
            res = model_service.predict_traffic(horizon=30)
            self.assertEqual(res["model_status"], "baseline")
            self.assertEqual(res["model_info"]["mode"], "baseline")
            self.assertNotIn("xgboost", res["model_info"]["name"].lower())
            self.assertTrue(bool(res["model_info"]["fallback_reason"]))
            self.assertEqual(len(res["predictions"]), 2)  # +15 dan +30 menit

    def test_08_15m_schema_yolo_results_and_horizons(self) -> None:
        """Pastikan skema 15m >=180 baris, 4 status, 5 kelas, results.csv, & horizon 15/30/45."""
        stats = db_module.get_stats(self.test_db)
        self.assertGreaterEqual(stats["total_rows"], 180)

        cur = db_module.get_current_traffic(self.test_db)
        for col in ("motor", "mobil", "bus", "truk", "ambulance", "total", "kepadatan", "status_label", "fps", "avg_confidence", "daily_max"):
            self.assertIn(col, cur)
        self.assertIn(cur["kepadatan"], ("low", "normal", "heavy", "high"))

        # Verifikasi pembacaan metrik asli runs/detect/train/results.csv
        metrics = config_module.get_yolo_training_metrics()
        self.assertIsNotNone(metrics)
        self.assertGreater(metrics["epoch"], 0)
        self.assertIsNotNone(metrics["map50"])

        for hz in (0, 15, 30, 60):
            r = self.client.get(f"/api/traffic/predict?horizon={hz}")
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertEqual(data["horizon_minutes"], hz)
            expected_len = 1 if hz in (0, 15) else (2 if hz == 30 else 3)
            self.assertEqual(len(data["predictions"]), expected_len)
            self.assertIn("CarCount", data["model_info"]["feature_columns"])
            self.assertIn("Total_lag1", data["model_info"]["feature_columns"])

        bad = self.client.get("/api/traffic/predict?horizon=45")
        self.assertEqual(bad.status_code, 400)

    def test_09_hls_proxy_rewrite_and_security(self) -> None:
        """Pastikan /hls_proxy rewrite fMP4 (#EXT-X-MAP), stream mp4, dan blok traversal."""
        for bad_name in ("..index.m3u8", "secret.env", "evil.php", "a..b.mp4"):
            resp = self.client.get(f"/hls_proxy/{bad_name}")
            self.assertIn(resp.status_code, (400, 404))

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
            body = r.get_data(as_text=True)
            self.assertIn('#EXT-X-MAP:URI="/hls_proxy/video1_init.mp4"', body)
            self.assertIn("/hls_proxy/video1_seg100.mp4", body)
            self.assertIn("/hls_proxy/video1_seg101.mp4", body)

        fake_seg_resp = MagicMock()
        fake_seg_resp.status_code = 200
        fake_seg_resp.headers = {"Content-Type": "video/mp4"}
        fake_seg_resp.iter_content.return_value = [b"\x00\x00\x00\x18ftyp", b"mp42data"]

        with patch.object(app_module._HLS_SESSION, "get", return_value=fake_seg_resp):
            r = self.client.get("/hls_proxy/video1_init.mp4")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data, b"\x00\x00\x00\x18ftypmp42data")
            fake_seg_resp.close.assert_called_once()

        secret_err = "UPSTREAM_INTERNAL_TLS_SECRET_999"
        with patch.object(
            app_module._HLS_SESSION,
            "get",
            side_effect=app_module.requests.ConnectionError(secret_err),
        ):
            r = self.client.get("/hls_proxy/index.m3u8")
            self.assertEqual(r.status_code, 502)
            self.assertNotIn(secret_err, r.get_data(as_text=True))

    def test_10_yolo_class_mapping_case_insensitive_5_classes(self) -> None:
        """Pastikan 5 kelas data.yaml terpetakan case-insensitive termasuk Ambulance."""
        for raw, expected in (
            ("Ambulance", "ambulance"),
            ("AMBULANCE", "ambulance"),
            ("Bus", "bus"),
            ("Car", "mobil"),
            ("Motorcycle", "motor"),
            ("Truck", "truk"),
        ):
            self.assertEqual(yolo_service.YOLO_CLASS_MAP.get(raw.lower()), expected)


    def test_11_xgb_lalin_joblib_loads_and_predicts(self) -> None:
        """Pastikan xgb_lalin.joblib termuat dengan benar dan mengembalikan label XGBoost."""
        with patch.object(model_service, "_CACHED_MODEL", None):
            status = model_service.get_xgb_status()
            self.assertTrue(status["model_file_exists"])
            self.assertTrue(status["loaded"])
            self.assertEqual(status["model_source"], "XGBoost")
            self.assertEqual(status["horizons"], [0, 15, 30, 60])
            self.assertEqual(status["feature_count"], 13)

            valid_classes = set(status["classes"])
            self.assertEqual(valid_classes, {"low", "normal", "high", "heavy"})

            for hz in (0, 15, 30, 60):
                res = model_service.predict_traffic(horizon=hz)
                self.assertEqual(res["model_source"], "XGBoost")
                self.assertEqual(res["model_status"], "xgboost")
                self.assertIn(res["target"]["kepadatan"], valid_classes)
                self.assertIsInstance(res["target"]["probabilities"], dict)
                self.assertAlmostEqual(
                    sum(res["target"]["probabilities"].values()), 1.0, places=2
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
