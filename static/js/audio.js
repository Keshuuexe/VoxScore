/*
  VoxScore shared browser audio (window.Vox), used by every interactive screen.

    Vox.Capture         raw microphone blocks stamped with the audio clock (AudioWorklet)
    Vox.PitchDetector   microphone -> {t, f, a} about 60 times a second (McLeod Pitch Method)
    Vox.Metronome       click track with an accented beat 1 and a beat callback
    Vox.latency         this device's measured round-trip audio delay (see calibrate.js)
    Vox.analyzeTone()   steadiness + vibrato of a held note (mirrors music.tone_report)
    Vox.Drone           a sustained tanpura-like drone on any note
    Vox.playNote()      one piano note; Vox.playNotes() plays a list of {midi, start, dur}
    Vox.piano           the sampled grand piano behind both (static/audio/piano/, FatBoy samples)
    Vox.postJSON()      fetch() with Django's CSRF token

  Pitch detection runs entirely in the browser; only the list of pitch numbers is sent to the
  server, never the audio itself.
*/
(function () {
  "use strict";

  const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  let ctx = null;

  function audioContext() {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }

  const freqToMidi = (f) => 69 + 12 * Math.log2(f / 440);
  const midiToFreq = (m) => 440 * Math.pow(2, (m - 69) / 12);
  const midiToName = (m) => {
    const r = Math.round(m);
    return NOTE_NAMES[((r % 12) + 12) % 12] + (Math.floor(r / 12) - 1);
  };

  /*
    How sure a frame must be that it hears a NOTE, not noise (0-1). A sung vowel is a steady,
    repeating wave and scores about 0.9 or more; a breath, a hiss or a consonant is random and
    scores much lower. Frames under this are reported as silence (f = 0), so breaths between
    phrases no longer turn into random notes. On test takes, sung frames scored 0.99+ and breath
    frames 0.07-0.15 (one 0.61 as a note released); 0.7 leaves room for breathy real voices.
  */
  const CLARITY_MIN = 0.7;

  /*
    FFT (in place, radix 2) used by the pitch detector to compute autocorrelation quickly.
  */
  function fft(re, im) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
    }
    for (let len = 2; len <= n; len <<= 1) {
      const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang);
      for (let i = 0; i < n; i += len) {
        let cr = 1, ci = 0;
        for (let k = 0; k < len / 2; k++) {
          const a = i + k, b = a + len / 2;
          const xr = re[b] * cr - im[b] * ci, xi = re[b] * ci + im[b] * cr;
          re[b] = re[a] - xr; im[b] = im[a] - xi; re[a] += xr; im[a] += xi;
          const t = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = t;
        }
      }
    }
  }
  const scratch = new Map();   // FFT size -> reusable arrays, so frames allocate nothing
  function work(n) {
    if (!scratch.has(n)) scratch.set(n, { re: new Float64Array(n), im: new Float64Array(n), nsdf: new Float64Array(n) });
    return scratch.get(n);
  }

  /*
    Pitch detection with the McLeod Pitch Method (McLeod & Wyvill 2005), as used by most
    modern tuners. It computes the normalised square difference function (NSDF) of the window:
    1 at a lag where the wave repeats perfectly, near 0 for noise. The first strong peak gives
    the period, which avoids the octave errors that plain autocorrelation makes, and the peak's
    height is the frame's "clarity", so the clarity gate below works exactly as before.
    Returns {f, rms, clarity}: f in Hz (0 = silence or noise).
  */
  const MPM_K = 0.9;   // a peak this close to the highest one wins, so we take the TRUE period
  function detectPitch(buf, sampleRate, clarityMin = CLARITY_MIN) {
    const W = buf.length;
    let energy = 0;
    for (let i = 0; i < W; i++) energy += buf[i] * buf[i];
    const rms = Math.sqrt(energy / W);
    if (rms < 0.012) return { f: 0, rms, clarity: 0 };

    const minLag = Math.max(2, Math.floor(sampleRate / 1400));
    const maxLag = Math.min(Math.floor(W / 2), Math.ceil(sampleRate / 60));
    let N = 1;
    while (N < 2 * W) N <<= 1;
    const { re, im, nsdf } = work(N);
    re.fill(0); im.fill(0);
    for (let i = 0; i < W; i++) re[i] = buf[i];
    fft(re, im);
    for (let k = 0; k < N; k++) { re[k] = re[k] * re[k] + im[k] * im[k]; im[k] = 0; }
    fft(re, im);   // the power spectrum is real and even, so a forward FFT = N x autocorrelation

    // NSDF(tau) = 2 r(tau) / m(tau), with m(tau) the energy of the two overlapping parts.
    let m = 2 * energy;
    for (let tau = 0; tau <= maxLag + 1; tau++) {
      if (tau > 0) m -= buf[tau - 1] * buf[tau - 1] + buf[W - tau] * buf[W - tau];
      nsdf[tau] = m > 1e-12 ? (2 * re[tau] / N) / m : 0;
    }

    // Key maxima: the highest point of each positive lobe after the first zero crossing.
    const peaks = [];
    let tau = 1;
    while (tau < maxLag && nsdf[tau] > 0) tau++;
    while (tau < maxLag) {
      while (tau < maxLag && nsdf[tau] <= 0) tau++;
      let best = -1, bestTau = -1;
      while (tau < maxLag && nsdf[tau] > 0) {
        if (nsdf[tau] > best) { best = nsdf[tau]; bestTau = tau; }
        tau++;
      }
      if (bestTau >= minLag) peaks.push(bestTau);
    }
    if (!peaks.length) return { f: 0, rms, clarity: 0 };
    const top = Math.max(...peaks.map((p) => nsdf[p]));
    const pick = peaks.find((p) => nsdf[p] >= MPM_K * top);

    // Parabolic interpolation for sub-sample accuracy.
    const a = nsdf[pick - 1], b = nsdf[pick], c = nsdf[pick + 1];
    const den = a - 2 * b + c;
    const shift = den ? 0.5 * (a - c) / den : 0;
    const period = pick + shift;
    const clarity = Math.min(1, den ? b - 0.25 * (a - c) * shift : b);
    const f = sampleRate / period;
    const voiced = f >= 60 && f <= 1400 && clarity >= clarityMin;
    return { f: voiced ? f : 0, rms, clarity };
  }

  /*
    Microphone capture. Prefers an AudioWorklet (static/js/pitch-worklet.js), which hands over
    blocks of samples stamped with the audio clock; falls back to an AnalyserNode polled by a
    timer on browsers without worklets. Either way onBlock(window, audioTime) receives the
    latest `win` samples and the audio-clock time (seconds) of the window's centre.
    Echo cancellation, noise suppression and auto gain are switched off: they bend pitch and
    loudness, and they would also hide the click the latency calibration listens for.
  */
  const workletReady = new WeakMap();
  function loadWorklet(ac) {
    if (!workletReady.has(ac)) {
      workletReady.set(ac, ac.audioWorklet.addModule((window.VOX_STATIC || "/static/") + "js/pitch-worklet.js"));
    }
    return workletReady.get(ac);
  }

  class Capture {
    constructor(onBlock, hopMs = 16) { this.onBlock = onBlock; this.hopMs = hopMs; this.running = false; }
    async start() {
      const ac = audioContext();
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
      });
      const sr = ac.sampleRate;
      let win = 1;
      while (win < sr * 0.0425) win <<= 1;          // ~43 ms: two periods of the lowest note
      this.win = win;
      this.sampleRate = sr;
      this.hop = Math.round(sr * this.hopMs / 1000);
      this.ring = new Float32Array(win);
      this.filled = 0;
      this.source = ac.createMediaStreamSource(this.stream);
      this.running = true;
      if (ac.audioWorklet && window.AudioWorkletNode) {
        try {
          await loadWorklet(ac);
          this.node = new AudioWorkletNode(ac, "vox-capture", {
            numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
            processorOptions: { hop: this.hop },
          });
          this.mute = ac.createGain();
          this.mute.gain.value = 0;                 // keeps the node running, makes no sound
          this.source.connect(this.node).connect(this.mute).connect(ac.destination);
          this.node.port.onmessage = (e) => this._block(e.data.start, e.data.data);
          this.mode = "worklet";
          return this;
        } catch (err) { /* fall back below */ }
      }
      this.analyser = ac.createAnalyser();
      this.analyser.fftSize = win;
      this.source.connect(this.analyser);
      this.mode = "analyser";
      this.timer = setInterval(() => {
        this.analyser.getFloatTimeDomainData(this.ring);
        this.onBlock(this.ring, ac.currentTime - (win / 2) / sr);
      }, this.hopMs);
      return this;
    }
    _block(start, data) {
      if (!this.running) return;
      const win = this.win, n = data.length;
      this.ring.copyWithin(0, n);
      this.ring.set(data, win - n);
      this.filled = Math.min(win, this.filled + n);
      if (this.onRaw) this.onRaw(data, start / this.sampleRate);
      if (this.filled < win) return;
      this.onBlock(this.ring, (start + n - win / 2) / this.sampleRate);
    }
    stop() {
      this.running = false;
      clearInterval(this.timer);
      try { if (this.node) { this.node.port.onmessage = null; this.node.disconnect(); } } catch (e) { /* gone */ }
      try { if (this.source) this.source.disconnect(); } catch (e) { /* gone */ }
      if (this.stream) this.stream.getTracks().forEach((tr) => tr.stop());
    }
  }

  /*
    Pitch frames for the whole app. onFrame receives {t, f, a, rms, clarity, ta}:
      t   seconds since this.t0 on the AUDIO clock (the same clock the metronome schedules on)
      f   Hz, 0 for silence or noise;   a = loudness (rms), lets the server hear a re-sung note
      ta  the raw audio-clock time, for code that lines frames up with scheduled sounds
    t0 starts at the moment start() is called; resetClock() or setting t0 moves it.
  */
  class PitchDetector {
    constructor(onFrame, intervalMs = 16, clarityMin = CLARITY_MIN) {
      this.onFrame = onFrame;
      this.clarityMin = clarityMin;
      this.intervalMs = intervalMs;
      this.running = false;
    }
    async start() {
      const ac = audioContext();
      this.capture = new Capture((buf, ta) => {
        const { f, rms, clarity } = detectPitch(buf, this.capture.sampleRate, this.clarityMin);
        const t = ta - this.t0;
        this.onFrame({ t: Math.round(t * 1000) / 1000, f: Math.round(f * 10) / 10,
                       a: Math.round(rms * 1000) / 1000, rms, clarity, ta });
      }, this.intervalMs);
      this.t0 = ac.currentTime;
      await this.capture.start();
      this.running = true;
      return this;
    }
    get mode() { return this.capture ? this.capture.mode : null; }
    now() { return audioContext().currentTime - this.t0; }
    resetClock() { this.t0 = audioContext().currentTime; }
    stop() {
      this.running = false;
      if (this.capture) this.capture.stop();
    }
  }

  /*
    This device's measured audio round trip (speaker -> ear/mic -> app), in ms, saved by the
    timing calibration (static/js/calibrate.js). Studio takes subtract it before transcription so
    on-time singing is scored as on time. Stored per browser, because it depends on the hardware.
  */
  const LATENCY_KEY = "vx-latency";
  const latency = {
    get() {
      try {
        const v = JSON.parse(localStorage.getItem(LATENCY_KEY));
        return v && Number.isFinite(v.ms) ? v : null;
      } catch (e) { return null; }
    },
    ms() { const v = latency.get(); return v ? v.ms : 0; },
    set(ms, method, spread) {
      const v = { ms: Math.round(ms), method, spread: Math.round(spread || 0), at: new Date().toISOString() };
      try { localStorage.setItem(LATENCY_KEY, JSON.stringify(v)); } catch (e) { /* private mode */ }
      document.dispatchEvent(new CustomEvent("vx-latency", { detail: v }));
      return v;
    },
    clear() {
      try { localStorage.removeItem(LATENCY_KEY); } catch (e) { /* private mode */ }
      document.dispatchEvent(new CustomEvent("vx-latency", { detail: null }));
    },
  };

  /*
    Tone of ONE held note from its pitch in cents, sampled every dt seconds. The same method as
    music.tone_report() on the server, so live bars and saved scores agree:
      * the first 80 ms (the scoop into the note) and last 50 ms (the release) are skipped;
      * vibrato is a regular 4-8 Hz wave: found by autocorrelation of the pitch after a slow
        trend is removed, then measured (rate in Hz, extent = +/- cents, regularity 0-1);
      * steadiness then ignores the vibrato wave itself and scores only the slow drift plus any
        irregular wobble, so good vibrato is no longer marked down as "wobbly".
    Returns null for notes shorter than 0.35 s.
  */
  function movingAverage(x, w) {
    const out = new Array(x.length), h = Math.floor(w / 2);
    for (let i = 0; i < x.length; i++) {
      let s = 0, n = 0;
      for (let j = Math.max(0, i - h); j <= Math.min(x.length - 1, i + h); j++) { s += x[j]; n++; }
      out[i] = s / n;
    }
    return out;
  }
  const mean = (x) => x.reduce((a, b) => a + b, 0) / x.length;
  const sd = (x) => { const m = mean(x); return Math.sqrt(mean(x.map((v) => (v - m) ** 2))); };
  function lagCorr(x, L) {
    let num = 0, a = 0, b = 0;
    for (let i = 0; i + L < x.length; i++) { num += x[i] * x[i + L]; a += x[i] * x[i]; b += x[i + L] * x[i + L]; }
    return a && b ? num / Math.sqrt(a * b) : 0;
  }
  function analyzeTone(cents, dt) {
    if (!cents || cents.length * dt < 0.35) return null;
    const c = cents.slice(Math.round(0.08 / dt), cents.length - Math.round(0.05 / dt));
    if (c.length * dt < 0.25) return null;
    const resid1 = ((tr) => c.map((v, i) => v - tr[i]))(movingAverage(c, Math.max(3, Math.round(0.4 / dt))));
    const lo = Math.max(2, Math.floor(1 / (8 * dt))), hi = Math.ceil(1 / (4 * dt));
    let bestR = -1, bestL = 0;
    for (let L = lo; L <= hi && L < c.length - 2; L++) {
      const r = lagCorr(resid1, L);
      if (r > bestR) { bestR = r; bestL = L; }
    }
    let vibrato = null, wobble = sd(c);
    if (bestL && bestR >= 0.45 && sd(resid1) >= 6 && c.length * dt >= 2 * bestL * dt) {
      const r0 = lagCorr(resid1, bestL - 1), r2 = lagCorr(resid1, bestL + 1);
      const den = r0 - 2 * bestR + r2, lag = bestL + (den ? 0.5 * (r0 - r2) / den : 0);
      // Averaging over exactly one vibrato cycle cancels the wave and leaves the drift.
      const w = Math.max(1, Math.round(lag)), h = Math.floor(w / 2);
      const trend = movingAverage(c, w).slice(h, c.length - h);
      const resid = c.slice(h, c.length - h).map((v, i) => v - trend[i]);
      const rmsResid = Math.sqrt(mean(resid.map((v) => v * v)));
      vibrato = { rate: 1 / (lag * dt), extent: rmsResid * Math.SQRT2, regularity: Math.min(1, bestR) };
      wobble = Math.sqrt(sd(trend) ** 2 + ((1 - vibrato.regularity) * rmsResid) ** 2);
    }
    return { steadiness: Math.max(0, Math.min(100, 100 - wobble * 2.5)), vibrato };
  }

  /*
    The click: a short woodblock-like "tock" (a pitched knock that drops slightly, plus a tiny
    burst of filtered noise for the attack). The sharp attack is easy to hear in a mix and easy
    for the timing calibration to find in the microphone signal. Beat 1 is higher and louder.
  */
  let noiseBuf = null;
  function noise(ac) {
    if (!noiseBuf || noiseBuf.sampleRate !== ac.sampleRate) {
      noiseBuf = ac.createBuffer(1, Math.round(ac.sampleRate * 0.02), ac.sampleRate);
      const d = noiseBuf.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / d.length);
    }
    return noiseBuf;
  }
  function click(time, accent, level = 1) {
    const ac = audioContext();
    const osc = ac.createOscillator(), gain = ac.createGain();
    const f = accent ? 1568 : 1175;                       // G6 / D6: a fifth apart, always in tune
    osc.type = "sine";
    osc.frequency.setValueAtTime(f, time);
    osc.frequency.exponentialRampToValueAtTime(f * 0.82, time + 0.04);
    const peak = (accent ? 0.55 : 0.36) * level;
    gain.gain.setValueAtTime(0.0001, time);
    gain.gain.exponentialRampToValueAtTime(peak, time + 0.0015);
    gain.gain.exponentialRampToValueAtTime(0.0001, time + 0.07);
    osc.connect(gain).connect(ac.destination);
    osc.start(time);
    osc.stop(time + 0.08);
    const n = ac.createBufferSource(), hp = ac.createBiquadFilter(), ng = ac.createGain();
    n.buffer = noise(ac);
    hp.type = "highpass"; hp.frequency.value = 2500;
    ng.gain.setValueAtTime(0.25 * level * (accent ? 1 : 0.7), time);
    ng.gain.exponentialRampToValueAtTime(0.0001, time + 0.012);
    n.connect(hp).connect(ng).connect(ac.destination);
    n.start(time);
    n.stop(time + 0.02);
  }

  class Metronome {
    constructor(bpm = 90, beatsPerBar = 4, onBeat = null) {
      this.bpm = bpm; this.beatsPerBar = beatsPerBar; this.onBeat = onBeat; this.running = false;
    }
    // firstBeat: the beat number of the first click, so a click track can start part-way
    // through a bar and still accent beat 1 (the Studio resumes a take mid-bar this way).
    start(firstBeat = 0) {
      const ac = audioContext();
      this.running = true;
      this.beat = firstBeat;
      this.next = ac.currentTime + 0.1;
      this.startTime = this.next;        // audio-clock time of the first click
      this.timer = setInterval(() => {
        while (this.next < ac.currentTime + 0.12) {
          const beat = this.beat, when = this.next;
          click(when, beat % this.beatsPerBar === 0);
          const delay = Math.max(0, (when - ac.currentTime) * 1000);
          if (this.onBeat) setTimeout(() => this.running && this.onBeat(beat, when), delay);
          this.beat++;
          this.next += 60 / this.bpm;
        }
      }, 25);
    }
    stop() { this.running = false; clearInterval(this.timer); }
    toggle() { this.running ? this.stop() : this.start(); return this.running; }
  }

  class Drone {
    constructor() { this.nodes = null; }
    start(midi) {
      this.stop();
      const ac = audioContext();
      const out = ac.createGain();
      out.gain.setValueAtTime(0, ac.currentTime);
      out.gain.linearRampToValueAtTime(0.12, ac.currentTime + 0.8);
      const filter = ac.createBiquadFilter();
      filter.type = "lowpass"; filter.frequency.value = 1200;
      filter.connect(out).connect(ac.destination);
      // Root, fifth and octave, slightly detuned, like a tanpura's open strings.
      const oscs = [0, 7, 12].map((iv, i) => {
        const o = ac.createOscillator();
        o.type = "sawtooth";
        o.frequency.value = midiToFreq(midi + iv - 12);
        o.detune.value = (i - 1) * 3;
        o.connect(filter);
        o.start();
        return o;
      });
      this.nodes = { out, oscs };
      this.midi = midi;
    }
    stop() {
      if (!this.nodes) return;
      const ac = audioContext(), { out, oscs } = this.nodes;
      out.gain.linearRampToValueAtTime(0, ac.currentTime + 0.3);
      oscs.forEach((o) => o.stop(ac.currentTime + 0.35));
      this.nodes = null;
    }
    get running() { return !!this.nodes; }
  }

  /*
    The piano: one recorded sample per key (MIDI 21-108, the 88 keys), from the FatBoy grand
    piano (CC BY-SA 3.0, see static/audio/piano/README.md). Samples load on first use and the
    browser caches them, so later pages start instantly. GAIN evens out how loudly each key was
    recorded. If a sample can't load (offline), that note falls back to a simple synth tone.
  */
  const PIANO_URL = (window.VOX_STATIC || "/static/") + "audio/piano/";
  const LOW = 21, HIGH = 108;
  const GAIN = [0.876,0.894,0.91,0.923,0.924,0.938,0.915,0.92,0.893,0.908,0.915,0.958,0.968,0.981,0.991,1.008,1.027,0.707,0.715,0.706,0.706,0.711,1.279,1.259,1.261,1.266,1.261,1.238,1.265,1.26,1.035,1.03,1.028,1.029,1.019,1.027,1.035,1.017,0.688,0.691,0.696,0.695,0.701,1.496,1.519,1.507,1.508,0.958,0.956,0.962,0.954,1.103,1.116,1.115,1.115,0.841,0.842,0.853,0.851,0.755,0.757,0.764,0.764,0.766,0.92,0.928,0.948,0.962,0.906,0.922,0.922,0.942,1.038,1.059,1.086,1.125,1.17,1.219,1.296,1.936,2.0,2.0,2.0,2.0,2.0,2.0,2.0,2.0];
  const buffers = new Map(), loading = new Map();
  const active = new Set();   // sounding notes, so Stop can silence them

  function loadKey(midi) {
    const m = Math.max(LOW, Math.min(HIGH, Math.round(midi)));
    if (buffers.has(m)) return Promise.resolve(buffers.get(m));
    if (!loading.has(m)) {
      loading.set(m, fetch(PIANO_URL + m + ".mp3")
        .then((r) => { if (!r.ok) throw new Error(r.status); return r.arrayBuffer(); })
        .then((data) => new Promise((ok, fail) => audioContext().decodeAudioData(data, ok, fail)))
        .then((buf) => { buffers.set(m, buf); return buf; })
        .catch(() => { buffers.set(m, null); return null; }));
    }
    return loading.get(m);
  }
  const loadKeys = (midis) => Promise.all([...new Set(midis.map(Math.round))].map(loadKey));

  // Warm up the singing range (C2-C6) in the background after the first click anywhere,
  // so the note player and "Play" buttons answer immediately.
  let warmed = false;
  function warmUp() {
    if (warmed) return; warmed = true;
    const keys = []; for (let m = 36; m <= 84; m++) keys.push(m);
    loadKeys(keys);
  }
  document.addEventListener("pointerdown", warmUp, { once: true, passive: true });

  function synthNote(midi, durSec, t, volume) {
    const ac = audioContext();
    const osc = ac.createOscillator(), osc2 = ac.createOscillator(), gain = ac.createGain(), g2 = ac.createGain();
    osc.type = "triangle"; osc2.type = "sine"; g2.gain.value = 0.15;
    osc.frequency.value = midiToFreq(midi); osc2.frequency.value = midiToFreq(midi) * 2;
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.exponentialRampToValueAtTime(volume, t + 0.02);
    gain.gain.setValueAtTime(volume, t + Math.max(0.03, durSec - 0.08));
    gain.gain.exponentialRampToValueAtTime(0.0001, t + durSec);
    osc.connect(gain); osc2.connect(g2).connect(gain); gain.connect(ac.destination);
    osc.start(t); osc2.start(t); osc.stop(t + durSec + 0.02); osc2.stop(t + durSec + 0.02);
    const voice = { stop: (at) => { try { osc.stop(at); osc2.stop(at); } catch (e) { /* already stopped */ } } };
    active.add(voice); osc.onended = () => active.delete(voice);
  }

  /* Start one key at time t (seconds, audio clock); the damper releases it after durSec. */
  function strike(midi, durSec, t, volume) {
    const m = Math.round(midi), buf = buffers.get(Math.max(LOW, Math.min(HIGH, m)));
    if (!buf) return synthNote(midi, durSec, t, volume);
    const ac = audioContext(), src = ac.createBufferSource(), g = ac.createGain();
    src.buffer = buf;
    if (m < LOW || m > HIGH) src.playbackRate.value = Math.pow(2, (m - Math.max(LOW, Math.min(HIGH, m))) / 12);
    const level = volume * 2.4 * GAIN[Math.max(LOW, Math.min(HIGH, m)) - LOW];
    const release = 0.32, off = t + Math.max(0.05, durSec);
    g.gain.setValueAtTime(level, t);
    g.gain.setValueAtTime(level, off);
    g.gain.setTargetAtTime(0.0001, off, release / 5);          // the damper falls on the string
    src.connect(g); g.connect(ac.destination);
    src.start(t); src.stop(Math.min(t + buf.duration, off + release + 0.05));
    const voice = { stop: (at) => {
      g.gain.cancelScheduledValues(at); g.gain.setTargetAtTime(0.0001, at, 0.02);
      try { src.stop(at + 0.12); } catch (e) { /* already stopped */ }
    } };
    active.add(voice); src.onended = () => active.delete(voice);
  }

  function playNote(midi, durSec = 0.6, when = 0, volume = 0.25) {
    const ac = audioContext();
    const t = when || ac.currentTime;
    if (buffers.has(Math.round(midi))) return strike(midi, durSec, t, volume);
    // Not loaded yet: fetch it (a few milliseconds from cache) and strike as soon as it's ready.
    loadKey(midi).then(() => strike(midi, durSec, Math.max(t, ac.currentTime + 0.01), volume));
  }

  /*
    Play [{midi, start, dur}] (beats). Loads the keys it needs first. Returns a stop() function.
    `at` (optional) = the audio-clock time of beat 0, so backing parts can start exactly on a
    click; otherwise playback starts 0.1 s from now.
  */
  function playNotes(notes, bpm, onNote, at) {
    const ac = audioContext(), spb = 60 / bpm, timers = [];
    let cancelled = false;
    loadKeys(notes.map((n) => n.midi)).then(() => {
      if (cancelled) return;
      const t0 = at && at > ac.currentTime + 0.005 ? at : ac.currentTime + 0.1;
      const lead = t0 - ac.currentTime;
      notes.forEach((n, i) => {
        strike(n.midi, Math.max(0.08, n.dur * spb * 0.95), t0 + n.start * spb, 0.25);
        if (onNote) timers.push(setTimeout(() => onNote(i, n), (lead + n.start * spb) * 1000));
      });
      const end = notes.reduce((m, n) => Math.max(m, n.start + n.dur), 0);
      if (onNote) timers.push(setTimeout(() => onNote(-1, null), (lead + end * spb) * 1000));
    });
    return () => {
      cancelled = true;
      timers.forEach(clearTimeout);
      const now = audioContext().currentTime;
      active.forEach((v) => v.stop(now));
      active.clear();
    };
  }

  async function postJSON(url, data) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": window.VOX_CSRF },
      body: JSON.stringify(data || {}),
    });
    let body = {};
    try { body = await response.json(); } catch (e) { /* not JSON */ }
    if (!response.ok) throw new Error(body.error || `Request failed (${response.status})`);
    return body;
  }

  function readJSON(id) {
    const el = document.getElementById(id);
    return el ? JSON.parse(el.textContent) : null;
  }

  /*
    Live feedback numbers shared by the tuner and warmups (the server recomputes the saved ones).
    Times are on the audio clock (frame.ta and the metronome's scheduled beat times), minus the
    calibrated latency, so the rhythm bar is not fooled by speaker or Bluetooth delay.
  */
  class LiveStats {
    constructor() { this.cents = []; this.onsets = []; this.beatTimes = []; this.held = []; this.lastVoiced = false; }
    addFrame(fr, targetMidi) {
      if (!fr.f) { this.lastVoiced = false; this.held = []; return; }
      const m = freqToMidi(fr.f);
      const ref = targetMidi != null ? targetMidi : Math.round(m);
      this.cents.push((m - ref) * 100);
      if (this.cents.length > 180) this.cents.shift();
      // The current held note, for tone: restart when the pitch moves to another note.
      const mc = m * 100;
      if (this.held.length) {
        const recent = this.held.slice(-8).map((h) => h.c).sort((a, b) => a - b);
        if (Math.abs(mc - recent[Math.floor(recent.length / 2)]) > 80) this.held = [];
      }
      this.held.push({ c: mc, t: fr.ta != null ? fr.ta : fr.t });
      if (this.held.length > 150) this.held.shift();
      const t = (fr.ta != null ? fr.ta : performance.now() / 1000) - latency.ms() / 1000;
      if (!this.lastVoiced) this.onsets.push(t);
      if (this.onsets.length > 32) this.onsets.shift();
      this.lastVoiced = true;
    }
    addBeat(when) {
      this.beatTimes.push(when != null ? when : audioContext().currentTime);
      if (this.beatTimes.length > 64) this.beatTimes.shift();
    }
    pitch() {
      if (this.cents.length < 8) return null;
      return Math.round(100 * this.cents.filter((c) => Math.abs(c) <= 25).length / this.cents.length);
    }
    toneDetail() {
      const h = this.held.slice(-90);                       // up to ~1.5 s of the held note
      if (h.length < 6) return null;
      const dt = (h[h.length - 1].t - h[0].t) / (h.length - 1);
      return dt > 0 ? analyzeTone(h.map((x) => x.c), dt) : null;
    }
    tone() { const d = this.toneDetail(); return d ? Math.round(d.steadiness) : null; }
    /* Timing of recent note starts against the nearest eighth note of the click. */
    rhythmDetail(bpm) {
      if (this.beatTimes.length < 2 || !this.onsets.length) return null;
      const grid = 60 / bpm / 2, b0 = this.beatTimes[0];
      const offs = this.onsets.slice(-12).filter((t) => t >= b0 - grid).map((t) => {
        const k = Math.round((t - b0) / grid);
        return (t - (b0 + k * grid)) * 1000;                // ms, + = late
      });
      if (!offs.length) return null;
      const avg = mean(offs);
      return { ms: Math.round(avg), spread: Math.round(sd(offs)),
               score: Math.round(100 * mean(offs.map((o) => Math.max(0, 1 - Math.max(0, Math.abs(o) - 50) / 150)))) };
    }
    rhythm(bpm) { const d = this.rhythmDetail(bpm); return d ? d.score : null; }
  }

  /* Plain-English labels shared by every screen, so feedback always reads the same way. */
  function toneLabel(d) {
    const s = Math.round(d.steadiness);
    const word = s >= 80 ? "Steady" : s >= 60 ? "Mostly steady" : "Wobbly";
    return d.vibrato
      ? `${word} · vibrato ${d.vibrato.rate.toFixed(1)} Hz, ±${Math.round(d.vibrato.extent)}¢`
      : `${word} (${s}%)`;
  }
  function timingLabel(ms) {
    if (ms == null) return "";
    if (Math.abs(ms) <= 25) return "On the beat";
    return `${Math.abs(ms)} ms ${ms > 0 ? "late" : "early"}`;
  }

  function setBar(name, value, label) {
    const bar = document.getElementById("bar-" + name), txt = document.getElementById("txt-" + name);
    if (bar) bar.style.width = (value == null ? 0 : value) + "%";
    if (txt && value != null) txt.textContent = label || value + "%";
  }

  /* Ask the AI coach about a saved session and render the answer into `el`. */
  async function coach(url, el, button) {
    if (button) { button.disabled = true; button.textContent = "Thinking…"; }
    try {
      const r = await postJSON(url);
      el.innerHTML = "";
      const p = document.createElement("p");
      p.className = "fw-semibold mb-2";
      p.textContent = r.summary;
      const ul = document.createElement("ul");
      r.tips.forEach((t) => { const li = document.createElement("li"); li.textContent = t; ul.appendChild(li); });
      const src = document.createElement("div");
      src.className = "small vx-sub";
      src.textContent = r.source === "groq" ? `Written by AI (${r.model}).` : "Built-in tips (no AI model was available).";
      el.append(p, ul, src);
      if (button) button.classList.add("d-none");
    } catch (e) {
      el.textContent = e.message;
      if (button) { button.disabled = false; button.textContent = "Try again"; }
    }
  }

  window.Vox = {
    NOTE_NAMES, CLARITY_MIN, audioContext, freqToMidi, midiToFreq, midiToName, detectPitch,
    Capture, PitchDetector, Metronome, Drone, click, latency, analyzeTone, fft,
    playNote, playNotes, postJSON, readJSON,
    piano: { load: loadKeys, loaded: (m) => !!buffers.get(m) },
    LiveStats, setBar, coach, toneLabel, timingLabel,
  };
})();
