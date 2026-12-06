/*
  Light and dark mode.

  The theme is set before the first paint by a one-line script in base.html (the saved choice,
  else the system setting), so a page never flashes white in dark mode. This file adds:
    - the switch in the top bar (remembered in this browser; "follow the system" until used),
    - a smooth change: the new theme spreads out in a circle from the switch where the browser
      supports view transitions, otherwise colours cross-fade,
    - a soft two-note sound (down for dark, up for light), muted with the transition sounds,
    - Vox.themeColors() and Vox.glowTrace(), so the live pitch traces drawn on <canvas> use the
      theme's colours and glow.
*/
(function () {
  "use strict";
  const html = document.documentElement;
  const Vox = (window.Vox = window.Vox || {});
  const reduced = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const KEY = "vx-theme";
  let cache = null;          // canvas colours, read once per theme (see Vox.themeColors below)

  const current = () => (html.dataset.theme === "dark" ? "dark" : "light");
  function stored() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }

  function apply(theme) {
    html.dataset.theme = theme;
    html.setAttribute("data-bs-theme", theme);
    cache = null;
    document.querySelectorAll("[data-theme-toggle]").forEach((b) => {
      b.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
      b.title = theme === "dark" ? "Dark mode on (click for light)" : "Light mode on (click for dark)";
    });
    window.dispatchEvent(new CustomEvent("vx-theme", { detail: { theme } }));
  }

  // ---- a soft "lights" sound: two sine bells, down a fifth for dark, up for light
  let ctx = null;
  function chime(theme) {
    try { if (localStorage.getItem("vx-sound") === "0") return; } catch (e) { /* fine */ }
    try {
      ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
      if (ctx.state === "suspended") ctx.resume();
      const notes = theme === "dark" ? [76, 69] : [69, 76], t0 = ctx.currentTime + 0.01;
      notes.forEach((m, i) => {
        const f = 440 * Math.pow(2, (m - 69) / 12), t = t0 + i * 0.09;
        [[1, 0.16], [2.01, 0.035]].forEach(([mult, peak]) => {
          const o = ctx.createOscillator(), g = ctx.createGain();
          o.type = "sine"; o.frequency.value = f * mult;
          g.gain.setValueAtTime(0.0001, t);
          g.gain.exponentialRampToValueAtTime(peak, t + 0.006);
          g.gain.exponentialRampToValueAtTime(0.0001, t + 0.55);
          o.connect(g); g.connect(ctx.destination); o.start(t); o.stop(t + 0.6);
        });
      });
    } catch (e) { /* no audio: the switch still works */ }
  }

  function setTheme(theme, from) {
    if (theme === current()) return;
    try { localStorage.setItem(KEY, theme); } catch (e) { /* private mode */ }
    chime(theme);
    if (reduced()) { apply(theme); return; }
    if (document.startViewTransition && from) {
      const r = from.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
      html.classList.add("vx-theme-switching");
      const vt = document.startViewTransition(() => apply(theme));
      vt.ready.then(() => {
        html.animate({ clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
          { duration: 620, easing: "cubic-bezier(.65,0,.35,1)", pseudoElement: "::view-transition-new(root)" });
      }).catch(() => {});
      vt.finished.finally(() => html.classList.remove("vx-theme-switching"));
    } else {
      html.classList.add("vx-theme-fade");
      apply(theme);
      setTimeout(() => html.classList.remove("vx-theme-fade"), 450);
    }
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-theme-toggle]");
    if (b) setTheme(current() === "dark" ? "light" : "dark", b);
  });
  // Follow the system setting until the user picks a theme here.
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (ev) => { const s = stored(); if (s !== "light" && s !== "dark") apply(ev.matches ? "dark" : "light"); };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
  }
  apply(current());

  // ---- colours for <canvas> drawings, read from the CSS custom properties
  Vox.themeColors = function () {
    if (cache) return cache;
    const cs = getComputedStyle(html), v = (n, d) => (cs.getPropertyValue(n).trim() || d);
    cache = {
      dark: current() === "dark",
      ink: v("--vx-trace-ink", "#111"),
      glow: v("--vx-trace-glow", "rgba(17,17,17,.35)"),
      halo: v("--vx-trace-halo", "rgba(17,17,17,.10)"),
      bar: v("--vx-trace-bar", "#8F8C84"),
      beat: v("--vx-trace-beat", "#E8E6E0"),
      shade: v("--vx-trace-shade", "rgba(17,17,17,.06)"),
      target: v("--vx-trace-target", "rgba(17,17,17,.12)"),
      ontune: v("--vx-ontune", "#16A34A"),
      regionFill: v("--vx-region-fill", "rgba(17,17,17,.05)"),
      regionEdge: v("--vx-region-edge", "rgba(17,17,17,.55)"),
      regionHead: v("--vx-region-head", "#1A1A1A"),
      regionText: v("--vx-region-text", "#FFFFFF"),
      wave: v("--vx-wave", "rgba(17,17,17,.30)"),
      ruler: v("--vx-ruler", "#6A6A6A"),
      playhead: v("--vx-playhead", "#111111"),
    };
    return cache;
  };

  /*
    Draws a sung pitch line with a glow. `segments` is a list of voiced stretches, each a list
    of [x, y] points. With live = true the newest point gets a pulsing light, like a signal LED.
  */
  Vox.glowTrace = function (g, segments, opts) {
    const c = Vox.themeColors(), o = Object.assign({ width: 3, live: false }, opts || {});
    const path = () => {
      g.beginPath();
      segments.forEach((seg) => seg.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y))));
    };
    if (!segments.some((s) => s.length)) return;
    g.save();
    g.lineJoin = "round"; g.lineCap = "round";
    // 1. a wide soft halo under the line
    g.strokeStyle = c.halo; g.lineWidth = o.width * 3.4; path(); g.stroke();
    // 2. the line itself, glowing
    g.shadowColor = c.glow; g.shadowBlur = c.dark ? 14 : 8;
    g.strokeStyle = c.ink; g.lineWidth = o.width; path(); g.stroke();
    // 3. the live point
    const last = segments[segments.length - 1];
    if (o.live && last && last.length) {
      const [x, y] = last[last.length - 1];
      const pulse = 0.5 + 0.5 * Math.sin(performance.now() / 140);
      const r = 10 + 6 * pulse;
      const grad = g.createRadialGradient(x, y, 0, x, y, r);
      grad.addColorStop(0, c.glow); grad.addColorStop(1, "rgba(0,0,0,0)");
      g.shadowBlur = 0; g.fillStyle = grad;
      g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill();
      g.shadowColor = c.glow; g.shadowBlur = c.dark ? 18 : 10;
      g.fillStyle = c.ink; g.beginPath(); g.arc(x, y, o.width + 1.6, 0, Math.PI * 2); g.fill();
    }
    g.restore();
  };

  Vox.theme = { current, set: setTheme };
})();
