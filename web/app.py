"""Server Flask Dashboard Traffic Monitor — Simpang Lima, Jl. Asia Afrika (YOLO + XGBoost)."""

from __future__ import annotations

import csv
import io
import os
import re
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import requests
from flask import Flask, Response, jsonify, render_template, request, stream_with_context
from requests.adapters import HTTPAdapter

WEB_DIR = Path(__file__).resolve().parent
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from config import Config, get_public_camera_config
from database import get_current_traffic, get_history_traffic, get_stats, init_db
from services.model_service import get_xgb_status, predict_traffic
from services.yolo_service import (
    acquire_camera_reader,
    generate_mjpeg_from_reader,
    get_yolo_status,
)

# Pin upstream base ATCS Simpang Lima agar /hls_proxy bebas risiko SSRF.
HLS_PROXY_UPSTREAM_BASE = "https://atcs-dishub.bandung.go.id:1990/SimpangLima/"
HLS_PROXY_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.(m3u8|mp4|ts)$")
HLS_PROXY_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')

# Satu Session global agar koneksi HTTP/TLS ke port 1990 di-reuse antar segmen.
_HLS_SESSION = requests.Session()
_HLS_SESSION.headers.update(
    {
        "Referer": "https://atcs-dishub.bandung.go.id/",
        "User-Agent": "Mozilla/5.0 TrafficMonitor-AsiaAfrika/1.0",
    }
)
_HLS_ADAPTER = HTTPAdapter(pool_connections=4, pool_maxsize=16, max_retries=1)
_HLS_SESSION.mount("https://", _HLS_ADAPTER)
_HLS_SESSION.mount("http://", _HLS_ADAPTER)


def _is_valid_hls_filename(filename: str) -> bool:
    """Validasi ketat nama file HLS untuk mencegah path traversal & SSRF."""
    if not filename or ".." in filename or "/" in filename or "\\" in filename:
        return False
    return bool(HLS_PROXY_FILENAME_RE.match(filename))


def _rewrite_m3u8_uri(raw_uri: str) -> str:
    """Ubah URI segmen/playlist/init.mp4 ke `/hls_proxy/<basename>`."""
    cleaned = raw_uri.strip()
    if not cleaned:
        return cleaned
    parsed_path = urlsplit(cleaned).path
    basename = os.path.basename(parsed_path)
    if _is_valid_hls_filename(basename):
        return f"/hls_proxy/{basename}"
    return cleaned


def _rewrite_m3u8_playlist(text: str) -> str:
    """Tulis ulang seluruh baris non-komentar dan atribut URI=\"...\" (#EXT-X-MAP)."""
    out_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
        elif stripped.startswith("#"):
            rewritten = HLS_PROXY_URI_ATTR_RE.sub(
                lambda m: f'URI="{_rewrite_m3u8_uri(m.group(1))}"',
                line,
            )
            out_lines.append(rewritten)
        else:
            out_lines.append(_rewrite_m3u8_uri(stripped))
    return "\n".join(out_lines) + ("\n" if text.endswith("\n") else "")


