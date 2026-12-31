"""Server Flask untuk Dashboard Monitoring & Prediksi Lalu Lintas Jl. Asia Afrika."""

from __future__ import annotations

import csv
import io
import socket
import sys
from pathlib import Path
from typing import Generator

from flask import Flask, Response, jsonify, render_template, request

# Pastikan import lokal berjalan baik ketika dijalankan dari root repo maupun dari folder web/
WEB_DIR = Path(__file__).resolve().parent
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from config import Config, get_public_camera_config
from database import get_current_traffic, get_history_traffic, get_stats, init_db
from services.model_service import predict_traffic


def create_app() -> Flask:
    """Inisialisasi aplikasi Flask beserta database SQLite."""
    app = Flask(
        __name__,
        template_folder=str(WEB_DIR / "templates"),
        static_folder=str(WEB_DIR / "static"),
    )
    app.config.from_object(Config)

    # Buat tabel & seed data awal bila kosong
    init_db()

    @app.route("/")
    def index():
        camera_config = get_public_camera_config()
        return render_template(
            "dashboard.html",
            camera_config=camera_config,
            refresh_interval=Config.REFRESH_INTERVAL_SEC,
        )

    @app.route("/api/health")
    def api_health():
        return jsonify(
            {
                "status": "ok",
                "camera_mode": Config.CAMERA_MODE,
                "database": get_stats(),
            }
        )

    @app.route("/api/config")
    def api_config():
        return jsonify(get_public_camera_config())

    @app.route("/api/traffic/current")
    def api_traffic_current():
        try:
            data = get_current_traffic()
            return jsonify(data)
        except Exception as exc:
            return jsonify({"error": f"Gagal memuat data terkini: {exc}"}), 500

    @app.route("/api/traffic/history")
    def api_traffic_history():
        try:
            date_str = request.args.get("date")
            range_str = request.args.get("range", "24h")
            status = request.args.get("status")
            sort_by = request.args.get("sort", "timestamp_desc")
            search = request.args.get("search")

            page_raw = request.args.get("page")
            per_page_raw = request.args.get("per_page")
            page = int(page_raw) if page_raw and page_raw.isdigit() else None
            per_page = (
                int(per_page_raw) if per_page_raw and per_page_raw.isdigit() else None
            )

            result = get_history_traffic(
                date_str=date_str,
                range_str=range_str,
                status=status,
                sort_by=sort_by,
                search=search,
                page=page,
                per_page=per_page,
            )
            return jsonify(result)
        except Exception as exc:
            return jsonify({"error": f"Gagal memuat data historis: {exc}"}), 500

    @app.route("/api/traffic/predict")
    def api_traffic_predict():
        try:
            hours_raw = request.args.get("hours", "1")
            hours = int(hours_raw) if hours_raw.isdigit() else 1
            if hours not in {1, 3, 6}:
                return (
                    jsonify(
                        {
                            "error": "Parameter 'hours' hanya mendukung nilai 1, 3, atau 6."
                        }
                    ),
                    400,
                )
            result = predict_traffic(hours=hours)
            return jsonify(result)
        except Exception as exc:
            return jsonify({"error": f"Gagal menjalankan prediksi: {exc}"}), 500

    @app.route("/api/traffic/export")
    def api_traffic_export():
        try:
            date_str = request.args.get("date")
            range_str = request.args.get("range", "24h")
            status = request.args.get("status")
            sort_by = request.args.get("sort", "timestamp_desc")
            search = request.args.get("search")

            result = get_history_traffic(
                date_str=date_str,
                range_str=range_str,
                status=status,
                sort_by=sort_by,
                search=search,
            )

            output = io.StringIO()
            # UTF-8 BOM agar karakter rapi saat dibuka di Microsoft Excel
            output.write("\ufeff")
            writer = csv.writer(output)
            writer.writerow(
                [
                    "Timestamp",
                    "Hari",
                    "Motor",
                    "Mobil",
                    "Kendaraan Besar",
                    "Total Kendaraan",
                    "Status Kepadatan",
                    "Sumber",
                    "Catatan",
                ]
            )
            for row in result["data"]:
                writer.writerow(
                    [
                        row["timestamp"],
                        row["day_name"],
                        row["motor"],
                        row["mobil"],
                        row["kendaraan_besar"],
                        row["total"],
                        row["status"],
                        row["source"],
                        row["note"],
                    ]
                )

            date_tag = date_str if date_str else (range_str or "all")
            status_tag = f"_{status.lower()}" if status else ""
            filename = f"traffic_asia_afrika_{date_tag}{status_tag}.csv"

            return Response(
                output.getvalue(),
                mimetype="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "Cache-Control": "no-store",
                },
            )
        except Exception as exc:
            return jsonify({"error": f"Gagal mengekspor CSV: {exc}"}), 500

    @app.route("/video_feed")
    def video_feed():
        """Endpoint MJPEG (OpenCV) untuk mode CAMERA_MODE='mjpeg'.

        Jika OpenCV belum terpasang atau CAMERA_MJPEG_SOURCE kosong,
        kembalikan 503 agar frontend otomatis berpindah ke video cadangan / simulasi.
        """
        source = Config.CAMERA_MJPEG_SOURCE
        if not source:
            return (
                jsonify(
                    {
                        "error": "CAMERA_MJPEG_SOURCE belum dikonfigurasi di web/config.py atau .env"
                    }
                ),
                503,
            )
        try:
            import cv2  # type: ignore
        except ImportError:
            return (
                jsonify(
                    {
                        "error": "OpenCV (opencv-python-headless) belum terpasang untuk mode MJPEG."
                    }
                ),
                503,
            )

        cap_source: int | str = int(source) if source.isdigit() else source

        def generate() -> Generator[bytes, None, None]:
            cap = cv2.VideoCapture(cap_source)
            try:
                while cap.isOpened():
                    ok, frame = cap.read()
                    if not ok:
                        break
                    ok_enc, buf = cv2.imencode(".jpg", frame)
                    if not ok_enc:
                        continue
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n\r\n"
                        + buf.tobytes()
                        + b"\r\n"
                    )
            finally:
                cap.release()

        return Response(
            generate(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )

    return app


def _detect_local_ip() -> str:
    """Deteksi IP lokal LAN agar mudah diuji lewat HP pada WiFi yang sama."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


app = create_app()


if __name__ == "__main__":
    local_ip = _detect_local_ip()
    print("=" * 60)
    print("Traffic Monitor — Jl. Asia Afrika, Bandung")
    print(f"Local URL : http://127.0.0.1:{Config.PORT}")
    print(f"LAN / HP  : http://{local_ip}:{Config.PORT}")
    print(f"CCTV Mode : {Config.CAMERA_MODE.upper()}")
    print("=" * 60)
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG, threaded=True)
