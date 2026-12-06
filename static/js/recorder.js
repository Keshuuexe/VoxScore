/*
  Screen 6: record a take, DAW style.

    REC        records; press again to PAUSE. Press REC once more to carry on: you get a one-bar
               count-in and the take continues on the beat where you paused, so you can breathe,
               reset or think between phrases and none of it lands in the take.
    Play       listen back to the take before it becomes sheet music, with the click and (when
               adding a part) the other parts, like a DAW's transport. Space plays / pauses,
               R records / pauses, Return goes back to the start, a click on the timeline moves
               the playhead.
    Transcribe sends the pitch frames (never the audio) to studio-transcribe, which builds the
               notes on the server (voxscore/music.py) and opens the score.

  Song time: every time here is in seconds from beat 1 of bar 1, after this device's calibrated
  audio delay (Vox.latency) is taken off. Pitch frames, the recorded audio and the click are all
  placed on it, so playback is in time and the transcription sees one continuous take. Each
  stretch between REC and pause is a region; the audio stays in this browser tab.
*/
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const existing = Vox.readJSON("score-data");      // null for a brand-new score
  const abcParts = Vox.readJSON("abc-parts") || [];
  const canvas = $("trace"), g = canvas.getContext("2d");
  const RULER = 22;                                  // px: the bar ruler above the track

  // Backing parts must start exactly on the click, so load their piano keys now, not on Record.
  if (existing) Vox.piano.load(existing.parts.flat().map((n) => n.midi));
  if (abcParts.length && window.ABCJS) {
    const box = $("existing");
    abcParts.forEach((abc) => {
      const div = document.createElement("div");
      box.appendChild(div);
      ABCJS.renderAbc(div, abc, { responsive: "resize", staffwidth: 900 });
    });
  }

  function settings() {
    if (existing) return { bpm: existing.bpm, beatsPerBar: existing.beatsPerBar, beatUnit: existing.beatUnit };
    const [b, u] = $("meter").value.split("/").map(Number);
    return { bpm: Math.max(40, Math.min(200, parseInt($("bpm").value, 10) || 96)), beatsPerBar: b, beatUnit: u };
  }

  // ------------------------------------------------------------------ the take
  let state = "idle";          // idle | countin | recording | paused
  let frames = [];             // pitch frames {t, f, a} in song time
  let regions = [];            // recorded audio: {start, sr, pcm, peaksT, peaksV, buffer}
  let seg = null;              // the stretch being recorded now
  let recordHead = 0;          // where the next REC carries on (song seconds, on a beat)
  let detector = null, metro = null, stopBacking = null;
  let latencySec = 0, recordedSec = 0, unsaved = false, lo = 55, hi = 72;
  const audioOK = () => !!(window.AudioWorkletNode && Vox.audioContext().audioWorklet);

  const spb = () => 60 / settings().bpm;
  const takeEnd = () => Math.max(recordHead, ...regions.map((r) => r.start + r.pcm.length / r.sr), 0);
  const nowSong = () => seg ? Vox.audioContext().currentTime - latencySec - seg.D + seg.P : 0;

  function lockSetup(on) {
    ["bpm", "meter", "count-in"].forEach((id) => {
      const el = $(id); if (!el) return;
      el.disabled = on;
      el.title = on ? "Fixed for this take. Discard it to change." : "";
    });
  }

  async function record() {
    if (state === "countin" || state === "recording") return pause();
    stopPlay();
    const s = settings(), beat = 60 / s.bpm;
    const first = state === "idle";
    const countIn = first ? ($("count-in").checked ? s.beatsPerBar : 0) : s.beatsPerBar;
    latencySec = Vox.latency.ms() / 1000;
    const P = recordHead;
    seg = { P, D: Infinity, countIn, chunks: [], peaksT: [], peaksV: [], start: null, sr: 0 };
    setState("countin");
    try {
      detector = new Vox.PitchDetector(onFrame);
      await detector.start();
    } catch (err) {
      detector = null; seg = null;
      setState(frames.length ? "paused" : "idle");
      $("status").textContent = "Microphone not available: " + err.message;
      return;
    }
    if (!seg) { detector.stop(); detector = null; return; }   // cancelled while the mic was opening
    seg.sr = detector.capture.sampleRate;
    if (detector.capture.mode === "worklet") detector.capture.onRaw = onRaw;
    // The click starts so that its count-in bar ends exactly on beat P, with beat 1 accented.
    const pBeats = Math.round(P / beat), bpb = s.beatsPerBar;
    metro = new Vox.Metronome(s.bpm, bpb, onBeat);
    metro.start((((pBeats - countIn) % bpb) + bpb) % bpb);
    seg.D = metro.startTime + countIn * beat;           // audio-clock time of song time P
    if (existing && $("play-parts") && $("play-parts").checked) {
      const notes = existing.parts.flat().filter((n) => n.start >= pBeats - 1e-3)
        .map((n) => Object.assign({}, n, { start: n.start - pBeats }));
      stopBacking = Vox.playNotes(notes, s.bpm, null, seg.D);
    }
    if (!countIn) setState("recording");
    unsaved = true;
    lockSetup(true);
    loop();
  }

  function onBeat(beatNo, when) {
    if (!seg) return;
    const s = settings(), beat = 60 / s.bpm;
    if (when < seg.D - 0.01) {
      $("status").textContent = `Count-in… ${Math.round((seg.D - when) / beat)}`;
      return;
    }
    if (state === "countin") setState("recording");
    const b = Math.round((when - seg.D) / beat + seg.P / beat);
    $("status").textContent = `Recording · bar ${Math.floor(b / s.beatsPerBar) + 1}, beat ${(b % s.beatsPerBar) + 1}`;
  }

  function onFrame(fr) {
    if (!seg || !Number.isFinite(seg.D)) return;
    const t = fr.ta - latencySec - seg.D + seg.P;
    if (t < seg.P - 0.02) return;                       // the count-in: not part of the take
    frames.push({ t: Math.round(t * 1000) / 1000, f: fr.f, a: fr.a });
    if (fr.f) {                                          // the view only ever widens, so it doesn't jump
      const m = Vox.freqToMidi(fr.f);
      if (m - 2 < lo) lo = Math.floor(m - 2);
      if (m + 2 > hi) hi = Math.ceil(m + 2);
    }
  }

  // Raw microphone samples, kept in this tab for playback. Anything before beat P is count-in.
  function onRaw(data, startSec) {
    if (!seg || !Number.isFinite(seg.D)) return;
    const t0 = startSec - latencySec - seg.D + seg.P;
    let from = 0;
    if (t0 < seg.P) from = Math.ceil((seg.P - t0) * seg.sr);
    if (from >= data.length) return;
    const chunk = from ? data.slice(from) : data;
    if (seg.start === null) seg.start = t0 + from / seg.sr;
    let peak = 0;
    for (let i = 0; i < chunk.length; i++) { const v = Math.abs(chunk[i]); if (v > peak) peak = v; }
    seg.peaksT.push(t0 + from / seg.sr); seg.peaksV.push(peak);
    seg.chunks.push(chunk);
  }

  function pause() {
    if (!seg) return;
    const s = settings(), beat = 60 / s.bpm;
    const wasRecording = state === "recording";
    const end = wasRecording ? Math.max(nowSong(), frames.length ? frames[frames.length - 1].t : 0) : seg.P;
    if (detector) detector.stop();
    if (metro) metro.stop();
    if (stopBacking) stopBacking();
    detector = null; metro = null; stopBacking = null;
    // Carry on from the next beat. A pause pressed just after a beat goes back to that beat, and
    // anything recorded after it is trimmed, so the take never has a gap or an overlap.
    const head = Math.max(seg.P, Math.ceil(end / beat - 0.15) * beat);
    frames = frames.filter((f) => f.t < head);
    if (seg.chunks.length) {
      const total = seg.chunks.reduce((n, c) => n + c.length, 0);
      const keep = Math.max(0, Math.min(total, Math.round((head - seg.start) * seg.sr)));
      if (keep > 0) {
        const pcm = new Float32Array(keep);
        let off = 0;
        for (const c of seg.chunks) { if (off >= keep) break; pcm.set(c.subarray(0, keep - off), off); off += c.length; }
        const n = seg.peaksT.findIndex((t) => t >= head);
        const cut = n < 0 ? seg.peaksT.length : n;
        regions.push({ start: seg.start, sr: seg.sr, pcm, peaksT: seg.peaksT.slice(0, cut), peaksV: seg.peaksV.slice(0, cut), buffer: null });
      }
    }
    recordedSec += Math.max(0, head - seg.P);
    recordHead = head;
    pb.head = seg.P;                                    // ready to hear what you just sang
    seg = null;
    const any = frames.some((f) => f.f) || regions.length;
    if (!any) { unsaved = false; lockSetup(false); }
    setState(any ? "paused" : "idle");
    draw();
  }

  function discardAll() {
    if (seg) pause();
    stopPlay();
    frames = []; regions = []; recordHead = 0; recordedSec = 0; pb.head = 0; lo = 55; hi = 72;
    unsaved = false;
    lockSetup(false);
    setState("idle");
    $("status").textContent = "Take discarded. Ready";
    draw();
  }

  async function transcribe() {
    if (state === "countin" || state === "recording") pause();
    stopPlay();
    if (!frames.some((f) => f.f)) { $("status").textContent = "Nothing sung yet: press REC first."; return; }
    const s = settings();
    $("status").textContent = "Transcribing…";
    $("transcribe").disabled = true;
    const body = {
      frames: frames.slice().sort((a, b) => a.t - b.t), bpm: s.bpm, beats_per_bar: s.beatsPerBar,
      beat_unit: s.beatUnit, count_in_beats: 0,          // frames are already in song time
      seconds: Math.round(recordedSec), breath_beats: parseFloat($("breaths").value),
      latency_ms: Math.round(latencySec * 1000),
    };
    if (existing) { body.score = existing.id; body.part_name = $("part-name").value; }
    else { body.title = $("title").value; body.key = $("key").value; }
    try {
      const r = await Vox.postJSON(window.VOX_URLS.transcribe, body);
      try { sessionStorage.setItem("vx-take-report", JSON.stringify(r.report)); } catch (e) { /* private mode */ }
      unsaved = false;
      $("status").textContent = `Found ${r.notes} notes in ${r.key || "an unknown key"}. Opening the editor…`;
      window.location = r.url;
    } catch (err) {
      $("status").textContent = err.message;
      $("transcribe").disabled = false;
    }
  }

  // ------------------------------------------------------------------ playback (the transport)
  const pb = { playing: false, head: 0, t0: 0, from: 0, sources: [], timer: null, stopParts: null };

  function bufferFor(r, ac) {
    if (!r.buffer) {
      r.buffer = ac.createBuffer(1, r.pcm.length, r.sr);
      r.buffer.copyToChannel(r.pcm, 0);
    }
    return r.buffer;
  }
  // Like a DAW's "normalise": quiet laptop mics are brought up to a comfortable level.
  function playbackGain() {
    let peak = 0;
    regions.forEach((r) => r.peaksV.forEach((v) => { if (v > peak) peak = v; }));
    return peak > 0 ? Math.min(6, 0.8 / peak) : 1;
  }

  function play() {
    if (pb.playing) return stopPlay();
    if (state === "countin" || state === "recording" || !regions.length) return;
    const ac = Vox.audioContext();
    if (ac.state === "suspended") ac.resume();
    const s = settings(), beat = 60 / s.bpm, end = takeEnd();
    if (pb.head >= end - 0.05) pb.head = 0;
    const from = pb.head, t0 = ac.currentTime + 0.08;
    Object.assign(pb, { playing: true, t0, from, sources: [] });
    const out = ac.createGain();
    out.gain.value = playbackGain();
    out.connect(ac.destination);
    pb.out = out;
    regions.forEach((r) => {
      const rEnd = r.start + r.pcm.length / r.sr;
      if (rEnd <= from) return;
      const src = ac.createBufferSource();
      src.buffer = bufferFor(r, ac);
      src.connect(out);
      src.start(t0 + Math.max(0, r.start - from), Math.max(0, from - r.start));
      pb.sources.push(src);
    });
    // The click, scheduled a little ahead so pausing stops it at once.
    if ($("pb-click").getAttribute("aria-pressed") === "true") {
      let b = Math.ceil(from / beat - 1e-6);
      pb.timer = setInterval(() => {
        while (b * beat <= end && t0 + (b * beat - from) < ac.currentTime + 0.12) {
          Vox.click(t0 + (b * beat - from), b % s.beatsPerBar === 0, 0.7);
          b++;
        }
      }, 25);
    }
    if (existing && $("pb-parts") && $("pb-parts").getAttribute("aria-pressed") === "true") {
      const fb = from / beat;
      const notes = existing.parts.flat().filter((n) => n.start >= fb - 1e-3)
        .map((n) => Object.assign({}, n, { start: n.start - fb }));
      pb.stopParts = Vox.playNotes(notes, s.bpm, null, t0);
    }
    showTransport();
    loop();
  }

  function stopPlay() {
    if (!pb.playing) return;
    pb.head = Math.min(takeEnd(), pb.from + Math.max(0, Vox.audioContext().currentTime - pb.t0));
    pb.playing = false;
    pb.sources.forEach((src) => { try { src.stop(); } catch (e) { /* already ended */ } });
    pb.sources = [];
    clearInterval(pb.timer); pb.timer = null;
    if (pb.stopParts) { pb.stopParts(); pb.stopParts = null; }
    if (pb.out) { try { pb.out.disconnect(); } catch (e) { /* gone */ } }
    showTransport();
    draw();
  }

  function playheadNow() {
    if (pb.playing) {
      const h = pb.from + Math.max(0, Vox.audioContext().currentTime - pb.t0);
      if (h >= takeEnd()) { pb.head = takeEnd(); stopPlay(); return pb.head; }
      return h;
    }
    return pb.head;
  }

  function fmtPos(t) {
    const s = settings(), beat = 60 / s.bpm, b = Math.max(0, t / beat);
    const bar = Math.floor(b / s.beatsPerBar) + 1, bt = Math.floor(b % s.beatsPerBar) + 1;
    const tick = Math.floor((b % 1) * 4) + 1;
    const sec = Math.max(0, t), m = Math.floor(sec / 60), ss = (sec % 60).toFixed(1).padStart(4, "0");
    return `${bar}.${bt}.${tick} · ${m}:${ss}`;
  }

  // ------------------------------------------------------------------ the arrange view
  function size() {
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    }
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    return [w, h];
  }

  function draw() {
    const [W, H] = size(), c = Vox.themeColors(), s = settings(), beat = 60 / s.bpm, bar = beat * s.beatsPerBar;
    const live = state === "countin" || state === "recording";
    const head = live ? (state === "recording" ? nowSong() : recordHead) : playheadNow();
    const span = Math.max(4 * bar, Math.ceil((Math.max(takeEnd(), head) + bar * 0.75) / bar) * bar);
    const x = (t) => (t / span) * W, laneTop = RULER, laneH = H - RULER;
    const y = (m) => laneTop + 6 + (1 - (m - lo) / (hi - lo)) * (laneH - 12);
    g.clearRect(0, 0, W, H);

    // Ruler: bar numbers and beat ticks.
    g.font = "600 11px Inter, system-ui, sans-serif"; g.textBaseline = "middle";
    for (let k = 0; k * beat <= span + 1e-6; k++) {
      const xx = Math.round(x(k * beat)) + 0.5, isBar = k % s.beatsPerBar === 0;
      g.fillStyle = isBar ? c.bar : c.beat;
      g.fillRect(xx, isBar ? 0 : RULER - 6, 1, isBar ? H : 6);
      if (!isBar) g.fillRect(xx, laneTop, 1, laneH);
      if (isBar) { g.fillStyle = c.ruler; g.fillText(String(k / s.beatsPerBar + 1), xx + 4, RULER / 2); }
    }
    g.fillStyle = c.bar; g.fillRect(0, RULER - 0.5, W, 1);

    // Regions, each with its waveform, like audio regions on a track.
    const allRegions = regions.slice();
    if (seg && seg.start !== null) {
      const len = seg.chunks.reduce((n, ch) => n + ch.length, 0);
      allRegions.push({ start: seg.start, sr: seg.sr, pcm: { length: len }, peaksT: seg.peaksT, peaksV: seg.peaksV, live: true });
    }
    const gain = Math.min(6, playbackGain());
    allRegions.forEach((r, i) => {
      const x0 = x(r.start), x1 = x(r.start + r.pcm.length / r.sr), top = laneTop + 4, h = laneH - 8;
      g.fillStyle = c.regionFill; g.strokeStyle = c.regionEdge; g.lineWidth = 1;
      roundRect(x0, top, Math.max(2, x1 - x0), h, 6); g.fill(); g.stroke();
      g.save(); roundRect(x0, top, Math.max(2, x1 - x0), 14, 6); g.clip();
      g.fillStyle = c.regionHead; g.fillRect(x0, top, x1 - x0, 14);
      g.fillStyle = c.regionText; g.font = "700 9.5px Inter, system-ui, sans-serif";
      g.fillText(r.live ? "Recording…" : `Take ${i + 1}`, x0 + 5, top + 7.5);
      g.restore();
      // The waveform as one filled shape (top edge out, mirrored edge back), one point per pixel.
      const mid = top + 14 + (h - 14) / 2, amp = (h - 22) / 2 * 0.8;
      const pts = [];
      for (let k = 0; k < r.peaksT.length; k++) {
        const px = x(r.peaksT[k]), a = Math.max(0.6, Math.min(1, r.peaksV[k] * gain) * amp);
        if (pts.length && px - pts[pts.length - 1][0] < 1) { pts[pts.length - 1][1] = Math.max(pts[pts.length - 1][1], a); continue; }
        pts.push([px, a]);
      }
      if (pts.length) {
        g.fillStyle = c.wave;
        g.beginPath(); g.moveTo(pts[0][0], mid);
        pts.forEach(([px, a]) => g.lineTo(px, mid - a));
        for (let k = pts.length - 1; k >= 0; k--) g.lineTo(pts[k][0], mid + pts[k][1]);
        g.closePath(); g.fill();
      }
    });

    // Your pitch on top, glowing; the newest point pulses while recording.
    const segs = []; let cur = null, lastT = -1;
    frames.forEach((f) => {
      if (!f.f || f.t - lastT > 0.08) cur = null;
      if (f.f) {
        if (!cur) { cur = []; segs.push(cur); }
        cur.push([x(f.t), y(Vox.freqToMidi(f.f))]);
      }
      lastT = f.t;
    });
    Vox.glowTrace(g, segs, { width: 2.6, live: state === "recording" && !!cur });

    // The playhead.
    const hx = Math.round(x(head)) + 0.5;
    g.save();
    g.shadowColor = c.glow; g.shadowBlur = c.dark ? 10 : 4;
    g.fillStyle = c.playhead;
    if (state !== "countin" || Math.floor(performance.now() / 300) % 2) {
      g.fillRect(hx - 1, 0, 2, H);
      g.beginPath(); g.moveTo(hx - 6, 0); g.lineTo(hx + 6, 0); g.lineTo(hx, 8); g.closePath(); g.fill();
    }
    g.restore();
    if (!live) $("pb-lcd").textContent = fmtPos(head);
    else $("pb-lcd").textContent = fmtPos(Math.max(head, 0));
  }
  function roundRect(x0, y0, w, h, r) {
    g.beginPath();
    g.moveTo(x0 + r, y0); g.arcTo(x0 + w, y0, x0 + w, y0 + h, r); g.arcTo(x0 + w, y0 + h, x0, y0 + h, r);
    g.arcTo(x0, y0 + h, x0, y0, r); g.arcTo(x0, y0, x0 + w, y0, r); g.closePath();
  }

  let raf = 0;
  function loop() {
    if (raf) return;
    const tick = () => {
      draw();
      raf = (state === "countin" || state === "recording" || pb.playing) ? requestAnimationFrame(tick) : 0;
    };
    raf = requestAnimationFrame(tick);
  }

  // Click or drag on the timeline to move the playhead (not while recording).
  function seekTo(ev) {
    if (state === "countin" || state === "recording" || !regions.length) return;
    const r = canvas.getBoundingClientRect(), s = settings(), bar = 60 / s.bpm * s.beatsPerBar;
    const span = Math.max(4 * bar, Math.ceil((takeEnd() + bar * 0.75) / bar) * bar);
    const t = Math.max(0, Math.min(takeEnd(), ((ev.clientX - r.left) / r.width) * span));
    const wasPlaying = pb.playing;
    if (wasPlaying) stopPlay();
    pb.head = t;
    if (wasPlaying) play(); else draw();
  }
  let dragging = false;
  canvas.addEventListener("pointerdown", (e) => { dragging = true; canvas.setPointerCapture(e.pointerId); seekTo(e); });
  canvas.addEventListener("pointermove", (e) => { if (dragging && !pb.playing) seekTo(e); });
  canvas.addEventListener("pointerup", () => { dragging = false; });

  // ------------------------------------------------------------------ buttons and keys
  function setState(next) {
    state = next;
    const rec = $("record"), live = next === "countin" || next === "recording";
    rec.setAttribute("aria-pressed", live ? "true" : "false");
    rec.setAttribute("aria-label", live ? "Pause recording" : next === "paused" ? "Record: carry on the take" : "Record");
    rec.title = live ? "Pause (R)" : next === "paused" ? "Carry on recording, after a one-bar count-in (R)" : "Record (R)";
    canvas.classList.toggle("is-live", live);
    $("transcribe").disabled = live ? false : !frames.some((f) => f.f);
    $("discard").disabled = next === "idle";
    if (next === "paused") {
      const s = settings(), b = Math.round(recordHead / (60 / s.bpm));
      $("status").textContent = `Paused at bar ${Math.floor(b / s.beatsPerBar) + 1}, beat ${(b % s.beatsPerBar) + 1}. ` +
        "REC carries on after a one-bar count-in. ▶ plays it back. Transcribe when you're happy.";
    } else if (next === "idle" && !$("status").textContent.startsWith("Microphone")) {
      $("status").textContent = "Ready";
    } else if (next === "countin") {
      $("status").textContent = "Count-in…";
    }
    showTransport();
  }
  function showTransport() {
    const canPlay = regions.length > 0 && state !== "countin" && state !== "recording";
    $("pb-play").disabled = !canPlay; $("pb-start").disabled = !canPlay;
    $("pb-play").setAttribute("aria-pressed", pb.playing ? "true" : "false");
    $("pb-play").setAttribute("aria-label", pb.playing ? "Pause playback (Space)" : "Play the take (Space)");
    $("pb-note").hidden = !(frames.length && !regions.length && state === "paused" && !audioOK());
  }

  $("record").onclick = () => record();
  $("transcribe").onclick = () => transcribe();
  $("pb-play").onclick = () => play();
  $("pb-start").onclick = () => { const p = pb.playing; stopPlay(); pb.head = 0; if (p) play(); else draw(); };
  document.querySelectorAll("[data-pb-toggle]").forEach((b) => {
    b.onclick = () => {
      b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") === "true" ? "false" : "true");
      if (pb.playing) { stopPlay(); play(); }
    };
  });
  // Discard asks once more in place (no pop-up): press again within 3 s to confirm.
  let discardTimer = null;
  $("discard").onclick = (e) => {
    const b = e.currentTarget;
    if (!b.classList.contains("is-confirm")) {
      b.classList.add("is-confirm"); b.textContent = "Discard the whole take?";
      discardTimer = setTimeout(() => { b.classList.remove("is-confirm"); b.textContent = "Discard take"; }, 3000);
      return;
    }
    clearTimeout(discardTimer); b.classList.remove("is-confirm"); b.textContent = "Discard take";
    discardAll();
  };

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (e.target.closest("input, textarea, select, [contenteditable], dialog")) return;
    if (e.key === " ") { e.preventDefault(); play(); }
    else if (e.key === "r" || e.key === "R") { e.preventDefault(); record(); }
    else if (e.key === "Enter" || e.key === "Home") {
      if (e.target.closest("button, a")) return;
      e.preventDefault(); $("pb-start").click();
    }
  });
  window.addEventListener("beforeunload", (e) => { if (unsaved) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("resize", () => draw());
  window.addEventListener("vx-theme", () => draw());

  setState("idle");
  draw();

  // For tests: the take as data.
  window.VoxRecorder = { get state() { return state; }, get frames() { return frames; }, get regions() { return regions; },
    get recordHead() { return recordHead; }, get playhead() { return playheadNow(); }, record, pause, play, stopPlay, transcribe };
})();
