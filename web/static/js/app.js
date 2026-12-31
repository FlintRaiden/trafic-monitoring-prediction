/**
 * Traffic Monitor — Jl. Asia Afrika, Bandung
 * Warm Daylight Civic Edition:
 * - Synced Live / Simulasi switch & single camera badge
 * - Clean top-down schematic traffic simulation with collision-free lane spacing
 * - Light editorial Chart.js styling
 * - Restrained 60fps transitions & count-up animations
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

  // Warm Daylight Civic Palette (consistent across KPI, dots, charts, modal)
  const COLORS = {
    total: '#181A18',
    prediksi: '#0F766E',
    motor: '#0F766E',
    mobil: '#334155',
    kendaraan_besar: '#D97706',
    lancarDot: '#16A34A',
    padatDot: '#D97706',
    macetDot: '#DC2626',
    grid: '#EAE8E1',
    tick: '#636761',
  };

  const initialCameraMode = CAMERA_CFG.has_live_source ? 'live' : 'simulation';

  const state = {
    date: '',
    range: '24h',
    horizon: 1,
    statusFilter: '',
    search: '',
    sort: 'timestamp_desc',
    page: 1,
    historyView: window.innerWidth < 768 ? 'cards' : 'table',
    userPickedHistoryView: false,
    compChartType: 'doughnut',
    cameraMode: initialCameraMode,
    cameraInfoOpen: false,
    autoRefresh: true,
    countdown: REFRESH_INTERVAL,
    isRefreshing: false,
    currentData: null,
    chartHistory: [],
    chartSummary: { motor: 0, mobil: 0, kendaraan_besar: 0 },
    predictions: [],
    highlightedSeries: null,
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
  let clockTimer = null;
  let simRafId = null;
  let simResizeHandler = null;
  let simLanes = [];
  let simTrees = [];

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

  function statusClass(status) {
    if (status === 'Lancar') return 'status-lancar';
    if (status === 'Padat') return 'status-padat';
    if (status === 'Macet') return 'status-macet';
    return 'status-neutral';
  }

  function statusDotColor(status) {
    if (status === 'Lancar') return COLORS.lancarDot;
    if (status === 'Padat') return COLORS.padatDot;
    if (status === 'Macet') return COLORS.macetDot;
    return '#8B8F87';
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

  function animateCount(el, fromVal, toVal, duration = 480) {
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
    el.className = 'toast-item pointer-events-auto rounded-lg bg-white border border-[#E4E2DA] shadow-md px-3.5 py-2.5 text-xs font-medium text-[#181A18] flex items-center gap-2.5';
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
    const banner = $('#error-banner');
    const text = $('#error-banner-text');
    if (text) text.textContent = msg;
    if (banner) banner.classList.remove('hidden');
  }

  function hideErrorBanner() {
    $('#error-banner')?.classList.add('hidden');
  }

  // =========================================================================
  // Sliding Active Pill for Segmented Controls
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
  // Single Synced Camera Badge & Player Logic
  // =========================================================================
  function setCameraBadge(label, tone = 'neutral', sourceDesc = '', pulsing = false) {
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
    if (canvas) {
      canvas.classList.add('hidden');
    }
    stopCanvasSimulation();
  }

  function startSimulationOrBackup({ preferMp4 = true } = {}) {
    hideAllMediaLayers();
    const video = $('#cctv-video');
    const canvas = $('#cctv-sim-canvas');

    // Sync segmented control to match actual running state
    state.cameraMode = 'simulation';
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'simulation');

    if (preferMp4 && CAMERA_CFG.has_fallback_video && video) {
      video.classList.remove('hidden');
      video.src = CAMERA_CFG.fallback_video_url;
      video.play().catch(() => {});
      setCameraBadge('Rekaman Lokal', 'backup', 'Rekaman lokal (MP4)', false);
      video.onerror = () => {
        video.classList.add('hidden');
        if (canvas) canvas.classList.remove('hidden');
        setCameraBadge('Simulasi', 'sim', 'Simulasi skematik top-down', false);
        startCanvasSimulation();
      };
      return;
    }

    if (canvas) canvas.classList.remove('hidden');
    setCameraBadge('Simulasi', 'sim', 'Simulasi skematik top-down', false);
    startCanvasSimulation();
  }

  function activateCameraMode(mode, { userInitiated = false } = {}) {
    if (mode === 'simulation') {
      startSimulationOrBackup({ preferMp4: false });
      return;
    }

    // Mode LIVE
    const cfgMode = CAMERA_CFG.mode;
    if (!CAMERA_CFG.has_live_source) {
      startSimulationOrBackup({ preferMp4: true });
      if (userInitiated) {
        showToast('URL stream live belum dikonfigurasi. Tetap di mode Simulasi.', 'info');
      }
      return;
    }

    hideAllMediaLayers();
    state.cameraMode = 'live';
    updateSegmentedThumb($('[data-segmented="camera-mode"]'), 'live');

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
          setCameraBadge('Live', 'live', 'Live HLS (.m3u8)', true);
        });
        hlsInstance.on(window.Hls.Events.ERROR, (_, data) => {
          if (data && data.fatal) {
            showToast('Stream HLS tidak tersedia, beralih ke Simulasi.', 'warning');
            startSimulationOrBackup({ preferMp4: true });
          }
        });
        return;
      } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
        video.classList.remove('hidden');
        video.src = CAMERA_CFG.hls_url;
        video.play().catch(() => {});
        setCameraBadge('Live', 'live', 'Live HLS', true);
        video.onerror = () => startSimulationOrBackup({ preferMp4: true });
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
      setCameraBadge('Live', 'live', 'Live YouTube', true);
      return;
    }

    if (cfgMode === 'mjpeg' && CAMERA_CFG.mjpeg_url) {
      mjpeg.classList.remove('hidden');
      mjpeg.src = `${CAMERA_CFG.mjpeg_url}?t=${Date.now()}`;
      setCameraBadge('Live', 'live', 'Live MJPEG', true);
      mjpeg.onerror = () => {
        showToast('Kamera MJPEG tidak merespons, beralih ke Simulasi.', 'warning');
        startSimulationOrBackup({ preferMp4: true });
      };
      return;
    }

    startSimulationOrBackup({ preferMp4: true });
  }

  // =========================================================================
  // Clean Top-Down Schematic Road Simulation (Jl. Asia Afrika)
  // Asphalt #2B3036, warm sidewalk #D6D3CB, olive trees #658165,
  // crisp cream lane dashes #E7E5DF, collision-free per-lane spacing.
  // =========================================================================
  function createVehicle(kind, xPos, laneDir) {
    // Normalized lengths relative to canvas width
    const spec =
      kind === 'besar'
        ? { len: 0.082, wid: 0.056, color: '#F59E0B', roof: '#D97706', speedMul: 0.78 }
        : kind === 'mobil'
        ? { len: 0.048, wid: 0.04, color: '#F8FAFC', roof: '#E2E8F0', speedMul: 1.0 }
        : { len: 0.022, wid: 0.019, color: '#14B8A6', roof: '#0F766E', speedMul: 1.18 };
    return {
      kind,
      x: xPos,
      dir: laneDir,
      len: spec.len,
      wid: spec.wid,
      color: spec.color,
      roof: spec.roof,
      speedMul: spec.speedMul * (0.94 + Math.random() * 0.12),
      speed: 0.1,
    };
  }

  function initSimScene() {
    // 4 lanes: 2 heading east (right, +1), 2 heading west (left, -1)
    simLanes = [
      { yPct: 0.315, dir: 1, vehicles: [] },
      { yPct: 0.435, dir: 1, vehicles: [] },
      { yPct: 0.565, dir: -1, vehicles: [] },
      { yPct: 0.685, dir: -1, vehicles: [] },
    ];

    const poolByLane = [
      ['mobil', 'besar', 'mobil', 'mobil', 'motor', 'mobil'],
      ['motor', 'mobil', 'motor', 'motor', 'mobil', 'motor', 'mobil'],
      ['mobil', 'motor', 'mobil', 'besar', 'mobil', 'motor'],
      ['motor', 'motor', 'mobil', 'motor', 'motor', 'mobil', 'motor'],
    ];

    // Evenly space vehicles initially with generous gap so zero overlap from frame 1
    simLanes.forEach((lane, lIdx) => {
      const pool = poolByLane[lIdx];
      const count = pool.length;
      const step = 1.24 / count;
      for (let i = 0; i < count; i++) {
        const startX = -0.12 + i * step + (Math.random() - 0.5) * 0.02;
        lane.vehicles.push(createVehicle(pool[i], startX, lane.dir));
      }
    });

    // Subtle olive shade trees lining Jl. Asia Afrika sidewalks
    simTrees = [
      { xPct: 0.07, yPct: 0.11, r: 0.032, tone: '#658165' },
      { xPct: 0.21, yPct: 0.12, r: 0.028, tone: '#587258' },
      { xPct: 0.38, yPct: 0.105, r: 0.034, tone: '#6E8A6E' },
      { xPct: 0.56, yPct: 0.115, r: 0.03, tone: '#658165' },
      { xPct: 0.75, yPct: 0.11, r: 0.035, tone: '#5C775C' },
      { xPct: 0.91, yPct: 0.12, r: 0.029, tone: '#6E8A6E' },

      { xPct: 0.12, yPct: 0.885, r: 0.033, tone: '#5C775C' },
      { xPct: 0.31, yPct: 0.89, r: 0.028, tone: '#6E8A6E' },
      { xPct: 0.49, yPct: 0.88, r: 0.034, tone: '#658165' },
      { xPct: 0.67, yPct: 0.89, r: 0.03, tone: '#587258' },
      { xPct: 0.84, yPct: 0.885, r: 0.032, tone: '#658165' },
    ];
  }

  function updateSimLanePhysics(lane, dt, baseSpeed, activeCap, minGap) {
    const vehicles = lane.vehicles;
    const count = Math.min(vehicles.length, activeCap);
    const active = vehicles.slice(0, count);
    if (!active.length) return active;

    // Sort so index 0 is farthest ahead in direction of travel
    const trackLen = 1.24; // from -0.12 to +1.12
    const minX = -0.12;

    if (lane.dir > 0) {
      active.sort((a, b) => b.x - a.x);
    } else {
      active.sort((a, b) => a.x - b.x);
    }

    for (let i = 0; i < active.length; i++) {
      const v = active[i];
      const desiredSpeed = baseSpeed * v.speedMul;
      let allowedSpeed = desiredSpeed;

      if (active.length > 1) {
        const leader = i === 0 ? active[active.length - 1] : active[i - 1];
        let gap;
        if (lane.dir > 0) {
          gap = leader.x - v.x;
          if (gap <= 0) gap += trackLen;
        } else {
          gap = v.x - leader.x;
          if (gap <= 0) gap += trackLen;
        }
        const safeDist = (v.len + leader.len) * 0.5 + minGap;
        const freeDist = safeDist + 0.08;

        if (gap < safeDist) {
          allowedSpeed = 0;
        } else if (gap < freeDist) {
          const factor = (gap - safeDist) / (freeDist - safeDist);
          allowedSpeed = Math.min(desiredSpeed, Math.max(0.012, desiredSpeed * factor));
        }
      }

      // Smooth velocity damping
      v.speed += (allowedSpeed - v.speed) * Math.min(1, dt * 6);
      v.x += lane.dir * v.speed * dt;

      if (lane.dir > 0 && v.x > minX + trackLen) v.x -= trackLen;
      if (lane.dir < 0 && v.x < minX) v.x += trackLen;
    }

    return active;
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

      // Map traffic status cleanly to density, spacing, and speed
      const densityCfg =
        status === 'Macet'
          ? { cap: 7, speed: 0.048, gap: 0.022 }
          : status === 'Padat'
          ? { cap: 5, speed: 0.11, gap: 0.045 }
          : { cap: 3, speed: 0.19, gap: 0.09 };

      // 1. Warm sidewalks (#D6D3CB)
      ctx.fillStyle = '#D6D3CB';
      ctx.fillRect(0, 0, w, h);

      // Subtle paving joint lines on sidewalks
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

      // 2. Curb edges (#C2BEB4)
      ctx.fillStyle = '#C2BEB4';
      ctx.fillRect(0, h * 0.21, w, h * 0.02);
      ctx.fillRect(0, h * 0.77, w, h * 0.02);

      // 3. Matte slate asphalt road (#2B3036)
      ctx.fillStyle = '#2B3036';
      ctx.fillRect(0, h * 0.23, w, h * 0.54);

      // Subtle center crosswalk / pedestrian zebra on left side (Jl. Asia Afrika heritage hint)
      ctx.fillStyle = 'rgba(231, 229, 223, 0.34)';
      const stripeW = w * 0.036;
      const stripeH = h * 0.036;
      for (let y = h * 0.26; y < h * 0.74; y += h * 0.072) {
        ctx.fillRect(w * 0.14, y, stripeW, stripeH);
      }

      // 4. Double median cream divider lines (#E7E5DF)
      ctx.strokeStyle = '#E7E5DF';
      ctx.lineWidth = Math.max(1.5, h * 0.0045);
      ctx.globalAlpha = 0.78;
      ctx.beginPath();
      ctx.moveTo(0, h * 0.493);
      ctx.lineTo(w, h * 0.493);
      ctx.moveTo(0, h * 0.507);
      ctx.lineTo(w, h * 0.507);
      ctx.stroke();

      // 5. Thin dashed lane dividers (#E7E5DF)
      ctx.strokeStyle = '#E7E5DF';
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

      // 6. Subtle lane direction chevrons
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

      // 7. Update & draw vehicles (clean rounded top-down geometry, zero overlap)
      for (const lane of simLanes) {
        const active = REDUCED_MOTION
          ? lane.vehicles.slice(0, densityCfg.cap)
          : updateSimLanePhysics(lane, dt, densityCfg.speed, densityCfg.cap, densityCfg.gap);

        const vy = lane.yPct * h;
        for (const v of active) {
          const vx = v.x * w;
          const vw = v.len * w;
          const vh = v.wid * h;
          const rad = Math.min(vw, vh) * (v.kind === 'motor' ? 0.45 : 0.24);

          // Ground shadow
          ctx.fillStyle = 'rgba(0, 0, 0, 0.24)';
          ctx.beginPath();
          ctx.roundRect(vx - vw / 2 + 2, vy - vh / 2 + 2, vw, vh, rad);
          ctx.fill();

          // Body
          ctx.fillStyle = v.color;
          ctx.beginPath();
          ctx.roundRect(vx - vw / 2, vy - vh / 2, vw, vh, rad);
          ctx.fill();

          // Cabin / windshield detail for sedan & bus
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
          } else if (v.kind === 'besar') {
            ctx.fillStyle = '#2B3036';
            const wsX = v.dir > 0 ? vx + vw * 0.33 : vx - vw * 0.45;
            ctx.beginPath();
            ctx.roundRect(wsX, vy - vh * 0.38, vw * 0.12, vh * 0.76, 2);
            ctx.fill();
            ctx.fillStyle = 'rgba(255, 255, 255, 0.28)';
            ctx.fillRect(vx - vw * 0.24, vy - vh * 0.22, vw * 0.48, vh * 0.44);
          } else {
            // Motor rider dot
            ctx.fillStyle = '#181A18';
            ctx.beginPath();
            ctx.arc(vx - v.dir * vw * 0.08, vy, Math.max(2, vh * 0.32), 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }

      // 8. Olive shade trees along sidewalk (#658165)
      for (const t of simTrees) {
        const tx = t.xPct * w;
        const ty = t.yPct * h;
        const tr = t.r * w;
        // Soft ground shadow
        ctx.fillStyle = 'rgba(24, 26, 24, 0.11)';
        ctx.beginPath();
        ctx.arc(tx + tr * 0.14, ty + tr * 0.16, tr, 0, Math.PI * 2);
        ctx.fill();
        // Tree canopy
        ctx.fillStyle = t.tone;
        ctx.beginPath();
        ctx.arc(tx, ty, tr, 0, Math.PI * 2);
        ctx.fill();
        // Subtle inner highlight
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
  // REST API Fetching
  // =========================================================================
  async function fetchJson(url) {
    const res = await fetch(url, { headers: { Accept: 'application/json' } });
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
    const data = await fetchJson(`/api/traffic/predict?hours=${state.horizon}`);
    state.predictions = data.predictions || [];
    renderPredictionCard(data);
    return data;
  }

  async function loadChartHistory() {
    const params = new URLSearchParams({ range: state.range, sort: 'timestamp_asc' });
    if (state.date) params.set('date', state.date);

    $('#line-chart-skeleton')?.classList.remove('hidden');
    $('#comp-chart-skeleton')?.classList.remove('hidden');

    const data = await fetchJson(`/api/traffic/history?${params.toString()}`);
    state.chartHistory = data.data || [];
    state.chartSummary = data.summary || { motor: 0, mobil: 0, kendaraan_besar: 0 };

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
    $('#icon-refresh')?.classList.add('is-spinning');

    try {
      await Promise.all([loadCurrent(), loadPrediction(), loadChartHistory(), loadHistoryTable()]);
      renderTrendChart();
      hideErrorBanner();
      $('#last-updated-text').textContent = formatNowTime();
      state.countdown = REFRESH_INTERVAL;
      if (manual) showToast('Data berhasil diperbarui.', 'success');
    } catch (err) {
      console.error(err);
      showErrorBanner(`Gagal memuat data (${err.message}). Menampilkan data terakhir.`);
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
    animateCount($('#kpi-besar'), state.prevKpi.kendaraan_besar, data.kendaraan_besar);

    state.prevKpi.total = data.total;
    state.prevKpi.motor = data.motor;
    state.prevKpi.mobil = data.mobil;
    state.prevKpi.kendaraan_besar = data.kendaraan_besar;

    const totalSafe = Math.max(1, data.total);
    $('#kpi-motor-share').textContent = `${((data.motor / totalSafe) * 100).toFixed(1)}%`;
    $('#kpi-mobil-share').textContent = `${((data.mobil / totalSafe) * 100).toFixed(1)}%`;
    $('#kpi-besar-share').textContent = `${((data.kendaraan_besar / totalSafe) * 100).toFixed(1)}%`;

    const delta = Number(data.delta_persen) || 0;
    const sign = delta > 0 ? '+' : '';
    const arrow = delta > 0 ? '↑' : delta < 0 ? '↓' : '→';
    const deltaEl = $('#kpi-delta');
    deltaEl.textContent = `${arrow} ${sign}${delta.toFixed(1)}%`;
    deltaEl.className = `font-semibold ${
      delta > 5 ? 'text-[#B91C1C]' : delta < -5 ? 'text-[#15803D]' : 'text-[#636761]'
    }`;

    const badge = $('#kpi-status-badge');
    badge.className = `status-badge ${statusClass(data.status)} shrink-0 mt-0.5`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(data.status)}"></span>${escapeHtml(data.status)}`;

    $('#kpi-subtitle').textContent = `Rata-rata hari ini: ${formatNumber(data.daily_avg || data.total)}`;

    // Compact responsive HUD overlay pill over camera
    const hudText = $('#hud-status-text');
    const hudDot = $('#hud-status-dot');
    if (hudText) hudText.textContent = `${formatNumber(data.total)} kend/jam · ${data.status}`;
    if (hudDot) hudDot.style.backgroundColor = statusDotColor(data.status);
  }

  function renderPredictionCard(res) {
    const target = res.target;
    if (!target) return;

    const modelName = res.model_info?.mode === 'ml' ? 'Model ML' : 'Baseline tren';
    $('#predict-model-label').textContent = modelName;
    $('#pred-target-time').textContent = `${target.time} (${target.day_name})`;
    animateCount($('#pred-total'), state.prevKpi.predTotal, target.total, 440);
    state.prevKpi.predTotal = target.total;

    const badge = $('#pred-status-badge');
    badge.className = `status-badge ${statusClass(target.status)} shrink-0 mt-1`;
    badge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(target.status)}"></span>${escapeHtml(target.status)}`;

    const delta = Number(target.delta_persen) || 0;
    const sign = delta > 0 ? '+' : '';
    const deltaEl = $('#pred-delta');
    deltaEl.textContent = `${sign}${delta.toFixed(1)}% vs saat ini`;
    deltaEl.className = `font-semibold ${
      delta > 5 ? 'text-[#B91C1C]' : delta < -5 ? 'text-[#15803D]' : 'text-[#181A18]'
    }`;

    $('#pred-confidence').textContent = `${target.confidence}%`;
    $('#pred-motor').textContent = formatNumber(target.motor);
    $('#pred-mobil').textContent = formatNumber(target.mobil);
    $('#pred-besar').textContent = formatNumber(target.kendaraan_besar);
    $('#chart-horizon-text').textContent = `+${state.horizon} Jam`;
  }

  // =========================================================================
  // Chart.js — Light Editorial Mode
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

    const histLabels = hist.map((r) => (state.range === '7d' ? r.label_full : r.label_short));
    const predLabels = preds.map((p) => (state.range === '7d' ? p.label_full : p.label_short));
    const labels = [...histLabels, ...predLabels];
    const padNulls = new Array(preds.length).fill(null);

    const predData = new Array(Math.max(0, hist.length - 1)).fill(null);
    if (hist.length > 0) predData.push(hist[hist.length - 1].total);
    preds.forEach((p) => predData.push(p.total));

    const totalAlpha = getLineAlpha('total');
    const predAlpha = state.highlightedSeries ? 0.22 : 1;
    const motorAlpha = getLineAlpha('motor');
    const mobilAlpha = getLineAlpha('mobil');
    const besarAlpha = getLineAlpha('kendaraan_besar');

    const datasets = [
      {
        label: 'Total Aktual',
        data: [...hist.map((r) => r.total), ...padNulls],
        borderColor: hexToRgba(COLORS.total, totalAlpha),
        backgroundColor: hexToRgba('#0F766E', totalAlpha * 0.055),
        borderWidth: 2.2,
        tension: 0.34,
        pointRadius: state.range === '7d' ? 0 : 2.5,
        pointHoverRadius: 5,
        pointBackgroundColor: COLORS.total,
        fill: true,
        hidden: !state.seriesVisible.total,
      },
      {
        label: `Prediksi (+${state.horizon} Jam)`,
        data: predData,
        borderColor: hexToRgba(COLORS.prediksi, predAlpha),
        backgroundColor: 'transparent',
        borderWidth: 2.2,
        borderDash: [6, 5],
        tension: 0.32,
        pointRadius: 4,
        pointBackgroundColor: '#FFFFFF',
        pointBorderColor: COLORS.prediksi,
        pointBorderWidth: 2,
        pointHoverRadius: 6,
        fill: false,
        hidden: !state.seriesVisible.prediksi,
      },
      {
        label: 'Motor',
        data: [...hist.map((r) => r.motor), ...padNulls],
        borderColor: hexToRgba(COLORS.motor, motorAlpha),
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
        borderColor: hexToRgba(COLORS.mobil, mobilAlpha),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'mobil' ? 2.6 : 1.7,
        tension: 0.34,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.mobil,
      },
      {
        label: 'Kendaraan Besar',
        data: [...hist.map((r) => r.kendaraan_besar), ...padNulls],
        borderColor: hexToRgba(COLORS.kendaraan_besar, besarAlpha),
        backgroundColor: 'transparent',
        borderWidth: state.highlightedSeries === 'kendaraan_besar' ? 2.6 : 1.7,
        tension: 0.34,
        pointRadius: 0,
        pointHoverRadius: 4,
        fill: false,
        hidden: !state.seriesVisible.kendaraan_besar,
      },
    ];

    const config = {
      type: 'line',
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: REDUCED_MOTION ? false : { duration: 380, easing: 'easeOutQuart' },
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: true,
            backgroundColor: '#FFFFFF',
            borderColor: '#E4E2DA',
            borderWidth: 1,
            titleColor: '#181A18',
            bodyColor: '#636761',
            padding: 12,
            cornerRadius: 8,
            boxPadding: 5,
            displayColors: true,
            titleFont: { family: '"Plus Jakarta Sans", sans-serif', weight: '700', size: 12 },
            bodyFont: { family: '"Plus Jakarta Sans", sans-serif', size: 12 },
            callbacks: {
              title: (items) => {
                if (!items.length) return '';
                const idx = items[0].dataIndex;
                return idx >= hist.length
                  ? `Proyeksi · ${items[0].label}`
                  : `Aktual · ${items[0].label}`;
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
            border: { color: '#E4E2DA' },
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
      trendChart = new window.Chart(canvas.getContext('2d'), config);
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
      ? `${state.date} (${rangeLabel})`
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
            borderColor: isBar ? 'transparent' : '#FFFFFF',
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
            backgroundColor: '#FFFFFF',
            borderColor: '#E4E2DA',
            borderWidth: 1,
            titleColor: '#181A18',
            bodyColor: '#636761',
            padding: 10,
            cornerRadius: 8,
            callbacks: {
              label: (ctx) => {
                const val = Number(ctx.raw) || 0;
                return ` ${formatNumber(val)} kend (${((val / sum) * 100).toFixed(1)}%)`;
              },
            },
          },
        },
        scales: isBar
          ? {
              x: {
                grid: { display: false },
                border: { color: '#E4E2DA' },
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
  // History Table / Mobile Cards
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
      tableWrap.classList.toggle('hidden', state.historyView === 'cards');
      cardsWrap.classList.toggle('hidden', state.historyView !== 'cards');
    }

    // Editorial table rows
    $('#history-table-body').innerHTML = rows
      .map(
        (r) => `
        <tr
          data-record-id="${escapeHtml(r.id)}"
          tabindex="0"
          class="cursor-pointer hover:bg-[#FAFAF7] transition-colors"
          role="button"
          aria-label="Lihat detail pukul ${escapeHtml(r.time)} tanggal ${escapeHtml(r.date)}"
        >
          <td class="px-5 py-3.5 whitespace-nowrap">
            <div class="font-semibold text-[#181A18] tabular-nums">${escapeHtml(r.date)} <span class="text-[#0F766E]">${escapeHtml(r.time)}</span></div>
            <div class="text-[11px] text-[#8B8F87]">${escapeHtml(r.day_name)}</div>
          </td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[#636761]">${formatNumber(r.motor)}</td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[#636761]">${formatNumber(r.mobil)}</td>
          <td class="px-3 py-3.5 text-right tabular-nums text-[#636761]">${formatNumber(r.kendaraan_besar)}</td>
          <td class="px-4 py-3.5 text-right tabular-nums font-bold text-[#181A18]">${formatNumber(r.total)}</td>
          <td class="px-4 py-3.5 whitespace-nowrap">
            <span class="status-badge ${statusClass(r.status)}">
              <span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(r.status)}"></span>
              ${escapeHtml(r.status)}
            </span>
          </td>
          <td class="px-5 py-3.5 text-xs text-[#636761] hidden lg:table-cell max-w-[240px] truncate">${escapeHtml(r.note || '—')}</td>
        </tr>`
      )
      .join('');

    // Clean light mobile cards
    cardsWrap.innerHTML = rows
      .map(
        (r) => `
        <button
          type="button"
          data-record-id="${escapeHtml(r.id)}"
          class="text-left rounded-xl bg-white hover:bg-[#FAFAF7] border border-[#E4E2DA] p-4 transition-colors flex flex-col gap-3"
        >
          <div class="flex items-start justify-between gap-2 w-full">
            <div>
              <p class="text-sm font-bold text-[#181A18] tabular-nums">${escapeHtml(r.time)} <span class="text-xs font-normal text-[#8B8F87]">· ${escapeHtml(r.date)}</span></p>
              <p class="text-[11px] text-[#8B8F87]">${escapeHtml(r.day_name)}</p>
            </div>
            <span class="status-badge ${statusClass(r.status)}">
              <span class="w-1.5 h-1.5 rounded-full" style="background:${statusDotColor(r.status)}"></span>
              ${escapeHtml(r.status)}
            </span>
          </div>
          <div class="flex items-baseline justify-between gap-2">
            <span class="text-xs text-[#636761]">Total Kendaraan</span>
            <span class="text-xl font-bold text-[#181A18] tabular-nums">${formatNumber(r.total)}</span>
          </div>
          <div class="grid grid-cols-3 divide-x divide-[#ECEAE3] text-[11px] tabular-nums pt-2.5 border-t border-[#ECEAE3]">
            <div class="pr-2"><span class="text-[#8B8F87] block">Motor</span><strong class="text-[#0F766E] font-semibold">${formatNumber(r.motor)}</strong></div>
            <div class="px-2"><span class="text-[#8B8F87] block">Mobil</span><strong class="text-[#334155] font-semibold">${formatNumber(r.mobil)}</strong></div>
            <div class="pl-2"><span class="text-[#8B8F87] block">Besar</span><strong class="text-[#D97706] font-semibold">${formatNumber(r.kendaraan_besar)}</strong></div>
          </div>
        </button>`
      )
      .join('');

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
      tIcon.className = 'text-[#0F766E]';
      totIcon.textContent = '↕';
      totIcon.className = 'text-[#B8B5AC]';
    } else if (state.sort === 'timestamp_desc') {
      tIcon.textContent = '↓';
      tIcon.className = 'text-[#0F766E]';
      totIcon.textContent = '↕';
      totIcon.className = 'text-[#B8B5AC]';
    } else if (state.sort === 'total_asc') {
      tIcon.textContent = '↕';
      tIcon.className = 'text-[#B8B5AC]';
      totIcon.textContent = '↑';
      totIcon.className = 'text-[#0F766E]';
    } else {
      tIcon.textContent = '↕';
      tIcon.className = 'text-[#B8B5AC]';
      totIcon.textContent = '↓';
      totIcon.className = 'text-[#0F766E]';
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

    $('#modal-subtitle').textContent = `${record.day_name}, ${record.date} · ${record.time} WIB`;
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
      label.classList.toggle('text-[#0F766E]', state.autoRefresh);
      label.classList.toggle('text-[#8B8F87]', !state.autoRefresh);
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
        link.classList.toggle('text-[#0F766E]', active);
        link.classList.toggle('font-semibold', active);
        link.classList.toggle('text-[#636761]', !active);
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
      loadChartHistory();
      loadHistoryTable();
      showToast(state.date ? `Menampilkan tanggal ${state.date}.` : 'Kembali ke rentang terbaru.', 'info');
    });

    // Live / Simulasi switcher (synced with actual state)
    $$('[data-segmented="camera-mode"] .segmented-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextMode = btn.dataset.value;
        if (nextMode === state.cameraMode) return;
        activateCameraMode(nextMode, { userInitiated: true });
      });
    });

    // Info Kamera collapsible drawer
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

    // Prediction horizon (+1 / +3 / +6 Jam)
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

    // Interactive KPI strip category highlight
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

    // Range chips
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
        if (state.historyRecordsMap.size > 0) {
          $('#history-table-wrap').classList.toggle('hidden', state.historyView === 'cards');
          $('#history-cards-wrap').classList.toggle('hidden', state.historyView !== 'cards');
        }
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
            if (state.historyRecordsMap.size > 0) {
              $('#history-table-wrap').classList.toggle('hidden', nextView === 'cards');
              $('#history-cards-wrap').classList.toggle('hidden', nextView !== 'cards');
            }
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
      }, 260);
    });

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
        loadHistoryTable();
      });
    });

    // Pagination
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
      showToast('Export CSV dimulai.', 'success');
    });
  }

  // =========================================================================
  // Init
  // =========================================================================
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
