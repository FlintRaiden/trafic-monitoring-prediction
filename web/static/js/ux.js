/* UI motion layer: liquid blob theme toggle, sidebar, scroll reveals, KPI sync. */
(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const root = document.documentElement;
  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const THRESHOLD_MAX = Number(window.__CAMERA_CONFIG__?.thresholds?.high_max) || 200;

  // Sapaan sesuai jam
  const h = new Date().getHours();
  const greetEl = $('#ux-greeting');
  if (greetEl) {
    greetEl.textContent = `Selamat ${h < 11 ? 'pagi' : h < 15 ? 'siang' : h < 18 ? 'sore' : 'malam'}`;
  }

  // Helper animasi kilas halus saat angka KPI berubah
  const lastValues = new Map();
  function flashIfChanged(el, val) {
    if (!el || still) return;
    const prev = lastValues.get(el);
    lastValues.set(el, val);
    if (prev !== undefined && prev !== val) {
      el.classList.remove('ux-updated');
      void el.offsetWidth;
      el.classList.add('ux-updated');
    }
  }

  const num = (id) => Number(($(id)?.textContent || '').replace(/\D/g, '')) || 0;
  const copy = (from, to) => {
    const src = $(from);
    const dst = $(to);
    if (src && dst) {
      const t = src.textContent.trim();
      if (t) {
        dst.textContent = t;
        flashIfChanged(dst, t);
      }
    }
  };

  function sync() {
    const totalVal = num('#kpi-total');
    const pct = Math.round((totalVal / THRESHOLD_MAX) * 100);
    const pctEl = $('#ux-ring-pct');
    const ringEl = $('#ux-ring-value');
    if (pctEl) {
      pctEl.textContent = `${pct}%`;
      flashIfChanged(pctEl, `${pct}%`);
    }
    if (ringEl) {
      ringEl.style.strokeDashoffset = 100 - Math.min(100, pct);
      ringEl.style.stroke =
        pct >= 100
          ? 'var(--status-heavy-dot)'
          : pct >= 70
          ? 'var(--status-high-dot)'
          : pct >= 35
          ? 'var(--status-normal-dot)'
          : 'var(--status-low-dot)';
    }

    ['motor', 'mobil', 'bus', 'truk'].forEach((k) => {
      const share = parseFloat($(`#kpi-${k}-share`)?.textContent) || 0;
      const bar = $(`[data-bar="${k}"]`);
      if (bar) bar.style.width = `${Math.min(100, share)}%`;
    });

    copy('#pred-total', '#ux-pred-total');
    copy('#pred-target-time', '#ux-pred-time');
    copy('#pred-status-badge', '#ux-pred-label');

    const sub = $('#kpi-subtitle')?.textContent || '';
    const avg = sub.match(/Rata-rata[^:]*:\s*([\d.,]+)/);
    if (avg && $('#ux-avg')) {
      $('#ux-avg').textContent = avg[1];
      flashIfChanged($('#ux-avg'), avg[1]);
    }
    const max = sub.match(/Maks:\s*([\d.,]+)/);
    if (max && $('#ux-max')) $('#ux-max').textContent = max[1];

    const hz = $('[data-segmented="predict-horizon"] [aria-pressed="true"]');
    if (hz && $('#ux-pred-horizon')) {
      const v = Number(hz.dataset.value);
      $('#ux-pred-horizon').textContent = v === 0 ? 'saat ini' : `+${v} mnt`;
    }

    // Sinkronkan class aktif pada progress bar & indikator YOLO live
    const stopBtn = $('#btn-stop-yolo');
    const isYoloLive = stopBtn && !stopBtn.classList.contains('hidden');
    $('#yolo-progress-fill')?.classList.toggle('is-active', Boolean(isYoloLive));
    $('#yolo-ops-dot')?.classList.toggle('is-live', Boolean(isYoloLive));

    // Sinkronkan bar loading di header saat ikon refresh berputar
    const spinning = $('#icon-refresh')?.classList.contains('is-spinning');
    document.body.classList.toggle('ux-syncing', Boolean(spinning));
  }

  const watch = new MutationObserver(sync);
  [
    '#kpi-total',
    '#kpi-subtitle',
    '#kpi-motor-share',
    '#kpi-mobil-share',
    '#kpi-bus-share',
    '#kpi-truk-share',
    '#pred-total',
    '#pred-target-time',
    '#pred-status-badge',
    '#btn-stop-yolo',
    '#icon-refresh',
    '[data-segmented="predict-horizon"]',
  ].forEach((s) => {
    const el = $(s);
    if (el) watch.observe(el, { childList: true, characterData: true, attributes: true, subtree: true });
  });

  // Sidebar toggle
  $('#ux-menu')?.addEventListener('click', () => {
    document.body.classList.toggle('ux-closed');
    setTimeout(() => window.dispatchEvent(new Event('resize')), 440);
  });

  const navs = [...document.querySelectorAll('[data-side]')];
  const setActive = (id) => navs.forEach((a) => a.classList.toggle('is-active', a.dataset.side === id));
  navs.forEach((a) => a.addEventListener('click', () => setActive(a.dataset.side)));
  window.addEventListener(
    'scroll',
    () => {
      const passed = ['section-grafik', 'section-riwayat'].filter((id) => {
        const el = document.getElementById(id);
        return el && el.getBoundingClientRect().top < window.innerHeight * 0.4;
      });
      setActive(passed.pop() || 'section-live');
    },
    { passive: true }
  );

  // Scroll-triggered reveal untuk bagian grafik & riwayat
  const revealEls = [...document.querySelectorAll('.ux-reveal')];
  if (revealEls.length) {
    if (still || !('IntersectionObserver' in window)) {
      revealEls.forEach((el) => el.classList.add('is-visible'));
    } else {
      const io = new IntersectionObserver(
        (entries) => {
          entries.forEach((e) => {
            if (e.isIntersecting) {
              e.target.classList.add('is-visible');
              io.unobserve(e.target);
            }
          });
        },
        { threshold: 0.08, rootMargin: '0px 0px -30px 0px' }
      );
      revealEls.forEach((el) => io.observe(el));
      // Pastikan elemen yang sudah tampak di viewport langsung tampil
      setTimeout(() => revealEls.forEach((el) => {
        if (el.getBoundingClientRect().top < window.innerHeight * 1.1) el.classList.add('is-visible');
      }), 180);
    }
  }

  // Animasi gelombang "cairan" (liquid blob) saat ganti mode gelap / terang
  function blob(x, y, r, phase) {
    const pts = [];
    for (let i = 0; i < 48; i++) {
      const a = (i / 48) * Math.PI * 2;
      const wob = 1 + 0.16 * Math.sin(a * 3 + phase) + 0.09 * Math.sin(a * 5 - phase * 2);
      pts.push(`${(x + Math.cos(a) * r * wob).toFixed(1)}px ${(y + Math.sin(a) * r * wob).toFixed(1)}px`);
    }
    return `polygon(${pts.join(',')})`;
  }

  function apply(theme) {
    root.dataset.theme = theme;
    try {
      localStorage.setItem('tm-theme', theme);
    } catch (e) {
      /* mode privat */
    }
    document.dispatchEvent(new Event('tm:theme'));
  }

  $('#ux-theme')?.addEventListener('click', (ev) => {
    const btn = ev.currentTarget;
    btn.classList.remove('is-switching');
    void btn.offsetWidth;
    btn.classList.add('is-switching');

    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    if (still || !document.startViewTransition) {
      apply(next);
      return;
    }

    const b = btn.getBoundingClientRect();
    const x = b.left + b.width / 2;
    const y = b.top + b.height / 2;
    const end = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y)) * 1.4;

    document.startViewTransition(() => apply(next)).ready.then(() => {
      root.animate(
        { clipPath: [blob(x, y, 0, 0), blob(x, y, end * 0.42, 2.2), blob(x, y, end, 4.4)] },
        {
          duration: 1050,
          easing: 'cubic-bezier(.65, 0, .35, 1)',
          fill: 'both',
          pseudoElement: '::view-transition-new(root)',
        }
      );
    });
  });

  sync();
})();
