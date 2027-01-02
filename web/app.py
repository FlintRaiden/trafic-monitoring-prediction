"""Server Flask Dashboard Traffic Monitor — Multi-CCTV (YOLO + XGBoost)."""

from __future__ import annotations

import csv
import io
import os
import re
import socket
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import requests
from flask import Flask, Response, jsonify, render_template, request, stream_with_context
from requests.adapters import HTTPAdapter

WEB_DIR = Path(__file__).resolve().parent
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from config import (
    Config,
    detect_stream_type,
    get_public_camera_config,
    sanitize_stream_url,
    to_youtube_embed_url,
    validate_stream_url,
)
from database import (
    delete_camera,
    get_camera,
    get_current_traffic,
    get_history_traffic,
    get_stats,
    init_db,
    list_cameras,
    upsert_camera,
)
from services.model_service import get_xgb_status, predict_traffic
from services.yolo_service import (
    acquire_camera_reader,
    flush_active_slot,
    generate_mjpeg_from_reader,
    get_live_analysis,
    get_yolo_status,
    start_background_analysis,
    stop_background_analysis,
)

# Pin upstream base ATCS Simpang Lima agar /hls_proxy/<filename> bebas risiko SSRF.
HLS_PROXY_UPSTREAM_BASE = "https://atcs-dishub.bandung.go.id:1990/SimpangLima/"
HLS_PROXY_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.(m3u8|mp4|ts)$")
HLS_PROXY_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')

# Satu Session global agar koneksi HTTP/TLS di-reuse antar segmen.
_HLS_SESSION = requests.Session()
_HLS_SESSION.headers.update(
    {
        "Referer": "https://atcs-dishub.bandung.go.id/",
        "User-Agent": "Mozilla/5.0 TrafficMonitor-AsiaAfrika/1.0",
    }
)
_HLS_ADAPTER = HTTPAdapter(pool_connections=6, pool_maxsize=20, max_retries=0)
_HLS_SESSION.mount("https://", _HLS_ADAPTER)
_HLS_SESSION.mount("http://", _HLS_ADAPTER)

_ACTIVE_CAM_LOCK = threading.Lock()
_ACTIVE_CAM_ID: str = Config.CAMERA_ID


def _get_active_camera_record() -> dict[str, Any]:
    with _ACTIVE_CAM_LOCK:
        cid = _ACTIVE_CAM_ID
    cam = get_camera(cid)
    if cam is not None:
        if cam.get("is_default"):
            cam["raw_url"] = Config.CAMERA_SOURCE_URL
            cam["url"] = sanitize_stream_url(Config.CAMERA_SOURCE_URL) or Config.CAMERA_SOURCE_URL
        return cam
    default_cam = get_camera(Config.CAMERA_ID)
    if default_cam is not None:
        default_cam["raw_url"] = Config.CAMERA_SOURCE_URL
        default_cam["url"] = sanitize_stream_url(Config.CAMERA_SOURCE_URL) or Config.CAMERA_SOURCE_URL
        return default_cam
    return {
        "id": Config.CAMERA_ID,
        "name": Config.CAMERA_NAME,
        "url": sanitize_stream_url(Config.CAMERA_SOURCE_URL),
        "raw_url": Config.CAMERA_SOURCE_URL,
        "stream_type": detect_stream_type(Config.CAMERA_SOURCE_URL),
        "location": Config.CAMERA_INFO.get("location", ""),
        "is_default": True,
        "created_at": "",
    }


def _set_active_camera_id(camera_id: str) -> None:
    global _ACTIVE_CAM_ID
    with _ACTIVE_CAM_LOCK:
        _ACTIVE_CAM_ID = camera_id


