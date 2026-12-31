/**
 * Traffic Monitor — Jl. Asia Afrika, Bandung
 * Frontend Vanilla JS: Live CCTV (HLS/YouTube/MJPEG/MP4/Canvas Sim),
 * KPI Count-Up, Interactive Charts (Chart.js), History Table/Cards & CSV Export.
 */

(() => {
  'use strict';

  const CAMERA_CFG = window.__CAMERA_CONFIG__ || {
    mode: 'hls',
    active_stream_url: '',
    has_live_source: false,
    fallback_video_url: '/static/videos/asia_afrika_sample.mp4',
    has_fallback_video: false,
    refresh_interval_sec: 30,
    thresholds: { lancar_max: 350, padat_max: 650 },
  };

  const REFRESH_INTERVAL = Number(CAMERA_CFG.refresh_interval_sec) || 30;
  const PER_PAGE = 10;

  const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const COLORS = {
    total: '#f8fafc',
    prediksi: '#38bdf8',
    motor: '#38bdf8',
    mobil: '#818cf8',
    kendaraan_besar: '#2dd4bf',
    lancar: '#10b981',
    padat: '#f59e0b',
    macet: '#ef4444',
    grid: 'rgba(148, 163, 184, 0.1)',
    tick: '#94a3b8',
  };

  // Global Dashboard State
  const state = {
    date: '', // YYYY-MM-DD (empty = latest relative range)
    range: '24h', // 6h | 24h | 7d
    horizon: 1, // 1 | 3 | 6
    statusFilter: '', // '' | 'Lancar' | 'Padat' | 'Macet'
    search: '',
    sort: 'timestamp_desc',
    page: 1,
    historyView: window.innerWidth < 768 ? 'cards' : 'table',
    userPickedHistoryView: false,
    compChartType: 'doughnut', // doughnut | bar
    cameraMode: 'live', // live | simulation
    cameraInfoOpen: false,
    autoRefresh: true,
    countdown: REFRESH_INTERVAL,
    isRefreshing: false,
    currentData: null,
    chartHistory: [],
    chartSummary: { motor: 0, mobil: 0, kendaraan_besar: 0 },
    predictions: [],
    highlightedSeries: null, // null | 'motor' | 'mobil' | 'kendaraan_besar'
    seriesVisible: {
      total: true,
      prediksi: true,
      motor: true,
      mobil: true,
      kendaraan_besar: true,
    },
    prevKpi: { total: 0, motor: 0, mobil: 0, kendaraan_besar: 0, predTotal: 0 },
    historyRecordsMap: new Map(),
  };

  let trendChart = null;
  let compChart = null;
  let hlsInstance = null;
  let countdownTimer = null;
  let searchDebounceTimer = null;
  let simRafId = null;
  let simVehicles = [];
  let clockTimer = null;

  // =========================================================================
  // DOM Helpers & Utilities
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

  function statusClass(status) {
    if (status === 'Lancar') return 'status-lancar';
    if (status === 'Padat') return 'status-padat';
    if (status === 'Macet') return 'status-macet';
    return 'bg-[#16233a] border-[#2d3f5a] text-[#94a3b8]';
  }

  function statusDotColor(status) {
    if (status === 'Lancar') return '#10b981';
    if (status === 'Padat') return '#f59e0b';
    if (status === 'Macet') return '#ef4444';
    return '#94a3b8';
  }

  function formatNowTime() {
    const now = new Date();
    return now.toLocaleTimeString('id-ID', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  }

  // Smooth count-up animation via requestAnimationFrame
  function animateCount(el, fromVal, toVal, duration = 560) {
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
      // easeOutQuart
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
  // Toast Notifications & Error Banner
  // =========================================================================
  function showToast(message, type = 'info') {
    const container = $('#toast-container');
    if (!container) return;

    const palette = {
      success: 'border-[#10b981]/40 text-[#a7f3d0] bg-[#0f2424]',
      warning: 'border-[#f59e0b]/40 text-[#fde68a] bg-[#241d11]',
      error: 'border-[#ef4444]/40 text-[#fecaca] bg-[#251319]',
      info: 'border-[#38bdf8]/40 text-[#e0f2fe] bg-[#102033]',
    };
    const dotColors = {
      success: '#10b981',
      warning: '#f59e0b',
      error: '#ef4444',
      info: '#38bdf8',
    };

    const el = document.createElement('div');
    el.className = `toast-item pointer-events-auto rounded-xl border px-3.5 py-2.5 text-xs font-medium shadow-lg flex items-center gap-2.5 ${palette[type] || palette.info}`;
    el.innerHTML = `
      <span class="w-2 h-2 rounded-full shrink-0" style="background:${dotColors[type] || dotColors.info}"></span>
      <span class="leading-snug">${escapeHtml(message)}</span>
    `;
    container.appendChild(el);

    setTimeout(() => {
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 220);
    }, 3200);
  }

  function showErrorBanner(msg) {
    const banner = $('#error-banner');
    const text = $('#error-banner-text');
    if (text) text.textContent = msg;
    if (banner) banner.classList.remove('hidden');
  }

  function hideErrorBanner() {
    const banner = $('#error-banner');
    if (banner) banner.classList.add('hidden');
  }

  // =========================================================================
  // Sliding Active Thumb for Segmented Controls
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
  // Live CCTV Player (HLS / YouTube / MJPEG / MP4 Fallback / Canvas Sim)
  // =========================================================================
  function setCameraBadge(label, colorHex, modeDesc) {
    const headerBadge = $('#header-cam-badge');
    const headerText = $('#header-cam-badge-text');
    const headerDot = $('#header-cam-dot');
    const streamLabel = $('#stream-mode-label');
    const streamDot = $('#stream-mode-dot');
    const hudDot = $('#hud-dot');
    const infoStatus = $('#info-connection-status');

    if (headerText) headerText.textContent = label;
    if (headerDot) {
      headerDot.style.backgroundColor = colorHex;
      headerDot.style.color = colorHex;
    }
    if (headerBadge) {
      headerBadge.style.borderColor = `${colorHex}55`;
      headerBadge.style.color = colorHex;
    }
    if (streamLabel) streamLabel.textContent = modeDesc;
    if (streamDot) streamDot.style.backgroundColor = colorHex;
    if (hudDot) hudDot.style.backgroundColor = colorHex;
    if (infoStatus) {
      infoStatus.textContent = modeDesc;
      infoStatus.style.color = colorHex;
    }
  }

  function hideAllMediaLayers() {
    const video = $('#cctv-video');
    const yt = $('#cctv-youtube');
    const mjpeg = $('#cctv-mjpeg');
    const canvas = $('#cctv-sim-canvas');
    const note = $('#hud-fallback-note');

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
    if (canvas) {
      canvas.classList.add('hidden');
    }
    if (note) {
      note.classList.add('hidden');
    }
    stopCanvasSimulation();
  }

  function startFallbackMedia(reason = '') {
    hideAllMediaLayers();
    const video = $('#cctv-video');
    const canvas = $('#cctv-sim-canvas');
    const note = $('#hud-fallback-note');

    if (CAMERA_CFG.has_fallback_video && video) {
      video.classList.remove('hidden');
      video.src = CAMERA_CFG.fallback_video_url;
      video.play().catch(() => {});
      setCameraBadge('CADANGAN', '#f59e0b', 'Rekaman Cadangan Lokal (MP4)');
      video.onerror = () => {
        // Jika MP4 gagal dimuat, beralih ke simulasi kanvas yang mulus
        video.classList.add('hidden');
        if (canvas) canvas.classList.remove('hidden');
        if (note) note.classList.remove('hidden');
        setCameraBadge('SIMULASI', '#38bdf8', 'Simulasi Visual Lalu Lintas');
        startCanvasSimulation();
      };
    } else {
      if (canvas) canvas.classList.remove('hidden');
      if (note) {
        note.classList.remove('hidden');
        if (reason === 'manual') {
          note.textContent = 'Mode Simulasi dipilih — visualisasi arus lalu lintas mengikuti status kepadatan terkini.';
        } else {
          note.innerHTML = 'Mode Simulasi Aktif — isi URL CCTV di <code class="text-[#38bdf8]">web/config.py</code> atau taruh <code class="text-[#38bdf8]">asia_afrika_sample.mp4</code> di <code class="text-[#38bdf8]">web/static/videos/</code>.';
        }
      }
      setCameraBadge(
        reason === 'manual' ? 'SIMULASI' : 'CADANGAN',
        reason === 'manual' ? '#38bdf8' : '#f59e0b',
        reason === 'manual' ? 'Simulasi Interaktif' : 'Cadangan · Simulasi Visual'
      );
      startCanvasSimulation();
    }
  }

  function activateCameraMode(mode) {
    state.cameraMode = mode;
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), mode);

    if (mode === 'simulation') {
      startFallbackMedia('manual');
      return;
    }

    // Mode LIVE — coba sumber sesuai config
    hideAllMediaLayers();
    const cfgMode = CAMERA_CFG.mode;
    const video = $('#cctv-video');
    const yt = $('#cctv-youtube');
    const mjpeg = $('#cctv-mjpeg');

    if (cfgMode === 'hls' && CAMERA_CFG.hls_url) {
      if (window.Hls && window.Hls.isSupported()) {
        video.classList.remove('hidden');
        hlsInstance = new window.Hls({ lowLatencyMode: true });
        hlsInstance.loadSource(CAMERA_CFG.hls_url);
        hlsInstance.attachMedia(video);
        hlsInstance.on(window.Hls.Events.MANIFEST_PARSED, () => {
          video.play().catch(() => {});
          setCameraBadge('LIVE', '#10b981', 'Live HLS (.m3u8)');
        });
        hlsInstance.on(window.Hls.Events.ERROR, (_, data) => {
          if (data && data.fatal) {
            showToast('Stream HLS tidak merespons, beralih ke mode cadangan.', 'warning');
            startFallbackMedia('fallback');
          }
        });
        return;
      } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
        video.classList.remove('hidden');
        video.src = CAMERA_CFG.hls_url;
        video.play().catch(() => {});
        setCameraBadge('LIVE', '#10b981', 'Live HLS (Native)');
        video.onerror = () => startFallbackMedia('fallback');
        return;
      }
    }

    if (cfgMode === 'youtube' && CAMERA_CFG.youtube_url) {
      let url = CAMERA_CFG.youtube_url;
      const sep = url.includes('?') ? '&' : '?';
      if (!url.includes('autoplay=')) {
        url += `${sep}autoplay=1&mute=1&rel=0&playsinline=1`;
      }
      yt.src = url;
      yt.classList.remove('hidden');
      setCameraBadge('LIVE', '#10b981', 'Live YouTube Embed');
      return;
    }

    if (cfgMode === 'mjpeg' && CAMERA_CFG.mjpeg_url) {
      mjpeg.classList.remove('hidden');
      mjpeg.src = `${CAMERA_CFG.mjpeg_url}?t=${Date.now()}`;
      setCameraBadge('LIVE', '#10b981', 'Live MJPEG (OpenCV)');
      mjpeg.onerror = () => {
        showToast('Endpoint /video_feed gagal, beralih ke cadangan.', 'warning');
        startFallbackMedia('fallback');
      };
      return;
    }

    // Jika URL live kosong / mode fallback -> otomatis ke rekaman cadangan / simulasi kanvas
    startFallbackMedia('fallback');
  }

  // Lightweight 60fps Canvas Traffic Flow Simulation for Jl. Asia Afrika
  function initSimVehicles(count) {
    simVehicles = [];
    const laneConfigs = [
      { yPct: 0.34, dir: 1, typePool: ['mobil', 'motor', 'motor', 'besar'] },
      { yPct: 0.48, dir: 1, typePool: ['motor', 'motor', 'mobil', 'mobil'] },
      { yPct: 0.64, dir: -1, typePool: ['mobil', 'motor', 'mobil', 'besar'] },
      { yPct: 0.78, dir: -1, typePool: ['motor', 'motor', 'mobil', 'motor'] },
    ];
    for (let i = 0; i < count; i++) {
      const lane = laneConfigs[i % laneConfigs.length];
      const kind = lane.typePool[Math.floor(Math.random() * lane.typePool.length)];
      simVehicles.push({
        x: Math.random(),
        laneIdx: i % laneConfigs.length,
        yPct: lane.yPct,
        dir: lane.dir,
        kind,
        speedFactor: 0.8 + Math.random() * 0.45,
        color:
          kind === 'motor'
            ? '#38bdf8'
            : kind === 'mobil'
            ? '#cbd5e1'
            : '#2dd4bf',
      });
    }
  }

  function startCanvasSimulation() {
    const canvas = $('#cctv-sim-canvas');
    if (!canvas) return;
    if (simRafId) cancelAnimationFrame(simRafId);
    const ctx = canvas.getContext('2d');
    if (!simVehicles.length) initSimVehicles(26);

    function resize() {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(320, Math.floor(rect.width * dpr));
      canvas.height = Math.max(180, Math.floor(rect.height * dpr));
    }
    resize();

    let lastTs = performance.now();
    function frame(now) {
      const dt = Math.min(0.05, (now - lastTs) / 1000);
      lastTs = now;

      const w = canvas.width;
      const h = canvas.height;
      const status = (state.currentData && state.currentData.status) || 'Padat';

      // Target count & base speed according to density status
      const targetCount = status === 'Macet' ? 38 : status === 'Padat' ? 24 : 12;
      const baseSpeed = status === 'Macet' ? 0.045 : status === 'Padat' ? 0.12 : 0.23;

      if (simVehicles.length < targetCount) {
        initSimVehicles(targetCount);
      }

      // Background dark road scene
      ctx.fillStyle = '#070e1a';
      ctx.fillRect(0, 0, w, h);

      // Sidewalk & heritage corridor silhouettes (top & bottom)
      ctx.fillStyle = '#0e192c';
      ctx.fillRect(0, 0, w, h * 0.24);
      ctx.fillRect(0, h * 0.88, w, h * 0.12);

      // Subtle Art Deco building blocks horizon
      ctx.fillStyle = '#132138';
      const blocks = 10;
      const bw = w / blocks;
      for (let i = 0; i < blocks; i++) {
        const bh = h * (0.09 + ((i * 7) % 5) * 0.018);
        ctx.fillRect(i * bw + 4, h * 0.24 - bh, bw - 8, bh);
      }

      // Subtle streetlamp glows (no heavy blur)
      for (let i = 0; i < 5; i++) {
        const lx = (i + 0.5) * (w / 5);
        ctx.fillStyle = 'rgba(56, 189, 248, 0.08)';
        ctx.beginPath();
        ctx.arc(lx, h * 0.25, w * 0.045, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = '#38bdf8';
        ctx.fillRect(lx - 2, h * 0.24 - 6, 4, 4);
      }

      // Asphalt surface
      ctx.fillStyle = '#0b1424';
      ctx.fillRect(0, h * 0.24, w, h * 0.64);

      // Double median line
      ctx.strokeStyle = 'rgba(245, 158, 11, 0.45)';
      ctx.lineWidth = Math.max(2, h * 0.005);
      ctx.beginPath();
      ctx.moveTo(0, h * 0.56);
      ctx.lineTo(w, h * 0.56);
      ctx.stroke();

      // Dashed lane dividers
      ctx.strokeStyle = 'rgba(148, 163, 184, 0.25)';
      ctx.lineWidth = Math.max(1.5, h * 0.003);
      ctx.setLineDash([w * 0.025, w * 0.025]);
      [0.41, 0.71].forEach((yp) => {
        ctx.beginPath();
        ctx.moveTo(0, h * yp);
        ctx.lineTo(w, h * yp);
        ctx.stroke();
      });
      ctx.setLineDash([]);

      // Draw vehicles + simulated YOLO-style detection boxes (subtle!)
      const activeList = simVehicles.slice(0, targetCount);
      for (const v of activeList) {
        if (!REDUCED_MOTION) {
          v.x += v.dir * baseSpeed * v.speedFactor * dt;
          if (v.x > 1.08) v.x = -0.08;
          if (v.x < -0.08) v.x = 1.08;
        }

        const vx = v.x * w;
        const vy = v.yPct * h;
        const vw = v.kind === 'besar' ? w * 0.068 : v.kind === 'mobil' ? w * 0.042 : w * 0.02;
        const vh = v.kind === 'besar' ? h * 0.065 : v.kind === 'mobil' ? h * 0.046 : h * 0.026;

        // Vehicle body
        ctx.fillStyle = v.color;
        ctx.beginPath();
        ctx.roundRect(vx - vw / 2, vy - vh / 2, vw, vh, 4);
        ctx.fill();

        // Headlight / taillight hint
        const frontX = v.dir > 0 ? vx + vw / 2 : vx - vw / 2;
        ctx.fillStyle = 'rgba(248, 250, 252, 0.6)';
        ctx.fillRect(frontX - 2, vy - vh * 0.35, 3, vh * 0.25);
        ctx.fillRect(frontX - 2, vy + vh * 0.1, 3, vh * 0.25);

        // Subtle detector bounding box
        ctx.strokeStyle =
          v.kind === 'motor'
            ? 'rgba(56, 189, 248, 0.45)'
            : v.kind === 'mobil'
            ? 'rgba(129, 140, 248, 0.45)'
            : 'rgba(45, 212, 191, 0.5)';
        ctx.lineWidth = 1;
        ctx.strokeRect(vx - vw / 2 - 3, vy - vh / 2 - 3, vw + 6, vh + 6);
      }

      // Status strip overlay top-right inside canvas
      const dotCol = statusDotColor(status);
      ctx.fillStyle = 'rgba(11, 18, 32, 0.85)';
      const boxW = Math.min(w * 0.34, 230);
      const boxH = 34;
      ctx.beginPath();
      ctx.roundRect(w - boxW - 14, 14, boxW, boxH, 8);
      ctx.fill();
      ctx.strokeStyle = '#1e293b';
      ctx.lineWidth = 1;
      ctx.stroke();

      ctx.fillStyle = dotCol;
      ctx.beginPath();
      ctx.arc(w - boxW + 2, 31, 4, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = '#e2e8f0';
      ctx.font = `600 ${Math.max(11, Math.round(h * 0.028))}px "Plus Jakarta Sans", sans-serif`;
      ctx.textBaseline = 'middle';
      const totalLabel = state.currentData ? `${formatNumber(state.currentData.total)} kend/jam` : '--';
      ctx.fillText(`Status: ${status} · ${totalLabel}`, w - boxW + 14, 31);

      if (!REDUCED_MOTION) {
        simRafId = requestAnimationFrame(frame);
      }
    }

    simRafId = requestAnimationFrame(frame);
    window.addEventListener('resize', resize, { passive: true });
  }

  function stopCanvasSimulation() {
    if (simRafId) {
      cancelAnimationFrame(simRafId);
      simRafId = null;
    }
  }

  // =========================================================================
  // Data Fetching (REST API)
  // =========================================================================
  async function fetchJson(url) {
    const res = await fetch(url, { headers: { Accept: 'application/json' } });
    if (!res.ok) {
      const errBody = await res.json().catch(() => ({}));
      throw new Error(errBody.error || `HTTP ${res.status}`);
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
    const data = await fetchJson(`/api/traffic/predict?hours=${state.horizon}`);
    state.predictions = data.predictions || [];
    renderPredictionCard(data);
    return data;
  }

  async function loadChartHistory() {
    const params = new URLSearchParams({
      range: state.range,
      sort: 'timestamp_asc',
    });
    if (state.date) params.set('date', state.date);

    $('#line-chart-skeleton')?.classList.remove('hidden');
    $('#comp-chart-skeleton')?.classList.remove('hidden');

    const data = await fetchJson(`/api/traffic/history?${params.toString()}`);
    state.chartHistory = data.data || [];
    state.chartSummary = data.summary || { motor: 0, mobil: 0, kendaraan_besar: 0 };

    // Set min/max on date picker from DB bounds once
    const dp = $('#date-picker');
    if (dp && data.date_bounds) {
      if (data.date_bounds.min) dp.min = data.date_bounds.min;
      if (data.date_bounds.max) dp.max = data.date_bounds.max;
    }

    renderTrendChart();
    renderCompositionChart();
    $('#line-chart-skeleton')?.classList.add('hidden');
    $('#comp-chart-skeleton')?.classList.add('hidden');
    return data;
  }

  async function loadHistoryTable() {
    const params = new URLSearchParams({
      range: state.date ? '24h' : state.range,
      sort: state.sort,
      page: String(state.page),
      per_page: String(PER_PAGE),
    });
    if (state.date) params.set('date', state.date);
    if (state.statusFilter) params.set('status', state.statusFilter);
    if (state.search.trim()) params.set('search', state.search.trim());

    toggleHistorySkeleton(true);
    try {
      const data = await fetchJson(`/api/traffic/history?${params.toString()}`);
      renderHistoryList(data);
    } finally {
      toggleHistorySkeleton(false);
    }
  }

  async function refreshAll({ manual = false } = {}) {
    if (state.isRefreshing) return;
    state.isRefreshing = true;
    const icon = $('#icon-refresh');
    if (icon) icon.classList.add('is-spinning');

    try {
      await Promise.all([loadCurrent(), loadPrediction(), loadChartHistory(), loadHistoryTable()]);
      // Re-render trend chart once both history & prediction arrived
      renderTrendChart();
      hideErrorBanner();
      $('#last-updated-text').textContent = formatNowTime();
      state.countdown = REFRESH_INTERVAL;
      if (manual) {
        showToast('Data lalu lintas berhasil diperbarui.', 'success');
      }
    } catch (err) {
      console.error(err);
      showErrorBanner(`Gagal memuat data API (${err.message}). Menampilkan data terakhir yang tersedia.`);
      if (manual) {
        showToast('Gagal menyinkronkan data. Periksa server Flask.', 'error');
      }
    } finally {
      state.isRefreshing = false;
      if (icon) icon.classList.remove('is-spinning');
      updateCountdownDisplay();
    }
  }

  // =========================================================================
  // Rendering: KPI Cards & Prediction Card
  // =========================================================================
  function renderCurrentKpi(data) {
    const totalEl = $('#kpi-total');
    const motorEl = $('#kpi-motor');
    const mobilEl = $('#kpi-mobil');
    const besarEl = $('#kpi-besar');

    animateCount(totalEl, state.prevKpi.total, data.total);
    animateCount(motorEl, state.prevKpi.motor, data.motor);
    animateCount(mobilEl, state.prevKpi.mobil, data.mobil);
    animateCount(besarEl, state.prevKpi.kendaraan_besar, data.kendaraan_besar);

    state.prevKpi.total = data.total;
    state.prevKpi.motor = data.motor;
    state.prevKpi.mobil = data.mobil;
    state.prevKpi.kendaraan_besar = data.kendaraan_besar;

    const totalSafe = Math.max(1, data.total);
    $('#kpi-motor-share').textContent = `${((data.motor / totalSafe) * 100).toFixed(1)}% porsi`;
    $('#kpi-mobil-share').textContent = `${((data.mobil / totalSafe) * 100).toFixed(1)}% porsi`;
    $('#kpi-besar-share').textContent = `${((data.kendaraan_besar / totalSafe) * 100).toFixed(1)}% porsi`;

    const delta = Number(data.delta_persen) || 0;
    const deltaEl = $('#kpi-delta');
    if (deltaEl) {
      const sign = delta > 0 ? '+' : '';
      const arrow = delta > 0 ? '▲' : delta < 0 ? '▼' : '•';
      deltaEl.textContent = `${arrow} ${sign}${delta.toFixed(1)}%`;
      deltaEl.className = `text-xs font-semibold tabular-nums ${
        delta > 5 ? 'text-[#f87171]' : delta < -5 ? 'text-[#34d399]' : 'text-[#94a3b8]'
      }`;
    }

    const badge = $('#kpi-status-badge');
    if (badge) {
      badge.className = `status-badge ${statusClass(data.status)} shrink-0`;
      badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(data.status)}"></span>${escapeHtml(data.status)}`;
    }

    const subtitle = $('#kpi-subtitle');
    if (subtitle) {
      subtitle.textContent = `Jam ${data.time || '--:--'} (${data.day_name || ''}) · Rata-rata hari ini: ${formatNumber(data.daily_avg || data.total)} kend/jam`;
    }
  }

  function renderPredictionCard(res) {
    const target = res.target;
    if (!target) return;

    $('#predict-model-label').textContent = res.model_info?.name || 'Baseline Heuristik + Tren';
    $('#pred-target-time').textContent = `${target.time} (${target.day_name})`;
    animateCount($('#pred-total'), state.prevKpi.predTotal, target.total, 480);
    state.prevKpi.predTotal = target.total;

    const badge = $('#pred-status-badge');
    if (badge) {
      badge.className = `status-badge ${statusClass(target.status)}`;
      badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(target.status)}"></span>${escapeHtml(target.status)}`;
    }

    const delta = Number(target.delta_persen) || 0;
    const sign = delta > 0 ? '+' : '';
    const deltaEl = $('#pred-delta');
    deltaEl.textContent = `${sign}${delta.toFixed(1)}% vs sekarang`;
    deltaEl.className = `tabular-nums ${
      delta > 5 ? 'text-[#f87171]' : delta < -5 ? 'text-[#34d399]' : 'text-[#f8fafc]'
    }`;

    $('#pred-confidence').textContent = `${target.confidence}%`;
    $('#pred-motor').textContent = formatNumber(target.motor);
    $('#pred-mobil').textContent = formatNumber(target.mobil);
    $('#pred-besar').textContent = formatNumber(target.kendaraan_besar);
    $('#chart-horizon-text').textContent = `+${state.horizon} Jam`;
  }

  // =========================================================================
  // Rendering: Chart.js Line & Doughnut/Bar
  // =========================================================================
  function getLineOpacity(seriesKey) {
    if (!state.highlightedSeries) return 1;
    if (seriesKey === state.highlightedSeries) return 1;
    return 0.18;
  }

  function hexToRgba(hex, alpha) {
    const h = hex.replace('#', '');
    const r = parseInt(h.substring(0, 2), 16);
    const g = parseInt(h.substring(2, 4), 16);
    const b = parseInt(h.substring(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function renderTrendChart() {
    const canvas = $('#trend-line-chart');
    if (!canvas || !window.Chart) return;

    const hist = state.chartHistory || [];
    const preds = state.predictions || [];

    // Use compact labels for 6h/24h, date+hour for 7d
    const histLabels = hist.map((r) => (state.range === '7d' ? r.label_full : r.label_short));
    const predLabels = preds.map((p) => (state.range === '7d' ? p.label_full : p.label_short));
    const labels = [...histLabels, ...predLabels];

    const padNulls = new Array(preds.length).fill(null);

    // Bridge prediction line cleanly from the last actual point
    const predSeriesData = new Array(Math.max(0, hist.length - 1)).fill(null);
    if (hist.length > 0) {
      predSeriesData.push(hist[hist.length - 1].total);
    }
    preds.forEach((p) => predSeriesData.push(p.total));

    const totalAlpha = getLineOpacity('total');
    const predAlpha = state.highlightedSeries ? 0.25 : 1;
    const motorAlpha = getLineOpacity('motor');
    const mobilAlpha = getLineOpacity('mobil');
    const besarAlpha = getLineOpacity('kendaraan_besar');

    const datasets = [
      {
        key: 'total',
        label: 'Total Aktual',
        data: [...hist.map((r) => r.total), ...padNulls],
        borderColor: hexToRgba(COLORS.total, totalAlpha),
        backgroundColor: hexToRgba('#38bdf8', totalAlpha * 0.08),
        borderWidth: 2.4,
        tension: 0.35,
        pointRadius: state.range === '7d' ? 0 : 2.5,
        pointHoverRadius: 5,
        fill: true,
        hidden: !state.seriesVisible.total,
      },
      {
        key: 'prediksi',
        label: `Prediksi (+${state.horizon} Jam)`,
        data: predSeriesData,
        borderColor: hexToRgba(COLORS.prediksi, predAlpha),
        backgroundColor: 'transparent',
        borderWidth: 2.4,
        borderDash: [6, 5],
        tension: 0.32,
        pointRadius: 4,
        pointBackgroundColor: '#0b1220',
        pointBorderColor: COLORS.prediksi,
        pointBorderWidth: 2,
        pointHoverRadius: 6,
        fill: false,
        hidden: !state.seriesVisible.prediksi,
      },
      {
        key: 'motor',
        label: 'Motor',
        data: [...hist.map((r) => r.motor), ...padNulls],
        borderColor: hexToRgba(COLORS.motor, motorAlpha),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'motor' ? 2.8 : 1.7,
        tension: 0.35,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.motor,
      },
      {
        key: 'mobil',
        label: 'Mobil',
        data: [...hist.map((r) => r.mobil), ...padNulls],
        borderColor: hexToRgba(COLORS.mobil, mobilAlpha),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'mobil' ? 2.8 : 1.7,
        tension: 0.35,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.mobil,
      },
      {
        key: 'kendaraan_besar',
        label: 'Kendaraan Besar',
        data: [...hist.map((r) => r.kendaraan_besar), ...padNulls],
        borderColor: hexToRgba(COLORS.kendaraan_besar, besarAlpha),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'kendaraan_besar' ? 2.8 : 1.7,
        tension: 0.35,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.kendaraan_besar,
      },
    ];

    const chartConfig = {
      type: 'line',
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: REDUCED_MOTION ? false : { duration: 420, easing: 'easeOutQuart' },
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: true,
            backgroundColor: '#0b1220',
            borderColor: '#2d3f5a',
            borderWidth: 1,
            titleColor: '#f8fafc',
            bodyColor: '#cbd5e1',
            padding: 12,
            cornerRadius: 10,
            displayColors: true,
            titleFont: { family: '"Plus Jakarta Sans", sans-serif', weight: '700', size: 12 },
            bodyFont: { family: '"Plus Jakarta Sans", sans-serif', size: 12 },
            callbacks: {
              title: (items) => {
                if (!items.length) return '';
                const idx = items[0].dataIndex;
                const isPred = idx >= hist.length;
                return isPred ? `Proyeksi · ${items[0].label}` : `Aktual · ${items[0].label}`;
              },
              label: (ctx) => {
                if (ctx.parsed.y === null || ctx.parsed.y === undefined) return null;
                return ` ${ctx.dataset.label}: ${formatNumber(ctx.parsed.y)} kend`;
              },
            },
          },
        },
        scales: {
          x: {
            grid: { display: false },
            border: { color: '#1e293b' },
            ticks: {
              color: COLORS.tick,
              maxTicksLimit: state.range === '7d' ? 10 : state.range === '24h' ? 12 : 8,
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
    };

    if (trendChart) {
      trendChart.data.labels = labels;
      trendChart.data.datasets = datasets;
      trendChart.options.scales.x.ticks.maxTicksLimit =
        state.range === '7d' ? 10 : state.range === '24h' ? 12 : 8;
      trendChart.update();
    } else {
      trendChart = new window.Chart(canvas.getContext('2d'), chartConfig);
    }
  }

  function renderCompositionChart() {
    const canvas = $('#composition-chart');
    if (!canvas || !window.Chart) return;

    const motor = Number(state.chartSummary.motor) || 0;
    const mobil = Number(state.chartSummary.mobil) || 0;
    const besar = Number(state.chartSummary.kendaraan_besar) || 0;
    const sum = Math.max(1, motor + mobil + besar);

    $('#comp-motor-val').textContent = formatNumber(motor);
    $('#comp-mobil-val').textContent = formatNumber(mobil);
    $('#comp-besar-val').textContent = formatNumber(besar);
    $('#comp-motor-pct').textContent = `${((motor / sum) * 100).toFixed(1)}%`;
    $('#comp-mobil-pct').textContent = `${((mobil / sum) * 100).toFixed(1)}%`;
    $('#comp-besar-pct').textContent = `${((besar / sum) * 100).toFixed(1)}%`;

    const rangeLabel = state.range === '6h' ? '6 Jam' : state.range === '7d' ? '7 Hari' : '24 Jam';
    $('#comp-range-subtitle').textContent = state.date
      ? `Tanggal ${state.date} (${rangeLabel})`
      : `Rentang aktif: ${rangeLabel}`;

    const isBar = state.compChartType === 'bar';
    if (compChart && compChart.config.type !== state.compChartType) {
      compChart.destroy();
      compChart = null;
    }

    const config = {
      type: state.compChartType,
      data: {
        labels: ['Motor', 'Mobil', 'Kendaraan Besar'],
        datasets: [
          {
            data: [motor, mobil, besar],
            backgroundColor: [COLORS.motor, COLORS.mobil, COLORS.kendaraan_besar],
            borderColor: isBar ? 'transparent' : '#111c2f',
            borderWidth: isBar ? 0 : 3,
            borderRadius: isBar ? 8 : 0,
            hoverOffset: isBar ? 0 : 6,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: isBar ? undefined : '66%',
        animation: REDUCED_MOTION ? false : { duration: 400, easing: 'easeOutQuart' },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: '#0b1220',
            borderColor: '#2d3f5a',
            borderWidth: 1,
            titleColor: '#f8fafc',
            bodyColor: '#cbd5e1',
            padding: 10,
            cornerRadius: 10,
            callbacks: {
              label: (ctx) => {
                const val = Number(ctx.raw) || 0;
                const pct = ((val / sum) * 100).toFixed(1);
                return ` ${formatNumber(val)} kend (${pct}%)`;
              },
            },
          },
        },
        scales: isBar
          ? {
              x: {
                grid: { display: false },
                border: { color: '#1e293b' },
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
    };

    if (compChart) {
      compChart.data.datasets[0].data = [motor, mobil, besar];
      compChart.update();
    } else {
      compChart = new window.Chart(canvas.getContext('2d'), config);
    }
  }

  // =========================================================================
  // Rendering: History Table / Mobile Cards & Pagination
  // =========================================================================
  function toggleHistorySkeleton(show) {
    $('#history-skeleton')?.classList.toggle('hidden', !show);
    if (show) {
      $('#history-table-wrap')?.classList.add('hidden');
      $('#history-cards-wrap')?.classList.add('hidden');
      $('#history-empty')?.classList.add('hidden');
    }
  }

  function renderHistoryList(res) {
    const rows = res.data || [];
    const pg = res.pagination || { page: 1, total_pages: 1, total_items: rows.length, per_page: PER_PAGE };
    state.historyRecordsMap.clear();
    rows.forEach((r) => state.historyRecordsMap.set(String(r.id), r));

    const tableWrap = $('#history-table-wrap');
    const cardsWrap = $('#history-cards-wrap');
    const emptyEl = $('#history-empty');

    if (rows.length === 0) {
      tableWrap.classList.add('hidden');
      cardsWrap.classList.add('hidden');
      emptyEl.classList.remove('hidden');
    } else {
      emptyEl.classList.add('hidden');
      if (state.historyView === 'cards') {
        tableWrap.classList.add('hidden');
        cardsWrap.classList.remove('hidden');
      } else {
        cardsWrap.classList.add('hidden');
        tableWrap.classList.remove('hidden');
      }
    }

    // Populate Table Body
    const tbody = $('#history-table-body');
    tbody.innerHTML = rows
      .map(
        (r) => `
        <tr
          data-record-id="${escapeHtml(r.id)}"
          tabindex="0"
          class="cursor-pointer hover:bg-[#16233a] transition-colors"
          role="button"
          aria-label="Lihat detail data pukul ${escapeHtml(r.time)} tanggal ${escapeHtml(r.date)}"
        >
          <td class="px-4 sm:px-5 py-3 whitespace-nowrap">
            <div class="font-semibold text-[#f8fafc] tabular-nums">${escapeHtml(r.date)} <span class="text-[#38bdf8]">${escapeHtml(r.time)}</span></div>
            <div class="text-[11px] text-[#64748b]">${escapeHtml(r.day_name)}</div>
          </td>
          <td class="px-3 py-3 text-right tabular-nums text-[#cbd5e1]">${formatNumber(r.motor)}</td>
          <td class="px-3 py-3 text-right tabular-nums text-[#cbd5e1]">${formatNumber(r.mobil)}</td>
          <td class="px-3 py-3 text-right tabular-nums text-[#cbd5e1]">${formatNumber(r.kendaraan_besar)}</td>
          <td class="px-4 py-3 text-right tabular-nums font-bold text-[#f8fafc]">${formatNumber(r.total)}</td>
          <td class="px-4 py-3 whitespace-nowrap">
            <span class="status-badge ${statusClass(r.status)}">
              <span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(r.status)}"></span>
              ${escapeHtml(r.status)}
            </span>
          </td>
          <td class="px-4 sm:px-5 py-3 text-xs text-[#94a3b8] hidden lg:table-cell max-w-[240px] truncate">${escapeHtml(r.note || '—')}</td>
        </tr>`
      )
      .join('');

    // Populate Card View
    cardsWrap.innerHTML = rows
      .map(
        (r) => `
        <button
          type="button"
          data-record-id="${escapeHtml(r.id)}"
          class="text-left rounded-xl bg-[#0b1220] hover:bg-[#142036] border border-[#1e293b] hover:border-[#334866] p-3.5 transition-all flex flex-col gap-2.5"
        >
          <div class="flex items-start justify-between gap-2 w-full">
            <div>
              <p class="text-sm font-bold text-[#f8fafc] tabular-nums">${escapeHtml(r.time)} <span class="text-xs font-normal text-[#94a3b8]">· ${escapeHtml(r.date)}</span></p>
              <p class="text-[11px] text-[#64748b]">${escapeHtml(r.day_name)}</p>
            </div>
            <span class="status-badge ${statusClass(r.status)}">
              <span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(r.status)}"></span>
              ${escapeHtml(r.status)}
            </span>
          </div>
          <div class="flex items-baseline justify-between gap-2 pt-1">
            <span class="text-xs text-[#94a3b8]">Total Kendaraan</span>
            <span class="text-lg font-extrabold text-[#f8fafc] tabular-nums">${formatNumber(r.total)}</span>
          </div>
          <div class="grid grid-cols-3 gap-1.5 text-[11px] tabular-nums pt-2 border-t border-[#1e293b]">
            <div><span class="text-[#64748b]">Motor</span> <strong class="text-[#38bdf8] block">${formatNumber(r.motor)}</strong></div>
            <div><span class="text-[#64748b]">Mobil</span> <strong class="text-[#818cf8] block">${formatNumber(r.mobil)}</strong></div>
            <div><span class="text-[#64748b]">Besar</span> <strong class="text-[#2dd4bf] block">${formatNumber(r.kendaraan_besar)}</strong></div>
          </div>
        </button>`
      )
      .join('');

    // Pagination labels
    const startItem = pg.total_items === 0 ? 0 : (pg.page - 1) * pg.per_page + 1;
    const endItem = Math.min(pg.total_items, pg.page * pg.per_page);
    $('#pagination-info').textContent = `Menampilkan ${startItem}–${endItem} dari ${formatNumber(pg.total_items)} baris`;
    $('#pagination-page').textContent = `${pg.page} / ${pg.total_pages}`;
    $('#btn-page-prev').disabled = pg.page <= 1;
    $('#btn-page-next').disabled = pg.page >= pg.total_pages;

    updateSortIcons();
  }

  function updateSortIcons() {
    const tIcon = $('#sort-icon-timestamp');
    const totIcon = $('#sort-icon-total');
    if (state.sort === 'timestamp_asc') {
      tIcon.textContent = '↑';
      tIcon.className = 'text-[#38bdf8]';
      totIcon.textContent = '↕';
      totIcon.className = 'text-[#64748b]';
    } else if (state.sort === 'timestamp_desc') {
      tIcon.textContent = '↓';
      tIcon.className = 'text-[#38bdf8]';
      totIcon.textContent = '↕';
      totIcon.className = 'text-[#64748b]';
    } else if (state.sort === 'total_asc') {
      tIcon.textContent = '↕';
      tIcon.className = 'text-[#64748b]';
      totIcon.textContent = '↑';
      totIcon.className = 'text-[#38bdf8]';
    } else {
      tIcon.textContent = '↕';
      tIcon.className = 'text-[#64748b]';
      totIcon.textContent = '↓';
      totIcon.className = 'text-[#38bdf8]';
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
    const bPct = ((record.kendaraan_besar / totalSafe) * 100).toFixed(1);

    $('#modal-subtitle').textContent = `${record.day_name}, ${record.date} · Pukul ${record.time} WIB`;
    $('#modal-total').textContent = formatNumber(record.total);

    const badge = $('#modal-status-badge');
    badge.className = `status-badge ${statusClass(record.status)}`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(record.status)}"></span>${escapeHtml(record.status)}`;

    $('#modal-motor').textContent = formatNumber(record.motor);
    $('#modal-mobil').textContent = formatNumber(record.mobil);
    $('#modal-besar').textContent = formatNumber(record.kendaraan_besar);
    $('#modal-motor-pct').textContent = `${mPct}%`;
    $('#modal-mobil-pct').textContent = `${cPct}%`;
    $('#modal-besar-pct').textContent = `${bPct}%`;

    $('#modal-bar-motor').style.width = `${mPct}%`;
    $('#modal-bar-mobil').style.width = `${cPct}%`;
    $('#modal-bar-besar').style.width = `${bPct}%`;

    $('#modal-source').textContent = record.source === 'seed_dummy' ? 'Data Seeder SQLite' : record.source;
    $('#modal-note').textContent = record.note || 'Tidak ada catatan khusus';

    $('#detail-modal').classList.add('is-open');
    document.body.style.overflow = 'hidden';
  }

  function closeDetailModal() {
    $('#detail-modal').classList.remove('is-open');
    document.body.style.overflow = '';
  }

  // =========================================================================
  // Auto-Refresh Countdown & Live Clock
  // =========================================================================
  function updateCountdownDisplay() {
    const label = $('#countdown-label');
    if (label) {
      label.textContent = state.autoRefresh ? `${state.countdown}s` : 'Jeda';
      label.classList.toggle('text-[#38bdf8]', state.autoRefresh);
      label.classList.toggle('text-[#94a3b8]', !state.autoRefresh);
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

  // =========================================================================
  // Mobile Bottom Nav Active Section Observer
  // =========================================================================
  function initMobileNavObserver() {
    const sections = ['section-live', 'section-prediksi', 'section-grafik', 'section-riwayat']
      .map((id) => document.getElementById(id))
      .filter(Boolean);
    const links = $$('.mobile-nav-link');
    if (!sections.length || !('IntersectionObserver' in window)) return;

    const setActive = (id) => {
      links.forEach((link) => {
        const active = link.dataset.navTarget === id;
        link.classList.toggle('text-[#38bdf8]', active);
        link.classList.toggle('text-[#94a3b8]', !active);
      });
    };

    const obs = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (visible.length) {
          setActive(visible[0].target.id);
        }
      },
      { rootMargin: '-25% 0px -55% 0px', threshold: [0.1, 0.35, 0.6] }
    );
    sections.forEach((s) => obs.observe(s));
  }

  // =========================================================================
  // Bind Events
  // =========================================================================
  function bindEvents() {
    // Manual refresh
    $('#btn-refresh')?.addEventListener('click', () => refreshAll({ manual: true }));
    $('#btn-retry-api')?.addEventListener('click', () => refreshAll({ manual: true }));
    $('#btn-dismiss-error')?.addEventListener('click', hideErrorBanner);

    // Auto-refresh pause / resume
    $('#btn-toggle-auto')?.addEventListener('click', () => {
      state.autoRefresh = !state.autoRefresh;
      updateCountdownDisplay();
      showToast(
        state.autoRefresh
          ? `Auto-refresh ${REFRESH_INTERVAL} detik dilanjutkan.`
          : 'Auto-refresh dijeda.',
        'info'
      );
    });

    // Date picker
    $('#date-picker')?.addEventListener('change', (e) => {
      state.date = e.target.value || '';
      state.page = 1;
      loadChartHistory();
      loadHistoryTable();
      showToast(
        state.date ? `Menampilkan data tanggal ${state.date}.` : 'Kembali ke rentang waktu terbaru.',
        'info'
      );
    });

    // Camera Mode Segmented Control
    $$('[data-segmented="camera-mode"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextMode = btn.dataset.value;
        if (nextMode === state.cameraMode) return;
        activateCameraMode(nextMode);
        showToast(
          nextMode === 'live' ? 'Beralih ke mode Live Kamera.' : 'Beralih ke mode Simulasi Visual.',
          'info'
        );
      });
    });

    // Camera Info Toggle
    $('#btn-camera-info')?.addEventListener('click', (e) => {
      state.cameraInfoOpen = !state.cameraInfoOpen;
      $('#camera-info-panel')?.classList.toggle('is-open', state.cameraInfoOpen);
      e.currentTarget.setAttribute('aria-expanded', state.cameraInfoOpen ? 'true' : 'false');
    });

    // Fullscreen toggle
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

    // Prediction Horizon Segmented Control (+1 / +3 / +6 Jam)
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
          showErrorBanner(`Gagal memuat prediksi +${val} Jam: ${err.message}`);
        }
      });
    });

    // Interactive KPI category highlight (click to focus on Line Chart)
    $$('[data-highlight-series]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.highlightSeries;
        state.highlightedSeries = state.highlightedSeries === key ? null : key;

        $$('[data-highlight-series]').forEach((el) => {
          el.classList.toggle('is-highlighted', el.dataset.highlightSeries === state.highlightedSeries);
        });

        // Ensure chosen series is visible if highlighted
        if (state.highlightedSeries) {
          state.seriesVisible[state.highlightedSeries] = true;
          const toggleChip = $(`[data-series-toggle="${state.highlightedSeries}"]`);
          toggleChip?.classList.add('is-active');
        }
        renderTrendChart();
      });
    });

    // Range chips (6h, 24h, 7d)
    $$('[data-range]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const range = chip.dataset.range;
        if (range === state.range) return;
        state.range = range;
        state.page = 1;
        $$('[data-range]').forEach((el) => el.classList.toggle('is-active', el === chip));
        loadChartHistory().then(() => renderTrendChart());
        loadHistoryTable();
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

    // Composition Chart Type Switcher (Doughnut / Bar)
    $$('[data-segmented="comp-chart"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const type = btn.dataset.value;
        if (type === state.compChartType) return;
        state.compChartType = type;
        updateSegmentedThumb($('[data-segmented="comp-chart"]'), type);
        renderCompositionChart();
      });
    });

    // History View Toggle (Tabel / Kartu)
    $$('[data-segmented="history-view"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.userPickedHistoryView = true;
        state.historyView = btn.dataset.value;
        updateSegmentedThumb($('[data-segmented="history-view"]'), state.historyView);
        const hasRows = state.historyRecordsMap.size > 0;
        if (hasRows) {
          $('#history-table-wrap').classList.toggle('hidden', state.historyView === 'cards');
          $('#history-cards-wrap').classList.toggle('hidden', state.historyView !== 'cards');
        }
      });
    });

    // Auto switch table <-> cards on viewport resize unless user explicitly toggled
    window.addEventListener('resize', () => {
      initAllSegmentedThumbs();
      if (!state.userPickedHistoryView) {
        const nextView = window.innerWidth < 768 ? 'cards' : 'table';
        if (nextView !== state.historyView) {
          state.historyView = nextView;
          updateSegmentedThumb($('[data-segmented="history-view"]'), nextView);
          if (state.historyRecordsMap.size > 0) {
            $('#history-table-wrap').classList.toggle('hidden', nextView === 'cards');
            $('#history-cards-wrap').classList.toggle('hidden', nextView !== 'cards');
          }
        }
      }
    }, { passive: true });

    // History status filter chips
    $$('[data-status]').forEach((chip) => {
      chip.addEventListener('click', () => {
        state.statusFilter = chip.dataset.status || '';
        state.page = 1;
        $$('[data-status]').forEach((el) => el.classList.toggle('is-active', el === chip));
        loadHistoryTable();
      });
    });

    // Debounced search
    $('#history-search')?.addEventListener('input', (e) => {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = setTimeout(() => {
        state.search = e.target.value || '';
        state.page = 1;
        loadHistoryTable();
      }, 280);
    });

    // Reset filters button in empty state
    $('#btn-reset-filters')?.addEventListener('click', () => {
      state.statusFilter = '';
      state.search = '';
      state.date = '';
      state.page = 1;
      $('#history-search').value = '';
      $('#date-picker').value = '';
      $$('[data-status]').forEach((el) => el.classList.toggle('is-active', (el.dataset.status || '') === ''));
      loadChartHistory();
      loadHistoryTable();
      showToast('Filter berhasil direset.', 'info');
    });

    // Sorting headers
    $$('[data-sort]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const field = btn.dataset.sort;
        if (field === 'timestamp') {
          state.sort = state.sort === 'timestamp_desc' ? 'timestamp_asc' : 'timestamp_desc';
        } else if (field === 'total') {
          state.sort = state.sort === 'total_desc' ? 'total_asc' : 'total_desc';
        }
        state.page = 1;
        loadHistoryTable();
      });
    });

    // Pagination buttons
    $('#btn-page-prev')?.addEventListener('click', () => {
      if (state.page > 1) {
        state.page -= 1;
        loadHistoryTable();
      }
    });
    $('#btn-page-next')?.addEventListener('click', () => {
      state.page += 1;
      loadHistoryTable();
    });

    // Delegate row / card clicks -> open detail modal
    const handleRecordClick = (e) => {
      const target = e.target.closest('[data-record-id]');
      if (!target) return;
      const rec = state.historyRecordsMap.get(String(target.dataset.recordId));
      openDetailModal(rec);
    };
    $('#history-table-body')?.addEventListener('click', handleRecordClick);
    $('#history-table-body')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        handleRecordClick(e);
      }
    });
    $('#history-cards-wrap')?.addEventListener('click', handleRecordClick);

    // Close modal
    $('#btn-close-modal')?.addEventListener('click', closeDetailModal);
    $('#detail-modal')?.addEventListener('click', (e) => {
      if (e.target.id === 'detail-modal') closeDetailModal();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeDetailModal();
    });

    // Export CSV honoring active filters
    $('#btn-export-csv')?.addEventListener('click', () => {
      const params = new URLSearchParams({
        range: state.date ? '24h' : state.range,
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
      showToast('Export CSV dimulai sesuai filter aktif.', 'success');
    });
  }

  // =========================================================================
  // Bootstrap
  // =========================================================================
  function init() {
    initAllSegmentedThumbs();
    bindEvents();
    activateCameraMode('live');
    startTimers();
    initMobileNavObserver();

    // Ensure Chart.js & hls.js are ready (defer scripts load before DOMContentLoaded)
    refreshAll({ manual: false });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
