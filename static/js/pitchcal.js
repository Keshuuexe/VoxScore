/*
  "Calibrate your pitch" (templates/voxscore/_pitchcal.html).

  VoxScore plays a note on the piano, then listens while the singer sings it back, for 8 notes
  spread across their range (or a typical lower / higher voice range). For each note it measures,
  on the STEADY part of the note (after the first 0.3 s):
    cents   how far the singer sat from the note (+ sharp, - flat), octave-folded, so a man
            singing a woman's reference an octave down still counts
    spread  how much the pitch wandered (median absolute deviation)
  and, from the start of each note, how deep and how long the singer's scoop into it is.
  The server folds this into Profile.pitch_profile (music.update_singer_profile), which the
  Studio uses when it writes sheet music, and which keeps learning from every take.
*/
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const dlg = $("vx-pitchcal");
  if (!dlg || !window.Vox) return;

  const LISTEN = 2.6, REF = 1.1, STEADY_FROM = 0.3;
  let running = false;

  function notesToSing() {
    const lo = parseInt(dlg.dataset.low, 10), hi = parseInt(dlg.dataset.high, 10);
    if (lo && hi && hi - lo >= 6) {
      const a = lo + 2, b = hi - 2;
      return Array.from({ length: 8 }, (_, i) => Math.round(a + (b - a) * i / 7));
    }
    return $("pc-voice").value === "high" ? [57, 60, 62, 64, 65, 67, 69, 72] : [45, 48, 50, 52, 53, 55, 57, 60];
  }

  function dots(states) {
    $("pc-dots").replaceChildren(...states.map((s) => {
      const d = document.createElement("span");
      d.className = "vx-cal-dot" + (s ? " is-" + s : "");
      return d;
    }));
  }
  const median = (xs) => { const s = [...xs].sort((a, b) => a - b); return s.length ? (s[(s.length - 1) >> 1] + s[s.length >> 1]) / 2 : null; };

  /* One note: play it, then listen and measure. Resolves to a sample or null. */
  async function one(target) {
    $("pc-note").textContent = Vox.midiToName(target);
    $("pc-say").textContent = "Listen…";
    $("pc-needle").style.left = "50%";
    Vox.playNote(target, REF, 0, 0.3);
    await new Promise((ok) => setTimeout(ok, REF * 1000 + 250));
    $("pc-say").textContent = "Now sing it: “ah”";
    const frames = [];
    const det = new Vox.PitchDetector((fr) => {
      if (!fr.f) return;
      let m = Vox.freqToMidi(fr.f);
      m -= 12 * Math.round((m - target) / 12);              // octave-folded
      const c = (m - target) * 100;
      frames.push({ t: fr.t, c });
      $("pc-needle").style.left = Math.max(2, Math.min(98, 50 + c / 2)) + "%";
    });
    try { await det.start(); } catch (err) { $("pc-say").textContent = "Microphone not available: " + err.message; return undefined; }
    await new Promise((ok) => setTimeout(ok, LISTEN * 1000));
    det.stop();
    if (frames.length < 12) return null;
    const t0 = frames[0].t;
    const steady = frames.filter((f) => f.t - t0 >= STEADY_FROM && Math.abs(f.c) < 150).map((f) => f.c);
    if (steady.length < 15) return null;
    const cents = median(steady);
    const spread = 1.4826 * median(steady.map((c) => Math.abs(c - cents)));
    // The scoop: how far below/above the steady pitch the note started, and how long it took.
    const start = frames.filter((f) => f.t - t0 < 0.08).map((f) => f.c);
    const scoopCents = start.length ? Math.abs(median(start) - cents) : 0;
    const settled = frames.find((f) => Math.abs(f.c - cents) < 20);
    return { target, cents: Math.round(cents * 10) / 10, spread: Math.round(spread * 10) / 10,
             scoop_cents: scoopCents, scoop_ms: settled ? Math.round((settled.t - t0) * 1000) : 0 };
  }

  async function run() {
    if (running) return;
    running = true;
    $("pc-start").disabled = true; $("pc-close").disabled = true;
    $("pc-result").hidden = true; $("pc-voice-row").hidden = true;
    dlg.classList.remove("is-done");
    const targets = notesToSing(), states = targets.map(() => ""), samples = [];
    dots(states);
    for (let i = 0; i < targets.length; i++) {
      states[i] = "tick"; dots(states);
      let s = await one(targets[i]);
      if (s === undefined) { finish(); return; }
      if (s === null) { $("pc-say").textContent = "I didn't catch that one. Once more…"; await new Promise((ok) => setTimeout(ok, 700)); s = await one(targets[i]); }
      if (s === undefined) { finish(); return; }
      states[i] = s ? "ok" : "miss"; dots(states);
      if (s) samples.push(s);
    }
    $("pc-say").textContent = "Working it out…";
    if (samples.length < 3) { $("pc-say").textContent = "I couldn't hear enough notes. Sing a little louder, close to the mic, and try again."; finish(); return; }
    const scoopy = samples.filter((s) => s.scoop_cents > 30);
    try {
      const r = await Vox.postJSON(dlg.dataset.url, {
        samples: samples.map(({ target, cents, spread }) => ({ target, cents, spread })),
        scoop: scoopy.length >= 2 ? { scoop_ms: median(scoopy.map((s) => s.scoop_ms)), scoop_cents: median(scoopy.map((s) => s.scoop_cents)) } : null,
      });
      showResult(samples, r.summary);
      document.querySelectorAll("[data-pc-open]").forEach((el) => { el.classList.add("is-set"); el.title = r.summary; el.querySelector("[data-pc-text]").textContent = "Pitch calibrated"; });
      Vox.playNote(72, 0.35, 0, 0.16);
      setTimeout(() => Vox.playNote(79, 0.6, 0, 0.16), 140);
    } catch (e) {
      $("pc-say").textContent = "Could not save: " + e.message;
    }
    finish();
  }

  /* A small chart: one bar per note, up = sharp, down = flat (±50¢ full scale). */
  function showResult(samples, summary) {
    const chart = $("pc-chart");
    chart.replaceChildren(...samples.map((s) => {
      const col = document.createElement("div");
      col.className = "vx-pc-col";
      const bar = document.createElement("span");
      const h = Math.min(50, Math.abs(s.cents)) / 50 * 50;
      bar.style.height = h + "%";
      bar.className = s.cents >= 0 ? "up" : "down";
      const label = document.createElement("small");
      label.textContent = Vox.midiToName(s.target);
      col.title = `${Vox.midiToName(s.target)}: ${s.cents > 0 ? "+" : ""}${Math.round(s.cents)}¢`;
      col.append(bar, label);
      return col;
    }));
    $("pc-summary").textContent = summary;
    $("pc-result").hidden = false;
    dlg.classList.add("is-done");               // compact: the result replaces the live meter
    $("pc-note").textContent = "✓";
    $("pc-say").textContent = "Calibrated";
  }

  function finish() {
    running = false;
    $("pc-start").disabled = false; $("pc-close").disabled = false;
    $("pc-start").textContent = "Calibrate again";
    $("pc-voice-row").hidden = !!(dlg.dataset.low && dlg.dataset.high) || dlg.classList.contains("is-done");
  }

  document.querySelectorAll("[data-pc-open]").forEach((el) => el.addEventListener("click", () => {
    $("pc-voice-row").hidden = !!(dlg.dataset.low && dlg.dataset.high);
    if (/soprano|mezzo|alto/.test(dlg.dataset.voice)) $("pc-voice").value = "high";
    dots(notesToSing().map(() => ""));
    dlg.showModal();
  }));
  $("pc-start").onclick = run;
  $("pc-close").onclick = () => dlg.close();
  dlg.addEventListener("cancel", (e) => { if (running) e.preventDefault(); });
})();
