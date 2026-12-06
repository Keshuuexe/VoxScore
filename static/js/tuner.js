/* Screen 3: tuner, live feedback bars, metronome, drone and note player. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const bpmInput = $("bpm");
  const bpm = () => Math.max(30, Math.min(240, parseInt(bpmInput.value, 10) || 90));
  const stats = new Vox.LiveStats();
  let frames = [], detector = null, started = 0;

  // ---- Metronome
  const metro = new Vox.Metronome(bpm(), 4, (beat, when) => stats.addBeat(when));
  $("bpm-down").onclick = () => { bpmInput.value = bpm() - 5; metro.bpm = bpm(); };
  $("bpm-up").onclick = () => { bpmInput.value = bpm() + 5; metro.bpm = bpm(); };
  bpmInput.onchange = () => { metro.bpm = bpm(); };
  $("metro-toggle").onclick = (e) => {
    const on = metro.toggle();
    e.target.setAttribute("aria-pressed", on);
    e.target.textContent = on ? "Metronome off" : "Metronome on";
  };

  // ---- Drone (on the 3rd octave below middle C's octave, like a tanpura)
  const drone = new Vox.Drone();
  const droneMidi = () => 48 + parseInt($("drone-note").value, 10);
  $("drone-toggle").onclick = (e) => {
    if (drone.running) drone.stop(); else drone.start(droneMidi());
    e.target.setAttribute("aria-pressed", drone.running);
    e.target.textContent = drone.running ? "Stop" : "Play";
  };
  $("drone-note").onchange = () => { if (drone.running) drone.start(droneMidi()); };

  // ---- Note player: one octave from C4
  const keys = $("keys");
  for (let m = 60; m < 72; m++) {
    const b = document.createElement("button");
    b.type = "button";
    const name = Vox.midiToName(m);
    b.textContent = name.replace("4", "");
    b.className = name.includes("#") ? "black" : "";
    b.setAttribute("aria-label", "Play " + name);
    b.onclick = () => Vox.playNote(m, 0.9);
    keys.appendChild(b);
  }

  // ---- Live tuner
  // The green check shows while you are within ±10 cents of a note. It stays up for a moment
  // after the last in-tune frame, so normal vibrato or a breath doesn't make it flicker.
  const ON_PITCH = 10, HOLD_MS = 220;
  let lastOnPitch = 0, lastVoiced = 0;
  function showOnPitch(now) {
    const on = now - lastOnPitch < HOLD_MS, live = now - lastVoiced < HOLD_MS;
    $("note-wrap").classList.toggle("is-ontune", on);
    $("note-wrap").classList.toggle("is-live", live);
    $("needle").classList.toggle("is-ontune", on);
  }
  setInterval(() => showOnPitch(performance.now()), 100);

  function onFrame(fr) {
    frames.push({ t: fr.t, f: fr.f });
    stats.addFrame(fr);
    const now = performance.now();
    if (!fr.f) { showOnPitch(now); return; }
    lastVoiced = now;
    const m = Vox.freqToMidi(fr.f), nearest = Math.round(m), cents = Math.round((m - nearest) * 100);
    $("note").textContent = Vox.midiToName(nearest);
    $("cents").textContent = cents === 0 ? "In tune" :
      `${cents > 0 ? "+" : ""}${cents} cents · ${Math.abs(cents) <= 10 ? "in tune" : cents > 0 ? "sharp, go down" : "flat, go up"}`;
    $("needle").style.left = Math.max(2, Math.min(98, 50 + cents)) + "%";
    if (Math.abs(cents) <= ON_PITCH) lastOnPitch = now;
    showOnPitch(now);
    Vox.setBar("pitch", stats.pitch(), stats.pitch() + "% on target");
    const tone = stats.toneDetail();
    if (tone) Vox.setBar("tone", Math.round(tone.steadiness), Vox.toneLabel(tone));
    if (metro.running) {
      const r = stats.rhythmDetail(bpm());
      if (r) Vox.setBar("rhythm", r.score, Vox.timingLabel(r.ms));
    }
  }

  $("mic").onclick = async (e) => {
    const btn = e.currentTarget;
    if (detector && detector.running) {
      detector.stop();
      btn.setAttribute("aria-pressed", "false");
      btn.textContent = "Start microphone";
      await save();
      return;
    }
    try {
      frames = []; started = Date.now();
      detector = new Vox.PitchDetector(onFrame);
      await detector.start();
      btn.setAttribute("aria-pressed", "true");
      btn.textContent = "Stop and save";
    } catch (err) {
      $("cents").textContent = "Microphone not available: " + err.message;
    }
  };

  async function save() {
    if (frames.filter((f) => f.f).length < 10) { $("cents").textContent = "Not enough singing to save a session."; return; }
    try {
      const r = await Vox.postJSON(window.VOX_URLS.save, {
        kind: "tuner", seconds: Math.round((Date.now() - started) / 1000), frames,
        latency_ms: Vox.latency.ms(),
      });
      $("summary").classList.remove("d-none");
      $("sum-pitch").textContent = r.pitch == null ? "Pitch –" : `Pitch ${Math.round(r.pitch)}%`;
      $("sum-tone").textContent = r.tone == null ? "Steadiness –" : `Steadiness ${Math.round(r.tone)}%`;
      $("sum-vibrato").textContent = r.vibrato
        ? `Vibrato ${r.vibrato.rate_hz.toFixed(1)} Hz · ±${Math.round(r.vibrato.extent_cents)}¢` : "No vibrato";
      const coachUrl = window.VOX_URLS.coach.replace("/0/", `/${r.id}/`);
      const old = $("coach-btn");
      const btn = old.cloneNode(true);  // drop the previous session's click handler
      old.replaceWith(btn);
      btn.classList.remove("d-none");
      btn.disabled = false;
      btn.textContent = "Get tips from the AI coach";
      $("coach").innerHTML = "";
      btn.onclick = () => Vox.coach(coachUrl, $("coach"), btn);
    } catch (err) {
      $("cents").textContent = "Could not save: " + err.message;
    }
  }
})();
