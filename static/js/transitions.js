/*
  Section transitions. When you move to a different section of the app (Dashboard, Practice,
  Studio, Learn, Tutor, Profile), a brushed-black curtain wipes across, the section's
  instrument drops onto a chrome staff, and that instrument plays a short phrase:

      Home / Dashboard  grand piano chord       Practice  electric guitar power chord
      Studio            drum fill               Learn     harp glissando
      Tutor             glockenspiel sparkle    Profile   bass guitar riff

  Every sound is synthesised with the Web Audio API (no audio files). The next page then fades
  the curtain away; that half is plain CSS (.vx-arriving in voxscore.css), so a page can never
  get stuck behind it.

  Skipped for: links inside the same section, new tabs, downloads, other sites, and users who
  ask their system for reduced motion. The speaker button in the top bar mutes the sounds
  (remembered in this browser only).
*/
(function () {
  "use strict";
  const html = document.documentElement;
  const curtain = document.getElementById("vx-curtain");
  const SECTIONS = window.VX_SECTIONS || {};
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const LEAVE_MS = 520;        // curtain only (sound muted)
  const TAIL_MS = 60;          // a little silence after the phrase before the page changes

  // ------------------------------------------------------------------ sound on/off
  const soundBtn = document.getElementById("vx-sound");
  function soundOn() {
    try { return localStorage.getItem("vx-sound") !== "0"; } catch (e) { return true; }
  }
  function showSound() {
    if (!soundBtn) return;
    const on = soundOn();
    soundBtn.setAttribute("aria-pressed", on ? "true" : "false");
    soundBtn.title = on ? "Transition sounds on (click to mute)" : "Transition sounds off (click to turn on)";
  }
  if (soundBtn) {
    showSound();
    soundBtn.addEventListener("click", () => {
      try { localStorage.setItem("vx-sound", soundOn() ? "0" : "1"); } catch (e) { /* private mode */ }
      showSound();
    });
  }

  // ------------------------------------------------------------------ synthesis
  let ctx = null, out = null, bus = null;   // bus = the phrase being played, faded out as a whole
  function audio() {
    if (!ctx) {
      ctx = new (window.AudioContext || window.webkitAudioContext)();
      // Gain -> compressor -> soft limiter: loud hits (kick, power chord) are rounded off
      // instead of clipping into a harsh crackle on laptop speakers.
      const comp = ctx.createDynamicsCompressor();
      comp.threshold.value = -16; comp.knee.value = 8; comp.ratio.value = 6;
      comp.attack.value = 0.002; comp.release.value = 0.18;
      const limiter = ctx.createWaveShaper(), curve = new Float32Array(2048);
      for (let i = 0; i < curve.length; i++) { const x = (i / (curve.length - 1)) * 2 - 1; curve[i] = Math.tanh(1.4 * x) / Math.tanh(1.4); }
      limiter.curve = curve; limiter.oversample = "4x";
      out = ctx.createGain();
      out.gain.value = 0.5;
      out.connect(comp); comp.connect(limiter); limiter.connect(ctx.destination);
    }
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }
  const hz = (midi) => 440 * Math.pow(2, (midi - 69) / 12);

  function env(g, t, peak, attack, decay) {
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(peak, t + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t + attack + decay);
  }
  function tone(type, freq, t, peak, attack, decay, dest) {
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.type = type; o.frequency.value = freq;
    env(g, t, peak, attack, decay);
    o.connect(g); g.connect(dest || bus);
    o.start(t); o.stop(t + attack + decay + 0.05);
    return o;
  }
  let noiseBuf = null;
  function noise(t, dur, peak, filterType, freq, dest) {
    if (!noiseBuf) {
      noiseBuf = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
      const d = noiseBuf.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    }
    const s = ctx.createBufferSource(), f = ctx.createBiquadFilter(), g = ctx.createGain();
    s.buffer = noiseBuf; f.type = filterType; f.frequency.value = freq;
    env(g, t, peak, 0.002, dur);
    s.connect(f); f.connect(g); g.connect(dest || bus);
    s.start(t); s.stop(t + dur + 0.05);
  }
  // Karplus-Strong plucked string: a burst of noise in a short, slowly damped delay loop.
  function pluck(freq, t, peak, opts) {
    const o = Object.assign({ dur: 1.2, decay: 0.996, soft: 0.0, dest: bus }, opts || {});
    const sr = ctx.sampleRate, n = Math.floor(sr * o.dur), p = Math.max(2, Math.round(sr / freq));
    const buf = ctx.createBuffer(1, n, sr), d = buf.getChannelData(0), ring = new Float32Array(p);
    let last = 0;
    for (let i = 0; i < p; i++) { last = (1 - o.soft) * (Math.random() * 2 - 1) + o.soft * last; ring[i] = last; }
    for (let i = 0, k = 0; i < n; i++) {
      const a = ring[k], b = ring[(k + 1) % p];
      d[i] = a;
      ring[k] = o.decay * 0.5 * (a + b);
      k = (k + 1) % p;
    }
    const s = ctx.createBufferSource(), g = ctx.createGain();
    s.buffer = buf; g.gain.value = peak;
    s.connect(g); g.connect(o.dest);
    s.start(t);
  }

  // How long each phrase is given to ring (seconds). The last 0.35 s is a smooth fade.
  const LENGTH = { piano: 1.25, guitar: 1.2, drums: 1.05, harp: 1.25, glock: 1.1, bass: 1.1 };
  const FADE = 0.35;

  const INSTRUMENTS = {
    piano(t) {           // a rolled C major chord with a few piano-like overtones
      [60, 64, 67, 72].forEach((m, i) => {
        const f = hz(m), at = t + i * 0.028;
        [1, 0.45, 0.25, 0.14, 0.07].forEach((amp, h) => {
          tone(h ? "sine" : "triangle", f * (h + 1) * (1 + 0.0004 * h * h), at, 0.16 * amp, 0.004, 1.6 / (h + 1));
        });
        noise(at, 0.03, 0.05, "bandpass", 2500);   // the hammer
      });
    },
    guitar(t) {          // an overdriven A5 power chord, strummed
      const drive = ctx.createWaveShaper(), lp = ctx.createBiquadFilter(), g = ctx.createGain();
      const curve = new Float32Array(1024);
      for (let i = 0; i < 1024; i++) { const x = i / 512 - 1; curve[i] = Math.tanh(6 * x); }
      drive.curve = curve; lp.type = "lowpass"; lp.frequency.value = 3200; g.gain.value = 0.32;
      drive.connect(lp); lp.connect(g); g.connect(bus);
      [45, 52, 57, 64].forEach((m, i) => pluck(hz(m), t + i * 0.014, 0.55, { dest: drive, decay: 0.998, dur: 1.3 }));
    },
    drums(t) {           // hat-kick, hat, snare, snare, kick + crash
      const kick = (at) => {
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.frequency.setValueAtTime(160, at); o.frequency.exponentialRampToValueAtTime(45, at + 0.13);
        env(g, at, 0.9, 0.003, 0.32); o.connect(g); g.connect(bus); o.start(at); o.stop(at + 0.4);
      };
      const snare = (at, v) => { noise(at, 0.16, 0.5 * v, "highpass", 1300); tone("triangle", 190, at, 0.3 * v, 0.002, 0.09); };
      const hat = (at) => noise(at, 0.045, 0.22, "highpass", 7500);
      hat(t); kick(t); hat(t + 0.1); snare(t + 0.19, 1); snare(t + 0.27, 0.7);
      kick(t + 0.37); noise(t + 0.37, 0.9, 0.18, "highpass", 4500);
    },
    harp(t) {            // a glissando up a C major pentatonic scale
      [60, 62, 64, 67, 69, 72, 74, 76, 79, 81, 84].forEach((m, i) =>
        pluck(hz(m), t + i * 0.034, 0.32, { soft: 0.55, decay: 0.9975, dur: 1.4 }));
    },
    glock(t) {           // bright metal bars: G6 B6 D7 G7
      [91, 95, 98, 103].forEach((m, i) => {
        const f = hz(m - 12), at = t + i * 0.065;
        tone("sine", f, at, 0.22, 0.002, 1.1);
        tone("sine", f * 2.756, at, 0.07, 0.002, 0.35);
        tone("sine", f * 5.404, at, 0.03, 0.002, 0.12);
      });
    },
    bass(t) {            // E - E (octave) - G - A
      const lp = ctx.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 900; lp.connect(bus);
      [[40, 0], [52, 0.12], [43, 0.24], [45, 0.33]].forEach(([m, dt]) =>
        pluck(hz(m), t + dt, 0.9, { soft: 0.7, decay: 0.997, dur: 0.9, dest: lp }));
    },
  };

  /* Plays a section's phrase and returns how many milliseconds it lasts (0 if silent). */
  function play(instrument) {
    if (!soundOn() || !INSTRUMENTS[instrument]) return 0;
    try {
      const c = audio(), t = c.currentTime + 0.02, len = LENGTH[instrument] || 1;
      bus = c.createGain();
      bus.gain.setValueAtTime(1, t);
      bus.gain.setValueAtTime(1, t + len - FADE);
      bus.gain.linearRampToValueAtTime(0.0001, t + len);   // every note dies away together, never cut
      bus.connect(out);
      INSTRUMENTS[instrument](t);
      return Math.round(len * 1000) + 20;
    } catch (e) { return 0; }  /* no audio: the animation still runs */
  }

  // ------------------------------------------------------------------ navigation
  function sectionOf(path) {
    if (path === "/" || path === "") return "home";
    const first = path.split("/")[1];
    return SECTIONS[first] ? first : null;
  }

  document.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest("a[href]");
    if (!a || (a.target && a.target !== "_self") || a.hasAttribute("download") || a.hasAttribute("data-no-transition")) return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin || /\/export\./.test(url.pathname)) return;
    const to = sectionOf(url.pathname), from = sectionOf(location.pathname);
    if (!to || to === from || reduced || !curtain) return;

    e.preventDefault();
    window.vxFillCurtain(to);
    html.classList.remove("vx-arriving");
    html.classList.add("vx-leaving");
    const phraseMs = play(SECTIONS[to].sound);
    if (phraseMs) html.classList.add("vx-playing");   // the instrument keeps moving while it plays
    try { sessionStorage.setItem("vx-curtain", "1"); } catch (err) { /* fine: no arrival wipe */ }
    setTimeout(() => { location.href = url.href; }, Math.max(LEAVE_MS, phraseMs + TAIL_MS));
  });

  // Coming back with the Back button can restore the page from memory with the curtain down.
  window.addEventListener("pageshow", (e) => { if (e.persisted) html.classList.remove("vx-leaving", "vx-arriving", "vx-playing"); });

  // For tests and the curious: window.VoxTransitions.play("harp")
  window.VoxTransitions = { play, sectionOf };
})();
