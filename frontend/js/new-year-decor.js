// =============================================================================
// Seasonal New Year Header Decoration (SD-GEN016)
// =============================================================================
// Automatically active from Dec 20 through Jan 1 inclusive.
// Automatically turns OFF on Jan 2 at 00:00 (local device time).
// Purely visual: pointer-events: none, aria-hidden="true", CSP-safe.

(function () {
  const DECOR_ID = 'nyHeaderDecorLayer';
  const ORNAMENTS_ID = 'nyHeaderOrnamentsLayer';
  const CHECK_INTERVAL_MS = 30 * 60 * 1000; // Re-check every 30 min across midnight

  function isNewYearSeason(now) {
    const d = now || new Date();
    const month = d.getMonth() + 1; // 1..12
    const day = d.getDate();        // 1..31
    return (month === 12 && day >= 20) || (month === 1 && day < 2);
  }

  function createPineBranchSvg(sideClass) {
    const svgNS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 80 42');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', `ny-branch ${sideClass}`);
    svg.innerHTML = [
      '<path d="M-2 3 C18 7, 38 14, 62 24" stroke="#14532d" stroke-width="2.2" stroke-linecap="round"/>',
      '<path d="M6 5 L12 16 M12 6 L19 19 M19 8 L26 22 M27 11 L34 24 M36 14 L42 26 M45 18 L50 28 M53 21 L57 29" stroke="#166534" stroke-width="2" stroke-linecap="round"/>',
      '<path d="M9 5 L20 2 M17 7 L29 5 M26 10 L38 8 M35 14 L47 12 M44 17 L56 16 M52 21 L63 20" stroke="#15803d" stroke-width="1.8" stroke-linecap="round"/>',
      '<path d="M14 7 L14 19 M24 10 L23 23 M34 13 L32 26 M44 17 L41 28" stroke="#22c55e" stroke-opacity="0.55" stroke-width="1.1" stroke-linecap="round"/>',
      '<circle cx="15" cy="9" r="2.2" fill="#e11d48"/>',
      '<circle cx="19" cy="11" r="1.8" fill="#fb7185"/>',
      '<circle cx="38" cy="17" r="2" fill="#eab308"/>',
    ].join('');
    return svg;
  }

  function createOrnament(posClass, strClass, baubleClass) {
    const wrap = document.createElement('div');
    wrap.className = `ny-ornament ${posClass}`;
    const line = document.createElement('span');
    line.className = `ny-ornament-string ${strClass}`;
    const ball = document.createElement('span');
    ball.className = `ny-bauble ${baubleClass}`;
    wrap.appendChild(line);
    wrap.appendChild(ball);
    return wrap;
  }

  function removeDecor(header) {
    const existingDecor = document.getElementById(DECOR_ID);
    if (existingDecor) existingDecor.remove();
    const existingOrnaments = document.getElementById(ORNAMENTS_ID);
    if (existingOrnaments) existingOrnaments.remove();
    if (header) header.classList.remove('ny-header-active');
  }

  function mountDecor() {
    const header = document.querySelector('.app-header');
    if (!header) return;

    if (!isNewYearSeason()) {
      removeDecor(header);
      return;
    }

    if (document.getElementById(DECOR_ID)) return;
    header.classList.add('ny-header-active');

    const decor = document.createElement('div');
    decor.id = DECOR_ID;
    decor.className = 'ny-decor-layer';
    decor.setAttribute('aria-hidden', 'true');

    const wire = document.createElement('div');
    wire.className = 'ny-garland-wire';
    const colors = ['ny-bulb-gold', 'ny-bulb-red', 'ny-bulb-cyan', 'ny-bulb-green'];
    const bulbCount = window.innerWidth <= 640 ? 12 : 20;
    for (let i = 0; i < bulbCount; i++) {
      const bulb = document.createElement('span');
      bulb.className = `ny-bulb ${colors[i % colors.length]}`;
      wire.appendChild(bulb);
    }

    decor.appendChild(wire);
    decor.appendChild(createPineBranchSvg('ny-branch-left'));
    decor.appendChild(createPineBranchSvg('ny-branch-right'));
    header.appendChild(decor);

    const ornaments = document.createElement('div');
    ornaments.id = ORNAMENTS_ID;
    ornaments.className = 'ny-ornaments-layer';
    ornaments.setAttribute('aria-hidden', 'true');
    ornaments.appendChild(createOrnament('ny-ornament-left-1', 'ny-str-md', 'ny-bauble-red'));
    ornaments.appendChild(createOrnament('ny-ornament-left-2', 'ny-str-sm', 'ny-bauble-gold ny-bauble-sm'));
    ornaments.appendChild(createOrnament('ny-ornament-right-1', 'ny-str-md', 'ny-bauble-gold'));
    ornaments.appendChild(createOrnament('ny-ornament-right-2', 'ny-str-sm', 'ny-bauble-blue ny-bauble-sm'));
    header.appendChild(ornaments);
  }

  function init() {
    mountDecor();
    window.setInterval(mountDecor, CHECK_INTERVAL_MS);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) mountDecor();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