def _build_camera_runtime_config(cam: dict[str, Any]) -> dict[str, Any]:
    """Bangun konfigurasi publik lengkap untuk kamera yang sedang aktif."""
    cfg = get_public_camera_config()
    raw_url = cam.get("raw_url") or cam.get("url") or Config.CAMERA_SOURCE_URL
    safe_url = sanitize_stream_url(raw_url) or raw_url
    stream_type = cam.get("stream_type") or detect_stream_type(raw_url)
    is_default = bool(cam.get("is_default"))

    hls_proxy = ""
    youtube_embed = ""
    active_url = ""
    effective_mode = "fallback"

    if stream_type == "youtube":
        youtube_embed = to_youtube_embed_url(raw_url) or safe_url
        active_url = youtube_embed
        effective_mode = "youtube"
    elif stream_type == "hls":
        if is_default and (
            raw_url.startswith(HLS_PROXY_UPSTREAM_BASE)
            or "atcs-dishub.bandung.go.id" in raw_url
        ):
            hls_proxy = "/hls_proxy/index.m3u8"
        else:
            hls_proxy = f"/hls_proxy_dynamic?url={quote(raw_url, safe='')}"
        active_url = hls_proxy
        effective_mode = "hls"
    elif stream_type in {"rtsp", "mjpeg", "video"}:
        active_url = f"/video_feed?camera_id={quote(cam['id'], safe='')}"
        effective_mode = "mjpeg"

    cfg["active_camera"] = {
        "id": cam["id"],
        "name": cam["name"],
        "url": safe_url,
        "stream_type": stream_type,
        "location": cam.get("location", ""),
        "is_default": is_default,
    }
    cfg["camera_info"] = {
        **cfg["camera_info"],
        "id": cam["id"],
        "name": cam["name"],
        "location": cam.get("location") or cfg["camera_info"].get("location", ""),
    }
    cfg["mode"] = effective_mode
    cfg["camera_source_url"] = safe_url
    cfg["hls_url"] = safe_url if stream_type == "hls" else sanitize_stream_url(Config.CAMERA_HLS_URL)
    cfg["hls_proxy_url"] = hls_proxy
    cfg["youtube_url"] = youtube_embed or sanitize_stream_url(Config.CAMERA_YOUTUBE_URL)
    cfg["mjpeg_url"] = f"/video_feed?camera_id={quote(cam['id'], safe='')}"
    cfg["active_stream_url"] = active_url
    cfg["has_live_source"] = bool(active_url)
    cfg["yolo_status"] = get_yolo_status()
    cfg["cameras"] = list_cameras()
    return cfg


def _is_valid_hls_filename(filename: str) -> bool:
    """Validasi ketat nama file HLS untuk mencegah path traversal & SSRF."""
    if not filename or ".." in filename or "/" in filename or "\\" in filename:
        return False
    return bool(HLS_PROXY_FILENAME_RE.match(filename))


def _rewrite_m3u8_uri(raw_uri: str) -> str:
    """Ubah URI segmen/playlist/init.mp4 Simpang Lima ke `/hls_proxy/<basename>`."""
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


def _rewrite_dynamic_m3u8_uri(raw_uri: str, base_url: str) -> str:
    """Tulis ulang URI segmen/playlist kamera dinamis ke `/hls_proxy_dynamic?url=...`."""
    cleaned = raw_uri.strip()
    if not cleaned:
        return cleaned
    abs_url = urljoin(base_url, cleaned)
    ok, valid_url, _ = validate_stream_url(abs_url, allow_schemes={"http", "https"})
    if not ok:
        return cleaned
    return f"/hls_proxy_dynamic?url={quote(valid_url, safe='')}"


def _rewrite_dynamic_m3u8_playlist(text: str, base_url: str) -> str:
    out_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
        elif stripped.startswith("#"):
            rewritten = HLS_PROXY_URI_ATTR_RE.sub(
                lambda m: f'URI="{_rewrite_dynamic_m3u8_uri(m.group(1), base_url)}"',
                line,
            )
            out_lines.append(rewritten)
        else:
            out_lines.append(_rewrite_dynamic_m3u8_uri(stripped, base_url))
    return "\n".join(out_lines) + ("\n" if text.endswith("\n") else "")


def _resolve_req_camera_id() -> str:
    raw = (request.args.get("camera_id") or "").strip()
    if raw:
        return raw
    return _get_active_camera_record()["id"]


