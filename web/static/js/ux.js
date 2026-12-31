/* Lapisan tampilan: tema, sidebar, dan animasi. Data tetap diurus app.js. */
(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const root = document.documentElement;
  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const THRESHOLD_MAX = Number(window.__CAMERA_CONFIG__?.thresholds?.high_max) || 200;

  // Sapaan sesuai jam
  const h = new Date().getHours();
  $('#ux-greeting').textContent = `Selamat ${h < 11 ? 'pagi' : h < 15 ? 'siang' : h < 18 ? 'sore' : 'malam'}`;

  // Salin nilai yang ditulis app.js ke kartu baru, cincin, dan bar
  const num = (id) => Number(($(id)?.textContent || '').replace(/\D/g, '')) || 0;
  const copy = (from, to) => { const t = $(from)?.textContent.trim(); if (t) $(to).textContent = t; };
  function sync() {
    const pct = Math.round((num('#kpi-total') / THRESHOLD_MAX) * 100);
    $('#ux-ring-pct').textContent = `${pct}%`;
    $('#ux-ring-value').style.strokeDashoffset = 100 - Math.min(100, pct);
    ['motor', 'mobil', 'bus', 'truk'].forEach((k) => {
      const share = parseFloat($(`#kpi-${k}-share`)?.textContent) || 0;
      $(`[data-bar="${k}"]`).style.width = `${Math.min(100, share)}%`;
    });
    copy('#pred-total', '#ux-pred-total');
    copy('#pred-target-time', '#ux-pred-time');
    copy('#pred-status-badge', '#ux-pred-label');
    const avg = $('#kpi-subtitle')?.textContent.match(/Rata-rata[^:]*:\s*([\d.,]+)/);
    if (avg) $('#ux-avg').textContent = avg[1];
    const max = $('#kpi-subtitle')?.textContent.match(/Maks:\s*([\d.,]+)/);
    if (max) $('#ux-max').textContent = max[1];
    const hz = $('[data-segmented="predict-horizon"] [aria-pressed="true"]');
    if (hz) $('#ux-pred-horizon').textContent = `+${hz.dataset.value} mnt`;
  }
  const watch = new MutationObserver(sync);
  ['#kpi-total', '#kpi-subtitle', '#kpi-motor-share', '#kpi-mobil-share', '#kpi-bus-share', '#kpi-truk-share',
    '#pred-total', '#pred-target-time', '#pred-status-badge', '[data-segmented="predict-horizon"]']
    .forEach((s) => { const el = $(s); if (el) watch.observe(el, { childList: true, characterData: true, attributes: true, subtree: true }); });

  // Tandai bila data masih simulasi
  fetch('/api/traffic/current').then((r) => r.json())
    .then((d) => $('#ux-sim-chip').classList.toggle('hidden', d.source !== 'simulasi'))
    .catch(() => {});

  // Sidebar
  $('#ux-menu')?.addEventListener('click', () => {
    document.body.classList.toggle('ux-closed');
    setTimeout(() => window.dispatchEvent(new Event('resize')), 480);
  });
  const navs = [...document.querySelectorAll('[data-side]')];
  const setActive = (id) => navs.forEach((a) => a.classList.toggle('is-active', a.dataset.side === id));
  navs.forEach((a) => a.addEventListener('click', () => setActive(a.dataset.side)));
  window.addEventListener('scroll', () => {
    const passed = ['section-grafik', 'section-riwayat']
      .filter((id) => document.getElementById(id).getBoundingClientRect().top < window.innerHeight * 0.4);
    setActive(passed.pop() || 'section-live');
  }, { passive: true });

  // Ganti tema dengan gelombang "cairan" yang melebar dari tombol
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
    try { localStorage.setItem('tm-theme', theme); } catch (e) { /* mode privat */ }
    document.dispatchEvent(new Event('tm:theme'));
  }
  $('#ux-theme')?.addEventListener('click', (ev) => {
    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    if (still || !document.startViewTransition) return apply(next);
    const b = ev.currentTarget.getBoundingClientRect();
    const x = b.left + b.width / 2, y = b.top + b.height / 2;
    const end = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y)) * 1.4;
    document.startViewTransition(() => apply(next)).ready.then(() => {
      root.animate(
        { clipPath: [blob(x, y, 0, 0), blob(x, y, end * 0.4, 2), blob(x, y, end, 4)] },
        { duration: 1100, easing: 'cubic-bezier(.65,0,.35,1)', fill: 'both', pseudoElement: '::view-transition-new(root)' },
      );
    });
  });
  sync();
})();
