/*
  Timing calibration dialog (templates/voxscore/_calibrate.html). The maths is in
  static/js/calibrate-core.js (Vox.calib), so it can be tested on its own.

  Why: the beat leaves the speaker, reaches your ears and you sing; your voice reaches the mic and
  the browser. Every step adds delay (often 20-80 ms on laptop speakers, 150-300 ms on Bluetooth),
  so without this every singer looks late. Browsers report output delay but not input delay
  reliably, so VoxScore measures the whole loop.

  Three ways, in the order most people should try them:
    speakers  VoxScore plays 10 short beeps and finds them in the mic signal with a matched
              filter. Fully automatic; you stay quiet. Talking or clapping can't fool it, but it
              can fail if the laptop filters its own speaker sound out of the mic (some Windows
              "audio enhancements" do), or with headphones, where the mic can't hear the beeps.
    clap      clap (or say "ta") on each beep. Works with headphones. It also folds in your own
              habit of being slightly early or late, which is the point: afterwards "on the
              beat" means on the beat for you on this device. Any beep the mic hears is removed
              first, so only your clap counts.
    by hand   a slider, for setups neither method can measure.
  Results are saved per browser in Vox.latency.
*/
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const dlg = $("vx-calibrate");
  if (!window.Vox || !Vox.calib || !dlg) return;

  const BEATS = 10, INTERVAL = 0.6, LEAD = 0.9;
  const dots = $("cal-dots"), status = $("cal-status"), readout = $("cal-readout"), level = $("cal-level");
  let running = null, sweepBuf = null;

  const say = (html, tone) => { status.innerHTML = html; status.dataset.tone = tone || ""; };

  function chip() {
    const v = Vox.latency.get();
    document.querySelectorAll("[data-cal-chip]").forEach((el) => {
      el.classList.toggle("is-set", !!v);
      el.querySelector("[data-cal-text]").textContent = v ? `Calibrated · ${v.ms} ms` : "Calibrate timing";
      el.title = v ? `This device adds ${v.ms} ms of audio delay (${v.method}, ${String(v.at).slice(0, 10)}). Click to re-measure.` : "";
    });
    readout.textContent = v ? `${v.ms} ms` : "– ms";
    $("cal-clear").hidden = !v;
    $("cal-manual-ms").value = v ? v.ms : 0;
    $("cal-manual-out").textContent = `${v ? v.ms : 0} ms`;
  }

  /* LEDs, one per beat: "lead" (count-in), "tick" (beep played), "ok" (found), "miss". */
  function drawDots(states) {
    dots.replaceChildren(...states.map((s) => {
      const d = document.createElement("span");
      d.className = "vx-cal-dot" + (s ? " is-" + s : "");
      return d;
    }));
  }

  function beep(t, gain) {
    const ac = Vox.audioContext();
    if (!sweepBuf || sweepBuf.sampleRate !== ac.sampleRate) {
      const x = Vox.calib.makeSweep(ac.sampleRate);
      sweepBuf = ac.createBuffer(1, x.length, ac.sampleRate);
      sweepBuf.copyToChannel(x, 0);
    }
    const src = ac.createBufferSource(), g = ac.createGain();
    src.buffer = sweepBuf; g.gain.value = gain;
    src.connect(g).connect(ac.destination);
    src.start(t);
  }

  async function run(mode) {
    if (running) return;
    const ac = Vox.audioContext();
    const states = new Array(BEATS).fill("").map((_, i) => (mode === "clap" && i < 2 ? "lead" : ""));
    drawDots(states);
    setBusy(true);
    say(mode === "speakers"
      ? "<strong>Stay quiet.</strong> VoxScore plays 10 short beeps and listens for them."
      : "<strong>Get ready:</strong> two beeps to count you in, then clap on every beep.");

    const blocks = [];
    let loudDuringGaps = 0, beatTimes = [];
    const cap = new Vox.Capture(() => {}, 16);
    cap.onRaw = (data, t) => {
      blocks.push({ t, data: data.slice() });
      let s = 0;
      for (let i = 0; i < data.length; i++) s += data[i] * data[i];
      const rms = Math.sqrt(s / data.length), db = 20 * Math.log10(rms + 1e-9);
      level.style.width = Math.max(0, Math.min(100, (db + 66) * 1.9)) + "%";
      // Loud sound well away from any beep = someone talking or clapping: ask for quiet.
      if (mode === "speakers" && rms > 0.05 && beatTimes.length &&
          beatTimes.every((b) => t < b - 0.05 || t > b + 0.4)) loudDuringGaps++;
    };
    try {
      await cap.start();
    } catch (err) {
      setBusy(false);
      say("Microphone not available: " + err.message, "bad");
      return;
    }
    if (cap.mode !== "worklet") {
      cap.stop(); setBusy(false);
      say("This browser can't time audio precisely enough to measure. Use <em>Set it by hand</em> below, or try Chrome, Edge, Firefox or Safari.", "bad");
      return;
    }
    running = cap;
    const t0 = ac.currentTime + LEAD;
    const times = Array.from({ length: BEATS }, (_, i) => t0 + i * INTERVAL);
    beatTimes = times;
    times.forEach((t, i) => {
      beep(t, mode === "speakers" ? 0.9 : 0.6);
      setTimeout(() => {
        if (!running) return;
        if (states[i] !== "lead") states[i] = "tick";
        drawDots(states);
        if (mode === "clap" && i === 2) say("<strong>Clap now</strong>, on every beep.");
        if (mode === "speakers" && loudDuringGaps > 6) say("<strong>Shh…</strong> it's listening for its own beeps.");
      }, (t - ac.currentTime) * 1000);
    });

    await new Promise((ok) => setTimeout(ok, (times[BEATS - 1] + 0.6 - ac.currentTime) * 1000));
    cap.stop();
    running = null;
    level.style.width = "0%";
    say("Measuring…");
    await new Promise((ok) => setTimeout(ok, 30));        // let the message paint
    const r = Vox.calib.measure(blocks, times, ac.sampleRate, mode);
    setBusy(false);
    const per = r.perClick.length ? r.perClick : new Array(BEATS).fill(null);
    drawDots(per.map((d, i) => (mode === "clap" && i < 2 ? "lead" : d == null ? "miss" : "ok")));
    report(mode, r);
  }

  function report(mode, r) {
    if (r.ok) {
      const v = Vox.latency.set(r.ms, mode, r.spread);
      const extra = mode === "clap" ? " That includes your own habit of clapping a little early or late." : "";
      say(`Done: your setup adds <strong>${v.ms} ms</strong> (±${Math.max(1, Math.round(r.spread))} ms). ` +
          `VoxScore subtracts it from your timing from now on.${extra}`, "good");
      Vox.playNote(72, 0.35, 0, 0.16);                     // a soft rising fifth on the app's piano
      setTimeout(() => Vox.playNote(79, 0.6, 0, 0.16), 140);
      chip();
      return;
    }
    const why = {
      "not-heard": "The mic didn't pick up the beeps. Turn the volume up to about 70% and try again. " +
        "If it still fails, your laptop is probably filtering its own speaker sound out of the mic " +
        "(common on Windows), or you're wearing headphones: use <strong>Clap along</strong> instead.",
      "few-blips": `Only ${r.found} of ${r.total} beeps came through clearly. Keep the room quiet and try again.`,
      "few-claps": `Only ${r.found} of ${r.total} claps ${r.found === 1 ? "was" : "were"} clear. Clap sharply, close to the laptop, on every beep after the first two.`,
      disagree: mode === "clap"
        ? `Your claps were spread over ±${Math.round(r.spread)} ms. Try again: being a little early or late is fine, just be steady.`
        : "The beeps arrived at different times, so something interfered. Try again.",
    }[r.reason] || "That didn't work. Try again.";
    say(why, "bad");
    Vox.playNote(55, 0.45, 0, 0.14);
  }

  function setBusy(b) {
    dlg.classList.toggle("is-busy", b);
    ["cal-speakers", "cal-clap", "cal-clear", "cal-close", "cal-manual-save", "cal-manual-ms"].forEach((id) => { const el = $(id); if (el) el.disabled = b; });
  }

  document.querySelectorAll("[data-cal-open]").forEach((el) => el.addEventListener("click", () => {
    drawDots(new Array(BEATS).fill(""));
    say("Measure once per device and per output (laptop speakers, headphones, Bluetooth).");
    chip();
    dlg.showModal();
  }));
  $("cal-speakers").onclick = () => run("speakers");
  $("cal-clap").onclick = () => run("clap");
  $("cal-clear").onclick = () => { Vox.latency.clear(); say("Calibration cleared."); chip(); };
  $("cal-close").onclick = () => dlg.close();
  $("cal-manual-ms").oninput = (e) => { $("cal-manual-out").textContent = `${e.target.value} ms`; };
  $("cal-manual-save").onclick = () => {
    const ms = Math.max(0, Math.min(400, parseInt($("cal-manual-ms").value, 10) || 0));
    Vox.latency.set(ms, "manual", 0);
    say(`Saved: VoxScore subtracts <strong>${ms} ms</strong>. If your timing still reads late, raise it; if early, lower it.`, "good");
    chip();
  };
  dlg.addEventListener("cancel", (e) => { if (running) e.preventDefault(); });
  document.addEventListener("vx-latency", chip);
  chip();
})();