def create_app() -> Flask:
    """Inisialisasi aplikasi Flask beserta database SQLite multi-kamera."""
    app = Flask(
        __name__,
        template_folder=str(WEB_DIR / "templates"),
        static_folder=str(WEB_DIR / "static"),
    )
    app.config.from_object(Config)

    init_db()

    @app.route("/")
    def index():
        active_cam = _get_active_camera_record()
        cfg = _build_camera_runtime_config(active_cam)
        return render_template(
            "dashboard.html",
            camera_config=cfg,
            refresh_interval=Config.REFRESH_INTERVAL_SEC,
        )

    @app.route("/api/health")
    def api_health():
        cam_id = _resolve_req_camera_id()
        return jsonify(
            {
                "status": "ok",
                "stream_mode": Config.STREAM_MODE,
                "active_camera_id": cam_id,
                "database": get_stats(camera_id=cam_id),
                "yolo": get_yolo_status(),
                "xgboost": get_xgb_status(),
            }
        )

    @app.route("/api/config")
    def api_config():
        return jsonify(_build_camera_runtime_config(_get_active_camera_record()))

    # =========================================================================
    # Multi-CCTV Management & Live YOLO Analysis Endpoints
    # =========================================================================
    @app.route("/api/cameras", methods=["GET"])
    def api_cameras_list():
        active_cam = _get_active_camera_record()
        return jsonify(
            {
                "active_camera_id": active_cam["id"],
                "cameras": list_cameras(),
            }
        )

    @app.route("/api/cameras", methods=["POST"])
    def api_cameras_add():
        payload = request.get_json(silent=True) or {}
        raw_url = str(payload.get("url") or "").strip()
        name = str(payload.get("name") or "").strip()
        location = str(payload.get("location") or "").strip()
        activate = bool(payload.get("activate", True))

        ok, valid_url, err = validate_stream_url(raw_url)
        if not ok:
            return jsonify({"error": err}), 400

        cam = upsert_camera(url=valid_url, name=name or None, location=location)
        if activate:
            _set_active_camera_id(cam["id"])

        return (
            jsonify(
                {
                    "camera": {
                        "id": cam["id"],
                        "name": cam["name"],
                        "url": sanitize_stream_url(cam["url"]) or cam["url"],
                        "stream_type": cam["stream_type"],
                        "location": cam.get("location", ""),
                        "is_default": cam["is_default"],
                    },
                    "config": _build_camera_runtime_config(_get_active_camera_record()),
                }
            ),
            201,
        )

    @app.route("/api/cameras/<camera_id>", methods=["DELETE"])
    def api_cameras_delete(camera_id: str):
        ok, msg = delete_camera(camera_id)
        if not ok:
            return jsonify({"error": msg}), 400
        if _get_active_camera_record()["id"] == camera_id:
            _set_active_camera_id(Config.CAMERA_ID)
        return jsonify(
            {
                "message": msg,
                "config": _build_camera_runtime_config(_get_active_camera_record()),
            }
        )

    @app.route("/api/camera/active", methods=["GET", "POST"])
    def api_camera_active():
        if request.method == "GET":
            return jsonify(_build_camera_runtime_config(_get_active_camera_record()))

        payload = request.get_json(silent=True) or {}
        cam_id = str(payload.get("camera_id") or "").strip()
        raw_url = str(payload.get("url") or "").strip()
        name = str(payload.get("name") or "").strip()
        location = str(payload.get("location") or "").strip()

        target_cam = None
        if cam_id:
            target_cam = get_camera(cam_id)
            if not target_cam:
                return jsonify({"error": "Kamera tidak ditemukan."}), 404
        elif raw_url:
            ok, valid_url, err = validate_stream_url(raw_url)
            if not ok:
                return jsonify({"error": err}), 400
            target_cam = upsert_camera(url=valid_url, name=name or None, location=location)
        else:
            return jsonify({"error": "Berikan camera_id atau url CCTV."}), 400

        # Jika background analyzer sedang jalan untuk kamera lain, hentikan rapi
        prev = _get_active_camera_record()
        if prev["id"] != target_cam["id"]:
            snap = get_live_analysis()
            if snap.get("running"):
                stop_background_analysis(flush_partial=True)

        _set_active_camera_id(target_cam["id"])
        return jsonify(_build_camera_runtime_config(target_cam))

    @app.route("/api/camera/live-status", methods=["GET"])
    def api_camera_live_status():
        return jsonify(
            {
                "active_camera_id": _get_active_camera_record()["id"],
                "analysis": get_live_analysis(),
            }
        )

    @app.route("/api/camera/analyze", methods=["POST"])
    def api_camera_analyze():
        payload = request.get_json(silent=True) or {}
        cam_id = str(payload.get("camera_id") or "").strip()
        raw_url = str(payload.get("url") or "").strip()

        if raw_url:
            ok, valid_url, err = validate_stream_url(raw_url)
            if not ok:
                return jsonify({"error": err}), 400
            cam = upsert_camera(
                url=valid_url,
                name=str(payload.get("name") or "").strip() or None,
                location=str(payload.get("location") or "").strip(),
            )
            _set_active_camera_id(cam["id"])
        elif cam_id:
            cam = get_camera(cam_id)
            if not cam:
                return jsonify({"error": "Kamera tidak ditemukan."}), 404
            _set_active_camera_id(cam["id"])
        else:
            cam = _get_active_camera_record()

        source_url = cam.get("raw_url") or cam.get("url") or Config.CAMERA_SOURCE_URL
        ok_start, err_msg = start_background_analysis(source_url, camera_id=cam["id"])
        if not ok_start:
            return (
                jsonify(
                    {
                        "error": err_msg or "Gagal memulai analisis YOLO.",
                        "analysis": get_live_analysis(),
                    }
                ),
                503,
            )
        return jsonify(
            {
                "status": "started",
                "camera_id": cam["id"],
                "analysis": get_live_analysis(),
            }
        )

    @app.route("/api/camera/stop", methods=["POST"])
    def api_camera_stop():
        saved = stop_background_analysis(flush_partial=True)
        return jsonify(
            {
                "status": "stopped",
                "saved_slot": saved,
                "analysis": get_live_analysis(),
            }
        )

    @app.route("/api/camera/flush-slot", methods=["POST"])
    def api_camera_flush_slot():
        saved = flush_active_slot()
        if saved is None:
            return (
                jsonify(
                    {
                        "error": "Belum ada frame deteksi YOLO pada slot aktif untuk disimpan."
                    }
                ),
                400,
            )
        return jsonify({"saved": saved, "analysis": get_live_analysis()})

    # =========================================================================
    # Traffic Data & Prediction Endpoints (per camera_id)
    # =========================================================================
    @app.route("/api/traffic/current")
    def api_traffic_current():
        try:
            cam_id = _resolve_req_camera_id()
            data = get_current_traffic(camera_id=cam_id)
            data["camera_id"] = cam_id
            return jsonify(data)
        except Exception:
            app.logger.exception("Error pada GET /api/traffic/current")
            return jsonify({"error": "Gagal memuat data lalu lintas terkini."}), 500

    @app.route("/api/traffic/history")
    def api_traffic_history():
        try:
            cam_id = _resolve_req_camera_id()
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
                camera_id=cam_id,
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
            cam_id = _resolve_req_camera_id()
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
            return jsonify(predict_traffic(horizon=horizon, camera_id=cam_id))
        except Exception:
            app.logger.exception("Error pada GET /api/traffic/predict")
            return jsonify({"error": "Gagal menjalankan prediksi lalu lintas."}), 500

    @app.route("/api/traffic/export")
    def api_traffic_export():
        try:
            cam_id = _resolve_req_camera_id()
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
                camera_id=cam_id,
            )

            output = io.StringIO()
            output.write("\ufeff")
            writer = csv.writer(output)
            writer.writerow(
                [
                    "Camera ID",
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
                        row.get("camera_id", cam_id),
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
            safe_cam = re.sub(r"[^A-Za-z0-9_-]", "_", cam_id)
            filename = f"traffic_{safe_cam}_{date_tag}{status_tag}.csv"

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

    # =========================================================================
    # HLS Proxy (Pinned default + Dynamic SSRF-safe proxy untuk CCTV lain)
    # =========================================================================
    @app.route("/hls_proxy/<filename>")
    def hls_proxy(filename: str):
        """Pass-through HLS fMP4 proxy untuk ATCS Simpang Lima (nol CORS, nol SSRF)."""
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

            return Response(
                stream_with_context(generate_bytes()),
                mimetype=content_type,
                headers={"Cache-Control": "public, max-age=15"},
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

    @app.route("/hls_proxy_dynamic")
    def hls_proxy_dynamic():
        """Proxy HLS pass-through SSRF-safe untuk URL CCTV lain yang diinput user."""
        raw_url = (request.args.get("url") or "").strip()
        ok, target_url, err = validate_stream_url(
            raw_url, allow_schemes={"http", "https"}
        )
        if not ok:
            return jsonify({"error": err}), 400

        parsed_path = urlsplit(target_url).path.lower()
        is_playlist = parsed_path.endswith(".m3u8") or ".m3u8" in target_url.lower()
        origin = f"{urlsplit(target_url).scheme}://{urlsplit(target_url).netloc}/"
        headers = {"Referer": origin}

        if is_playlist:
            try:
                upstream = _HLS_SESSION.get(
                    target_url, headers=headers, timeout=(6, 12), allow_redirects=True
                )
                if upstream.status_code >= 400:
                    return jsonify({"error": "Playlist CCTV tidak dapat diakses."}), 502
                rewritten = _rewrite_dynamic_m3u8_playlist(upstream.text, upstream.url)
                return Response(
                    rewritten,
                    mimetype="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-store"},
                )
            except requests.RequestException:
                return jsonify({"error": "Gagal terhubung ke URL CCTV."}), 502
            except Exception:
                app.logger.exception("Error tak terduga pada /hls_proxy_dynamic")
                return jsonify({"error": "Gagal memproses stream HLS."}), 500

        upstream = None
        try:
            upstream = _HLS_SESSION.get(
                target_url,
                headers=headers,
                stream=True,
                timeout=(6, 15),
                allow_redirects=True,
            )
            if upstream.status_code >= 400:
                upstream.close()
                return jsonify({"error": "Segmen CCTV tidak tersedia."}), 502

            default_mime = "video/mp4" if parsed_path.endswith(".mp4") else "video/mp2t"
            content_type = upstream.headers.get("Content-Type") or default_mime

            def generate_bytes():
                try:
                    for chunk in upstream.iter_content(chunk_size=65536):
                        if chunk:
                            yield chunk
                except requests.RequestException:
                    pass
                finally:
                    upstream.close()

            return Response(
                stream_with_context(generate_bytes()),
                mimetype=content_type,
                headers={"Cache-Control": "public, max-age=10"},
            )
        except requests.RequestException:
            if upstream is not None:
                upstream.close()
            return jsonify({"error": "Gagal mengalirkan segmen CCTV."}), 502
        except Exception:
            if upstream is not None:
                upstream.close()
            app.logger.exception("Error tak terduga saat streaming /hls_proxy_dynamic")
            return jsonify({"error": "Gagal mengalirkan segmen video."}), 500

    @app.route("/video_feed")
    def video_feed():
        """Endpoint MJPEG real-time (`?overlay=1|0&camera_id=...&url=...`) via OpenCV + YOLO."""
        overlay_param = request.args.get("overlay", "1").strip().lower()
        overlay = overlay_param not in {"0", "false", "no", "off"}

        raw_url = (request.args.get("url") or "").strip()
        cam_id = (request.args.get("camera_id") or "").strip()

        if raw_url:
            ok, valid_url, err = validate_stream_url(raw_url)
            if not ok:
                return jsonify({"error": err}), 400
            source = valid_url
            target_cam_id = cam_id or _get_active_camera_record()["id"]
        elif cam_id:
            cam = get_camera(cam_id)
            if not cam:
                return jsonify({"error": "Kamera tidak ditemukan."}), 404
            source = cam.get("raw_url") or cam.get("url") or ""
            target_cam_id = cam["id"]
        else:
            source = Config.CAMERA_MJPEG_SOURCE or Config.CAMERA_SOURCE_URL
            target_cam_id = Config.CAMERA_ID

        reader, err_msg = acquire_camera_reader(source, camera_id=target_cam_id)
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
    print("Traffic Monitor — Multi-CCTV Dishub (YOLO + XGBoost)")
    print(f"Local URL : http://127.0.0.1:{Config.PORT}")
    print(f"LAN / HP  : http://{local_ip}:{Config.PORT}")
    print(f"Stream    : {Config.STREAM_MODE.upper()} | Interval Poll: {Config.REFRESH_INTERVAL_SEC}s")
    print("=" * 64)
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG, threaded=True)
