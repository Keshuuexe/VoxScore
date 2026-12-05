/*
  Timing calibration maths (no page, no DOM), used by static/js/calibrate.js and its tests.

  The signal: a 30 ms exponential sweep ("blip") from 900 Hz to 6 kHz. A sweep is used instead of
  a click because it has a precise, unmistakable shape: cross-correlating the recording with the
  sweep (a "matched filter") gives a sharp peak exactly where it arrived, even when it is quiet,
  turned down by the laptop's own audio processing, or mixed with talking, singing or clapping,
  none of which have that shape. This is how audio-latency testers measure round-trip delay.

  measure(blocks, times, sr, mode) -> {ok, ms, spread, found, total, reason, perClick}
    blocks  [{t, data}] recorded microphone audio, t = audio-clock time of data[0]
    times   audio-clock times the blips were scheduled at
    mode    "speakers": find the blip itself (the loop speaker -> mic)
            "clap":     find the user's clap/"ta" near each blip, ignoring the blip's own echo
*/
(function () {
  "use strict";
  const Vox = window.Vox;
  if (!Vox) return;

  const SWEEP = { dur: 0.03, f0: 900, f1: 6000 };
  const MAX_DELAY = 0.5;           // s: Bluetooth can reach ~300 ms; nothing sane is longer
  const PRE = 0.02;                // s before each blip included in its search window

  function makeSweep(sr) {
    const n = Math.round(sr * SWEEP.dur), k = Math.log(SWEEP.f1 / SWEEP.f0), x = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const t = i / sr;
      const phase = 2 * Math.PI * SWEEP.f0 * SWEEP.dur / k * (Math.exp((t / SWEEP.dur) * k) - 1);
      x[i] = (0.5 - 0.5 * Math.cos(2 * Math.PI * i / (n - 1))) * Math.sin(phase);   // Hann window
    }
    return x;
  }

  /* Samples between audio-clock times [from, to) from the recorded blocks (zeros where missing). */
  function slice(blocks, sr, from, to) {
    const n = Math.max(0, Math.round((to - from) * sr)), out = new Float32Array(n);
    for (const b of blocks) {
      const bEnd = b.t + b.data.length / sr;
      if (bEnd <= from || b.t >= to) continue;
      const off = Math.round((b.t - from) * sr);
      for (let i = 0; i < b.data.length; i++) { const j = off + i; if (j >= 0 && j < n) out[j] = b.data[i]; }
    }
    return out;
  }

  /* |cross-correlation| of x with template h at lags 0..x.length-h.length, via FFT. */
  function xcorr(x, h) {
    let N = 1;
    while (N < x.length + h.length) N <<= 1;
    const xr = new Float64Array(N), xi = new Float64Array(N), hr = new Float64Array(N), hi = new Float64Array(N);
    xr.set(x); hr.set(h);
    Vox.fft(xr, xi); Vox.fft(hr, hi);
    for (let k = 0; k < N; k++) {                     // X * conj(H), then conjugate for the inverse
      const r = xr[k] * hr[k] + xi[k] * hi[k], im = xi[k] * hr[k] - xr[k] * hi[k];
      xr[k] = r; xi[k] = -im;
    }
    Vox.fft(xr, xi);
    const L = x.length - h.length + 1, out = new Float64Array(Math.max(0, L));
    for (let i = 0; i < L; i++) out[i] = Math.abs(xr[i] / N);
    return out;
  }

  const median = (xs) => { const s = Array.from(xs).sort((a, b) => a - b); return s.length ? s[Math.floor(s.length / 2)] : 0; };

  /* 2nd-order high-pass (RBJ biquad): removes most of a voice's energy below the blip's band. */
  function highpass(x, sr, fc = 800) {
    const w = 2 * Math.PI * fc / sr, q = Math.SQRT1_2, al = Math.sin(w) / (2 * q), cw = Math.cos(w);
    const a0 = 1 + al, b0 = (1 + cw) / 2 / a0, b1 = -(1 + cw) / a0, b2 = b0, a1 = -2 * cw / a0, a2 = (1 - al) / a0;
    const y = new Float32Array(x.length);
    let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    for (let i = 0; i < x.length; i++) {
      const v = b0 * x[i] + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2;
      x2 = x1; x1 = x[i]; y2 = y1; y1 = v; y[i] = v;
    }
    return y;
  }

  /*
    Normalised cross-correlation (-1..1, here its size 0..1) of x with the sweep at every lag:
    how closely the sound at that moment has the sweep's SHAPE, whatever its loudness. A real
    blip scores ~1 (about 0.5 when it is barely above the noise); claps, words and singing ~0.1.
  */
  function ncc(x, h) {
    const raw = xcorr(x, h), M = h.length;
    let Eh = 0;
    for (let i = 0; i < M; i++) Eh += h[i] * h[i];
    let Ex = 0;
    for (let i = 0; i < M && i < x.length; i++) Ex += x[i] * x[i];
    const out = new Float64Array(raw.length);
    for (let i = 0; i < raw.length; i++) {
      out[i] = Ex > 1e-12 ? raw[i] / Math.sqrt(Ex * Eh) : 0;
      Ex += (x[i + M] || 0) ** 2 - x[i] * x[i];
    }
    return { ncc: out, raw, Eh };
  }

  /* The sweep's delay in each beat's window, using the shape score. */
  function findSweeps(blocks, times, sr) {
    const h = makeSweep(sr), per = [];
    let avg = null;
    times.forEach((ct) => {
      const seg = slice(blocks, sr, ct - PRE, ct + MAX_DELAY + SWEEP.dur);
      const r = ncc(highpass(seg, sr), h);
      per.push({ seg, ...r });
      if (!avg) avg = new Float64Array(r.ncc.length);
      for (let i = 0; i < r.ncc.length && i < avg.length; i++) avg[i] += r.ncc[i] / times.length;
    });
    // The earliest strong peak of the average (the direct sound, not a reflection).
    let max = 0, at = -1;
    avg.forEach((v, i) => { if (v > max) { max = v; at = i; } });
    for (let i = Math.max(1, at - Math.round(0.015 * sr)); i < at; i++) {
      if (avg[i] >= 0.6 * max && avg[i] >= avg[i - 1] && avg[i] >= avg[i + 1]) { at = i; break; }
    }
    return { per, h, at, score: max, floor: median(avg) };
  }

  /* Onsets for clap mode: energy of the sample-to-sample difference (it favours sharp attacks). */
  function clapOnset(seg, segStart, sr) {
    const hop = Math.max(1, Math.round(sr * 0.001)), e = [];
    for (let k = 1; k * hop < seg.length; k++) {
      let s = 0;
      for (let i = (k - 1) * hop + 1; i < k * hop; i++) { const d = seg[i] - seg[i - 1]; s += d * d; }
      e.push(Math.sqrt(s / hop));
    }
    const floor = median(e) || 1e-6;
    let best = -1, bestJump = 0;
    for (let k = 12; k < e.length; k++) {
      let base = 0;
      for (let j = k - 12; j < k - 3; j++) base += e[j];
      const jump = e[k] - base / 9;
      if (jump > bestJump) { bestJump = jump; best = k; }
    }
    if (best < 0 || e[best] < 4 * floor) return null;
    let base = 0;
    for (let j = best - 12; j < best - 3; j++) base += e[j];
    base /= 9;
    let k = best;
    while (k > best - 8 && e[k - 1] > base + 0.4 * (e[best] - base)) k--;
    return segStart + k * hop / sr;
  }

  function measure(blocks, times, sr, mode) {
    const total = mode === "clap" ? times.length - 2 : times.length;
    const sw = findSweeps(blocks, times, sr);
    // Heard the blips? Their average shape score must stand clearly above chance.
    const heard = sw.at >= 0 && sw.score >= 0.12 && sw.score >= 4 * sw.floor;
    const loop = heard ? sw.at / sr - PRE : null;                    // seconds, speaker -> mic
    const perClick = [];
    if (mode === "speakers") {
      if (loop == null) return { ok: false, found: 0, total, perClick, reason: "not-heard", score: sw.score };
      sw.per.forEach((p) => {
        // This beat's own best match within 8 ms of the answer; it must look like the sweep too.
        const lo = Math.max(0, sw.at - Math.round(0.008 * sr)), hi = Math.min(p.ncc.length - 1, sw.at + Math.round(0.008 * sr));
        let at = -1, max = 0;
        for (let i = lo; i <= hi; i++) if (p.ncc[i] > max) { max = p.ncc[i]; at = i; }
        perClick.push(at >= 0 && max >= 0.1 && max >= 0.4 * sw.score ? (at / sr - PRE) * 1000 : null);
      });
    } else {
      sw.per.forEach((p, k) => {
        if (k < 2) { perClick.push(null); return; }                  // the first two are the count-in
        // Search from 0.25 s before the beat (people clap a little early) to 0.35 s after.
        const ct = times[k], segStart = ct - 0.25, seg = slice(blocks, sr, segStart, ct + 0.4);
        if (loop != null) {
          // Echo cancelling: remove this beat's own blip (best-fit level, exact delay) so only
          // the clap is left, even when the clap lands right on top of it.
          let at = sw.at, best = -1;
          for (let i = Math.max(0, sw.at - 48); i <= Math.min(p.ncc.length - 1, sw.at + 48); i++) {
            if (p.ncc[i] > best) { best = p.ncc[i]; at = i; }
          }
          const hp = highpass(p.seg, sr);
          let dot = 0;
          for (let i = 0; i < sw.h.length; i++) dot += hp[at + i] * sw.h[i];
          const g = dot / p.Eh, idx = Math.round((ct - PRE + at / sr - segStart) * sr);
          for (let i = 0; i < sw.h.length; i++) if (idx + i >= 0 && idx + i < seg.length) seg[idx + i] -= g * sw.h[i];
        }
        const on = clapOnset(seg, segStart, sr);
        perClick.push(on == null ? null : (on - ct) * 1000);
      });
    }
    const found = perClick.filter((d) => d != null);
    const need = mode === "clap" ? 6 : 7;
    if (found.length < need) {
      return { ok: false, found: found.length, total, perClick, reason: mode === "clap" ? "few-claps" : "few-blips",
               loopMs: loop != null ? loop * 1000 : null, score: sw.score };
    }
    const med = median(found);
    const spread = 1.4826 * median(found.map((d) => Math.abs(d - med)));
    const limit = mode === "speakers" ? 5 : 30;
    if (spread > limit) return { ok: false, found: found.length, total, perClick, spread, reason: "disagree" };
    return { ok: true, ms: Math.max(0, med), spread, found: found.length, total, perClick,
             loopMs: loop != null ? loop * 1000 : null, score: sw.score };
  }

  Vox.calib = { SWEEP, MAX_DELAY, makeSweep, measure, slice, xcorr, ncc, highpass };
})();
