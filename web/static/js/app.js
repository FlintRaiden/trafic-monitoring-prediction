/**
 * Traffic Ops — Multi-CCTV Monitoring & Prediction (YOLO + XGBoost)
 * - Dynamic multi-camera switcher & custom CCTV URL analyzer
 * - Live YOLO tracking accumulator strip + auto-refresh on slot save
 * - XGBoost prediction for current (+0 mnt) and future (+15/+30/+60 mnt)
 * - Includes all Graphify PR #1 fixes (AbortController, finally skeleton cleanup,
 *   dynamic tooltip closures, continuous collision-free lane simulation)
 */

(() => {
  'use strict';

  let CAMERA_CFG = window.__CAMERA_CONFIG__ || {
    mode: 'fallback',
    active_stream_url: '',
    has_live_source: false,
    fallback_video_url: '/static/videos/asia_afrika_sample.mp4',
    has_fallback_video: false,
    refresh_interval_sec: 10,
    thresholds: { low_max: 70, normal_max: 140, high_max: 200 },
    active_camera: { id: 'ATCS-BDG-SPLIMA', name: 'Simpang Lima — Jl. Asia Afrika, Bandung', is_default: true },
    cameras: [],
  };

  const REFRESH_INTERVAL = Number(CAMERA_CFG.refresh_interval_sec) || 10;
  const PER_PAGE = 10;
  const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const COLORS = {
    total: '#171716',
    prediksi: '#b85d09',
    motor: '#1f6e5c',
    mobil: '#2f3e4e',
    bus: '#c26d0e',
    truk: '#8c3b2b',
    ambulance: '#c02a2a',
    lowDot: '#2b6cb0',
    normalDot: '#1e7e4e',
    highDot: '#c26d0e',
    heavyDot: '#c02a2a',
    grid: '#e9e6de',
    tick: '#58564f',
    surface: '#ffffff',
    border: '#dcd8cd',
  };

  function syncChartColors() {
    const css = getComputedStyle(document.documentElement);
    const v = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
    Object.assign(COLORS, {
      total: v('--text-primary', COLORS.total),
      prediksi: v('--accent', COLORS.prediksi),
      motor: v('--series-motor', COLORS.motor),
      mobil: v('--series-mobil', COLORS.mobil),
      bus: v('--series-bus', COLORS.bus),
      truk: v('--series-truk', COLORS.truk),
      lowDot: v('--status-low-dot', COLORS.lowDot),
      normalDot: v('--status-normal-dot', COLORS.normalDot),
      highDot: v('--status-high-dot', COLORS.highDot),
      heavyDot: v('--status-heavy-dot', COLORS.heavyDot),
      grid: v('--border-subtle', COLORS.grid),
      tick: v('--text-secondary', COLORS.tick),
      surface: v('--surface', COLORS.surface),
      border: v('--border', COLORS.border),
    });
  }
  syncChartColors();

  const STATUS_LABELS = { low: 'Sepi', normal: 'Lancar', high: 'Padat', heavy: 'Macet' };

  const initialCameraMode = CAMERA_CFG.has_live_source ? 'live' : 'simulation';

  const state = {
    activeCameraId: CAMERA_CFG.active_camera?.id || CAMERA_CFG.camera_info?.id || 'ATCS-BDG-SPLIMA',
    cameras: Array.isArray(CAMERA_CFG.cameras) ? CAMERA_CFG.cameras : [],
    date: '',
    range: '24h',
    horizon: 15, // 0 | 15 | 30 | 60
    statusFilter: '',
    search: '',
    sort: 'timestamp_desc',
    page: 1,
    historyView: window.innerWidth < 768 ? 'cards' : 'table',
    userPickedHistoryView: false,
    compChartType: 'doughnut',
    cameraMode: initialCameraMode,
    showOverlay: false,
    cameraInfoOpen: false,
    autoRefresh: true,
    countdown: REFRESH_INTERVAL,
    isRefreshing: false,
    currentData: null,
    chartHistory: [],
    chartSummary: { motor: 0, mobil: 0, bus: 0, truk: 0 },
    predictions: [],
    highlightedSeries: null,
    seriesVisible: { total: true, prediksi: true, motor: true, mobil: true, bus: true, truk: true },
    prevKpi: { total: 0, motor: 0, mobil: 0, bus: 0, truk: 0, predTotal: 0 },
    historyRecordsMap: new Map(),
    lastSavedSlotsCount: 0,
  };

  let trendChart = null;
  let compChart = null;
  let hlsInstance = null;
  let streamWatchdogTimer = null;
  let countdownTimer = null;
  let liveStatusTimer = null;
  let searchDebounceTimer = null;
  let clockTimer = null;
  let simRafId = null;
  let simResizeHandler = null;
  let simLanes = [];
  let simTrees = [];

  let historyAbortController = null;
  let historyRequestId = 0;
  let chartAbortController = null;
  let chartRequestId = 0;

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function formatNumber(n) {
    return new Intl.NumberFormat('id-ID').format(Math.round(Number(n) || 0));
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function statusLabel(status) {
    const key = String(status || '').trim().toLowerCase();
    return STATUS_LABELS[key] || status || '—';
  }

  function statusClass(status) {
    const key = String(status || '').trim().toLowerCase();
    if (key === 'low' || key === 'sepi') return 'status-low';
    if (key === 'normal' || key === 'lancar') return 'status-normal';
    if (key === 'heavy' || key === 'macet') return 'status-heavy';
    if (key === 'high' || key === 'padat') return 'status-high';
    return 'status-neutral';
  }

  function statusDotColor(status) {
    const key = String(status || '').trim().toLowerCase();
    if (key === 'low' || key === 'sepi') return COLORS.lowDot;
    if (key === 'normal' || key === 'lancar') return COLORS.normalDot;
    if (key === 'heavy' || key === 'macet') return COLORS.heavyDot;
    if (key === 'high' || key === 'padat') return COLORS.highDot;
    return '#6d6a62';
  }

  function formatNowTime() {
    return new Date().toLocaleTimeString('id-ID', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  }

  function hexToRgba(hex, alpha) {
    const clean = (hex || '#171716').trim().replace('#', '');
    if (clean.length !== 6) return `rgba(23, 23, 22, ${alpha})`;
    const r = parseInt(clean.substring(0, 2), 16);
    const g = parseInt(clean.substring(2, 4), 16);
    const b = parseInt(clean.substring(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function animateCount(el, fromVal, toVal, duration = 360) {
    if (!el) return;
    const startVal = Number(fromVal) || 0;
    const endVal = Number(toVal) || 0;
    if (REDUCED_MOTION || duration <= 0 || startVal === endVal) {
      el.textContent = formatNumber(endVal);
      return;
    }
    const startTs = performance.now();
    const diff = endVal - startVal;
    function tick(now) {
      const progress = Math.min(1, (now - startTs) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      el.textContent = formatNumber(startVal + diff * eased);
      if (progress < 1) requestAnimationFrame(tick);
      else el.textContent = formatNumber(endVal);
    }
    requestAnimationFrame(tick);
  }

  // =========================================================================
  // Toast & Error Banner
  // =========================================================================
  function showToast(message, type = 'info') {
    const container = $('#toast-container');
    if (!container) return;
    const dotColors = {
      success: COLORS.normalDot,
      warning: COLORS.highDot,
      error: COLORS.heavyDot,
      info: COLORS.prediksi,
    };
    const el = document.createElement('div');
    el.className = 'toast-item pointer-events-auto rounded-lg bg-[var(--surface)] border border-[var(--border)] shadow-md px-3.5 py-2.5 text-xs font-medium text-[var(--text-primary)] flex items-center gap-2.5';
    el.innerHTML = `<span class="w-2 h-2 rounded-sm shrink-0" style="background:${dotColors[type] || dotColors.info}"></span><span class="leading-snug">${escapeHtml(message)}</span>`;
    container.appendChild(el);
    setTimeout(() => {
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 200);
    }, 3200);
  }

  function showErrorBanner(msg) {
    const text = $('#error-banner-text');
    if (text) text.textContent = msg;
    $('#error-banner')?.classList.remove('hidden');
  }
  function hideErrorBanner() {
    $('#error-banner')?.classList.add('hidden');
  }

  // =========================================================================
  // Segmented Controls
  // =========================================================================
  function updateSegmentedThumb(groupEl, value) {
    if (!groupEl) return;
    const buttons = Array.from(groupEl.querySelectorAll('.segmented-btn'));
    const thumb = groupEl.querySelector('.segmented-thumb');
    const activeBtn = buttons.find((b) => b.dataset.value === String(value));
    if (!activeBtn || !thumb) return;
    buttons.forEach((b) => {
      const isAct = b === activeBtn;
      b.setAttribute('aria-pressed', isAct ? 'true' : 'false');
      b.classList.toggle('is-active', isAct);
    });
    thumb.style.width = `${activeBtn.offsetWidth}px`;
    thumb.style.transform = `translateX(${activeBtn.offsetLeft - 3}px)`;
  }

  function initAllSegmentedThumbs() {
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), state.cameraMode);
    updateSegmentedThumb($('[data-segmented="predict-horizon"]'), state.horizon);
    updateSegmentedThumb($('[data-segmented="comp-chart"]'), state.compChartType);
    updateSegmentedThumb($('[data-segmented="history-view"]'), state.historyView);
  }

  // =========================================================================
  // Multi-CCTV Dropdown & Switching
  // =========================================================================
  function renderCameraSelector() {
    const select = $('#camera-select');
    const delBtn = $('#btn-delete-camera');
    const countEl = $('#sidebar-cam-count');
    if (countEl) countEl.textContent = String(state.cameras.length || 1);

    if (select) {
      select.innerHTML = state.cameras
        .map((c) => {
          const tag = c.is_default ? '[Default] ' : `[${(c.stream_type || 'cctv').toUpperCase()}] `;
          const yoloNote = c.yolo_logs > 0 ? ` (${c.yolo_logs} YOLO)` : '';
          return `<option value="${escapeHtml(c.id)}" ${c.id === state.activeCameraId ? 'selected' : ''}>${escapeHtml(tag + c.name + yoloNote)}</option>`;
        })
        .join('');
    }

    const activeCam = state.cameras.find((c) => c.id === state.activeCameraId) || CAMERA_CFG.active_camera;
    if (delBtn) delBtn.classList.toggle('hidden', !activeCam || Boolean(activeCam.is_default));
    if (activeCam) {
      if ($('#header-active-cam')) $('#header-active-cam').textContent = activeCam.name || activeCam.id;
      if ($('#active-cam-heading')) $('#active-cam-heading').textContent = activeCam.id;
      if ($('#hud-cam-url')) $('#hud-cam-url').textContent = activeCam.url || '';
      if ($('#info-location')) $('#info-location').textContent = activeCam.location || activeCam.name || '—';
    }
  }

  function applyRuntimeConfig(nextCfg) {
    CAMERA_CFG = nextCfg;
    state.activeCameraId = nextCfg.active_camera?.id || nextCfg.camera_info?.id || state.activeCameraId;
    if (Array.isArray(nextCfg.cameras)) state.cameras = nextCfg.cameras;
    state.page = 1;
    renderCameraSelector();
    syncOverlayButton();
    if (nextCfg.has_live_source) {
      activateCameraMode('live', { userInitiated: false });
    } else {
      activateCameraMode('simulation', { userInitiated: false });
    }
  }

  // =========================================================================
  // Camera Player & Overlay
  // =========================================================================
  function setCameraBadge(label, tone = 'sim', sourceDesc = '', pulsing = false) {
    const badge = $('#stream-mode-badge');
    const dot = $('#stream-mode-dot');
    const text = $('#stream-mode-label');
    const infoStatus = $('#info-connection-status');
    const map = {
      live: { cls: 'status-normal', color: COLORS.normalDot },
      backup: { cls: 'status-high', color: COLORS.highDot },
      sim: { cls: 'status-neutral', color: COLORS.prediksi },
    };
    const style = map[tone] || map.sim;
    if (badge) badge.className = `status-badge ${style.cls} shrink-0`;
    if (dot) {
      dot.style.backgroundColor = style.color;
      dot.style.color = style.color;
      dot.classList.toggle('is-pulsing', pulsing);
    }
    if (text) text.textContent = label;
    if (infoStatus) infoStatus.textContent = sourceDesc || label;
  }

  function showCameraOverlay({ title, desc = '', loading = false, showActions = false }) {
    const ov = $('#camera-status-overlay');
    if (!ov) return;
    ov.classList.remove('hidden');
    if ($('#camera-overlay-title')) $('#camera-overlay-title').textContent = title;
    if ($('#camera-overlay-desc')) $('#camera-overlay-desc').textContent = desc;
    $('#camera-overlay-spinner')?.classList.toggle('hidden', !loading);
    $('#camera-overlay-actions')?.classList.toggle('hidden', !showActions);
  }

  function hideCameraOverlay() {
    $('#camera-status-overlay')?.classList.add('hidden');
    if (streamWatchdogTimer) {
      clearTimeout(streamWatchdogTimer);
      streamWatchdogTimer = null;
    }
  }

  function hideAllMediaLayers() {
    hideCameraOverlay();
    const video = $('#cctv-video');
    const yt = $('#cctv-youtube');
    const mjpeg = $('#cctv-mjpeg');
    const canvas = $('#cctv-sim-canvas');

    if (hlsInstance) {
      hlsInstance.destroy();
      hlsInstance = null;
    }
    if (video) {
      video.pause();
      video.removeAttribute('src');
      video.load();
      video.classList.add('hidden');
      video.onerror = null;
    }
    if (yt) {
      yt.src = '';
      yt.classList.add('hidden');
    }
    if (mjpeg) {
      mjpeg.src = '';
      mjpeg.classList.add('hidden');
      mjpeg.onerror = null;
    }
    if (canvas) canvas.classList.add('hidden');
    stopCanvasSimulation();
  }

  function isYoloLoaded() {
    const ys = CAMERA_CFG.yolo_status || {};
    return Boolean(ys.loaded || ys.can_enable_box);
  }

  function syncOverlayButton() {
    const btn = $('#btn-toggle-overlay');
    const textEl = $('#overlay-btn-text');
    if (!btn || !textEl) return;

    if (state.cameraMode === 'simulation') {
      btn.disabled = false;
      btn.classList.remove('is-waiting');
      btn.setAttribute('aria-pressed', state.showOverlay ? 'true' : 'false');
      textEl.textContent = state.showOverlay ? 'Box Deteksi: On' : 'Box Deteksi: Off';
      return;
    }

    if (!isYoloLoaded()) {
      btn.disabled = true;
      btn.classList.add('is-waiting');
      btn.setAttribute('aria-pressed', 'false');
      textEl.textContent = 'Box: YOLO Belum Siap';
      return;
    }

    btn.disabled = false;
    btn.classList.remove('is-waiting');
    btn.setAttribute('aria-pressed', state.showOverlay ? 'true' : 'false');
    textEl.textContent = state.showOverlay ? 'Box YOLO: On' : 'Box YOLO: Off';
  }

  function startSimulationOrBackup({ preferMp4 = true } = {}) {
    hideAllMediaLayers();
    const video = $('#cctv-video');
    const canvas = $('#cctv-sim-canvas');
    state.cameraMode = 'simulation';
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'simulation');
    syncOverlayButton();

    if (preferMp4 && CAMERA_CFG.has_fallback_video && video) {
      video.classList.remove('hidden');
      video.loop = true;
      video.src = CAMERA_CFG.fallback_video_url;
      video.play().catch(() => {});
      setCameraBadge('Rekaman Lokal', 'backup', 'Rekaman lokal (MP4)', false);
      video.onerror = () => {
        video.classList.add('hidden');
        if (canvas) canvas.classList.remove('hidden');
        setCameraBadge('Simulasi', 'sim', 'Visualisasi skematik arus', false);
        startCanvasSimulation();
      };
      return;
    }
    if (canvas) canvas.classList.remove('hidden');
    setCameraBadge('Simulasi', 'sim', 'Visualisasi skematik arus', false);
    startCanvasSimulation();
  }

  function startMjpegStream({ useOverlay = false } = {}) {
    const mjpeg = $('#cctv-mjpeg');
    if (!CAMERA_CFG.mjpeg_url || !mjpeg) {
      startSimulationOrBackup({ preferMp4: true });
      return;
    }
    hideAllMediaLayers();
    state.cameraMode = 'live';
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'live');
    syncOverlayButton();

    const yoloReady = isYoloLoaded();
    const ov = yoloReady && useOverlay ? '1' : '0';
    const sep = CAMERA_CFG.mjpeg_url.includes('?') ? '&' : '?';
    mjpeg.classList.remove('hidden');
    showCameraOverlay({
      title: 'Menghubungkan ke stream CCTV...',
      desc: yoloReady && useOverlay ? 'Memuat MJPEG + deteksi YOLO' : 'Membuka stream kamera via OpenCV',
      loading: true,
    });
    mjpeg.onload = () => hideCameraOverlay();
    mjpeg.src = `${CAMERA_CFG.mjpeg_url}${sep}overlay=${ov}&t=${Date.now()}`;
    setCameraBadge(
      yoloReady && useOverlay ? 'YOLO LIVE' : 'LIVE CCTV',
      'live',
      yoloReady && useOverlay ? 'MJPEG + Tracking YOLO aktif' : 'Live CCTV (MJPEG)',
      true
    );
    streamWatchdogTimer = setTimeout(() => {
      if (!mjpeg.naturalWidth) {
        showCameraOverlay({
          title: 'Stream kamera tidak merespons',
          desc: 'Server CCTV sedang offline atau port stream diblokir jaringan. Coba lagi, ganti link CCTV lain, atau buka mode Simulasi.',
          loading: false,
          showActions: true,
        });
        setCameraBadge('OFFLINE', 'backup', 'Stream CCTV timeout', false);
      }
    }, 12000);
    mjpeg.onerror = () => {
      showCameraOverlay({
        title: 'Stream kamera gagal dibuka',
        desc: 'Periksa URL CCTV atau koneksi ke server ATCS. Kamu bisa coba lagi, input link CCTV lain, atau lihat Simulasi.',
        loading: false,
        showActions: true,
      });
      setCameraBadge('OFFLINE', 'backup', 'Stream CCTV tidak tersedia', false);
      showToast('Stream kamera gagal dibuka.', 'warning');
    };
  }

  function startHlsDirect() {
    const video = $('#cctv-video');
    const hlsSource = CAMERA_CFG.hls_proxy_url || CAMERA_CFG.hls_url;
    if (!hlsSource || !video) {
      startSimulationOrBackup({ preferMp4: true });
      return;
    }
    hideAllMediaLayers();
    state.cameraMode = 'live';
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'live');
    syncOverlayButton();

    video.loop = false;
    video.muted = true;
    video.playsInline = true;

    let streamReady = false;
    const handleStreamUnavailable = (reasonText) => {
      if (hlsInstance) {
        hlsInstance.destroy();
        hlsInstance = null;
      }
      setCameraBadge('OFFLINE', 'backup', 'Server CCTV tidak merespons', false);
      showCameraOverlay({
        title: 'Server CCTV sedang offline / timeout',
        desc: reasonText || 'Tidak dapat terhubung ke server stream CCTV dari jaringan ini. Coba lagi, masukkan link CCTV lain, atau lihat mode Simulasi.',
        loading: false,
        showActions: true,
      });
    };

    showCameraOverlay({
      title: 'Menghubungkan ke live CCTV...',
      desc: hlsSource,
      loading: true,
    });

    streamWatchdogTimer = setTimeout(() => {
      if (!streamReady) {
        handleStreamUnavailable(`Waktu tunggu habis saat mengakses ${CAMERA_CFG.camera_source_url || hlsSource}.`);
      }
    }, 11000);

    video.onplaying = () => {
      streamReady = true;
      hideCameraOverlay();
    };

    if (window.Hls && window.Hls.isSupported()) {
      video.classList.remove('hidden');
      hlsInstance = new window.Hls({
        lowLatencyMode: false,
        enableWorker: true,
        liveSyncDurationCount: 3,
        liveMaxLatencyDurationCount: 6,
        maxBufferLength: 10,
        backBufferLength: 10,
      });
      hlsInstance.loadSource(hlsSource);
      hlsInstance.attachMedia(video);
      hlsInstance.on(window.Hls.Events.MANIFEST_PARSED, () => {
        streamReady = true;
        hideCameraOverlay();
        video.play().catch(() => {});
        setCameraBadge('LIVE HLS', 'live', `Live HLS · ${state.activeCameraId}`, true);
      });
      let fatalRetries = 0;
      hlsInstance.on(window.Hls.Events.ERROR, (_, data) => {
        if (!data || !data.fatal) return;
        fatalRetries += 1;
        if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR && fatalRetries <= 1) {
          hlsInstance.startLoad();
          return;
        }
        if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && fatalRetries <= 1) {
          hlsInstance.recoverMediaError();
          return;
        }
        const detail = data.response?.code
          ? `Server mengembalikan HTTP ${data.response.code} (${data.details || 'networkError'}).`
          : `Koneksi ke server CCTV gagal (${data.details || 'timeout'}).`;
        handleStreamUnavailable(detail);
      });
      return;
    }

    if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.classList.remove('hidden');
      video.src = hlsSource;
      video.play().catch(() => {});
      setCameraBadge('LIVE HLS', 'live', `Live HLS · ${state.activeCameraId}`, true);
      video.onerror = () => handleStreamUnavailable();
      return;
    }

    startMjpegStream({ useOverlay: false });
  }

  function activateCameraMode(mode, { userInitiated = false } = {}) {
    if (mode === 'simulation') {
      startSimulationOrBackup({ preferMp4: false });
      return;
    }
    if (!CAMERA_CFG.has_live_source) {
      startSimulationOrBackup({ preferMp4: true });
      if (userInitiated) showToast('URL CCTV belum tersedia. Tetap di mode Simulasi.', 'info');
      return;
    }

    const yoloReady = isYoloLoaded();
    const cfgMode = CAMERA_CFG.mode;

    if (yoloReady && state.showOverlay && CAMERA_CFG.mjpeg_url) {
      startMjpegStream({ useOverlay: true });
      return;
    }
    if (cfgMode === 'youtube' && CAMERA_CFG.youtube_url) {
      hideAllMediaLayers();
      state.cameraMode = 'live';
      updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'live');
      syncOverlayButton();
      const yt = $('#cctv-youtube');
      let url = CAMERA_CFG.youtube_url;
      const sep = url.includes('?') ? '&' : '?';
      if (!url.includes('autoplay=')) url += `${sep}autoplay=1&mute=1&rel=0&playsinline=1`;
      yt.src = url;
      yt.classList.remove('hidden');
      setCameraBadge('LIVE YT', 'live', 'YouTube Live Embed', true);
      return;
    }
    if (cfgMode === 'mjpeg' && CAMERA_CFG.mjpeg_url) {
      startMjpegStream({ useOverlay: yoloReady && state.showOverlay });
      return;
    }
    if (CAMERA_CFG.hls_proxy_url || CAMERA_CFG.hls_url) {
      startHlsDirect();
      return;
    }
    startMjpegStream({ useOverlay: false });
  }

  // =========================================================================
  // Clean Top-Down Schematic Road Simulation (bugfix: lowercase status keys)
  // =========================================================================
  function createVehicle(kind, xPos, laneDir) {
    const spec =
      kind === 'bus'
        ? { len: 0.086, wid: 0.056, color: '#d97706', roof: '#b45309', box: '#d97706', speedMul: 0.78, conf: 0.86 + Math.random() * 0.1 }
        : kind === 'truk'
        ? { len: 0.074, wid: 0.052, color: '#8c3b2b', roof: '#6b2a1e', box: '#c26d0e', speedMul: 0.72, conf: 0.81 + Math.random() * 0.12 }
        : kind === 'mobil'
        ? { len: 0.048, wid: 0.04, color: '#f1f0ea', roof: '#d6d3ca', box: '#94a3b8', speedMul: 1.0, conf: 0.83 + Math.random() * 0.13 }
        : { len: 0.022, wid: 0.019, color: '#1f6e5c', roof: '#165244', box: '#52a991', speedMul: 1.16, conf: 0.75 + Math.random() * 0.17 };

    return {
      kind,
      x: xPos,
      dir: laneDir,
      len: spec.len,
      wid: spec.wid,
      color: spec.color,
      roof: spec.roof,
      boxColor: spec.box,
      conf: Math.min(0.98, spec.conf),
      speedMul: spec.speedMul * (0.94 + Math.random() * 0.12),
      speed: 0.1,
      visible: true,
      alpha: 1,
    };
  }

  function initSimScene() {
    simLanes = [
      { yPct: 0.315, dir: 1, vehicles: [] },
      { yPct: 0.435, dir: 1, vehicles: [] },
      { yPct: 0.565, dir: -1, vehicles: [] },
      { yPct: 0.685, dir: -1, vehicles: [] },
    ];
    const poolByLane = [
      ['mobil', 'bus', 'mobil', 'truk', 'motor', 'mobil', 'mobil'],
      ['motor', 'mobil', 'motor', 'motor', 'mobil', 'motor', 'mobil'],
      ['mobil', 'motor', 'bus', 'mobil', 'truk', 'mobil', 'motor'],
      ['motor', 'motor', 'mobil', 'motor', 'motor', 'mobil', 'motor'],
    ];
    const trackLen = 1.28;
    simLanes.forEach((lane, lIdx) => {
      const pool = poolByLane[lIdx];
      const step = trackLen / pool.length;
      pool.forEach((kind, i) => lane.vehicles.push(createVehicle(kind, -0.14 + i * step, lane.dir)));
    });
    simTrees = [
      { xPct: 0.08, yPct: 0.11, r: 0.032, tone: '#637560' },
      { xPct: 0.24, yPct: 0.115, r: 0.028, tone: '#556652' },
      { xPct: 0.42, yPct: 0.105, r: 0.034, tone: '#6f826b' },
      { xPct: 0.62, yPct: 0.115, r: 0.03, tone: '#637560' },
      { xPct: 0.8, yPct: 0.11, r: 0.033, tone: '#556652' },
      { xPct: 0.93, yPct: 0.12, r: 0.027, tone: '#6f826b' },
      { xPct: 0.11, yPct: 0.885, r: 0.032, tone: '#556652' },
      { xPct: 0.29, yPct: 0.89, r: 0.028, tone: '#6f826b' },
      { xPct: 0.5, yPct: 0.882, r: 0.034, tone: '#637560' },
      { xPct: 0.71, yPct: 0.89, r: 0.03, tone: '#556652' },
      { xPct: 0.88, yPct: 0.885, r: 0.032, tone: '#637560' },
    ];
  }

  function updateSimLanePhysics(lane, dt, baseSpeed, activeCap, minGap) {
    const vehicles = lane.vehicles;
    if (!vehicles.length) return vehicles;
    const trackLen = 1.28;
    const minX = -0.14;

    vehicles.forEach((v, idx) => {
      const wantVisible = idx < activeCap;
      if (wantVisible) v.visible = true;
      else if (v.x < -0.08 || v.x > 1.08) v.visible = false;
      v.alpha += ((v.visible ? 1 : 0) - v.alpha) * Math.min(1, dt * 4.5);
    });

    const ordered = [...vehicles];
    if (lane.dir > 0) ordered.sort((a, b) => b.x - a.x);
    else ordered.sort((a, b) => a.x - b.x);

    for (let i = 0; i < ordered.length; i++) {
      const v = ordered[i];
      const desiredSpeed = baseSpeed * v.speedMul;
      let allowedSpeed = desiredSpeed;
      if (ordered.length > 1) {
        const leader = i === 0 ? ordered[ordered.length - 1] : ordered[i - 1];
        let gap = lane.dir > 0 ? leader.x - v.x : v.x - leader.x;
        if (gap <= 0) gap += trackLen;
        const safeDist = (v.len + leader.len) * 0.5 + minGap;
        const freeDist = safeDist + 0.08;
        if (gap < safeDist) allowedSpeed = 0;
        else if (gap < freeDist) {
          allowedSpeed = Math.min(desiredSpeed, Math.max(0.012, desiredSpeed * ((gap - safeDist) / (freeDist - safeDist))));
        }
      }
      v.speed += (allowedSpeed - v.speed) * Math.min(1, dt * 6);
      v.x += lane.dir * v.speed * dt;
      if (lane.dir > 0 && v.x > minX + trackLen) v.x -= trackLen;
      if (lane.dir < 0 && v.x < minX) v.x += trackLen;
    }
    return ordered;
  }

  function startCanvasSimulation() {
    const canvas = $('#cctv-sim-canvas');
    if (!canvas) return;
    if (simRafId) cancelAnimationFrame(simRafId);
    const ctx = canvas.getContext('2d');
    if (!simLanes.length) initSimScene();

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(320, Math.floor(rect.width * dpr));
      canvas.height = Math.max(180, Math.floor(rect.height * dpr));
    };
    resize();
    if (simResizeHandler) window.removeEventListener('resize', simResizeHandler);
    simResizeHandler = resize;
    window.addEventListener('resize', simResizeHandler, { passive: true });

    let lastTs = performance.now();
    function drawFrame(now) {
      const dt = Math.min(0.04, (now - lastTs) / 1000);
      lastTs = now;
      const w = canvas.width;
      const h = canvas.height;
      const rawStatus = String((state.currentData && (state.currentData.kepadatan || state.currentData.status)) || 'normal').toLowerCase();

      const densityCfg =
        rawStatus === 'heavy' || rawStatus === 'macet'
          ? { cap: 7, speed: 0.045, gap: 0.024 }
          : rawStatus === 'high' || rawStatus === 'padat'
          ? { cap: 5, speed: 0.1, gap: 0.04 }
          : rawStatus === 'low' || rawStatus === 'sepi'
          ? { cap: 2, speed: 0.21, gap: 0.085 }
          : { cap: 3, speed: 0.17, gap: 0.065 };

      ctx.fillStyle = '#cfcbc1';
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = '#b9b4a8';
      ctx.fillRect(0, h * 0.21, w, h * 0.02);
      ctx.fillRect(0, h * 0.77, w, h * 0.02);
      ctx.fillStyle = '#242524';
      ctx.fillRect(0, h * 0.23, w, h * 0.54);

      ctx.fillStyle = 'rgba(235, 232, 224, 0.28)';
      for (let y = h * 0.26; y < h * 0.74; y += h * 0.072) ctx.fillRect(w * 0.14, y, w * 0.036, h * 0.036);

      ctx.strokeStyle = '#e5a93d';
      ctx.lineWidth = Math.max(1.5, h * 0.0042);
      ctx.globalAlpha = 0.8;
      ctx.beginPath();
      ctx.moveTo(0, h * 0.493);
      ctx.lineTo(w, h * 0.493);
      ctx.moveTo(0, h * 0.507);
      ctx.lineTo(w, h * 0.507);
      ctx.stroke();

      ctx.strokeStyle = '#eceae2';
      ctx.lineWidth = Math.max(1.1, h * 0.003);
      ctx.globalAlpha = 0.45;
      ctx.setLineDash([w * 0.03, w * 0.032]);
      [0.375, 0.625].forEach((yp) => {
        ctx.beginPath();
        ctx.moveTo(0, h * yp);
        ctx.lineTo(w, h * yp);
        ctx.stroke();
      });
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;

      const fontPx = Math.max(9, Math.round(h * 0.022));
      for (const lane of simLanes) {
        const ordered = REDUCED_MOTION
          ? lane.vehicles
          : updateSimLanePhysics(lane, dt, densityCfg.speed, densityCfg.cap, densityCfg.gap);
        const vy = lane.yPct * h;
        for (const v of ordered) {
          if (v.alpha < 0.04) continue;
          const vx = v.x * w;
          const vw = v.len * w;
          const vh = v.wid * h;
          const rad = Math.min(vw, vh) * (v.kind === 'motor' ? 0.45 : 0.2);

          ctx.save();
          ctx.globalAlpha = v.alpha;
          ctx.fillStyle = 'rgba(0, 0, 0, 0.24)';
          ctx.beginPath();
          ctx.roundRect(vx - vw / 2 + 2, vy - vh / 2 + 2, vw, vh, rad);
          ctx.fill();
          ctx.fillStyle = v.color;
          ctx.beginPath();
          ctx.roundRect(vx - vw / 2, vy - vh / 2, vw, vh, rad);
          ctx.fill();

          if (v.kind === 'mobil') {
            ctx.fillStyle = '#2f3e4e';
            ctx.beginPath();
            ctx.roundRect(v.dir > 0 ? vx + vw * 0.06 : vx - vw * 0.24, vy - vh * 0.36, vw * 0.18, vh * 0.72, 2);
            ctx.fill();
          } else if (v.kind === 'bus') {
            ctx.fillStyle = '#1d1d1a';
            ctx.fillRect(v.dir > 0 ? vx + vw * 0.33 : vx - vw * 0.45, vy - vh * 0.38, vw * 0.12, vh * 0.76);
          } else if (v.kind === 'truk') {
            ctx.fillStyle = '#431e16';
            ctx.fillRect(v.dir > 0 ? vx + vw * 0.2 : vx - vw * 0.48, vy - vh * 0.42, vw * 0.28, vh * 0.84);
          }

          if (state.showOverlay) {
            const pad = 3;
            const bx = vx - vw / 2 - pad;
            const by = vy - vh / 2 - pad;
            ctx.strokeStyle = v.boxColor;
            ctx.lineWidth = Math.max(1, w * 0.0014);
            ctx.strokeRect(bx, by, vw + pad * 2, vh + pad * 2);
            const tag = `${v.kind} ${v.conf.toFixed(2)}`;
            ctx.font = `500 ${fontPx}px "IBM Plex Mono", monospace`;
            const tw = ctx.measureText(tag).width + 6;
            const th = fontPx + 4;
            const ty = Math.max(h * 0.235, by - th - 1);
            ctx.fillStyle = 'rgba(20, 20, 19, 0.85)';
            ctx.fillRect(bx, ty, tw, th);
            ctx.fillStyle = '#eceae2';
            ctx.textBaseline = 'middle';
            ctx.fillText(tag, bx + 3, ty + th / 2 + 0.5);
          }
          ctx.restore();
        }
      }

      for (const t of simTrees) {
        const tx = t.xPct * w;
        const ty = t.yPct * h;
        const tr = t.r * w;
        ctx.fillStyle = 'rgba(20, 20, 19, 0.12)';
        ctx.beginPath();
        ctx.arc(tx + tr * 0.14, ty + tr * 0.16, tr, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = t.tone;
        ctx.beginPath();
        ctx.arc(tx, ty, tr, 0, Math.PI * 2);
        ctx.fill();
      }

      if (!REDUCED_MOTION) simRafId = requestAnimationFrame(drawFrame);
    }
    simRafId = requestAnimationFrame(drawFrame);
  }

  function stopCanvasSimulation() {
    if (simRafId) {
      cancelAnimationFrame(simRafId);
      simRafId = null;
    }
    if (simResizeHandler) {
      window.removeEventListener('resize', simResizeHandler);
      simResizeHandler = null;
    }
  }

  // =========================================================================
  // REST API Fetching
  // =========================================================================
  async function fetchJson(url, { signal, method = 'GET', body = null } = {}) {
    const opts = { method, headers: { Accept: 'application/json' }, signal };
    if (body !== null) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.error || `HTTP ${res.status}`);
    return json;
  }

  function camQuery() {
    return `camera_id=${encodeURIComponent(state.activeCameraId)}`;
  }

  async function loadCurrent() {
    const data = await fetchJson(`/api/traffic/current?${camQuery()}`);
    state.currentData = data;
    renderCurrentKpi(data);
    $('#ux-sim-chip')?.classList.toggle('hidden', data.source !== 'simulasi');
    return data;
  }

  async function loadPrediction() {
    const data = await fetchJson(`/api/traffic/predict?horizon=${state.horizon}&${camQuery()}`);
    state.predictions = data.predictions || [];
    renderPredictionCard(data);
    return data;
  }

  async function loadLiveYoloStatus() {
    try {
      const res = await fetchJson('/api/camera/live-status');
      renderYoloOpsPanel(res.analysis || {});
    } catch (_) {
      /* non-blocking */
    }
  }

  async function loadChartHistory() {
    if (chartAbortController) chartAbortController.abort();
    chartAbortController = new AbortController();
    const reqId = ++chartRequestId;

    const params = new URLSearchParams({
      range: state.range,
      sort: 'timestamp_asc',
      camera_id: state.activeCameraId,
    });
    if (state.date) params.set('date', state.date);

    $('#line-chart-skeleton')?.classList.remove('hidden');
    $('#comp-chart-skeleton')?.classList.remove('hidden');
    try {
      const data = await fetchJson(`/api/traffic/history?${params.toString()}`, { signal: chartAbortController.signal });
      if (reqId !== chartRequestId) return null;
      state.chartHistory = data.data || [];
      state.chartSummary = data.summary || { motor: 0, mobil: 0, bus: 0, truk: 0 };
      const dp = $('#date-picker');
      if (dp && data.date_bounds) {
        if (data.date_bounds.min) dp.min = data.date_bounds.min;
        if (data.date_bounds.max) dp.max = data.date_bounds.max;
      }
      renderTrendChart();
      renderCompositionChart();
      return data;
    } catch (err) {
      if (err && err.name === 'AbortError') return null;
      throw err;
    } finally {
      if (reqId === chartRequestId) {
        $('#line-chart-skeleton')?.classList.add('hidden');
        $('#comp-chart-skeleton')?.classList.add('hidden');
      }
    }
  }

  async function loadHistoryTable() {
    if (historyAbortController) historyAbortController.abort();
    historyAbortController = new AbortController();
    const reqId = ++historyRequestId;

    const params = new URLSearchParams({
      range: state.date ? '3h' : state.range,
      sort: state.sort,
      page: String(state.page),
      per_page: String(PER_PAGE),
      camera_id: state.activeCameraId,
    });
    if (state.date) params.set('date', state.date);
    if (state.statusFilter) params.set('status', state.statusFilter);
    if (state.search.trim()) params.set('search', state.search.trim());

    toggleHistorySkeleton(true);
    try {
      const data = await fetchJson(`/api/traffic/history?${params.toString()}`, { signal: historyAbortController.signal });
      if (reqId !== historyRequestId) return null;
      renderHistoryList(data);
      return data;
    } catch (err) {
      if (err && err.name === 'AbortError') return null;
      throw err;
    } finally {
      if (reqId === historyRequestId) toggleHistorySkeleton(false);
    }
  }

  async function refreshAll({ manual = false } = {}) {
    if (state.isRefreshing) return;
    state.isRefreshing = true;
    $('#icon-refresh')?.classList.add('is-spinning');
    try {
      await Promise.all([loadCurrent(), loadPrediction(), loadChartHistory(), loadHistoryTable(), loadLiveYoloStatus()]);
      renderTrendChart();
      hideErrorBanner();
      $('#last-updated-text').textContent = formatNowTime();
      state.countdown = REFRESH_INTERVAL;
      if (manual) showToast('Data berhasil dimuat ulang.', 'success');
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      console.error(err);
      showErrorBanner('Gagal memuat data terbaru. Menampilkan data terakhir yang tersimpan.');
      if (manual) showToast('Gagal memuat ulang data.', 'error');
    } finally {
      state.isRefreshing = false;
      $('#icon-refresh')?.classList.remove('is-spinning');
      updateCountdownDisplay();
    }
  }

  // =========================================================================
  // Render KPI, Prediction & Live YOLO Panel
  // =========================================================================
  function renderCurrentKpi(data) {
    animateCount($('#kpi-total'), state.prevKpi.total, data.total);
    animateCount($('#kpi-motor'), state.prevKpi.motor, data.motor);
    animateCount($('#kpi-mobil'), state.prevKpi.mobil, data.mobil);
    animateCount($('#kpi-bus'), state.prevKpi.bus, data.bus);
    animateCount($('#kpi-truk'), state.prevKpi.truk, data.truk);

    state.prevKpi = {
      ...state.prevKpi,
      total: data.total,
      motor: data.motor,
      mobil: data.mobil,
      bus: data.bus,
      truk: data.truk,
    };

    const totalSafe = Math.max(1, data.total);
    $('#kpi-motor-share').textContent = `${((data.motor / totalSafe) * 100).toFixed(0)}%`;
    $('#kpi-mobil-share').textContent = `${((data.mobil / totalSafe) * 100).toFixed(0)}%`;
    $('#kpi-bus-share').textContent = `${((data.bus / totalSafe) * 100).toFixed(0)}%`;
    $('#kpi-truk-share').textContent = `${((data.truk / totalSafe) * 100).toFixed(0)}%`;

    const delta = Number(data.delta_persen) || 0;
    const deltaEl = $('#kpi-delta');
    deltaEl.textContent = `${delta > 0 ? '↑ +' : delta < 0 ? '↓ ' : '→ '}${delta.toFixed(1)}%`;
    deltaEl.className = `font-semibold font-mono-ops ${
      delta > 5 ? 'text-[var(--status-heavy-text)]' : delta < -5 ? 'text-[var(--status-normal-text)]' : 'text-[var(--text-secondary)]'
    }`;

    const badge = $('#kpi-status-badge');
    const st = data.kepadatan || data.status || 'low';
    const stText = data.status_label || statusLabel(st);
    badge.className = `status-badge ${statusClass(st)} shrink-0`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-sm" style="background:${statusDotColor(st)}"></span>${escapeHtml(stText)}`;

    $('#kpi-subtitle').textContent = `Rata-rata: ${formatNumber(data.daily_avg || data.total)} · Maks: ${formatNumber(data.daily_max || data.total)}`;

    const ambCount = Number(data.ambulance) || 0;
    if ($('#kpi-ambulance-count')) $('#kpi-ambulance-count').textContent = formatNumber(ambCount);
    const ambBadge = $('#ambulance-alert-badge');
    if (ambBadge) {
      ambBadge.classList.toggle('hidden', ambCount <= 0);
      if ($('#ambulance-alert-text') && ambCount > 0) {
        $('#ambulance-alert-text').textContent = ambCount > 1 ? `${ambCount} Ambulance terdeteksi` : 'Ambulance terdeteksi';
      }
    }

    if ($('#info-fps')) $('#info-fps').textContent = (Number(data.fps) || 0).toFixed(1);
    if ($('#info-conf')) $('#info-conf').textContent = `${Math.round((Number(data.avg_confidence) || 0) * 100)}%`;

    if ($('#hud-status-text')) $('#hud-status-text').textContent = `${formatNumber(data.total)} kend/15m · ${stText}`;
    if ($('#hud-status-dot')) $('#hud-status-dot').style.backgroundColor = statusDotColor(st);
  }

  function renderPredictionCard(res) {
    const target = res.target;
    if (!target) return;

    const isXgb = res.model_status === 'xgboost' || res.model_source === 'XGBoost';
    $('#predict-model-label').textContent = isXgb ? 'XGBoost' : 'Baseline';

    // Render Kondisi Saat Ini (+0 Mnt)
    const nowPred = res.current_prediction || target;
    const nowSt = nowPred.kepadatan || nowPred.status || 'low';
    const nowBadge = $('#pred-now-badge');
    if (nowBadge) {
      nowBadge.className = `status-badge ${statusClass(nowSt)} shrink-0`;
      nowBadge.innerHTML = `<span class="w-1.5 h-1.5 rounded-sm" style="background:${statusDotColor(nowSt)}"></span>${escapeHtml(nowPred.status_label || statusLabel(nowSt))}`;
    }
    if ($('#pred-now-conf')) $('#pred-now-conf').textContent = `${nowPred.confidence ?? '--'}%`;

    // Render Target Horizon
    $('#pred-target-time').textContent = `${target.time} (${target.day_name})`;
    animateCount($('#pred-total'), state.prevKpi.predTotal, target.total, 360);
    state.prevKpi.predTotal = target.total;

    const st = target.kepadatan || target.status || 'normal';
    const badge = $('#pred-status-badge');
    badge.className = `status-badge ${statusClass(st)} shrink-0 mt-1`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-sm" style="background:${statusDotColor(st)}"></span>${escapeHtml(target.status_label || statusLabel(st))}`;

    const delta = Number(target.delta_persen) || 0;
    const deltaEl = $('#pred-delta');
    deltaEl.textContent = state.horizon === 0 ? 'Slot saat ini' : `${delta > 0 ? '+' : ''}${delta.toFixed(1)}% vs skrg`;
    deltaEl.className = `font-semibold ${
      delta > 5 ? 'text-[var(--status-heavy-text)]' : delta < -5 ? 'text-[var(--status-normal-text)]' : 'text-[var(--text-primary)]'
    }`;

    $('#pred-confidence').textContent = `${target.confidence}%`;
    $('#pred-motor').textContent = formatNumber(target.motor);
    $('#pred-mobil').textContent = formatNumber(target.mobil);
    $('#pred-bus').textContent = formatNumber(target.bus);
    $('#pred-truk').textContent = formatNumber(target.truk);
    $('#chart-horizon-text').textContent = state.horizon === 0 ? 'Saat Ini (+0 Mnt)' : `+${state.horizon} Menit`;

    const fbNote = $('#pred-fallback-note');
    if (fbNote) {
      const reason = res.model_info?.fallback_reason;
      fbNote.classList.toggle('hidden', isXgb || !reason);
      if (reason && !isXgb) fbNote.textContent = reason;
    }
  }

  function renderYoloOpsPanel(a) {
    const running = Boolean(a.running && a.yolo_enabled);
    const sc = a.slot_counts || { motor: 0, mobil: 0, bus: 0, truk: 0 };
    const dot = $('#yolo-ops-dot');
    const sub = $('#yolo-ops-sub');
    const startBtn = $('#btn-start-yolo');
    const stopBtn = $('#btn-stop-yolo');
    const flushBtn = $('#btn-flush-slot');

    if (dot) dot.style.backgroundColor = running ? COLORS.normalDot : 'var(--text-tertiary)';
    if (sub) {
      if (running) {
        const modeTxt = a.tracking_active ? 'Tracking ID unik aktif' : 'Deteksi per frame';
        sub.textContent = `Aktif (${a.camera_id}) · ${modeTxt} · ${a.slot_frames || 0} frame · Conf ${Math.round((a.avg_confidence || 0) * 100)}%`;
      } else {
        sub.textContent = `Status: Idle · ${a.error || 'Klik "Mulai Tracking" untuk merekam otomatis ke SQLite'}`;
      }
    }
    startBtn?.classList.toggle('hidden', running);
    stopBtn?.classList.toggle('hidden', !running);
    if (flushBtn) flushBtn.disabled = !(running && (a.slot_frames || 0) > 0);

    if ($('#yolo-slot-motor')) $('#yolo-slot-motor').textContent = formatNumber(sc.motor);
    if ($('#yolo-slot-mobil')) $('#yolo-slot-mobil').textContent = formatNumber(sc.mobil);
    if ($('#yolo-slot-bus')) $('#yolo-slot-bus').textContent = formatNumber(sc.bus);
    if ($('#yolo-slot-truk')) $('#yolo-slot-truk').textContent = formatNumber(sc.truk);
    if ($('#yolo-live-fps')) $('#yolo-live-fps').textContent = Number(a.yolo_fps || 0).toFixed(1);
    if ($('#yolo-saved-count')) $('#yolo-saved-count').textContent = formatNumber(a.saved_slots_count || 0);

    const pct = Math.max(0, Math.min(100, Number(a.slot_progress_pct) || 0));
    if ($('#yolo-progress-fill')) $('#yolo-progress-fill').style.width = `${pct}%`;
    if ($('#yolo-progress-label')) {
      $('#yolo-progress-label').textContent = `Progres slot 15 menit aktif: ${pct}% (${a.slot_elapsed_sec || 0}d / ${a.slot_interval_sec || 900}d)`;
    }
    if ($('#yolo-last-saved')) {
      $('#yolo-last-saved').textContent = a.last_saved_ts ? `Tersimpan: ${a.last_saved_ts}` : 'Belum ada slot baru';
    }

    // Jika ada slot baru otomatis tersimpan oleh YOLO, muat ulang dashboard!
    const savedCount = Number(a.saved_slots_count) || 0;
    if (savedCount > state.lastSavedSlotsCount) {
      state.lastSavedSlotsCount = savedCount;
      refreshAll({ manual: false });
    }
  }

  // =========================================================================
  // Chart.js Trend & Composition
  // =========================================================================
  function getLineAlpha(key) {
    if (!state.highlightedSeries) return 1;
    return key === state.highlightedSeries ? 1 : 0.16;
  }

  function renderTrendChart() {
    const canvas = $('#trend-line-chart');
    if (!canvas || !window.Chart) return;
    const hist = state.chartHistory || [];
    const preds = state.predictions || [];

    const labels = [...hist.map((r) => r.label_short), ...preds.map((p) => p.label_short)];
    const padNulls = new Array(preds.length).fill(null);

    const predData = new Array(Math.max(0, hist.length - 1)).fill(null);
    if (hist.length > 0) predData.push(hist[hist.length - 1].total);
    preds.forEach((p) => predData.push(p.total));

    const datasets = [
      {
        label: 'Total Aktual',
        data: [...hist.map((r) => r.total), ...padNulls],
        borderColor: hexToRgba(COLORS.total, getLineAlpha('total')),
        backgroundColor: hexToRgba(COLORS.prediksi, getLineAlpha('total') * 0.08),
        borderWidth: 2,
        tension: 0.25,
        pointRadius: 2,
        pointHoverRadius: 5,
        fill: true,
        hidden: !state.seriesVisible.total,
      },
      {
        label: state.horizon === 0 ? 'Prediksi Saat Ini' : `Prediksi (+${state.horizon}m)`,
        data: predData,
        borderColor: hexToRgba(COLORS.prediksi, state.highlightedSeries ? 0.22 : 1),
        borderWidth: 2.2,
        borderDash: [5, 4],
        tension: 0.25,
        pointRadius: 4,
        pointBackgroundColor: COLORS.surface,
        pointBorderColor: COLORS.prediksi,
        pointBorderWidth: 2,
        fill: false,
        hidden: !state.seriesVisible.prediksi,
      },
      { label: 'Motor', data: [...hist.map((r) => r.motor), ...padNulls], borderColor: hexToRgba(COLORS.motor, getLineAlpha('motor')), borderWidth: state.highlightedSeries === 'motor' ? 2.5 : 1.5, tension: 0.25, pointRadius: 0, fill: false, hidden: !state.seriesVisible.motor },
      { label: 'Mobil', data: [...hist.map((r) => r.mobil), ...padNulls], borderColor: hexToRgba(COLORS.mobil, getLineAlpha('mobil')), borderWidth: state.highlightedSeries === 'mobil' ? 2.5 : 1.5, tension: 0.25, pointRadius: 0, fill: false, hidden: !state.seriesVisible.mobil },
      { label: 'Bus', data: [...hist.map((r) => r.bus), ...padNulls], borderColor: hexToRgba(COLORS.bus, getLineAlpha('bus')), borderWidth: state.highlightedSeries === 'bus' ? 2.5 : 1.5, tension: 0.25, pointRadius: 0, fill: false, hidden: !state.seriesVisible.bus },
      { label: 'Truk', data: [...hist.map((r) => r.truk), ...padNulls], borderColor: hexToRgba(COLORS.truk, getLineAlpha('truk')), borderWidth: state.highlightedSeries === 'truk' ? 2.5 : 1.5, tension: 0.25, pointRadius: 0, fill: false, hidden: !state.seriesVisible.truk },
    ];

    const maxTicks = state.range === '3h' ? 12 : 10;
    const titleCb = (items) => {
      if (!items.length) return '';
      return items[0].dataIndex >= state.chartHistory.length
        ? `Proyeksi · ${items[0].label}`
        : `Aktual · ${items[0].label}`;
    };

    if (trendChart) {
      trendChart.data.labels = labels;
      trendChart.data.datasets = datasets;
      trendChart.options.scales.x.ticks.maxTicksLimit = maxTicks;
      trendChart.options.plugins.tooltip.callbacks.title = titleCb;
      trendChart.update();
    } else {
      trendChart = new window.Chart(canvas.getContext('2d'), {
        type: 'line',
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: REDUCED_MOTION ? false : { duration: 280 },
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: { display: false },
            tooltip: {
              backgroundColor: COLORS.surface,
              borderColor: COLORS.border,
              borderWidth: 1,
              titleColor: COLORS.total,
              bodyColor: COLORS.tick,
              padding: 10,
              cornerRadius: 6,
              callbacks: {
                title: titleCb,
                label: (ctx) => (ctx.parsed.y == null ? null : ` ${ctx.dataset.label}: ${formatNumber(ctx.parsed.y)} kend/15m`),
              },
            },
          },
          scales: {
            x: { grid: { display: false }, border: { color: COLORS.border }, ticks: { color: COLORS.tick, maxTicksLimit: maxTicks, font: { family: '"IBM Plex Mono", monospace', size: 10 } } },
            y: { beginAtZero: true, grid: { color: COLORS.grid, drawTicks: false }, border: { display: false }, ticks: { color: COLORS.tick, padding: 6, font: { family: '"IBM Plex Mono", monospace', size: 10 } } },
          },
        },
      });
    }
  }

  function renderCompositionChart() {
    const canvas = $('#composition-chart');
    if (!canvas || !window.Chart) return;
    const motor = Number(state.chartSummary.motor) || 0;
    const mobil = Number(state.chartSummary.mobil) || 0;
    const bus = Number(state.chartSummary.bus) || 0;
    const truk = Number(state.chartSummary.truk) || 0;
    const sum = Math.max(1, motor + mobil + bus + truk);

    $('#comp-motor-val').textContent = formatNumber(motor);
    $('#comp-mobil-val').textContent = formatNumber(mobil);
    $('#comp-bus-val').textContent = formatNumber(bus);
    $('#comp-truk-val').textContent = formatNumber(truk);
    $('#comp-motor-pct').textContent = `${((motor / sum) * 100).toFixed(1)}%`;
    $('#comp-mobil-pct').textContent = `${((mobil / sum) * 100).toFixed(1)}%`;
    $('#comp-bus-pct').textContent = `${((bus / sum) * 100).toFixed(1)}%`;
    $('#comp-truk-pct').textContent = `${((truk / sum) * 100).toFixed(1)}%`;

    const rangeLabel = state.range === '3h' ? '3 Jam' : state.range === '12h' ? '12 Jam' : '24 Jam';
    $('#comp-range-subtitle').textContent = state.date ? `${state.date} (${rangeLabel})` : `Rentang aktif: ${rangeLabel}`;

    const isBar = state.compChartType === 'bar';
    if (compChart && compChart.config.type !== state.compChartType) {
      compChart.destroy();
      compChart = null;
    }
    const nextValues = [motor, mobil, bus, truk];
    if (compChart) {
      compChart.data.datasets[0].data = nextValues;
      compChart.update();
      return;
    }
    compChart = new window.Chart(canvas.getContext('2d'), {
      type: state.compChartType,
      data: {
        labels: ['Motor', 'Mobil', 'Bus', 'Truk'],
        datasets: [{ data: nextValues, backgroundColor: [COLORS.motor, COLORS.mobil, COLORS.bus, COLORS.truk], borderColor: isBar ? 'transparent' : COLORS.surface, borderWidth: isBar ? 0 : 2, borderRadius: isBar ? 4 : 0 }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: isBar ? undefined : '64%',
        animation: REDUCED_MOTION ? false : { duration: 280 },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: COLORS.surface,
            borderColor: COLORS.border,
            borderWidth: 1,
            titleColor: COLORS.total,
            bodyColor: COLORS.tick,
            cornerRadius: 6,
            callbacks: {
              label: (ctx) => {
                const values = Array.isArray(ctx.dataset?.data) ? ctx.dataset.data : [];
                const total = Math.max(1, values.reduce((a, v) => a + (Number(v) || 0), 0));
                const val = Number(ctx.raw) || 0;
                return ` ${formatNumber(val)} kend (${((val / total) * 100).toFixed(1)}%)`;
              },
            },
          },
        },
        scales: isBar
          ? {
              x: { grid: { display: false }, border: { color: COLORS.border }, ticks: { color: COLORS.tick, font: { size: 11 } } },
              y: { beginAtZero: true, grid: { color: COLORS.grid }, border: { display: false }, ticks: { color: COLORS.tick, font: { family: '"IBM Plex Mono", monospace', size: 10 } } },
            }
          : {},
      },
    });
  }

  // =========================================================================
  // History Table / Mobile Cards
  // =========================================================================
  function toggleHistorySkeleton(show) {
    $('#history-skeleton')?.classList.toggle('hidden', !show);
    const tableWrap = $('#history-table-wrap');
    const cardsWrap = $('#history-cards-wrap');
    const emptyEl = $('#history-empty');
    if (show) {
      tableWrap?.classList.add('hidden');
      cardsWrap?.classList.add('hidden');
      emptyEl?.classList.add('hidden');
      return;
    }
    if (state.historyRecordsMap.size > 0) {
      emptyEl?.classList.add('hidden');
      tableWrap?.classList.toggle('hidden', state.historyView === 'cards');
      cardsWrap?.classList.toggle('hidden', state.historyView !== 'cards');
    } else {
      tableWrap?.classList.add('hidden');
      cardsWrap?.classList.add('hidden');
      emptyEl?.classList.remove('hidden');
    }
  }

  function renderHistoryList(res) {
    const rows = res.data || [];
    const pg = res.pagination || { page: 1, total_pages: 1, total_items: rows.length, per_page: PER_PAGE };
    state.historyRecordsMap.clear();
    rows.forEach((r) => state.historyRecordsMap.set(String(r.id), r));

    $('#history-table-body').innerHTML = rows
      .map((r) => {
        const st = r.kepadatan || r.status;
        const srcBadge =
          r.source === 'yolo'
            ? '<span class="px-1.5 py-0.5 rounded bg-[var(--status-normal-bg)] text-[var(--status-normal-text)] text-[10px] font-semibold">YOLO</span>'
            : '<span class="px-1.5 py-0.5 rounded bg-[var(--track)] text-[var(--text-secondary)] text-[10px] font-semibold">SIM</span>';
        return `
        <tr data-record-id="${escapeHtml(r.id)}" tabindex="0" class="cursor-pointer transition-colors">
          <td class="px-5 py-3 whitespace-nowrap">
            <div class="font-semibold text-[var(--text-primary)]">${escapeHtml(r.date)} <span class="text-[var(--accent)]">${escapeHtml(r.time)}</span></div>
            <div class="text-[10px] font-sans text-[var(--text-tertiary)]">${escapeHtml(r.day_name)}</div>
          </td>
          <td class="px-3 py-3 text-right text-[var(--text-secondary)]">${formatNumber(r.motor)}</td>
          <td class="px-3 py-3 text-right text-[var(--text-secondary)]">${formatNumber(r.mobil)}</td>
          <td class="px-3 py-3 text-right text-[var(--text-secondary)]">${formatNumber(r.bus)}</td>
          <td class="px-3 py-3 text-right text-[var(--text-secondary)]">${formatNumber(r.truk)}</td>
          <td class="px-4 py-3 text-right font-bold text-[var(--text-primary)]">${formatNumber(r.total)}</td>
          <td class="px-4 py-3 whitespace-nowrap font-sans">
            <span class="status-badge ${statusClass(st)}">
              <span class="w-1.5 h-1.5 rounded-sm" style="background:${statusDotColor(st)}"></span>
              ${escapeHtml(r.status_label || statusLabel(st))}
            </span>
          </td>
          <td class="px-3 py-3 hidden md:table-cell font-sans">${srcBadge}</td>
          <td class="px-4 py-3 text-right text-xs text-[var(--text-secondary)] hidden xl:table-cell">${Number(r.fps || 0).toFixed(1)}</td>
          <td class="px-5 py-3 text-xs font-sans text-[var(--text-secondary)] hidden lg:table-cell max-w-[200px] truncate">${escapeHtml(r.note || '—')}</td>
        </tr>`;
      })
      .join('');

    $('#history-cards-wrap').innerHTML = rows
      .map((r) => {
        const st = r.kepadatan || r.status;
        return `
        <button type="button" data-record-id="${escapeHtml(r.id)}" class="text-left rounded-lg bg-[var(--surface)] hover:bg-[var(--surface-subtle)] border border-[var(--border)] p-3.5 flex flex-col gap-2.5">
          <div class="flex items-start justify-between gap-2 w-full">
            <div>
              <p class="text-sm font-bold font-mono-ops text-[var(--text-primary)]">${escapeHtml(r.time)} <span class="text-xs font-normal text-[var(--text-tertiary)]">· ${escapeHtml(r.date)}</span></p>
              <p class="text-[11px] text-[var(--text-tertiary)]">${escapeHtml(r.day_name)} · ${r.source === 'yolo' ? 'YOLO Live' : 'Simulasi'}</p>
            </div>
            <span class="status-badge ${statusClass(st)}">${escapeHtml(r.status_label || statusLabel(st))}</span>
          </div>
          <div class="grid grid-cols-5 gap-1 pt-2 border-t border-[var(--border-subtle)] text-[11px] font-mono-ops">
            <div><span class="text-[var(--text-tertiary)] font-sans block text-[10px]">Motor</span><strong class="text-[var(--series-motor)]">${formatNumber(r.motor)}</strong></div>
            <div><span class="text-[var(--text-tertiary)] font-sans block text-[10px]">Mobil</span><strong class="text-[var(--series-mobil)]">${formatNumber(r.mobil)}</strong></div>
            <div><span class="text-[var(--text-tertiary)] font-sans block text-[10px]">Bus</span><strong class="text-[var(--series-bus)]">${formatNumber(r.bus)}</strong></div>
            <div><span class="text-[var(--text-tertiary)] font-sans block text-[10px]">Truk</span><strong class="text-[var(--series-truk)]">${formatNumber(r.truk)}</strong></div>
            <div class="text-right"><span class="text-[var(--text-tertiary)] font-sans block text-[10px]">Total</span><strong>${formatNumber(r.total)}</strong></div>
          </div>
        </button>`;
      })
      .join('');

    const startItem = pg.total_items === 0 ? 0 : (pg.page - 1) * pg.per_page + 1;
    const endItem = Math.min(pg.total_items, pg.page * pg.per_page);
    $('#pagination-info').textContent = `${startItem}–${endItem} dari ${formatNumber(pg.total_items)} baris`;
    $('#pagination-page').textContent = `${pg.page} / ${pg.total_pages}`;
    $('#btn-page-prev').disabled = pg.page <= 1;
    $('#btn-page-next').disabled = pg.page >= pg.total_pages;

    updateSortIcons();
    toggleHistorySkeleton(false);
  }

  function updateSortIcons() {
    const tIcon = $('#sort-icon-timestamp');
    const totIcon = $('#sort-icon-total');
    tIcon.textContent = state.sort === 'timestamp_asc' ? '↑' : state.sort === 'timestamp_desc' ? '↓' : '↕';
    totIcon.textContent = state.sort === 'total_asc' ? '↑' : state.sort === 'total_desc' ? '↓' : '↕';
    tIcon.className = state.sort.startsWith('timestamp') ? 'text-[var(--accent)]' : 'text-[var(--text-tertiary)]';
    totIcon.className = state.sort.startsWith('total') ? 'text-[var(--accent)]' : 'text-[var(--text-tertiary)]';
  }

  function openDetailModal(record) {
    if (!record) return;
    const totalSafe = Math.max(1, record.total);
    const mPct = ((record.motor / totalSafe) * 100).toFixed(1);
    const cPct = ((record.mobil / totalSafe) * 100).toFixed(1);
    const bPct = ((record.bus / totalSafe) * 100).toFixed(1);
    const tPct = ((record.truk / totalSafe) * 100).toFixed(1);
    const st = record.kepadatan || record.status;

    $('#modal-subtitle').textContent = `${record.day_name}, ${record.date} · ${record.time} WIB`;
    $('#modal-total').textContent = formatNumber(record.total);
    const badge = $('#modal-status-badge');
    badge.className = `status-badge ${statusClass(st)}`;
    badge.textContent = record.status_label || statusLabel(st);
    $('#modal-motor').textContent = formatNumber(record.motor);
    $('#modal-mobil').textContent = formatNumber(record.mobil);
    $('#modal-bus').textContent = formatNumber(record.bus);
    $('#modal-truk').textContent = formatNumber(record.truk);
    $('#modal-motor-pct').textContent = `${mPct}%`;
    $('#modal-mobil-pct').textContent = `${cPct}%`;
    $('#modal-bus-pct').textContent = `${bPct}%`;
    $('#modal-truk-pct').textContent = `${tPct}%`;
    $('#modal-bar-motor').style.width = `${mPct}%`;
    $('#modal-bar-mobil').style.width = `${cPct}%`;
    $('#modal-bar-bus').style.width = `${bPct}%`;
    $('#modal-bar-truk').style.width = `${tPct}%`;
    $('#modal-camera').textContent = record.camera_id || state.activeCameraId;
    $('#modal-perf').textContent = `${Number(record.fps || 0).toFixed(1)} FPS · Conf ${Math.round((Number(record.avg_confidence) || 0) * 100)}%`;
    $('#modal-source').textContent = record.source === 'yolo' ? 'Deteksi YOLO Real-Time' : 'Baseline Simulasi';
    $('#modal-note').textContent = record.note || '—';

    $('#detail-modal').classList.add('is-open');
    document.body.style.overflow = 'hidden';
  }

  function closeDetailModal() {
    $('#detail-modal').classList.remove('is-open');
    document.body.style.overflow = '';
  }

  // =========================================================================
  // Timers
  // =========================================================================
  function updateCountdownDisplay() {
    const label = $('#countdown-label');
    if (label) {
      label.textContent = state.autoRefresh ? `${state.countdown}s` : 'Jeda';
      label.classList.toggle('text-[var(--accent)]', state.autoRefresh);
    }
    $('#icon-auto-pause')?.classList.toggle('hidden', !state.autoRefresh);
    $('#icon-auto-play')?.classList.toggle('hidden', state.autoRefresh);
  }

  function startTimers() {
    if (clockTimer) clearInterval(clockTimer);
    const updateHudClock = () => {
      if ($('#hud-clock')) $('#hud-clock').textContent = `${formatNowTime()} WIB`;
    };
    updateHudClock();
    clockTimer = setInterval(updateHudClock, 1000);

    if (countdownTimer) clearInterval(countdownTimer);
    countdownTimer = setInterval(() => {
      if (!state.autoRefresh || state.isRefreshing) return;
      state.countdown -= 1;
      if (state.countdown <= 0) {
        state.countdown = REFRESH_INTERVAL;
        refreshAll({ manual: false });
      }
      updateCountdownDisplay();
    }, 1000);

    if (liveStatusTimer) clearInterval(liveStatusTimer);
    liveStatusTimer = setInterval(loadLiveYoloStatus, 3000);
  }

  function handleAsyncFilter(fn) {
    Promise.resolve(fn()).catch((err) => {
      if (err && err.name === 'AbortError') return;
      showErrorBanner('Gagal memperbarui data filter.');
    });
  }

  // =========================================================================
  // Event Binding
  // =========================================================================
  function bindEvents() {
    $('#btn-refresh')?.addEventListener('click', () => refreshAll({ manual: true }));
    $('#btn-retry-api')?.addEventListener('click', () => refreshAll({ manual: true }));
    $('#btn-dismiss-error')?.addEventListener('click', hideErrorBanner);
    $('#btn-overlay-retry')?.addEventListener('click', () => activateCameraMode('live', { userInitiated: true }));
    $('#btn-overlay-sim')?.addEventListener('click', () => activateCameraMode('simulation', { userInitiated: true }));

    $('#btn-toggle-auto')?.addEventListener('click', () => {
      state.autoRefresh = !state.autoRefresh;
      updateCountdownDisplay();
    });

    // Multi-CCTV selector change
    $('#camera-select')?.addEventListener('change', async (e) => {
      const camId = e.target.value;
      if (!camId || camId === state.activeCameraId) return;
      try {
        const nextCfg = await fetchJson('/api/camera/active', { method: 'POST', body: { camera_id: camId } });
        applyRuntimeConfig(nextCfg);
        await refreshAll({ manual: false });
        showToast(`Beralih ke ${nextCfg.active_camera?.name || camId}.`, 'success');
      } catch (err) {
        showToast(err.message || 'Gagal mengganti kamera.', 'error');
      }
    });

    // Tambah link CCTV lain & langsung analisis
    $('#form-add-camera')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const urlInput = $('#input-camera-url');
      const nameInput = $('#input-camera-name');
      const url = (urlInput?.value || '').trim();
      const name = (nameInput?.value || '').trim();
      if (!url) return;

      const submitBtn = $('#btn-add-camera');
      if (submitBtn) submitBtn.disabled = true;
      try {
        const res = await fetchJson('/api/cameras', {
          method: 'POST',
          body: { url, name, activate: true },
        });
        urlInput.value = '';
        nameInput.value = '';
        applyRuntimeConfig(res.config);
        await refreshAll({ manual: false });
        showToast(`Kamera "${res.camera?.name}" ditambahkan & diaktifkan.`, 'success');
      } catch (err) {
        showToast(err.message || 'URL CCTV tidak valid.', 'error');
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });

    // Hapus kamera custom
    $('#btn-delete-camera')?.addEventListener('click', async () => {
      const camId = state.activeCameraId;
      try {
        const res = await fetchJson(`/api/cameras/${encodeURIComponent(camId)}`, { method: 'DELETE' });
        applyRuntimeConfig(res.config);
        await refreshAll({ manual: false });
        showToast('Kamera custom berhasil dihapus.', 'info');
      } catch (err) {
        showToast(err.message || 'Gagal menghapus kamera.', 'error');
      }
    });

    // YOLO background tracking controls
    $('#btn-start-yolo')?.addEventListener('click', async () => {
      try {
        const res = await fetchJson('/api/camera/analyze', {
          method: 'POST',
          body: { camera_id: state.activeCameraId },
        });
        renderYoloOpsPanel(res.analysis || {});
        showToast('Tracking YOLO dimulai. Slot akan disimpan otomatis ke SQLite.', 'success');
      } catch (err) {
        showToast(err.message || 'Gagal memulai tracking YOLO.', 'error');
      }
    });

    $('#btn-stop-yolo')?.addEventListener('click', async () => {
      try {
        const res = await fetchJson('/api/camera/stop', { method: 'POST' });
        renderYoloOpsPanel(res.analysis || {});
        await refreshAll({ manual: false });
        showToast('Tracking YOLO dihentikan.', 'info');
      } catch (err) {
        showToast(err.message || 'Gagal menghentikan tracking YOLO.', 'error');
      }
    });

    $('#btn-flush-slot')?.addEventListener('click', async () => {
      try {
        const res = await fetchJson('/api/camera/flush-slot', { method: 'POST' });
        renderYoloOpsPanel(res.analysis || {});
        await refreshAll({ manual: false });
        showToast('Slot YOLO disimpan ke tabel histori & prediksi diperbarui.', 'success');
      } catch (err) {
        showToast(err.message || 'Belum ada frame deteksi untuk disimpan.', 'warning');
      }
    });

    $('#date-picker')?.addEventListener('change', (e) => {
      state.date = e.target.value || '';
      state.page = 1;
      handleAsyncFilter(() => Promise.all([loadChartHistory(), loadHistoryTable()]));
    });

    $$('[data-segmented="camera-mode"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.dataset.value !== state.cameraMode) activateCameraMode(btn.dataset.value, { userInitiated: true });
      });
    });

    $('#btn-toggle-overlay')?.addEventListener('click', () => {
      if (state.cameraMode === 'live' && !isYoloLoaded()) return;
      state.showOverlay = !state.showOverlay;
      syncOverlayButton();
      if (state.cameraMode === 'live' && isYoloLoaded()) activateCameraMode('live', { userInitiated: true });
    });

    $('#btn-camera-info')?.addEventListener('click', (e) => {
      state.cameraInfoOpen = !state.cameraInfoOpen;
      $('#camera-info-panel')?.classList.toggle('is-open', state.cameraInfoOpen);
      e.currentTarget.setAttribute('aria-expanded', state.cameraInfoOpen ? 'true' : 'false');
    });

    $('#btn-fullscreen')?.addEventListener('click', () => {
      const stage = $('#camera-stage');
      if (!stage) return;
      if (!document.fullscreenElement) stage.requestFullscreen?.().catch(() => {});
      else document.exitFullscreen?.();
    });

    $$('[data-segmented="predict-horizon"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const val = Number(btn.dataset.value);
        if (val === state.horizon) return;
        state.horizon = val;
        updateSegmentedThumb($('[data-segmented="predict-horizon"]'), val);
        try {
          await loadPrediction();
          renderTrendChart();
        } catch (_) {
          showErrorBanner('Gagal memuat prediksi.');
        }
      });
    });

    const clearHighlight = () => {
      state.highlightedSeries = null;
      $$('[data-highlight-series]').forEach((el) => el.classList.remove('is-highlighted'));
      $('#btn-clear-highlight')?.classList.add('hidden');
      renderTrendChart();
    };
    $$('[data-highlight-series]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.highlightSeries;
        if (state.highlightedSeries === key) return clearHighlight();
        state.highlightedSeries = key;
        $$('[data-highlight-series]').forEach((el) => el.classList.toggle('is-highlighted', el.dataset.highlightSeries === key));
        $('#btn-clear-highlight')?.classList.remove('hidden');
        state.seriesVisible[key] = true;
        $(`[data-series-toggle="${key}"]`)?.classList.add('is-active');
        renderTrendChart();
      });
    });
    $('#btn-clear-highlight')?.addEventListener('click', clearHighlight);

    $$('[data-range]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const range = chip.dataset.range;
        if (range === state.range) return;
        state.range = range;
        state.page = 1;
        $$('[data-range]').forEach((el) => el.classList.toggle('is-active', el === chip));
        handleAsyncFilter(() => Promise.all([loadChartHistory().then(() => renderTrendChart()), loadHistoryTable()]));
      });
    });

    $$('[data-series-toggle]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const key = chip.dataset.seriesToggle;
        state.seriesVisible[key] = !state.seriesVisible[key];
        chip.classList.toggle('is-active', state.seriesVisible[key]);
        renderTrendChart();
      });
    });

    $$('[data-segmented="comp-chart"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.dataset.value === state.compChartType) return;
        state.compChartType = btn.dataset.value;
        updateSegmentedThumb($('[data-segmented="comp-chart"]'), state.compChartType);
        renderCompositionChart();
      });
    });

    $$('[data-segmented="history-view"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.userPickedHistoryView = true;
        state.historyView = btn.dataset.value;
        updateSegmentedThumb($('[data-segmented="history-view"]'), state.historyView);
        toggleHistorySkeleton(false);
      });
    });

    window.addEventListener('resize', () => {
      initAllSegmentedThumbs();
      if (!state.userPickedHistoryView) {
        const nextView = window.innerWidth < 768 ? 'cards' : 'table';
        if (nextView !== state.historyView) {
          state.historyView = nextView;
          updateSegmentedThumb($('[data-segmented="history-view"]'), nextView);
          toggleHistorySkeleton(false);
        }
      }
    }, { passive: true });

    $$('[data-status]').forEach((chip) => {
      chip.addEventListener('click', () => {
        state.statusFilter = chip.dataset.status || '';
        state.page = 1;
        $$('[data-status]').forEach((el) => el.classList.toggle('is-active', el === chip));
        handleAsyncFilter(() => loadHistoryTable());
      });
    });

    $('#history-search')?.addEventListener('input', (e) => {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = setTimeout(() => {
        state.search = e.target.value || '';
        state.page = 1;
        handleAsyncFilter(() => loadHistoryTable());
      }, 250);
    });

    $('#btn-reset-filters')?.addEventListener('click', () => {
      state.statusFilter = '';
      state.search = '';
      state.date = '';
      state.page = 1;
      if ($('#history-search')) $('#history-search').value = '';
      if ($('#date-picker')) $('#date-picker').value = '';
      $$('[data-status]').forEach((el) => el.classList.toggle('is-active', (el.dataset.status || '') === ''));
      handleAsyncFilter(() => Promise.all([loadChartHistory(), loadHistoryTable()]));
    });

    $$('[data-sort]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const f = btn.dataset.sort;
        if (f === 'timestamp') state.sort = state.sort === 'timestamp_desc' ? 'timestamp_asc' : 'timestamp_desc';
        else state.sort = state.sort === 'total_desc' ? 'total_asc' : 'total_desc';
        state.page = 1;
        handleAsyncFilter(() => loadHistoryTable());
      });
    });

    $('#btn-page-prev')?.addEventListener('click', () => {
      if (state.page > 1) {
        state.page -= 1;
        handleAsyncFilter(() => loadHistoryTable());
      }
    });
    $('#btn-page-next')?.addEventListener('click', () => {
      state.page += 1;
      handleAsyncFilter(() => loadHistoryTable());
    });

    const handleRecordClick = (e) => {
      const target = e.target.closest('[data-record-id]');
      if (target) openDetailModal(state.historyRecordsMap.get(String(target.dataset.recordId)));
    };
    $('#history-table-body')?.addEventListener('click', handleRecordClick);
    $('#history-table-body')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        handleRecordClick(e);
      }
    });
    $('#history-cards-wrap')?.addEventListener('click', handleRecordClick);

    $('#btn-close-modal')?.addEventListener('click', closeDetailModal);
    $('#detail-modal')?.addEventListener('click', (e) => {
      if (e.target.id === 'detail-modal') closeDetailModal();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeDetailModal();
    });

    $('#btn-export-csv')?.addEventListener('click', () => {
      const params = new URLSearchParams({
        range: state.date ? '3h' : state.range,
        sort: state.sort,
        camera_id: state.activeCameraId,
      });
      if (state.date) params.set('date', state.date);
      if (state.statusFilter) params.set('status', state.statusFilter);
      if (state.search.trim()) params.set('search', state.search.trim());
      const link = document.createElement('a');
      link.href = `/api/traffic/export?${params.toString()}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      showToast('Export CSV dimulai.', 'success');
    });
  }

  document.addEventListener('tm:theme', () => {
    syncChartColors();
    if (trendChart) {
      trendChart.destroy();
      trendChart = null;
    }
    if (compChart) {
      compChart.destroy();
      compChart = null;
    }
    renderTrendChart();
    renderCompositionChart();
  });

  function init() {
    renderCameraSelector();
    initAllSegmentedThumbs();
    bindEvents();
    activateCameraMode(initialCameraMode, { userInitiated: false });
    startTimers();
    refreshAll({ manual: false });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