def create_app() -> Flask:
    """Inisialisasi aplikasi Flask beserta database SQLite agregasi per menit."""
    app = Flask(
        __name__,
        template_folder=str(WEB_DIR / "templates"),
        static_folder=str(WEB_DIR / "static"),
    )
    app.config.from_object(Config)

    init_db()

    @app.route("/")
    def index():
        cfg = get_public_camera_config()
        cfg["yolo_status"] = get_yolo_status()
        return render_template(
            "dashboard.html",
            camera_config=cfg,
            refresh_interval=Config.REFRESH_INTERVAL_SEC,
        )

    @app.route("/api/health")
    def api_health():
        return jsonify(
            {
                "status": "ok",
                "stream_mode": Config.STREAM_MODE,
                "database": get_stats(),
                "yolo": get_yolo_status(),
                "xgboost": get_xgb_status(),
            }
        )

    @app.route("/api/config")
    def api_config():
        cfg = get_public_camera_config()
        cfg["yolo_status"] = get_yolo_status()
        return jsonify(cfg)

    @app.route("/api/traffic/current")
    def api_traffic_current():
        try:
            return jsonify(get_current_traffic())
        except Exception:
            app.logger.exception("Error pada GET /api/traffic/current")
            return jsonify({"error": "Gagal memuat data lalu lintas terkini."}), 500

    @app.route("/api/traffic/history")
    def api_traffic_history():
        try:
            date_str = request.args.get("date")
            range_str = request.args.get("range", "24h")
            status = request.args.get("status")
            source = request.args.get("source")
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
                source=source,
                sort_by=sort_by,
                search=search,
                page=page,
                per_page=per_page,
            )
            return jsonify(result)
        except Exception:
            app.logger.exception("Error pada GET /api/traffic/history")
            return jsonify({"error": "Gagal memuat data historis."}), 500

    @app.route("/api/traffic/predict")
    def api_traffic_predict():
        try:
            horizon_raw = request.args.get("horizon", "15")
            if not horizon_raw.isdigit():
                return (
                    jsonify(
                        {
                            "error": "Parameter 'horizon' hanya mendukung nilai 0, 15, 30, atau 60 (menit)."
                        }
                    ),
                    400,
                )
            horizon = int(horizon_raw)
            if horizon not in {0, 15, 30, 60}:
                return (
                    jsonify(
                        {
                            "error": "Parameter 'horizon' hanya mendukung nilai 0, 15, 30, atau 60 (menit)."
                        }
                    ),
                    400,
                )
            return jsonify(predict_traffic(horizon=horizon))
        except Exception:
            app.logger.exception("Error pada GET /api/traffic/predict")
            return jsonify({"error": "Gagal menjalankan prediksi lalu lintas."}), 500

    @app.route("/api/traffic/export")
    def api_traffic_export():
        try:
            date_str = request.args.get("date")
            range_str = request.args.get("range", "24h")
            status = request.args.get("status")
            source = request.args.get("source")
            sort_by = request.args.get("sort", "timestamp_desc")
            search = request.args.get("search")

            result = get_history_traffic(
                date_str=date_str,
                range_str=range_str,
                status=status,
                source=source,
                sort_by=sort_by,
                search=search,
            )

            output = io.StringIO()
            output.write("\ufeff")
            writer = csv.writer(output)
            writer.writerow(
                [
                    "Timestamp",
                    "Hari",
                    "Motor",
                    "Mobil",
                    "Bus",
                    "Truk",
                    "Ambulance",
                    "Total Kendaraan",
                    "Kepadatan",
                    "Status Label",
                    "FPS",
                    "Avg Confidence",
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
                        row["bus"],
                        row["truk"],
                        row["ambulance"],
                        row["total"],
                        row["kepadatan"],
                        row["status_label"],
                        row["fps"],
                        row["avg_confidence"],
                        row["source"],
                        row["note"],
                    ]
                )

            date_tag = date_str if date_str else (range_str or "all")
            status_tag = (
                f"_{status.strip().lower()}" if status and status.strip() else ""
            )
            filename = f"traffic_simpang_lima_{date_tag}{status_tag}.csv"

            return Response(
                output.getvalue(),
                mimetype="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "Cache-Control": "no-store",
                },
            )
        except Exception:
            app.logger.exception("Error pada GET /api/traffic/export")
            return jsonify({"error": "Gagal mengekspor data CSV."}), 500

    @app.route("/hls_proxy/<filename>")
    def hls_proxy(filename: str):
        """Pass-through HLS fMP4 proxy (ZERO OpenCV decode/re-encode, nol CORS)."""
        if not _is_valid_hls_filename(filename):
            return jsonify({"error": "Nama file HLS tidak valid."}), 400

        upstream_url = f"{HLS_PROXY_UPSTREAM_BASE}{filename}"
        is_playlist = filename.lower().endswith(".m3u8")

        if is_playlist:
            try:
                upstream = _HLS_SESSION.get(upstream_url, timeout=(5, 10))
                if upstream.status_code >= 400:
                    app.logger.warning(
                        "Upstream HLS playlist gagal (%s) untuk %s",
                        upstream.status_code,
                        filename,
                    )
                    return jsonify({"error": "Playlist HLS tidak tersedia."}), 502
                rewritten = _rewrite_m3u8_playlist(upstream.text)
                return Response(
                    rewritten,
                    mimetype="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-store"},
                )
            except requests.RequestException:
                app.logger.exception("Error upstream saat memuat playlist %s", filename)
                return jsonify({"error": "Gagal terhubung ke server CCTV ATCS."}), 502
            except Exception:
                app.logger.exception("Error tak terduga pada /hls_proxy/%s", filename)
                return jsonify({"error": "Gagal memproses playlist HLS."}), 500

        # Streaming byte mentah untuk segmen fMP4 (.mp4) atau MPEG-TS (.ts)
        upstream = None
        try:
            upstream = _HLS_SESSION.get(upstream_url, stream=True, timeout=(5, 15))
            if upstream.status_code >= 400:
                status_code = 502 if upstream.status_code >= 500 else 503
                upstream.close()
                return jsonify({"error": "Segmen video CCTV tidak tersedia."}), status_code

            default_mime = "video/mp4" if filename.lower().endswith(".mp4") else "video/mp2t"
            content_type = upstream.headers.get("Content-Type") or default_mime

            def generate_bytes():
                try:
                    for chunk in upstream.iter_content(chunk_size=65536):
                        if chunk:
                            yield chunk
                except requests.RequestException:
                    app.logger.warning("Stream segmen %s terputus di tengah transfer.", filename)
                finally:
                    upstream.close()

            cache_header = "public, max-age=15"
            return Response(
                stream_with_context(generate_bytes()),
                mimetype=content_type,
                headers={"Cache-Control": cache_header},
            )
        except requests.RequestException:
            if upstream is not None:
                upstream.close()
            app.logger.exception("Error upstream saat streaming segmen %s", filename)
            return jsonify({"error": "Gagal terhubung ke server CCTV ATCS."}), 502
        except Exception:
            if upstream is not None:
                upstream.close()
            app.logger.exception("Error tak terduga saat streaming /hls_proxy/%s", filename)
            return jsonify({"error": "Gagal mengalirkan segmen video."}), 500

    @app.route("/video_feed")
    def video_feed():
        """Endpoint MJPEG real-time (`?overlay=1|0`) via LiveCameraReader (OpenCV + YOLO).

        Pengecekan `is_opened()` dilakukan SEBELUM mengembalikan Response streaming
        agar kegagalan sumber selalu menghasilkan HTTP 503 JSON (bukan HTTP 200 kosong).
        """
        overlay_param = request.args.get("overlay", "1").strip().lower()
        overlay = overlay_param not in {"0", "false", "no", "off"}

        source = Config.CAMERA_MJPEG_SOURCE or Config.CAMERA_SOURCE_URL
        reader, err_msg = acquire_camera_reader(source)
        if reader is None or not reader.is_opened():
            return jsonify({"error": err_msg or "Stream kamera tidak tersedia."}), 503

        return Response(
            generate_mjpeg_from_reader(reader, overlay=overlay),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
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
    print("=" * 64)
    print("Traffic Monitor — Simpang Lima, Jl. Asia Afrika (YOLO + XGBoost)")
    print(f"Local URL : http://127.0.0.1:{Config.PORT}")
    print(f"LAN / HP  : http://{local_ip}:{Config.PORT}")
    print(f"Stream    : {Config.STREAM_MODE.upper()} | Interval Poll: {Config.REFRESH_INTERVAL_SEC}s")
    print("=" * 64)
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG, threaded=True)
