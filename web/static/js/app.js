/**
 * Traffic Monitor — Simpang Lima, Jl. Asia Afrika, Bandung (YOLO + XGBoost)
 * Warm Daylight Civic Edition — includes all Graphify PR #1 fixes:
 * - #2: try/catch/finally in loadChartHistory (skeleton always cleared)
 * - #3: restore existing history view on toggleHistorySkeleton(false)
 * - #4: dynamic state lookup inside trend chart tooltip title
 * - #5: dynamic dataset sum inside composition chart tooltip label
 * - #6: continuous collision-free movement for ALL lane vehicles (no freezing)
 * - #7: AbortController + requestId guard against history fetch race conditions
 */

(() => {
  'use strict';

  const CAMERA_CFG = window.__CAMERA_CONFIG__ || {
    mode: 'fallback',
    active_stream_url: '',
    has_live_source: false,
    fallback_video_url: '/static/videos/asia_afrika_sample.mp4',
    has_fallback_video: false,
    refresh_interval_sec: 8,
    thresholds: { lancar_max: 18, padat_max: 32 },
  };

  const REFRESH_INTERVAL = Number(CAMERA_CFG.refresh_interval_sec) || 10;
  const PER_PAGE = 10;
  const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Consistent 4-class YOLO + Warm Daylight Civic palette
  const COLORS = {
    total: '#181A18',
    prediksi: '#0F766E',
    motor: '#0F766E',
    mobil: '#334155',
    bus: '#D97706',
    truk: '#7C2D12',
    ambulance: '#DC2626',
    lowDot: '#0284C7',
    normalDot: '#16A34A',
    heavyDot: '#DC2626',
    highDot: '#D97706',
    grid: '#EAE8E1',
    tick: '#636761',
  };

  // Warna grafik mengikuti tema aktif (gelap / terang)
  function syncChartColors() {
    const css = getComputedStyle(document.documentElement);
    const v = (name) => css.getPropertyValue(name).trim();
    Object.assign(COLORS, {
      total: v('--text-primary'), prediksi: v('--accent'), motor: v('--series-motor'),
      mobil: v('--series-mobil'), bus: v('--series-bus'), truk: v('--series-truk'),
      grid: v('--border-subtle'), tick: v('--text-secondary'), surface: v('--surface'), border: v('--border'),
    });
  }
  syncChartColors();

  const STATUS_LABELS = {
    low: 'Sepi',
    normal: 'Lancar',
    heavy: 'Macet',
    high: 'Padat',
  };

  const initialCameraMode = CAMERA_CFG.has_live_source ? 'live' : 'simulation';

  const state = {
    date: '',
    range: '24h', // 3h | 12h | 24h (interval 15 menit)
    horizon: 15, // 15 | 30 | 60 (menit)
    statusFilter: '',
    search: '',
    sort: 'timestamp_desc',
    page: 1,
    historyView: window.innerWidth < 768 ? 'cards' : 'table',
    userPickedHistoryView: false,
    compChartType: 'doughnut',
    cameraMode: initialCameraMode,
    showOverlay: true,
    cameraInfoOpen: false,
    autoRefresh: true,
    countdown: REFRESH_INTERVAL,
    isRefreshing: false,
    currentData: null,
    chartHistory: [],
    chartSummary: { motor: 0, mobil: 0, bus: 0, truk: 0 },
    predictions: [],
    highlightedSeries: null,
    seriesVisible: {
      total: true,
      prediksi: true,
      motor: true,
      mobil: true,
      bus: true,
      truk: true,
    },
    prevKpi: { total: 0, motor: 0, mobil: 0, bus: 0, truk: 0, predTotal: 0 },
    historyRecordsMap: new Map(),
  };

  let trendChart = null;
  let compChart = null;
  let hlsInstance = null;
  let countdownTimer = null;
  let searchDebounceTimer = null;
  let clockTimer = null;
  let simRafId = null;
  let simResizeHandler = null;
  let simLanes = [];
  let simTrees = [];

  // Race-condition guards (#7)
  let historyAbortController = null;
  let historyRequestId = 0;
  let chartAbortController = null;
  let chartRequestId = 0;

  // =========================================================================
  // DOM Utilities
  // =========================================================================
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
    return '#6E726B';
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
    const h = hex.replace('#', '');
    const r = parseInt(h.substring(0, 2), 16);
    const g = parseInt(h.substring(2, 4), 16);
    const b = parseInt(h.substring(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function animateCount(el, fromVal, toVal, duration = 420) {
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
      const eased = 1 - Math.pow(1 - progress, 4);
      el.textContent = formatNumber(startVal + diff * eased);
      if (progress < 1) {
        requestAnimationFrame(tick);
      } else {
        el.textContent = formatNumber(endVal);
      }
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
      success: '#16A34A',
      warning: '#D97706',
      error: '#DC2626',
      info: '#0F766E',
    };

    const el = document.createElement('div');
    el.className = 'toast-item pointer-events-auto rounded-lg bg-[var(--surface)] border border-[var(--border)] shadow-md px-3.5 py-2.5 text-xs font-medium text-[var(--text-primary)] flex items-center gap-2.5';
    el.innerHTML = `
      <span class="w-2 h-2 rounded-full shrink-0" style="background:${dotColors[type] || dotColors.info}"></span>
      <span class="leading-snug">${escapeHtml(message)}</span>
    `;
    container.appendChild(el);

    setTimeout(() => {
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 200);
    }, 3000);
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
  // Sliding Segmented Controls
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

    const left = activeBtn.offsetLeft - 3;
    const width = activeBtn.offsetWidth;
    thumb.style.width = `${width}px`;
    thumb.style.transform = `translateX(${left}px)`;
  }

  function initAllSegmentedThumbs() {
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), state.cameraMode);
    updateSegmentedThumb($('[data-segmented="predict-horizon"]'), state.horizon);
    updateSegmentedThumb($('[data-segmented="comp-chart"]'), state.compChartType);
    updateSegmentedThumb($('[data-segmented="history-view"]'), state.historyView);
  }

  // =========================================================================
  // Camera Feed & Single Synced Status Badge
  // =========================================================================
  function setCameraBadge(label, tone = 'sim', sourceDesc = '', pulsing = false) {
    const badge = $('#stream-mode-badge');
    const dot = $('#stream-mode-dot');
    const text = $('#stream-mode-label');
    const infoStatus = $('#info-connection-status');

    const map = {
      live: { cls: 'status-lancar', color: '#16A34A' },
      backup: { cls: 'status-padat', color: '#D97706' },
      sim: { cls: 'status-neutral', color: '#0F766E' },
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

  function hideAllMediaLayers() {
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
      // Simulasi canvas tetap bisa menampilkan kotak deteksi skematik
      btn.disabled = false;
      btn.classList.remove('is-waiting');
      btn.setAttribute('aria-pressed', state.showOverlay ? 'true' : 'false');
      textEl.textContent = state.showOverlay ? 'Box Deteksi: On' : 'Box Deteksi: Off';
      return;
    }

    if (!isYoloLoaded()) {
      // Model YOLO .pt belum tersedia -> tampilkan non-aktif yang jujur
      btn.disabled = true;
      btn.classList.add('is-waiting');
      btn.setAttribute('aria-pressed', 'false');
      textEl.textContent = 'Box: Menunggu YOLO';
      return;
    }

    btn.disabled = false;
    btn.classList.remove('is-waiting');
    btn.setAttribute('aria-pressed', state.showOverlay ? 'true' : 'false');
    textEl.textContent = state.showOverlay ? 'Box Deteksi: On' : 'Box Deteksi: Off';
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
        setCameraBadge('Simulasi', 'sim', 'Simulasi Simpang Lima', false);
        startCanvasSimulation();
      };
      return;
    }

    if (canvas) canvas.classList.remove('hidden');
    setCameraBadge('Simulasi', 'sim', 'Simulasi Simpang Lima', false);
    startCanvasSimulation();
  }

  function startMjpegFallback({ useOverlay = false } = {}) {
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
    const badgeLabel = yoloReady && useOverlay ? 'YOLO LIVE' : 'LIVE CCTV';
    const desc = yoloReady && useOverlay
      ? 'Live ATCS SP Lima + Deteksi YOLO'
      : 'Live CCTV ATCS SP Lima (MJPEG)';

    mjpeg.classList.remove('hidden');
    mjpeg.src = `${CAMERA_CFG.mjpeg_url}?overlay=${ov}&t=${Date.now()}`;
    setCameraBadge(badgeLabel, 'live', desc, true);
    mjpeg.onerror = () => {
      showToast('Stream CCTV sedang tidak tersedia, beralih ke Simulasi.', 'warning');
      startSimulationOrBackup({ preferMp4: true });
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

    const handleStreamUnavailable = () => {
      showToast('Stream HLS tidak tersedia, beralih ke Simulasi.', 'warning');
      startSimulationOrBackup({ preferMp4: true });
    };

    if (window.Hls && window.Hls.isSupported()) {
      video.classList.remove('hidden');
      // Konfigurasi stabil untuk fMP4 HLS standar (tanpa low-latency agresif)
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
        video.play().catch(() => {});
        setCameraBadge('LIVE CCTV', 'live', 'Live CCTV ATCS SP Lima (HLS)', true);
      });

      let fatalRetries = 0;
      hlsInstance.on(window.Hls.Events.ERROR, (_, data) => {
        if (!data || !data.fatal) return;
        fatalRetries += 1;
        if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR && fatalRetries <= 3) {
          hlsInstance.startLoad();
          return;
        }
        if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && fatalRetries <= 3) {
          hlsInstance.recoverMediaError();
          return;
        }
        handleStreamUnavailable();
      });
      return;
    }

    if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.classList.remove('hidden');
      video.src = hlsSource;
      video.play().catch(() => {});
      setCameraBadge('LIVE CCTV', 'live', 'Live CCTV ATCS SP Lima (HLS)', true);
      video.onerror = handleStreamUnavailable;
      return;
    }

    // Fallback MJPEG hanya bila browser sama sekali tidak mendukung HLS / MSE
    startMjpegFallback({ useOverlay: false });
  }

  function activateCameraMode(mode, { userInitiated = false } = {}) {
    if (mode === 'simulation') {
      startSimulationOrBackup({ preferMp4: false });
      return;
    }

    if (!CAMERA_CFG.has_live_source && !CAMERA_CFG.hls_url && !CAMERA_CFG.mjpeg_url) {
      startSimulationOrBackup({ preferMp4: true });
      if (userInitiated) {
        showToast('URL ATCS live belum dikonfigurasi. Tetap di mode Simulasi.', 'info');
      }
      return;
    }

    const yoloReady = isYoloLoaded();
    const cfgMode = CAMERA_CFG.mode;

    // Jika model YOLO sudah aktif & Box Deteksi ON -> gunakan /video_feed?overlay=1
    if (yoloReady && state.showOverlay && CAMERA_CFG.mjpeg_url) {
      startMjpegFallback({ useOverlay: true });
      return;
    }

    // Mode YouTube eksplisit
    if (cfgMode === 'youtube' && CAMERA_CFG.youtube_url) {
      hideAllMediaLayers();
      state.cameraMode = 'live';
      updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'live');
      syncOverlayButton();
      const yt = $('#cctv-youtube');
      let url = CAMERA_CFG.youtube_url;
      const sep = url.includes('?') ? '&' : '?';
      if (!url.includes('autoplay=')) {
        url += `${sep}autoplay=1&mute=1&rel=0&playsinline=1`;
      }
      yt.src = url;
      yt.classList.remove('hidden');
      setCameraBadge('LIVE CCTV', 'live', 'Live YouTube', true);
      return;
    }

    // Mode MJPEG eksplisit (di-set lewat env STREAM_MODE=mjpeg)
    if (cfgMode === 'mjpeg' && CAMERA_CFG.mjpeg_url) {
      startMjpegFallback({ useOverlay: yoloReady && state.showOverlay });
      return;
    }

    // Default saat YOLO belum siap / Box Deteksi Off:
    // putar HLS fMP4 melalui proxy Flask same-origin (/hls_proxy/index.m3u8).
    if (CAMERA_CFG.hls_proxy_url || CAMERA_CFG.hls_url) {
      startHlsDirect();
      return;
    }

    startMjpegFallback({ useOverlay: false });
  }

  // =========================================================================
  // Clean Top-Down Schematic Road Simulation — Simpang Lima, Jl. Asia Afrika
  // (#6 fix): ALL lane vehicles keep moving with gap checks — zero freezing!
  // Supports optional YOLO-style thin bounding boxes when Box Deteksi is ON.
  // =========================================================================
  function createVehicle(kind, xPos, laneDir) {
    const spec =
      kind === 'bus'
        ? { len: 0.086, wid: 0.056, color: '#F59E0B', roof: '#D97706', box: '#D97706', speedMul: 0.78, conf: 0.86 + Math.random() * 0.1 }
        : kind === 'truk'
        ? { len: 0.074, wid: 0.052, color: '#9A3412', roof: '#7C2D12', box: '#B45309', speedMul: 0.72, conf: 0.81 + Math.random() * 0.12 }
        : kind === 'mobil'
        ? { len: 0.048, wid: 0.04, color: '#F8FAFC', roof: '#E2E8F0', box: '#94A3B8', speedMul: 1.0, conf: 0.83 + Math.random() * 0.13 }
        : { len: 0.022, wid: 0.019, color: '#14B8A6', roof: '#0F766E', box: '#14B8A6', speedMul: 1.16, conf: 0.75 + Math.random() * 0.17 };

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
      const count = pool.length;
      const step = trackLen / count;
      for (let i = 0; i < count; i++) {
        const startX = -0.14 + i * step;
        lane.vehicles.push(createVehicle(pool[i], startX, lane.dir));
      }
    });

    // Olive canopy trees lining Jl. Asia Afrika sidewalks
    simTrees = [
      { xPct: 0.08, yPct: 0.11, r: 0.032, tone: '#658165' },
      { xPct: 0.24, yPct: 0.115, r: 0.028, tone: '#587258' },
      { xPct: 0.42, yPct: 0.105, r: 0.034, tone: '#6E8A6E' },
      { xPct: 0.62, yPct: 0.115, r: 0.03, tone: '#658165' },
      { xPct: 0.8, yPct: 0.11, r: 0.033, tone: '#5C775C' },
      { xPct: 0.93, yPct: 0.12, r: 0.027, tone: '#6E8A6E' },

      { xPct: 0.11, yPct: 0.885, r: 0.032, tone: '#5C775C' },
      { xPct: 0.29, yPct: 0.89, r: 0.028, tone: '#6E8A6E' },
      { xPct: 0.5, yPct: 0.882, r: 0.034, tone: '#658165' },
      { xPct: 0.71, yPct: 0.89, r: 0.03, tone: '#587258' },
      { xPct: 0.88, yPct: 0.885, r: 0.032, tone: '#658165' },
    ];
  }

  /**
   * Per-lane physics (#6):
   * ALL vehicles in `lane.vehicles` advance AND check gaps continuously so none
   * ever freeze or overlap when the density cap fluctuates. Extra vehicles fade
   * out smoothly only when outside the visible road edge or via soft opacity.
   */
  function updateSimLanePhysics(lane, dt, baseSpeed, activeCap, minGap) {
    const vehicles = lane.vehicles;
    if (!vehicles.length) return vehicles;

    const trackLen = 1.28; // [-0.14 .. +1.14]
    const minX = -0.14;

    // Assign visibility preference cleanly without halting hidden vehicles
    vehicles.forEach((v, idx) => {
      const wantVisible = idx < activeCap;
      if (wantVisible) {
        v.visible = true;
      } else if (v.x < -0.08 || v.x > 1.08) {
        v.visible = false;
      }
      const targetAlpha = v.visible ? 1 : 0;
      v.alpha += (targetAlpha - v.alpha) * Math.min(1, dt * 4.5);
    });

    // Sort a shallow copy so index 0 is farthest ahead in direction of travel
    const ordered = [...vehicles];
    if (lane.dir > 0) {
      ordered.sort((a, b) => b.x - a.x);
    } else {
      ordered.sort((a, b) => a.x - b.x);
    }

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

        if (gap < safeDist) {
          allowedSpeed = 0;
        } else if (gap < freeDist) {
          const factor = (gap - safeDist) / (freeDist - safeDist);
          allowedSpeed = Math.min(desiredSpeed, Math.max(0.012, desiredSpeed * factor));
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
      const status = (state.currentData && state.currentData.status) || 'Padat';

      const densityCfg =
        status === 'Macet'
          ? { cap: 7, speed: 0.045, gap: 0.024 }
          : status === 'Padat'
          ? { cap: 5, speed: 0.11, gap: 0.042 }
          : { cap: 3, speed: 0.19, gap: 0.068 };

      // 1. Warm sidewalks (#D6D3CB)
      ctx.fillStyle = '#D6D3CB';
      ctx.fillRect(0, 0, w, h);

      // Subtle paving seams
      ctx.strokeStyle = 'rgba(24, 26, 24, 0.05)';
      ctx.lineWidth = Math.max(1, w * 0.0012);
      const tileW = w / 16;
      for (let i = 1; i < 16; i++) {
        ctx.beginPath();
        ctx.moveTo(i * tileW, 0);
        ctx.lineTo(i * tileW, h * 0.22);
        ctx.moveTo(i * tileW, h * 0.78);
        ctx.lineTo(i * tileW, h);
        ctx.stroke();
      }

      // 2. Curb edges
      ctx.fillStyle = '#C2BEB4';
      ctx.fillRect(0, h * 0.21, w, h * 0.02);
      ctx.fillRect(0, h * 0.77, w, h * 0.02);

      // 3. Matte slate asphalt road (#2B3036)
      ctx.fillStyle = '#2B3036';
      ctx.fillRect(0, h * 0.23, w, h * 0.54);

      // Simpang Lima subtle cross-street zebra hint on left
      ctx.fillStyle = 'rgba(231, 229, 223, 0.32)';
      for (let y = h * 0.26; y < h * 0.74; y += h * 0.072) {
        ctx.fillRect(w * 0.14, y, w * 0.036, h * 0.036);
      }

      // 4. Double cream median
      ctx.strokeStyle = '#E7E5DF';
      ctx.lineWidth = Math.max(1.5, h * 0.0045);
      ctx.globalAlpha = 0.78;
      ctx.beginPath();
      ctx.moveTo(0, h * 0.493);
      ctx.lineTo(w, h * 0.493);
      ctx.moveTo(0, h * 0.507);
      ctx.lineTo(w, h * 0.507);
      ctx.stroke();

      // 5. Thin dashed lane dividers
      ctx.lineWidth = Math.max(1.2, h * 0.0032);
      ctx.globalAlpha = 0.5;
      ctx.setLineDash([w * 0.03, w * 0.032]);
      [0.375, 0.625].forEach((yp) => {
        ctx.beginPath();
        ctx.moveTo(0, h * yp);
        ctx.lineTo(w, h * yp);
        ctx.stroke();
      });
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;

      // 6. Subtle direction chevrons
      ctx.strokeStyle = 'rgba(231, 229, 223, 0.16)';
      ctx.lineWidth = Math.max(1.5, h * 0.0035);
      const drawArrow = (ax, ay, dir) => {
        const s = w * 0.011;
        ctx.beginPath();
        ctx.moveTo(ax - s * dir, ay - s * 0.65);
        ctx.lineTo(ax, ay);
        ctx.lineTo(ax - s * dir, ay + s * 0.65);
        ctx.stroke();
      };
      [0.315, 0.435].forEach((yp) => {
        drawArrow(w * 0.42, h * yp, 1);
        drawArrow(w * 0.72, h * yp, 1);
      });
      [0.565, 0.685].forEach((yp) => {
        drawArrow(w * 0.36, h * yp, -1);
        drawArrow(w * 0.66, h * yp, -1);
      });

      // 7. Vehicles + optional clean YOLO bounding box overlay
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
          const rad = Math.min(vw, vh) * (v.kind === 'motor' ? 0.45 : 0.24);

          ctx.save();
          ctx.globalAlpha = v.alpha;

          // Ground shadow
          ctx.fillStyle = 'rgba(0, 0, 0, 0.22)';
          ctx.beginPath();
          ctx.roundRect(vx - vw / 2 + 2, vy - vh / 2 + 2, vw, vh, rad);
          ctx.fill();

          // Body
          ctx.fillStyle = v.color;
          ctx.beginPath();
          ctx.roundRect(vx - vw / 2, vy - vh / 2, vw, vh, rad);
          ctx.fill();

          if (v.kind === 'mobil') {
            ctx.fillStyle = '#334155';
            const wsX = v.dir > 0 ? vx + vw * 0.06 : vx - vw * 0.24;
            ctx.beginPath();
            ctx.roundRect(wsX, vy - vh * 0.36, vw * 0.18, vh * 0.72, 2);
            ctx.fill();
            ctx.fillStyle = v.roof;
            const rfX = v.dir > 0 ? vx - vw * 0.2 : vx - vw * 0.06;
            ctx.beginPath();
            ctx.roundRect(rfX, vy - vh * 0.33, vw * 0.28, vh * 0.66, 2);
            ctx.fill();
          } else if (v.kind === 'bus') {
            ctx.fillStyle = '#2B3036';
            const wsX = v.dir > 0 ? vx + vw * 0.33 : vx - vw * 0.45;
            ctx.beginPath();
            ctx.roundRect(wsX, vy - vh * 0.38, vw * 0.12, vh * 0.76, 2);
            ctx.fill();
            ctx.fillStyle = 'rgba(255, 255, 255, 0.28)';
            ctx.fillRect(vx - vw * 0.24, vy - vh * 0.22, vw * 0.48, vh * 0.44);
          } else if (v.kind === 'truk') {
            ctx.fillStyle = '#431407';
            const cabX = v.dir > 0 ? vx + vw * 0.2 : vx - vw * 0.48;
            ctx.beginPath();
            ctx.roundRect(cabX, vy - vh * 0.42, vw * 0.28, vh * 0.84, 2);
            ctx.fill();
          } else {
            ctx.fillStyle = '#181A18';
            ctx.beginPath();
            ctx.arc(vx - v.dir * vw * 0.08, vy, Math.max(2, vh * 0.32), 0, Math.PI * 2);
            ctx.fill();
          }

          // Optional clean YOLO bounding box + confidence tag
          if (state.showOverlay) {
            const pad = 3;
            const bx = vx - vw / 2 - pad;
            const by = vy - vh / 2 - pad;
            const bw = vw + pad * 2;
            const bh = vh + pad * 2;

            ctx.strokeStyle = v.boxColor;
            ctx.lineWidth = Math.max(1, w * 0.0014);
            ctx.strokeRect(bx, by, bw, bh);

            const tag = `${v.kind} ${v.conf.toFixed(2)}`;
            ctx.font = `600 ${fontPx}px "Plus Jakarta Sans", sans-serif`;
            const tw = ctx.measureText(tag).width + 6;
            const th = fontPx + 4;
            const ty = Math.max(h * 0.235, by - th - 1);

            ctx.fillStyle = 'rgba(24, 26, 24, 0.82)';
            ctx.fillRect(bx, ty, tw, th);
            ctx.fillStyle = '#F6F5F1';
            ctx.textBaseline = 'middle';
            ctx.fillText(tag, bx + 3, ty + th / 2 + 0.5);
          }

          ctx.restore();
        }
      }

      // 8. Olive canopy trees
      for (const t of simTrees) {
        const tx = t.xPct * w;
        const ty = t.yPct * h;
        const tr = t.r * w;
        ctx.fillStyle = 'rgba(24, 26, 24, 0.11)';
        ctx.beginPath();
        ctx.arc(tx + tr * 0.14, ty + tr * 0.16, tr, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = t.tone;
        ctx.beginPath();
        ctx.arc(tx, ty, tr, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = 'rgba(255, 255, 255, 0.1)';
        ctx.beginPath();
        ctx.arc(tx - tr * 0.22, ty - tr * 0.22, tr * 0.55, 0, Math.PI * 2);
        ctx.fill();
      }

      if (!REDUCED_MOTION) {
        simRafId = requestAnimationFrame(drawFrame);
      }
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
  // REST API Fetching (with AbortController & finally cleanup)
  // =========================================================================
  async function fetchJson(url, { signal } = {}) {
    const res = await fetch(url, { headers: { Accept: 'application/json' }, signal });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.error || `HTTP ${res.status}`);
    }
    return res.json();
  }

  async function loadCurrent() {
    const data = await fetchJson('/api/traffic/current');
    state.currentData = data;
    renderCurrentKpi(data);
    return data;
  }

  async function loadPrediction() {
    const data = await fetchJson(`/api/traffic/predict?horizon=${state.horizon}`);
    state.predictions = data.predictions || [];
    renderPredictionCard(data);
    return data;
  }

  // (#2 fix): always hide chart skeletons inside finally
  async function loadChartHistory() {
    if (chartAbortController) chartAbortController.abort();
    chartAbortController = new AbortController();
    const reqId = ++chartRequestId;

    const params = new URLSearchParams({ range: state.range, sort: 'timestamp_asc' });
    if (state.date) params.set('date', state.date);

    $('#line-chart-skeleton')?.classList.remove('hidden');
    $('#comp-chart-skeleton')?.classList.remove('hidden');

    try {
      const data = await fetchJson(`/api/traffic/history?${params.toString()}`, {
        signal: chartAbortController.signal,
      });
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

  // (#3 & #7 fix): AbortController + requestId guard + restore view on error
  async function loadHistoryTable() {
    if (historyAbortController) historyAbortController.abort();
    historyAbortController = new AbortController();
    const reqId = ++historyRequestId;

    const params = new URLSearchParams({
      range: state.date ? '3h' : state.range,
      sort: state.sort,
      page: String(state.page),
      per_page: String(PER_PAGE),
    });
    if (state.date) params.set('date', state.date);
    if (state.statusFilter) params.set('status', state.statusFilter);
    if (state.search.trim()) params.set('search', state.search.trim());

    toggleHistorySkeleton(true);
    try {
      const data = await fetchJson(`/api/traffic/history?${params.toString()}`, {
        signal: historyAbortController.signal,
      });
      if (reqId !== historyRequestId) return null;
      renderHistoryList(data);
      return data;
    } catch (err) {
      if (err && err.name === 'AbortError') return null;
      throw err;
    } finally {
      if (reqId === historyRequestId) {
        toggleHistorySkeleton(false);
      }
    }
  }

  async function refreshAll({ manual = false } = {}) {
    if (state.isRefreshing) return;
    state.isRefreshing = true;
    $('#icon-refresh')?.classList.add('is-spinning');

    try {
      await Promise.all([loadCurrent(), loadPrediction(), loadChartHistory(), loadHistoryTable()]);
      renderTrendChart();
      hideErrorBanner();
      $('#last-updated-text').textContent = formatNowTime();
      state.countdown = REFRESH_INTERVAL;
      if (manual) showToast('Data berhasil diperbarui.', 'success');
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
  // Render KPI & Prediction
  // =========================================================================
  function renderCurrentKpi(data) {
    animateCount($('#kpi-total'), state.prevKpi.total, data.total);
    animateCount($('#kpi-motor'), state.prevKpi.motor, data.motor);
    animateCount($('#kpi-mobil'), state.prevKpi.mobil, data.mobil);
    animateCount($('#kpi-bus'), state.prevKpi.bus, data.bus);
    animateCount($('#kpi-truk'), state.prevKpi.truk, data.truk);

    state.prevKpi.total = data.total;
    state.prevKpi.motor = data.motor;
    state.prevKpi.mobil = data.mobil;
    state.prevKpi.bus = data.bus;
    state.prevKpi.truk = data.truk;

    const totalSafe = Math.max(1, data.total);
    $('#kpi-motor-share').textContent = `${((data.motor / totalSafe) * 100).toFixed(0)}%`;
    $('#kpi-mobil-share').textContent = `${((data.mobil / totalSafe) * 100).toFixed(0)}%`;
    $('#kpi-bus-share').textContent = `${((data.bus / totalSafe) * 100).toFixed(0)}%`;
    $('#kpi-truk-share').textContent = `${((data.truk / totalSafe) * 100).toFixed(0)}%`;

    const delta = Number(data.delta_persen) || 0;
    const sign = delta > 0 ? '+' : '';
    const arrow = delta > 0 ? '↑' : delta < 0 ? '↓' : '→';
    const deltaEl = $('#kpi-delta');
    deltaEl.textContent = `${arrow} ${sign}${delta.toFixed(1)}%`;
    deltaEl.className = `font-semibold ${
      delta > 5 ? 'text-[var(--status-heavy-text)]' : delta < -5 ? 'text-[var(--status-normal-text)]' : 'text-[var(--text-secondary)]'
    }`;

    const badge = $('#kpi-status-badge');
    const st = data.kepadatan || data.status || 'normal';
    const stText = data.status_label || statusLabel(st);
    badge.className = `status-badge ${statusClass(st)} shrink-0 mt-0.5`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(st)}"></span>${escapeHtml(stText)}`;

    $('#kpi-subtitle').textContent = `Rata-rata: ${formatNumber(data.daily_avg || data.total)} · Maks: ${formatNumber(data.daily_max || data.total)}`;

    // Indikator darurat Ambulance (muncul bila terdeteksi > 0)
    const ambCount = Number(data.ambulance) || 0;
    const ambEl = $('#kpi-ambulance-count');
    if (ambEl) ambEl.textContent = formatNumber(ambCount);
    const ambBadge = $('#ambulance-alert-badge');
    const ambText = $('#ambulance-alert-text');
    if (ambBadge) {
      ambBadge.classList.toggle('hidden', ambCount <= 0);
      if (ambText && ambCount > 0) {
        ambText.textContent = ambCount > 1 ? `${ambCount} Ambulance terdeteksi` : 'Ambulance terdeteksi';
      }
    }

    // Info Sistem FPS & Confidence
    const fpsEl = $('#info-fps');
    const confEl = $('#info-conf');
    if (fpsEl) fpsEl.textContent = (Number(data.fps) || 0).toFixed(1);
    if (confEl) confEl.textContent = `${Math.round((Number(data.avg_confidence) || 0) * 100)}%`;

    // Compact slim status bar below video
    const hudText = $('#hud-status-text');
    const hudDot = $('#hud-status-dot');
    if (hudText) hudText.textContent = `${formatNumber(data.total)} kend/15m · ${stText}`;
    if (hudDot) hudDot.style.backgroundColor = statusDotColor(st);
  }

  function renderPredictionCard(res) {
    const target = res.target;
    if (!target) return;

    const isXgb = res.model_status === 'xgboost' || res.model_source === 'XGBoost';
    $('#predict-model-label').textContent = isXgb ? 'XGBoost' : 'Baseline';
    $('#pred-target-time').textContent = `${target.time} (${target.day_name})`;
    animateCount($('#pred-total'), state.prevKpi.predTotal, target.total, 400);
    state.prevKpi.predTotal = target.total;

    const st = target.kepadatan || target.status || 'normal';
    const stText = target.status_label || statusLabel(st);
    const badge = $('#pred-status-badge');
    badge.className = `status-badge ${statusClass(st)} shrink-0 mt-1`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(st)}"></span>${escapeHtml(stText)}`;

    const delta = Number(target.delta_persen) || 0;
    const sign = delta > 0 ? '+' : '';
    const deltaEl = $('#pred-delta');
    deltaEl.textContent = `${sign}${delta.toFixed(1)}% vs saat ini`;
    deltaEl.className = `font-semibold ${
      delta > 5 ? 'text-[var(--status-heavy-text)]' : delta < -5 ? 'text-[var(--status-normal-text)]' : 'text-[var(--text-primary)]'
    }`;

    $('#pred-confidence').textContent = `${target.confidence}%`;
    $('#pred-motor').textContent = formatNumber(target.motor);
    $('#pred-mobil').textContent = formatNumber(target.mobil);
    $('#pred-bus').textContent = formatNumber(target.bus);
    $('#pred-truk').textContent = formatNumber(target.truk);
    $('#chart-horizon-text').textContent = `+${state.horizon} Menit`;
  }

  // =========================================================================
  // Chart.js — Light Editorial Mode (#4 & #5 dynamic tooltip closures)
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

    const histLabels = hist.map((r) => (state.range === '3h' ? r.label_short : r.label_short));
    const predLabels = preds.map((p) => p.label_short);
    const labels = [...histLabels, ...predLabels];
    const padNulls = new Array(preds.length).fill(null);

    const predData = new Array(Math.max(0, hist.length - 1)).fill(null);
    if (hist.length > 0) predData.push(hist[hist.length - 1].total);
    preds.forEach((p) => predData.push(p.total));

    const totalAlpha = getLineAlpha('total');
    const predAlpha = state.highlightedSeries ? 0.22 : 1;

    const datasets = [
      {
        label: 'Total Aktual',
        data: [...hist.map((r) => r.total), ...padNulls],
        borderColor: hexToRgba(COLORS.total, totalAlpha),
        backgroundColor: hexToRgba(COLORS.prediksi, totalAlpha * 0.09),
        borderWidth: 2.2,
        tension: 0.34,
        pointRadius: state.range === '3h' ? 0 : 2.2,
        pointHoverRadius: 5,
        pointBackgroundColor: COLORS.total,
        fill: true,
        hidden: !state.seriesVisible.total,
      },
      {
        label: `Prediksi (+${state.horizon} Mnt)`,
        data: predData,
        borderColor: hexToRgba(COLORS.prediksi, predAlpha),
        backgroundColor: 'transparent',
        borderWidth: 2.2,
        borderDash: [6, 5],
        tension: 0.32,
        pointRadius: 4,
        pointBackgroundColor: COLORS.surface,
        pointBorderColor: COLORS.prediksi,
        pointBorderWidth: 2,
        pointHoverRadius: 6,
        fill: false,
        hidden: !state.seriesVisible.prediksi,
      },
      {
        label: 'Motor',
        data: [...hist.map((r) => r.motor), ...padNulls],
        borderColor: hexToRgba(COLORS.motor, getLineAlpha('motor')),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'motor' ? 2.6 : 1.7,
        tension: 0.34,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.motor,
      },
      {
        label: 'Mobil',
        data: [...hist.map((r) => r.mobil), ...padNulls],
        borderColor: hexToRgba(COLORS.mobil, getLineAlpha('mobil')),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'mobil' ? 2.6 : 1.7,
        tension: 0.34,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.mobil,
      },
      {
        label: 'Bus',
        data: [...hist.map((r) => r.bus), ...padNulls],
        borderColor: hexToRgba(COLORS.bus, getLineAlpha('bus')),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'bus' ? 2.6 : 1.7,
        tension: 0.34,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.bus,
      },
      {
        label: 'Truk',
        data: [...hist.map((r) => r.truk), ...padNulls],
        borderColor: hexToRgba(COLORS.truk, getLineAlpha('truk')),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'truk' ? 2.6 : 1.7,
        tension: 0.34,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.truk,
      },
    ];

    const maxTicks = state.range === '15m' ? 8 : state.range === '3h' ? 12 : 10;

    if (trendChart) {
      trendChart.data.labels = labels;
      trendChart.data.datasets = datasets;
      trendChart.options.scales.x.ticks.maxTicksLimit = maxTicks;
      // (#4 fix): ensure callback always reads live state.chartHistory.length
      trendChart.options.plugins.tooltip.callbacks.title = (items) => {
        if (!items.length) return '';
        const idx = items[0].dataIndex;
        return idx >= state.chartHistory.length
          ? `Proyeksi · ${items[0].label}`
          : `Aktual · ${items[0].label}`;
      };
      trendChart.update();
    } else {
      trendChart = new window.Chart(canvas.getContext('2d'), {
        type: 'line',
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: REDUCED_MOTION ? false : { duration: 360, easing: 'easeOutQuart' },
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: { display: false },
            tooltip: {
              enabled: true,
              backgroundColor: COLORS.surface,
              borderColor: COLORS.border,
              borderWidth: 1,
              titleColor: COLORS.total,
              bodyColor: COLORS.tick,
              padding: 12,
              cornerRadius: 8,
              boxPadding: 5,
              displayColors: true,
              titleFont: { family: '"Plus Jakarta Sans", sans-serif', weight: '700', size: 12 },
              bodyFont: { family: '"Plus Jakarta Sans", sans-serif', size: 12 },
              callbacks: {
                // (#4 fix): always read fresh state.chartHistory.length, never closed-over hist
                title: (items) => {
                  if (!items.length) return '';
                  const idx = items[0].dataIndex;
                  return idx >= state.chartHistory.length
                    ? `Proyeksi · ${items[0].label}`
                    : `Aktual · ${items[0].label}`;
                },
                label: (ctx) => {
                  if (ctx.parsed.y === null || ctx.parsed.y === undefined) return null;
                  return ` ${ctx.dataset.label}: ${formatNumber(ctx.parsed.y)} kend/15m`;
                },
              },
            },
          },
          scales: {
            x: {
              grid: { display: false },
              border: { color: COLORS.border },
              ticks: {
                color: COLORS.tick,
                maxTicksLimit: maxTicks,
                font: { family: '"Plus Jakarta Sans", sans-serif', size: 11 },
              },
            },
            y: {
              beginAtZero: true,
              grid: { color: COLORS.grid, drawTicks: false },
              border: { display: false },
              ticks: {
                color: COLORS.tick,
                padding: 8,
                font: { family: '"Plus Jakarta Sans", sans-serif', size: 11 },
              },
            },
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
    const displaySum = Math.max(1, motor + mobil + bus + truk);

    $('#comp-motor-val').textContent = formatNumber(motor);
    $('#comp-mobil-val').textContent = formatNumber(mobil);
    $('#comp-bus-val').textContent = formatNumber(bus);
    $('#comp-truk-val').textContent = formatNumber(truk);
    $('#comp-motor-pct').textContent = `${((motor / displaySum) * 100).toFixed(1)}%`;
    $('#comp-mobil-pct').textContent = `${((mobil / displaySum) * 100).toFixed(1)}%`;
    $('#comp-bus-pct').textContent = `${((bus / displaySum) * 100).toFixed(1)}%`;
    $('#comp-truk-pct').textContent = `${((truk / displaySum) * 100).toFixed(1)}%`;

    const rangeLabel = state.range === '3h' ? '3 Jam' : state.range === '12h' ? '12 Jam' : '24 Jam';
    $('#comp-range-subtitle').textContent = state.date
      ? `${state.date} (${rangeLabel})`
      : `Rentang aktif: ${rangeLabel}`;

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
        datasets: [
          {
            data: nextValues,
            backgroundColor: [COLORS.motor, COLORS.mobil, COLORS.bus, COLORS.truk],
            borderColor: isBar ? 'transparent' : COLORS.surface,
            borderWidth: isBar ? 0 : 3,
            borderRadius: isBar ? 6 : 0,
            hoverOffset: isBar ? 0 : 5,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: isBar ? undefined : '66%',
        animation: REDUCED_MOTION ? false : { duration: 360, easing: 'easeOutQuart' },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: COLORS.surface,
            borderColor: COLORS.border,
            borderWidth: 1,
            titleColor: COLORS.total,
            bodyColor: COLORS.tick,
            padding: 10,
            cornerRadius: 8,
            callbacks: {
              // (#5 fix): compute sum dynamically from ctx.dataset.data, never closed-over sum
              label: (ctx) => {
                const values = Array.isArray(ctx.dataset?.data) ? ctx.dataset.data : [];
                const total = Math.max(
                  1,
                  values.reduce((acc, v) => acc + (Number(v) || 0), 0)
                );
                const val = Number(ctx.raw) || 0;
                return ` ${formatNumber(val)} kend (${((val / total) * 100).toFixed(1)}%)`;
              },
            },
          },
        },
        scales: isBar
          ? {
              x: {
                grid: { display: false },
                border: { color: COLORS.border },
                ticks: { color: COLORS.tick, font: { family: '"Plus Jakarta Sans", sans-serif', size: 11 } },
              },
              y: {
                beginAtZero: true,
                grid: { color: COLORS.grid },
                border: { display: false },
                ticks: { color: COLORS.tick, font: { family: '"Plus Jakarta Sans", sans-serif', size: 11 } },
              },
            }
          : {},
      },
    });
  }

  // =========================================================================
  // History Table / Mobile Cards (#3 fix: restore view when show === false)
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

    // Restore previously rendered view when hiding skeleton (including on failed refresh)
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
        return `
        <tr
          data-record-id="${escapeHtml(r.id)}"
          tabindex="0"
          class="cursor-pointer hover:bg-[var(--surface-subtle)] transition-colors"
          role="button"
          aria-label="Lihat detail pukul ${escapeHtml(r.time)} tanggal ${escapeHtml(r.date)}"
        >
          <td class="px-5 py-3.5 whitespace-nowrap">
            <div class="font-semibold text-[var(--text-primary)] tabular-nums">${escapeHtml(r.date)} <span class="text-[var(--accent)]">${escapeHtml(r.time)}</span></div>
            <div class="text-[11px] text-[var(--text-tertiary)]">${escapeHtml(r.day_name)}</div>
          </td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[var(--text-secondary)]">${formatNumber(r.motor)}</td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[var(--text-secondary)]">${formatNumber(r.mobil)}</td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[var(--text-secondary)]">${formatNumber(r.bus)}</td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[var(--text-secondary)]">${formatNumber(r.truk)}</td>
          <td class="px-4 py-3.5 text-right tabular-nums font-bold text-[var(--text-primary)]">${formatNumber(r.total)}</td>
          <td class="px-4 py-3.5 whitespace-nowrap">
            <span class="status-badge ${statusClass(st)}">
              <span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(st)}"></span>
              ${escapeHtml(r.status_label || statusLabel(st))}
            </span>
          </td>
          <td class="px-4 py-3.5 text-right tabular-nums text-xs text-[var(--text-secondary)] hidden xl:table-cell">${Number(r.fps || 0).toFixed(1)}</td>
          <td class="px-5 py-3.5 text-xs text-[var(--text-secondary)] hidden lg:table-cell max-w-[220px] truncate">${escapeHtml(r.note || '—')}</td>
        </tr>`;
      })
      .join('');

    $('#history-cards-wrap').innerHTML = rows
      .map((r) => {
        const st = r.kepadatan || r.status;
        return `
        <button
          type="button"
          data-record-id="${escapeHtml(r.id)}"
          class="text-left rounded-xl bg-[var(--surface)] hover:bg-[var(--surface-subtle)] border border-[var(--border)] p-4 transition-colors flex flex-col gap-3"
        >
          <div class="flex items-start justify-between gap-2 w-full">
            <div>
              <p class="text-sm font-bold text-[var(--text-primary)] tabular-nums">${escapeHtml(r.time)} <span class="text-xs font-normal text-[var(--text-tertiary)]">· ${escapeHtml(r.date)}</span></p>
              <p class="text-[11px] text-[var(--text-tertiary)]">${escapeHtml(r.day_name)}</p>
            </div>
            <span class="status-badge ${statusClass(st)}">
              <span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(st)}"></span>
              ${escapeHtml(r.status_label || statusLabel(st))}
            </span>
          </div>
          <div class="flex items-baseline justify-between gap-2">
            <span class="text-xs text-[var(--text-secondary)]">Kendaraan / 15 mnt</span>
            <span class="text-xl font-bold text-[var(--text-primary)] tabular-nums">${formatNumber(r.total)}</span>
          </div>
          <div class="grid grid-cols-4 divide-x divide-[var(--track)] text-[11px] tabular-nums pt-2.5 border-t border-[var(--track)]">
            <div class="pr-1.5"><span class="text-[var(--text-tertiary)] block">Motor</span><strong class="text-[var(--accent)] font-semibold">${formatNumber(r.motor)}</strong></div>
            <div class="px-1.5"><span class="text-[var(--text-tertiary)] block">Mobil</span><strong class="text-[var(--series-mobil)] font-semibold">${formatNumber(r.mobil)}</strong></div>
            <div class="px-1.5"><span class="text-[var(--text-tertiary)] block">Bus</span><strong class="text-[var(--series-bus)] font-semibold">${formatNumber(r.bus)}</strong></div>
            <div class="pl-1.5"><span class="text-[var(--text-tertiary)] block">Truk</span><strong class="text-[var(--series-truk)] font-semibold">${formatNumber(r.truk)}</strong></div>
          </div>
        </button>`;
      })
      .join('');

    const startItem = pg.total_items === 0 ? 0 : (pg.page - 1) * pg.per_page + 1;
    const endItem = Math.min(pg.total_items, pg.page * pg.per_page);
    $('#pagination-info').textContent = `Menampilkan ${startItem}–${endItem} dari ${formatNumber(pg.total_items)} baris`;
    $('#pagination-page').textContent = `${pg.page} / ${pg.total_pages}`;
    $('#btn-page-prev').disabled = pg.page <= 1;
    $('#btn-page-next').disabled = pg.page >= pg.total_pages;

    updateSortIcons();
    toggleHistorySkeleton(false);
  }

  function updateSortIcons() {
    const tIcon = $('#sort-icon-timestamp');
    const totIcon = $('#sort-icon-total');
    if (state.sort === 'timestamp_asc') {
      tIcon.textContent = '↑';
      tIcon.className = 'text-[var(--accent)]';
      totIcon.textContent = '↕';
      totIcon.className = 'text-[var(--text-tertiary)]';
    } else if (state.sort === 'timestamp_desc') {
      tIcon.textContent = '↓';
      tIcon.className = 'text-[var(--accent)]';
      totIcon.textContent = '↕';
      totIcon.className = 'text-[var(--text-tertiary)]';
    } else if (state.sort === 'total_asc') {
      tIcon.textContent = '↕';
      tIcon.className = 'text-[var(--text-tertiary)]';
      totIcon.textContent = '↑';
      totIcon.className = 'text-[var(--accent)]';
    } else {
      tIcon.textContent = '↕';
      tIcon.className = 'text-[var(--text-tertiary)]';
      totIcon.textContent = '↓';
      totIcon.className = 'text-[var(--accent)]';
    }
  }

  // =========================================================================
  // Detail Modal
  // =========================================================================
  function openDetailModal(record) {
    if (!record) return;
    const totalSafe = Math.max(1, record.total);
    const mPct = ((record.motor / totalSafe) * 100).toFixed(1);
    const cPct = ((record.mobil / totalSafe) * 100).toFixed(1);
    const bPct = ((record.bus / totalSafe) * 100).toFixed(1);
    const tPct = ((record.truk / totalSafe) * 100).toFixed(1);
    const st = record.kepadatan || record.status;
    const stText = record.status_label || statusLabel(st);

    $('#modal-subtitle').textContent = `${record.day_name}, ${record.date} · ${record.time} WIB`;
    $('#modal-total').textContent = formatNumber(record.total);

    const badge = $('#modal-status-badge');
    badge.className = `status-badge ${statusClass(st)}`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(st)}"></span>${escapeHtml(stText)}`;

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

    $('#modal-perf').textContent = `${Number(record.fps || 0).toFixed(1)} FPS · Conf ${Math.round((Number(record.avg_confidence) || 0) * 100)}%`;
    $('#modal-source').textContent = record.source === 'yolo' ? 'Deteksi YOLO' : 'Simulasi Agregasi Menit';
    $('#modal-note').textContent = record.note || '—';

    $('#detail-modal').classList.add('is-open');
    document.body.style.overflow = 'hidden';
  }

  function closeDetailModal() {
    $('#detail-modal').classList.remove('is-open');
    document.body.style.overflow = '';
  }

  // =========================================================================
  // Timers & Mobile Nav Observer
  // =========================================================================
  function updateCountdownDisplay() {
    const label = $('#countdown-label');
    if (label) {
      label.textContent = state.autoRefresh ? `${state.countdown}s` : 'Jeda';
      label.classList.toggle('text-[var(--accent)]', state.autoRefresh);
      label.classList.toggle('text-[var(--text-secondary)]', !state.autoRefresh);
    }
    $('#icon-auto-pause')?.classList.toggle('hidden', !state.autoRefresh);
    $('#icon-auto-play')?.classList.toggle('hidden', state.autoRefresh);
  }

  function startTimers() {
    if (clockTimer) clearInterval(clockTimer);
    const updateHudClock = () => {
      const el = $('#hud-clock');
      if (el) el.textContent = `${formatNowTime()} WIB`;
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
  }

  function initMobileNavObserver() {
    const sections = ['section-live', 'section-prediksi', 'section-grafik', 'section-riwayat']
      .map((id) => document.getElementById(id))
      .filter(Boolean);
    const links = $$('.mobile-nav-link');
    if (!sections.length || !('IntersectionObserver' in window)) return;

    const setActive = (id) => {
      links.forEach((link) => {
        const active = link.dataset.navTarget === id;
        link.classList.toggle('text-[var(--accent)]', active);
        link.classList.toggle('font-semibold', active);
        link.classList.toggle('text-[var(--text-secondary)]', !active);
        link.classList.toggle('font-medium', !active);
      });
    };

    const obs = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (visible.length) setActive(visible[0].target.id);
      },
      { rootMargin: '-25% 0px -55% 0px', threshold: [0.1, 0.35, 0.6] }
    );
    sections.forEach((s) => obs.observe(s));
  }

  // Safe wrapper for async UI actions
  function handleAsyncFilter(fn) {
    Promise.resolve(fn()).catch((err) => {
      if (err && err.name === 'AbortError') return;
      showErrorBanner('Gagal memperbarui data filter. Menampilkan data sebelumnya.');
    });
  }

  // =========================================================================
  // Bind Events
  // =========================================================================
  function bindEvents() {
    $('#btn-refresh')?.addEventListener('click', () => refreshAll({ manual: true }));
    $('#btn-retry-api')?.addEventListener('click', () => refreshAll({ manual: true }));
    $('#btn-dismiss-error')?.addEventListener('click', hideErrorBanner);

    $('#btn-toggle-auto')?.addEventListener('click', () => {
      state.autoRefresh = !state.autoRefresh;
      updateCountdownDisplay();
      showToast(
        state.autoRefresh ? `Auto-refresh ${REFRESH_INTERVAL}d dilanjutkan.` : 'Auto-refresh dijeda.',
        'info'
      );
    });

    $('#date-picker')?.addEventListener('change', (e) => {
      state.date = e.target.value || '';
      state.page = 1;
      handleAsyncFilter(() => Promise.all([loadChartHistory(), loadHistoryTable()]));
      showToast(state.date ? `Menampilkan tanggal ${state.date}.` : 'Kembali ke rentang terbaru.', 'info');
    });

    // Live / Simulasi switcher
    $$('[data-segmented="camera-mode"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextMode = btn.dataset.value;
        if (nextMode === state.cameraMode) return;
        activateCameraMode(nextMode, { userInitiated: true });
      });
    });

    // Box Deteksi toggle (aktif hanya bila simulasi atau model YOLO sudah tersedia)
    $('#btn-toggle-overlay')?.addEventListener('click', () => {
      if (state.cameraMode === 'live' && !isYoloLoaded()) {
        return;
      }
      state.showOverlay = !state.showOverlay;
      syncOverlayButton();
      if (state.cameraMode === 'live' && isYoloLoaded()) {
        activateCameraMode('live', { userInitiated: true });
      }
    });

    // Info Kamera drawer
    $('#btn-camera-info')?.addEventListener('click', (e) => {
      state.cameraInfoOpen = !state.cameraInfoOpen;
      $('#camera-info-panel')?.classList.toggle('is-open', state.cameraInfoOpen);
      e.currentTarget.setAttribute('aria-expanded', state.cameraInfoOpen ? 'true' : 'false');
    });

    // Fullscreen
    $('#btn-fullscreen')?.addEventListener('click', () => {
      const stage = $('#camera-stage');
      if (!stage) return;
      if (!document.fullscreenElement) {
        stage.requestFullscreen?.().catch(() => {
          showToast('Browser tidak mengizinkan fullscreen.', 'warning');
        });
      } else {
        document.exitFullscreen?.();
      }
    });

    // Prediction horizon (+5 / +10 / +15 Menit)
    $$('[data-segmented="predict-horizon"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const val = Number(btn.dataset.value);
        if (val === state.horizon) return;
        state.horizon = val;
        updateSegmentedThumb($('[data-segmented="predict-horizon"]'), val);
        try {
          await loadPrediction();
          renderTrendChart();
        } catch (err) {
          showErrorBanner(`Gagal memuat prediksi +${val} Menit.`);
        }
      });
    });

    // KPI strip category highlight
    const clearHighlight = () => {
      state.highlightedSeries = null;
      $$('[data-highlight-series]').forEach((el) => el.classList.remove('is-highlighted'));
      $('#btn-clear-highlight')?.classList.add('hidden');
      renderTrendChart();
    };

    $$('[data-highlight-series]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.highlightSeries;
        if (state.highlightedSeries === key) {
          clearHighlight();
          return;
        }
        state.highlightedSeries = key;
        $$('[data-highlight-series]').forEach((el) => {
          el.classList.toggle('is-highlighted', el.dataset.highlightSeries === key);
        });
        $('#btn-clear-highlight')?.classList.remove('hidden');
        state.seriesVisible[key] = true;
        $(`[data-series-toggle="${key}"]`)?.classList.add('is-active');
        renderTrendChart();
      });
    });
    $('#btn-clear-highlight')?.addEventListener('click', clearHighlight);

    // Range chips (15m / 1h / 3h)
    $$('[data-range]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const range = chip.dataset.range;
        if (range === state.range) return;
        state.range = range;
        state.page = 1;
        $$('[data-range]').forEach((el) => el.classList.toggle('is-active', el === chip));
        handleAsyncFilter(() =>
          Promise.all([loadChartHistory().then(() => renderTrendChart()), loadHistoryTable()])
        );
      });
    });

    // Series visibility chips
    $$('[data-series-toggle]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const key = chip.dataset.seriesToggle;
        state.seriesVisible[key] = !state.seriesVisible[key];
        chip.classList.toggle('is-active', state.seriesVisible[key]);
        renderTrendChart();
      });
    });

    // Composition chart switcher (Donut / Bar)
    $$('[data-segmented="comp-chart"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const type = btn.dataset.value;
        if (type === state.compChartType) return;
        state.compChartType = type;
        updateSegmentedThumb($('[data-segmented="comp-chart"]'), type);
        renderCompositionChart();
      });
    });

    // History view toggle (Tabel / Kartu)
    $$('[data-segmented="history-view"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.userPickedHistoryView = true;
        state.historyView = btn.dataset.value;
        updateSegmentedThumb($('[data-segmented="history-view"]'), state.historyView);
        toggleHistorySkeleton(false);
      });
    });

    window.addEventListener(
      'resize',
      () => {
        initAllSegmentedThumbs();
        if (!state.userPickedHistoryView) {
          const nextView = window.innerWidth < 768 ? 'cards' : 'table';
          if (nextView !== state.historyView) {
            state.historyView = nextView;
            updateSegmentedThumb($('[data-segmented="history-view"]'), nextView);
            toggleHistorySkeleton(false);
          }
        }
      },
      { passive: true }
    );

    // Status filter chips
    $$('[data-status]').forEach((chip) => {
      chip.addEventListener('click', () => {
        state.statusFilter = chip.dataset.status || '';
        state.page = 1;
        $$('[data-status]').forEach((el) => el.classList.toggle('is-active', el === chip));
        handleAsyncFilter(() => loadHistoryTable());
      });
    });

    // Debounced search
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
      $('#history-search').value = '';
      $('#date-picker').value = '';
      $$('[data-status]').forEach((el) => el.classList.toggle('is-active', (el.dataset.status || '') === ''));
      handleAsyncFilter(() => Promise.all([loadChartHistory(), loadHistoryTable()]));
      showToast('Filter direset.', 'info');
    });

    // Sorting
    $$('[data-sort]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const field = btn.dataset.sort;
        if (field === 'timestamp') {
          state.sort = state.sort === 'timestamp_desc' ? 'timestamp_asc' : 'timestamp_desc';
        } else if (field === 'total') {
          state.sort = state.sort === 'total_desc' ? 'total_asc' : 'total_desc';
        }
        state.page = 1;
        handleAsyncFilter(() => loadHistoryTable());
      });
    });

    // Pagination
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

    // Modal trigger
    const handleRecordClick = (e) => {
      const target = e.target.closest('[data-record-id]');
      if (!target) return;
      openDetailModal(state.historyRecordsMap.get(String(target.dataset.recordId)));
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

    // Export CSV
    $('#btn-export-csv')?.addEventListener('click', () => {
      const params = new URLSearchParams({
        range: state.date ? '3h' : state.range,
        sort: state.sort,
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

  // =========================================================================
  // Init
  // =========================================================================
  document.addEventListener('tm:theme', () => {
    syncChartColors();
    if (trendChart) { trendChart.destroy(); trendChart = null; }
    if (compChart) { compChart.destroy(); compChart = null; }
    renderTrendChart();
    renderCompositionChart();
  });

  function init() {
    initAllSegmentedThumbs();
    bindEvents();
    activateCameraMode(initialCameraMode, { userInitiated: false });
    startTimers();
    initMobileNavObserver();
    refreshAll({ manual: false });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
