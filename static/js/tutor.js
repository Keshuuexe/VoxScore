/*
  Tutor page: suggested questions, playing the notes in an answer, and "Sing it back".

  Sing it back follows how good voice teachers give feedback (claude/voxscore-tutor-blueprint.md):
    1. Listen: the drill plays once, then four clicks count you in.
    2. Sing: one note per beat while the mic listens (your line glows on the targets).
    3. Rate it yourself first ("How did that feel?"), and only then see the result, because
       judging your own attempt first builds your ear.
    4. Feedback only where it's needed: notes within 25 cents get a check; the others say which
       way to go (higher or lower) before how far.
    5. Three tries make a round. The summary shows your progress over the round and how often
       your own feeling matched the meter. Each try is saved (a "Tutor check" session), ticks
       off Today's practice, and teaches your pitch profile.
*/
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const form = $("ask-form"), input = $("id_question");

  // ---- Asking
  document.querySelectorAll(".vx-chip[data-q]").forEach((chip) => chip.onclick = () => {
    input.value = chip.dataset.q;
    form.requestSubmit();
  });
  form.addEventListener("submit", () => {
    const btn = $("ask-btn");
    btn.disabled = true; btn.textContent = "Thinking…";
  });
  if (!location.hash) input.focus();

  // ---- Listening
  const BPM = 80, SPB = 60 / BPM, BAND = 25;
  function playDrill(notes, at) {
    return Vox.playNotes(notes.map((m, i) => ({ midi: m, start: i, dur: 0.92 })), BPM, null, at);
  }
  document.querySelectorAll("[data-play]").forEach((btn) => btn.onclick = () => playDrill(JSON.parse(btn.dataset.play)));

  // ---- Sing it back
  document.querySelectorAll("[data-singback]").forEach((btn) => btn.onclick = () => openSingback(btn.closest(".vx-coach-drill")));

  function el(tag, cls, text) {
    const x = document.createElement(tag);
    if (cls) x.className = cls;
    if (text != null) x.textContent = text;
    return x;
  }

  function openSingback(box) {
    const panel = box.querySelector(".vx-singback");
    if (!panel.hidden) { panel.scrollIntoView({ block: "nearest", behavior: "smooth" }); return; }
    const notes = JSON.parse(box.dataset.notes);
    const st = { notes, attempts: [], round: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), busy: false };
    panel.replaceChildren();
    const head = el("div", "vx-sb-head");
    const step = el("span", "vx-sb-step", "Try 1 of 3");
    const dots = el("span", "vx-sb-dots");
    for (let i = 0; i < 3; i++) dots.append(el("i"));
    head.append(step, dots);
    const canvas = el("canvas", "vx-trace vx-sb-trace");
    canvas.setAttribute("aria-label", "Your pitch against the target notes");
    const status = el("div", "vx-sb-status", "You'll hear the notes, then four clicks, then it's your turn. One note per click.");
    status.setAttribute("aria-live", "polite");
    const actions = el("div", "vx-sb-actions");
    const go = el("button", "btn btn-sm btn-vx", "Start");
    go.type = "button";
    actions.append(go);
    const rate = el("div", "vx-sb-rate");
    rate.hidden = true;
    rate.append(el("span", "vx-sb-q", "How did that feel?"));
    [["spot", "Spot on"], ["close", "Close"], ["off", "Off"]].forEach(([v, label]) => {
      const b = el("button", "btn btn-sm btn-outline-vx", label);
      b.type = "button"; b.dataset.rate = v;
      rate.append(b);
    });
    const result = el("div", "vx-sb-result");
    result.hidden = true;
    panel.append(head, canvas, status, actions, rate, result);
    panel.hidden = false;
    Object.assign(st, { panel, step, dots, canvas, status, actions, go, rate, result, box });
    drawTargets(st, [], false);
    go.onclick = () => attempt(st);
    rate.querySelectorAll("[data-rate]").forEach((b) => b.onclick = () => reveal(st, b.dataset.rate));
    panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function size(canvas) {
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    return [g, w, h];
  }

  // Targets as bars, your voice as a glowing line (folded into the drill's octave).
  function drawTargets(st, frames, live) {
    const [g, W, H] = size(st.canvas), c = Vox.themeColors(), n = st.notes.length;
    const lo = Math.min(...st.notes) - 3, hi = Math.max(...st.notes) + 3;
    const y = (m) => H - 8 - ((m - lo) / (hi - lo)) * (H - 16);
    g.clearRect(0, 0, W, H);
    st.notes.forEach((m, i) => {
      g.fillStyle = c.target;
      g.fillRect((i / n) * W + 3, y(m) - 6, W / n - 6, 12);
    });
    const segs = []; let seg = null;
    frames.forEach((f) => {
      if (!f.f || f.t < 0 || f.t > n * SPB) { seg = null; return; }
      const idx = Math.min(n - 1, Math.floor(f.t / SPB));
      let m = Vox.freqToMidi(f.f);
      m -= 12 * Math.round((m - st.notes[idx]) / 12);         // any octave counts
      if (!seg) { seg = []; segs.push(seg); }
      seg.push([(f.t / (n * SPB)) * W, y(Math.max(lo, Math.min(hi, m)))]);
    });
    Vox.glowTrace(g, segs, { width: 2.6, live });
  }

  async function attempt(st) {
    if (st.busy) return;
    st.busy = true;
    st.go.disabled = true;
    st.result.hidden = true; st.rate.hidden = true;
    const n = st.notes.length, frames = [];
    let detector;
    try {
      detector = new Vox.PitchDetector((fr) => frames.push({ ta: fr.ta, f: fr.f }));
      await detector.start();
    } catch (err) {
      st.status.textContent = "Microphone not available: " + err.message;
      st.busy = false; st.go.disabled = false;
      return;
    }
    const ac = Vox.audioContext(), lat = Vox.latency.ms() / 1000;
    const t0 = ac.currentTime + 0.15;
    playDrill(st.notes, t0);
    for (let k = 0; k < 4; k++) Vox.click(t0 + (n + k) * SPB, k === 0);
    const sing = t0 + (n + 4) * SPB, end = sing + n * SPB + 0.25;
    st.box.classList.add("is-live");
    st.canvas.classList.add("is-live");
    await new Promise((resolve) => {
      const tick = () => {
        const now = ac.currentTime;
        if (now < t0 + n * SPB) st.status.textContent = "Listen…";
        else if (now < sing) st.status.textContent = `Get ready: ${Math.max(1, Math.ceil((sing - now) / SPB))}`;
        else if (now < end) st.status.textContent = "Sing!";
        const rel = frames.map((f) => ({ t: f.ta - lat - sing, f: f.f }));
        drawTargets(st, rel, now >= sing && now < end);
        if (now < end) requestAnimationFrame(tick); else resolve();
      };
      requestAnimationFrame(tick);
    });
    detector.stop();
    st.box.classList.remove("is-live");
    st.canvas.classList.remove("is-live");
    const rel = frames.map((f) => ({ t: f.ta - lat - sing, f: f.f }));
    drawTargets(st, rel, false);
    st.current = { notes: st.notes.map((m, i) => ({ target: m, cents: measure(rel, m, i) })), self: "" };
    st.status.textContent = "Before you see the result: how did that feel?";
    st.rate.hidden = false;
    st.rate.querySelector("button").focus();
    st.busy = false;
  }

  // The middle of each beat (skipping the scoop into the note), any octave, median cents.
  function measure(frames, target, i) {
    const from = i * SPB + 0.25 * SPB, to = (i + 1) * SPB - 0.05;
    const inBeat = frames.filter((f) => f.t >= from && f.t < to);
    const voiced = inBeat.filter((f) => f.f > 0);
    if (!inBeat.length || voiced.length / inBeat.length < 0.3) return null;
    const cents = voiced.map((f) => {
      let c = 1200 * Math.log2(f.f / (440 * Math.pow(2, (target - 69) / 12)));
      return ((c + 600) % 1200 + 1200) % 1200 - 600;
    }).sort((a, b) => a - b);
    return Math.round(cents[Math.floor(cents.length / 2)]);
  }

  async function reveal(st, self) {
    st.rate.hidden = true;
    st.current.self = self;
    st.attempts.push(st.current);
    const k = st.attempts.length;
    st.dots.children[k - 1].className = "is-done";
    const a = st.current, chips = el("ol", "vx-sb-notes");
    const off = [];
    a.notes.forEach((nt) => {
      const name = Vox.midiToName(nt.target);
      const li = el("li", "vx-sb-note");
      if (nt.cents === null) { li.classList.add("is-miss"); li.append(el("b", null, name), el("span", null, "not heard")); off.push(`${name} wasn't heard`); }
      else if (Math.abs(nt.cents) <= BAND) { li.classList.add("is-on"); li.append(el("b", null, name), el("span", "vx-sb-tick", "✓")); }
      else {
        const flat = nt.cents < 0;
        li.classList.add(flat ? "is-flat" : "is-sharp");
        li.title = `${Math.abs(nt.cents)} cents ${flat ? "flat" : "sharp"}`;
        li.append(el("b", null, name), el("span", null, flat ? "↑ higher" : "↓ lower"));
        off.push(`${name} was ${flat ? "flat, so aim a little higher" : "sharp, so aim a little lower"}`);
      }
      chips.append(li);
    });
    const good = a.notes.filter((nt) => nt.cents !== null && Math.abs(nt.cents) <= BAND).length;
    const msg = off.length ? `${good} of ${a.notes.length} in tune. ${off.slice(0, 2).join("; ")}.` : `All ${a.notes.length} notes landed within 25 cents.`;
    st.result.replaceChildren(chips, el("p", "vx-sb-msg", msg));
    st.result.hidden = false;
    st.status.textContent = k < 3 ? "Use the feedback on your next try." : "Round complete.";
    const saved = await save(st);
    if (k < 3) {
      st.step.textContent = `Try ${k + 1} of 3`;
      st.go.textContent = "Try again";
      st.go.disabled = false;
      st.go.focus();
    } else {
      summary(st, saved);
    }
  }

  async function save(st) {
    try {
      const r = await Vox.postJSON(st.box.dataset.checkUrl, { round: st.round, attempts: st.attempts });
      return r.summary;
    } catch (e) { st.status.textContent = "Couldn't save this try: " + e.message; return null; }
  }

  function summary(st, s) {
    const pcts = st.attempts.map((a) => Math.round(100 * a.notes.filter((n) => n.cents !== null && Math.abs(n.cents) <= BAND).length / a.notes.length));
    const box = el("div", "vx-sb-summary");
    box.append(el("strong", null, "Round summary"));
    box.append(el("p", null, `In tune: ${pcts.map((p) => p + "%").join(" → ")}.`));
    if (s && s.rated) box.append(el("p", null, `Your own feeling matched the meter ${s.matched} of ${s.rated} times.` +
      (s.matched === s.rated ? " Your ear is a reliable guide." : " Keep rating yourself first: it trains your ear.")));
    box.append(el("p", "vx-fact-note", "Saved to your practice. It counts toward Today's practice and your pitch profile."));
    st.result.append(box);
    st.step.textContent = "Done";
    st.go.textContent = "New round";
    st.go.disabled = false;
    st.go.onclick = () => { st.panel.hidden = true; openSingback(st.box); };
  }
})();
