/*
  Screen 7: the score page, laid out like a notation program (MuseScore).

    Engraving   every accepted part, drawn by abcjs from the ABC the server writes
                (music.score_to_abc), one system at a time, then laid out onto white A4 pages on
                a grey desk with zoom, like MuseScore's page view. The paper stays white in dark
                mode. The server also sends a note map (for each written note: its characters in
                the ABC, its part and index), which links every engraved note to the note it is.
    Mouse       click a note to select and hear it (MuseScore blue); drag it up or down to move
                it step by step on the staff, following the key signature, hearing each pitch as
                you go (Esc cancels). Click empty paper to deselect. Ctrl+wheel zooms.
    Editing     the palette or MuseScore's shortcuts: arrows move and repitch, 3-7 set the
                length, "." dots it, Del deletes, Ctrl+Z / Ctrl+Y undo and redo. Each edit is
                saved to part-save, which validates the notes and returns the re-engraved page.
    Playback    play / pause / stop on the transport, resuming where it paused or from the
                selected note, at 50-125% speed, with muted parts left out. The note being
                played lights up on the page.
    Take        right after recording, this take's results appear once in a slim strip.
*/
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const data = Vox.readJSON("editor-data");
  const parts = data.parts.filter((p) => !p.pending);
  const byId = Object.fromEntries(data.parts.map((p) => [p.id, p]));
  const spbBase = 60 / data.bpm;
  let plain = { abc: data.abc, map: data.map }, named = data.named || plain;
  let showNames = false;
  try { showNames = localStorage.getItem("vx-note-names") === "1"; } catch (e) { /* private mode */ }
  let score = showNames ? named : plain;
  let current = parts[0] || null, selected = -1;
  let undo = [], redo = [], saveTimer = null;
  const muted = new Set();
  const elems = new Map();       // "partId:noteIndex" -> [svg elements]
  let elToKey = new WeakMap();   // svg note group -> "partId:noteIndex"
  let systems = [];              // the engraved header + one <div> per system, laid onto pages
  // Engraving text in a book serif, as published scores (and MuseScore's Edwin) use.
  const FORMAT = {
    titlefont: '"Times New Roman" 24', subtitlefont: '"Times New Roman" 15', composerfont: '"Times New Roman" italic 12',
    partsfont: '"Times New Roman" 12', voicefont: '"Times New Roman" 12', tempofont: '"Times New Roman" bold 11',
    measurefont: '"Times New Roman" italic 9', vocalfont: '"Times New Roman" 10', annotationfont: '"Times New Roman" 10',
  };

  // ------------------------------------------------------------------------ engraving
  function renderSheet() {
    const sheet = $("sheet");
    if (!window.ABCJS) { sheet.textContent = "Sheet music could not load (check your internet connection)."; return; }
    if (!parts.length) { sheet.innerHTML = '<p class="p-4 vx-sub mb-0">No parts yet. Record a melody to get started.</p>'; return; }
    const desk = $("desk"), keepTop = desk.scrollTop, keepLeft = desk.scrollLeft;
    // abcjs engraves each system as its own SVG into a scratch box; layoutPages() then places
    // them onto pages. abcjs's own click-selection is off: selecting and dragging are ours.
    const scratch = document.createElement("div");
    scratch.className = "vx-scratch";
    sheet.appendChild(scratch);
    const visual = ABCJS.renderAbc(scratch, score.abc, {
      responsive: "resize", staffwidth: 700, add_classes: true, oneSvgPerLine: true, selectTypes: false,
      paddingtop: 0, paddingbottom: 6, paddingleft: 0, paddingright: 2, format: FORMAT,
    })[0];
    systems = [...scratch.children];
    systems.forEach((sys, i) => sys.classList.add(i ? "vx-system" : "vx-score-head"));
    scratch.remove();
    // startChar -> svg elements, then note -> elements via the server's note map.
    const byChar = new Map();
    (visual.lines || []).forEach((line) => (line.staff || []).forEach((st) => (st.voices || []).forEach((v) => v.forEach((el) => {
      if (el.el_type === "note" && el.abselem && el.abselem.elemset) byChar.set(el.startChar, el.abselem.elemset);
    }))));
    elems.clear();
    score.map.forEach(([s, , pid, n]) => {
      const key = pid + ":" + n, els = byChar.get(s);
      if (els) elems.set(key, (elems.get(key) || []).concat(els));
    });
    elToKey = new WeakMap();
    elems.forEach((els, key) => els.forEach((e) => elToKey.set(e, key)));
    layoutPages();
    desk.scrollTop = keepTop; desk.scrollLeft = keepLeft;
    paintSelection();
    document.querySelectorAll("[data-abc-pending]").forEach((el) => {
      ABCJS.renderAbc(el, byId[el.dataset.abcPending].abc, { responsive: "resize", staffwidth: 300, scale: 0.7 });
    });
  }

  function mark(key, cls, on) { (elems.get(key) || []).forEach((e) => e.classList.toggle(cls, on)); }
  function paintSelection() {
    document.querySelectorAll(".vx-sel").forEach((e) => e.classList.remove("vx-sel"));
    if (current && selected >= 0) mark(current.id + ":" + selected, "vx-sel", true);
  }

  // ---- Pages and zoom (MuseScore's page view) -----------------------------------------
  const A4 = { w: 794, h: 1123, mx: 62, my: 70, foot: 26 };   // CSS px at 100% (96 dpi)
  const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2];
  let zoomSetting = "fit";
  try { zoomSetting = localStorage.getItem("vx-zoom") || "fit"; } catch (e) { /* private mode */ }
  function zoom() {
    if (zoomSetting !== "fit") return parseFloat(zoomSetting) || 1;
    const room = $("desk").clientWidth - 48;
    return Math.max(0.5, Math.min(1.5, room / A4.w));
  }
  function newPage(n) {
    const page = document.createElement("div");
    page.className = "vx-paper";
    page.innerHTML = '<div class="vx-paper-body"></div><div class="vx-paper-foot" aria-hidden="true"></div>';
    if (n > 1) page.lastChild.textContent = n;
    $("sheet").appendChild(page);
    return page.firstChild;
  }
  function layoutPages() {
    const sheet = $("sheet"), z = zoom();
    sheet.style.setProperty("--z", z);
    systems.forEach((sys) => sys.remove());
    sheet.replaceChildren();
    const room = (A4.h - 2 * A4.my - A4.foot) * z;
    let n = 1, body = newPage(n), used = 0;
    systems.forEach((sys) => {
      body.appendChild(sys);
      const h = sys.getBoundingClientRect().height + 10 * z;
      if (used > 0 && used + h > room) { sys.remove(); body = newPage(++n); body.appendChild(sys); used = 0; }
      used += h;
    });
    const sel = $("zoom");
    if (sel) {
      sel.value = zoomSetting;
      sel.querySelector('option[value="fit"]').textContent = `Page width (${Math.round(z * 100)}%)`;
    }
  }
  function setZoom(v) {
    zoomSetting = String(v);
    try { localStorage.setItem("vx-zoom", zoomSetting); } catch (e) { /* private mode */ }
    layoutPages();
  }
  function stepZoom(dir) {
    const z = zoom(), next = dir > 0 ? ZOOMS.find((x) => x > z + 0.01) : [...ZOOMS].reverse().find((x) => x < z - 0.01);
    if (next) setZoom(next);
  }
  if ($("zoom")) $("zoom").onchange = (e) => setZoom(e.target.value);
  if ($("zoom-in")) $("zoom-in").onclick = () => stepZoom(1);
  if ($("zoom-out")) $("zoom-out").onclick = () => stepZoom(-1);
  $("desk").addEventListener("wheel", (e) => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    stepZoom(e.deltaY < 0 ? 1 : -1);
  }, { passive: false });
  let resizeTimer = null;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (zoomSetting === "fit") layoutPages(); }, 120); });

  // ---- Mouse: click to select, drag up / down to change the pitch ----------------------
  /*
    Like MuseScore: a note follows the mouse one staff step (line to space) at a time, and its
    pitch follows the key signature (in D major a step up from E is F#). Each new pitch is
    played and shown beside the cursor and in the status bar; releasing keeps it (one Undo
    step), Esc puts it back. abcjs engraves one staff step as 3.875 SVG units.
  */
  const STEP = 3.875;
  let drag = null;
  function diatonic(m, steps) {
    let x = m;
    for (let k = Math.abs(steps), dir = Math.sign(steps); k > 0; k--) {
      x += dir;
      while (!KEY_PCS.includes(pcOf(x))) x += dir;
    }
    return Math.max(21, Math.min(108, x));
  }
  function noteAt(target) {
    const g = target.closest && target.closest("g.abcjs-note");
    return g ? elToKey.get(g) || null : null;
  }
  function moveDrag(steps) {
    drag.steps = steps;
    drag.midi = diatonic(drag.from, steps);
    drag.els.forEach((e) => e.setAttribute("transform", `translate(0 ${(-steps * STEP).toFixed(2)})`));
  }
  $("sheet").addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const key = noteAt(e.target);
    if (!key) { if (e.target.closest(".vx-paper")) select(current, -1); return; }
    const [pid, idx] = key.split(":").map(Number), part = byId[pid];
    e.preventDefault();
    select(part, idx, true);
    const n = part.notes[idx], svg = e.target.closest("svg");
    drag = { key, part, idx, y0: e.clientY, x0: e.clientX, from: n.midi, midi: n.midi, steps: 0, moved: false,
             els: elems.get(key) || [], px: STEP * (svg.getScreenCTM() ? svg.getScreenCTM().d : 1), pointer: e.pointerId };
    $("sheet").setPointerCapture(e.pointerId);
  });
  $("sheet").addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dy = e.clientY - drag.y0;
    if (!drag.moved && Math.abs(dy) < 4) return;
    if (!drag.moved) { drag.moved = true; document.body.classList.add("vx-dragging"); }
    const steps = Math.round(-dy / drag.px);
    if (steps !== drag.steps) {
      moveDrag(steps);
      if (drag.midi !== drag.lastHeard) { Vox.playNote(drag.midi, 0.3, 0, 0.2); drag.lastHeard = drag.midi; }
      status(`Pitch: ${Vox.midiToName(drag.midi)} (was ${Vox.midiToName(drag.from)}). Release to keep it, Esc to cancel.`);
    }
    const tip = $("drag-tip"), desk = $("desk").getBoundingClientRect();
    tip.hidden = false;
    tip.textContent = Vox.midiToName(drag.midi);
    tip.style.left = (e.clientX - desk.left + $("desk").scrollLeft + 16) + "px";
    tip.style.top = (e.clientY - desk.top + $("desk").scrollTop - 30) + "px";
  });
  function endDrag(keep) {
    if (!drag) return;
    const d = drag;
    drag = null;
    document.body.classList.remove("vx-dragging");
    $("drag-tip").hidden = true;
    if (keep && d.moved && d.midi !== d.from) {
      // The note stays where it was dropped until the re-engraved page arrives: no jump back.
      edit((ns) => { ns[d.idx].midi = d.midi; });
    } else {
      d.els.forEach((el) => el.removeAttribute("transform"));
      refresh();
    }
  }
  $("sheet").addEventListener("pointerup", () => endDrag(true));
  $("sheet").addEventListener("pointercancel", () => endDrag(false));
  $("sheet").addEventListener("lostpointercapture", () => endDrag(true));

  // ---- Playback cursor: a translucent blue bar across the system, as in MuseScore --------
  function moveCursor(key) {
    const el = (elems.get(key) || [])[0], cur = $("playcursor");
    if (!el || !cur) return;
    const sys = el.closest(".vx-system");
    if (!sys) return;
    if (cur.parentNode !== sys) {
      sys.appendChild(cur);
      const d = $("desk"), r = sys.getBoundingClientRect(), dr = d.getBoundingClientRect();
      if (r.bottom > dr.bottom - 20 || r.top < dr.top) d.scrollBy({ top: r.top - dr.top - 60, behavior: "smooth" });
    }
    const r = el.getBoundingClientRect(), sr = sys.getBoundingClientRect();
    cur.style.left = (r.left - sr.left + r.width / 2 - 6) + "px";
    cur.hidden = false;
  }
  function hideCursor() { const c = $("playcursor"); if (c) c.hidden = true; }

  // ------------------------------------------------------------------------ selection
  function select(part, index, audition) {
    if (part && part !== current) {
      current = part;
      document.querySelectorAll("[data-part]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.part === part.id)));
    }
    selected = current && index >= 0 && index < current.notes.length ? index : -1;
    const n = current && current.notes[selected];
    if (n) {
      if (audition) Vox.playNote(n.midi, 0.4, 0, 0.22);
      if (!transport.playing) transport.seek(n.start);
    }
    refresh();
  }

  function describe(n) {
    const len = { 0.25: "sixteenth", 0.375: "dotted sixteenth", 0.5: "eighth", 0.75: "dotted eighth", 1: "quarter",
                  1.5: "dotted quarter", 2: "half", 3: "dotted half", 4: "whole", 6: "dotted whole" }[n.dur] || `${n.dur} beats`;
    const bar = Math.floor(n.start / data.beatsPerBar) + 1, beat = +(n.start % data.beatsPerBar + 1).toFixed(2);
    return `${Vox.midiToName(n.midi)} · ${len} · bar ${bar}, beat ${beat}`;
  }

  // MuseScore's status bar: what is selected, in its words.
  function status(text) { $("selected-label").textContent = text; }
  function statusFor(n) {
    const len = { 0.25: "16th", 0.375: "Dotted 16th", 0.5: "Eighth", 0.75: "Dotted eighth", 1: "Quarter", 1.5: "Dotted quarter",
                  2: "Half", 3: "Dotted half", 4: "Whole", 6: "Dotted whole" }[n.dur] || `${n.dur} beats`;
    const bar = Math.floor(n.start / data.beatsPerBar) + 1, beat = +(n.start % data.beatsPerBar + 1).toFixed(2);
    return `Note · Pitch: ${Vox.midiToName(n.midi)} · Duration: ${len} · Measure: ${bar} · Beat: ${beat} · ${current.name}`;
  }
  function refresh() {
    const n = current && current.notes[selected];
    if (!drag) status(n ? statusFor(n) : "Click a note to select it. Drag it up or down to change its pitch.");
    document.querySelectorAll(".vx-pal").forEach((b) => { b.disabled = !n; });
    document.querySelectorAll("[data-dur]").forEach((b) => {
      const d = parseFloat(b.dataset.dur);
      b.setAttribute("aria-pressed", String(!!n && (n.dur === d || n.dur === d * 1.5)));
    });
    $("dot").setAttribute("aria-pressed", String(!!n && isDotted(n.dur)));
    $("undo").disabled = !undo.length;
    $("redo").disabled = !redo.length;
    renderFixes();
    const del = $("delete-part-form");
    if (del) { del.hidden = !current; if (current) del.action = window.VOX_URLS.del.replace("/0/", `/${current.id}/`); }
    paintSelection();
    renderStrip();
  }

  function renderStrip() {
    const strip = $("strip");
    strip.innerHTML = "";
    if (!current) return;
    current.notes.forEach((n, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "vx-chip" + (i === selected ? " is-on" : "");
      b.setAttribute("role", "option");
      b.setAttribute("aria-selected", i === selected);
      b.setAttribute("aria-label", describe(n));
      b.textContent = Vox.midiToName(n.midi);
      b.onclick = () => select(current, i, true);
      strip.appendChild(b);
    });
  }

  // ------------------------------------------------------------------------ editing
  const BASE = [0.25, 0.5, 1, 2, 4];
  const isDotted = (d) => BASE.some((b) => Math.abs(d - b * 1.5) < 1e-6);

  function edit(fn, sound) {
    if (!current || selected < 0) return;
    undo.push({ part: current.id, notes: JSON.stringify(current.notes), sel: selected });
    redo = [];
    const keep = current.notes[selected];
    fn(current.notes);
    current.notes.sort((a, b) => a.start - b.start);
    if (keep && current.notes.includes(keep)) selected = current.notes.indexOf(keep);
    if (sound && current.notes[selected]) Vox.playNote(current.notes[selected].midi, 0.35, 0, 0.22);
    save(current);
    refresh();
  }

  function setDur(d) {
    edit((ns) => {
      const delta = d - ns[selected].dur;
      ns[selected].dur = d;
      // Ripple: later notes in this part move with the change, so nothing overlaps.
      for (let i = selected + 1; i < ns.length; i++) ns[i].start = Math.max(0, +(ns[i].start + delta).toFixed(4));
    });
  }
  const shift = (st) => edit((ns) => { ns[selected].midi = Math.max(21, Math.min(108, ns[selected].midi + st)); }, true);

  function save(part) {
    $("save-state").textContent = "Saving…";
    $("save-state").dataset.state = "busy";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        const r = await Vox.postJSON(window.VOX_URLS.save.replace("/0/", `/${part.id}/`), { notes: part.notes });
        part.abc = r.abc;
        plain = r.score; named = r.named || r.score;
        score = showNames ? named : plain;
        renderSheet();
        $("save-state").textContent = "All changes saved";
        $("save-state").dataset.state = "";
      } catch (e) {
        $("save-state").textContent = "Not saved: " + e.message;
        $("save-state").dataset.state = "error";
      }
    }, 90);
  }

  function history(from, to) {
    if (!from.length) return;
    const step = from.pop(), part = byId[step.part];
    to.push({ part: part.id, notes: JSON.stringify(part.notes), sel: selected });
    part.notes = JSON.parse(step.notes);
    current = part;
    selected = Math.min(step.sel, part.notes.length - 1);
    save(part);
    refresh();
  }

  document.querySelectorAll("[data-dur]").forEach((b) => { b.onclick = () => setDur(parseFloat(b.dataset.dur)); });
  $("dot").onclick = () => {
    const n = current && current.notes[selected];
    if (n) setDur(isDotted(n.dur) ? n.dur / 1.5 : (BASE.includes(n.dur) && n.dur < 4 ? n.dur * 1.5 : n.dur));
  };
  $("up").onclick = () => shift(1);
  $("down").onclick = () => shift(-1);
  $("oct-up").onclick = () => shift(12);
  $("oct-down").onclick = () => shift(-12);
  $("del").onclick = () => edit((ns) => { ns.splice(selected, 1); selected = Math.min(selected, ns.length - 1); });

  // ---- Tools for fixing transcription slips (musicians) --------------------------------
  // Join: this note absorbs the next one (a held note that a breath split in two).
  function joinNext() {
    edit((ns) => {
      const a = ns[selected], b = ns[selected + 1];
      if (!b) return;
      a.dur = +(b.start + b.dur - a.start).toFixed(4);
      ns.splice(selected + 1, 1);
    }, true);
  }
  // Split: two equal notes of the same pitch (never shorter than a sixteenth).
  function splitNote() {
    edit((ns) => {
      const a = ns[selected];
      if (a.dur < 0.5) return;
      const half = Math.round(a.dur / 2 * 4) / 4;
      ns.splice(selected + 1, 0, { midi: a.midi, start: +(a.start + half).toFixed(4), dur: +(a.dur - half).toFixed(4) });
      a.dur = half;
    }, true);
  }
  // Insert: a copy straight after, pushing the rest of the part later; the copy is selected.
  function insertAfter() {
    if (!current || selected < 0) return;
    const at = selected;
    edit((ns) => {
      const a = ns[at], start = +(a.start + a.dur).toFixed(4);
      for (let i = at + 1; i < ns.length; i++) ns[i].start = +(ns[i].start + a.dur).toFixed(4);
      ns.splice(at + 1, 0, { midi: a.midi, start, dur: a.dur });
    }, true);
    selected = Math.min(at + 1, current.notes.length - 1);
    refresh();
  }
  // Nudge: a sixteenth earlier or later, without running into the neighbours.
  function nudge(dir) {
    edit((ns) => {
      const a = ns[selected], prev = ns[selected - 1], next = ns[selected + 1];
      const start = +(a.start + dir * 0.25).toFixed(4);
      if (start < 0 || (prev && start < prev.start + 0.25) || (next && start >= next.start)) return;
      if (prev && prev.start + prev.dur > start) prev.dur = +(start - prev.start).toFixed(4);
      a.start = start;
      if (next && a.start + a.dur > next.start) a.dur = Math.max(0.25, +(next.start - a.start).toFixed(4));
    });
  }
  // Letters A-G: the nearest note with that letter, sharpened or flattened as the key says.
  const LETTER_PC = { c: 0, d: 2, e: 4, f: 5, g: 7, a: 9, b: 11 };
  function scalePcs(keyName) {
    const names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
    const flats = { Db: 1, Eb: 3, Gb: 6, Ab: 8, Bb: 10 };
    const [n, mode] = String(keyName || "C major").split(" ");
    const tonic = n in flats ? flats[n] : Math.max(0, names.indexOf(n));
    return (mode === "minor" ? [0, 2, 3, 5, 7, 8, 10] : [0, 2, 4, 5, 7, 9, 11]).map((x) => (tonic + x) % 12);
  }
  const KEY_PCS = scalePcs(data.key);
  const pcOf = (m) => ((m % 12) + 12) % 12;
  function setLetter(letter) {
    edit((ns) => {
      const a = ns[selected];
      let pc = LETTER_PC[letter];
      if (!KEY_PCS.includes(pc)) pc = KEY_PCS.includes((pc + 1) % 12) ? (pc + 1) % 12 : (pc + 11) % 12;
      let best = a.midi, dist = 99;
      for (let m = a.midi - 6; m <= a.midi + 6; m++) if (pcOf(m) === pc && Math.abs(m - a.midi) < dist) { dist = Math.abs(m - a.midi); best = m; }
      a.midi = best;
    }, true);
  }
  $("join").onclick = joinNext;
  $("split").onclick = splitNote;
  $("insert").onclick = insertAfter;
  $("earlier").onclick = () => nudge(-1);
  $("later").onclick = () => nudge(1);

  // ---- Note names under the staff (for readers who don't read notation yet) -------------
  function setNames(on) {
    showNames = on;
    score = on ? named : plain;
    $("names").setAttribute("aria-pressed", String(on));
    try { localStorage.setItem("vx-note-names", on ? "1" : "0"); } catch (e) { /* private mode */ }
    renderSheet();
  }
  $("names").onclick = () => setNames(!showNames);
  $("names").setAttribute("aria-pressed", String(showNames));

  // ---- Quick fixes: likely transcription slips, in plain words -------------------------
  /*
    Each check looks for a pattern the transcriber is known to get wrong, and offers a fix:
      breath   two notes of the same pitch with at most half a beat between them: often ONE
               long note that a breath split in two
      slide    a sixteenth squeezed between two longer notes: the voice sliding between them
      key      a short note outside the key: usually a note sung a little flat or sharp
      gap      a sixteenth rest between notes: usually a breath, not a written rest
    Suggestions only: nothing changes until the user presses Fix, and Undo always works.
  */
  const LEN = { 0.25: "sixteenth", 0.5: "eighth note", 0.75: "dotted eighth", 1: "quarter note", 1.5: "dotted quarter",
                2: "half note", 3: "dotted half", 4: "whole note", 6: "dotted whole" };
  const where = (n) => `bar ${Math.floor(n.start / data.beatsPerBar) + 1}`;
  function findFixes() {
    const out = [];
    parts.forEach((p) => {
      const ns = p.notes;
      for (let i = 0; i < ns.length; i++) {
        const a = ns[i], b = ns[i + 1], prev = ns[i - 1];
        const gap = b ? +(b.start - (a.start + a.dur)).toFixed(4) : null;
        if (b && b.midi === a.midi && gap >= 0 && gap <= 0.5 && b.start + b.dur - a.start <= Math.max(4, data.beatsPerBar)) {
          const total = +(b.start + b.dur - a.start).toFixed(4);
          out.push({ kind: "breath", part: p, i, title: `Two ${Vox.midiToName(a.midi)}s in a row (${where(a)})`,
            text: `If you held one long note and took a breath, join them into one ${LEN[total] || total + "-beat note"}.`,
            fix: (n) => { n[i].dur = total; n.splice(i + 1, 1); } });
        } else if (prev && b && a.dur <= 0.25 && prev.dur >= 0.5 && b.dur >= 0.5 && a.midi !== prev.midi && a.midi !== b.midi &&
                   Math.min(prev.midi, b.midi) - 1 <= a.midi && a.midi <= Math.max(prev.midi, b.midi) + 1) {
          out.push({ kind: "slide", part: p, i, title: `A very short ${Vox.midiToName(a.midi)} (${where(a)})`,
            text: `Squeezed between ${Vox.midiToName(prev.midi)} and ${Vox.midiToName(b.midi)}, it's probably your voice sliding between them. Remove it?`,
            fix: (n) => { n[i - 1].dur = +(n[i].start + n[i].dur - n[i - 1].start).toFixed(4); n.splice(i, 1); } });
        } else if (!KEY_PCS.includes(pcOf(a.midi)) && a.dur <= 0.5) {
          const ref = prev ? prev.midi : a.midi;
          const target = [a.midi - 1, a.midi + 1].filter((m) => KEY_PCS.includes(pcOf(m)))
            .sort((x, y) => Math.abs(x - ref) - Math.abs(y - ref))[0];
          if (target != null) out.push({ kind: "key", part: p, i, title: `${Vox.midiToName(a.midi)} isn't in ${data.key || "the key"} (${where(a)})`,
            text: `A short note just outside the key is usually sung a little sharp or flat. Did you mean ${Vox.midiToName(target)}?`,
            fix: (n) => { n[i].midi = target; } });
        }
        if (b && gap > 0 && gap <= 0.25 && b.midi !== a.midi) {
          out.push({ kind: "gap", part: p, i, title: `A tiny rest after ${Vox.midiToName(a.midi)} (${where(a)})`,
            text: "Probably a breath or a consonant, not a rest you meant. Hold the note through it?",
            fix: (n) => { n[i].dur = +(n[i + 1].start - n[i].start).toFixed(4); } });
        }
      }
    });
    return out.slice(0, 12);
  }
  function applyFix(f) {
    const p = f.part;
    undo.push({ part: p.id, notes: JSON.stringify(p.notes), sel: selected });
    redo = [];
    f.fix(p.notes);
    p.notes.sort((x, y) => x.start - y.start);
    current = p; selected = Math.min(f.i, p.notes.length - 1);
    save(p);
    refresh();
  }
  const ICON = { breath: "\u{1D110}", slide: "↗", key: "♯", gap: "\u{1D13D}" };
  function renderFixes() {
    const list = $("fix-list");
    if (!list) return;
    const fixes = findFixes();
    list.innerHTML = "";
    $("fix-all").hidden = fixes.length < 2;
    if (!fixes.length) { list.innerHTML = '<div class="vx-fix-none">No likely slips found.</div>'; return; }
    fixes.forEach((f) => {
      const row = document.createElement("div");
      row.className = "vx-fix";
      row.innerHTML = '<span class="vx-fix-icon vx-glyph" aria-hidden="true"></span><div class="vx-fix-body"><div class="vx-fix-title"></div><div class="vx-fix-text"></div>' +
        '<div class="vx-fix-actions"><button type="button" class="btn btn-sm btn-vx" data-a="fix">Fix</button>' +
        '<button type="button" class="btn btn-sm btn-outline-vx" data-a="show">Show &amp; play</button></div></div>';
      row.querySelector(".vx-fix-icon").textContent = ICON[f.kind];
      row.querySelector(".vx-fix-title").textContent = f.title;
      row.querySelector(".vx-fix-text").textContent = f.text;
      row.querySelector('[data-a="fix"]').onclick = () => applyFix(f);
      row.querySelector('[data-a="show"]').onclick = () => {
        select(f.part, f.i);
        const ns = f.part.notes, from = Math.max(0, f.i - 1), to = Math.min(ns.length, f.i + 3);
        const bit = ns.slice(from, to).map((n) => ({ ...n, start: n.start - ns[from].start }));
        if (transport.playing) transport.halt();
        transport.stopFn = Vox.playNotes(bit, data.bpm);
      };
      list.appendChild(row);
    });
  }
  $("fix-all").onclick = () => {
    // Up to three rounds (a fix can only touch notes nobody else changed this round), from the
    // end of each part so earlier fixes don't shift later ones; one Undo step per part.
    const before = new Map(parts.map((p) => [p.id, JSON.stringify(p.notes)]));
    for (let round = 0; round < 3; round++) {
      const fixes = findFixes();
      if (!fixes.length) break;
      parts.forEach((p) => {
        const done = new Set();
        fixes.filter((f) => f.part === p).sort((x, y) => y.i - x.i).forEach((f) => {
          if ([f.i - 1, f.i, f.i + 1].some((k) => done.has(k))) return;
          f.fix(p.notes);
          done.add(f.i);
        });
        p.notes.sort((x, y) => x.start - y.start);
      });
    }
    parts.forEach((p) => {
      if (before.get(p.id) === JSON.stringify(p.notes)) return;
      undo.push({ part: p.id, notes: before.get(p.id), sel: selected });
      save(p);
    });
    redo = [];
    selected = -1;
    refresh();
  };

  $("undo").onclick = () => history(undo, redo);
  $("redo").onclick = () => history(redo, undo);

  document.querySelectorAll("[data-part]").forEach((btn) => {
    btn.onclick = () => select(byId[btn.dataset.part], -1);
  });
  document.querySelectorAll("[data-mute]").forEach((btn) => {
    btn.onclick = () => {
      const id = +btn.dataset.mute, on = !muted.has(id);
      on ? muted.add(id) : muted.delete(id);
      btn.setAttribute("aria-pressed", String(on));
      btn.title = on ? "Unmute" : "Mute in playback";
      if (transport.playing) { transport.pause(); transport.play(); }
    };
  });

  // ------------------------------------------------------------------------ playback
  const transport = {
    playing: false, pos: 0, startedAt: 0, startPos: 0, stopFn: null, raf: 0, lit: [],
    speed() { return parseFloat($("speed").value) || 1; },
    spb() { return spbBase / this.speed(); },
    now() { return this.playing ? this.startPos + (Vox.audioContext().currentTime - this.startedAt) / this.spb() : this.pos; },
    end() { return Math.max(0, ...parts.flatMap((p) => p.notes.map((n) => n.start + n.dur))); },
    play() {
      if (this.playing || !parts.length) return;
      if (this.pos >= this.end() - 1e-6) this.pos = 0;
      const from = this.pos, list = [];
      parts.forEach((p) => { if (!muted.has(p.id)) p.notes.forEach((n, i) => {
        if (n.start + n.dur <= from + 1e-6) return;
        const start = Math.max(0, n.start - from), dur = n.start + n.dur - from - start;
        list.push({ midi: n.midi, start, dur, key: p.id + ":" + i });
      }); });
      const ac = Vox.audioContext(), at = ac.currentTime + 0.12;
      this.playing = true; this.startPos = from; this.startedAt = at;
      const bpm = data.bpm * this.speed();
      this.stopFn = Vox.playNotes(list, bpm, (i) => {
        if (i < 0) { this.finish(); return; }
        const k = list[i].key;
        mark(k, "vx-play", true);
        moveCursor(k);
        setTimeout(() => mark(k, "vx-play", false), Math.max(80, list[i].dur * this.spb() * 1000 - 30));
      }, at);
      setPlayButton(true);
      const tick = () => { if (!this.playing) return; showPos(this.now()); this.raf = requestAnimationFrame(tick); };
      tick();
    },
    pause() {
      if (!this.playing) return;
      this.pos = Math.min(this.end(), Math.max(0, this.now()));
      this.halt();
    },
    stop() { this.halt(); this.pos = 0; showPos(0); },
    finish() { this.halt(); this.pos = 0; showPos(0); },
    halt() {
      if (this.stopFn) this.stopFn();
      this.stopFn = null; this.playing = false;
      cancelAnimationFrame(this.raf);
      document.querySelectorAll(".vx-play").forEach((e) => e.classList.remove("vx-play"));
      hideCursor();
      setPlayButton(false);
      showPos(this.pos);
    },
    seek(beat) { this.pos = Math.max(0, beat); showPos(this.pos); },
    toggle() { this.playing ? this.pause() : this.play(); },
  };
  function showPos(beat) {
    const b = Math.max(0, beat), bar = Math.floor(b / data.beatsPerBar) + 1, inBar = Math.floor(b % data.beatsPerBar) + 1;
    $("position").textContent = `Bar ${bar} · ${inBar}`;
  }
  function setPlayButton(on) {
    $("play").setAttribute("aria-pressed", String(on));
    $("play").setAttribute("aria-label", on ? "Pause" : "Play");
  }
  $("play").onclick = () => transport.toggle();
  $("stop").onclick = () => transport.stop();
  $("rewind").onclick = () => { const was = transport.playing; transport.halt(); transport.seek(0); if (was) transport.play(); };
  $("speed").onchange = () => { if (transport.playing) { transport.pause(); transport.play(); } };
  document.querySelectorAll("[data-preview]").forEach((btn) => {
    btn.onclick = () => {
      transport.halt();
      const p = byId[btn.dataset.preview];
      transport.stopFn = Vox.playNotes(parts.flatMap((x) => x.notes).concat(p.notes), data.bpm);
    };
  });

  // ------------------------------------------------------------------------ keyboard
  document.addEventListener("keydown", (e) => {
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName))) return;
    if (document.querySelector("dialog[open]")) return;
    const ctrl = e.ctrlKey || e.metaKey, k = e.key;
    let used = true;
    if (k === " ") transport.toggle();
    else if (ctrl && (k === "z" || k === "Z") && !e.shiftKey) history(undo, redo);
    else if (ctrl && (k === "y" || ((k === "z" || k === "Z") && e.shiftKey))) history(redo, undo);
    else if (k === "Home") { transport.halt(); transport.seek(0); }
    else if (k === "Escape" && drag) endDrag(false);
    else if (k === "Escape") select(current, -1);
    else if (ctrl && (k === "=" || k === "+")) stepZoom(1);
    else if (ctrl && k === "-") stepZoom(-1);
    else if (!current) used = false;
    else if (e.altKey && k === "ArrowRight" && selected >= 0) nudge(1);
    else if (e.altKey && k === "ArrowLeft" && selected >= 0) nudge(-1);
    else if (k === "ArrowRight") select(current, Math.min(current.notes.length - 1, selected + 1), true);
    else if (k === "ArrowLeft") select(current, Math.max(0, selected - 1), true);
    else if (selected < 0) used = false;
    else if (e.altKey && e.shiftKey && (k === "ArrowUp" || k === "ArrowDown")) {
      const dir = k === "ArrowUp" ? 1 : -1;
      edit((ns) => { ns[selected].midi = diatonic(ns[selected].midi, dir); }, true);
    }
    else if (k === "ArrowUp") shift(ctrl ? 12 : 1);
    else if (k === "ArrowDown") shift(ctrl ? -12 : -1);
    else if ("34567".includes(k) && k.length === 1) setDur(BASE["34567".indexOf(k)]);
    else if (k === ".") $("dot").click();
    else if (k === "Delete" || k === "Backspace") $("del").click();
    else if (k === "+" || k === "j" || k === "J") joinNext();
    else if (k === "/") splitNote();
    else if (k === "n" || k === "N") insertAfter();
    else if (!ctrl && !e.altKey && /^[a-gA-G]$/.test(k)) setLetter(k.toLowerCase());
    else used = false;
    if (used) e.preventDefault();
  });

  // ------------------------------------------------------------------------ take results
  /*
    Shown once, right after recording in the Studio (recorder.js keeps the server's report in
    sessionStorage): pitch, timing and tone as three readouts in one slim strip, plus the one
    thing to work on next. Timing is split into what a singer can practise separately: early or
    late on average, consistency, and keeping the tempo.
  */
  function takeReport() {
    let r = null;
    try { r = JSON.parse(sessionStorage.getItem("vx-take-report")); sessionStorage.removeItem("vx-take-report"); } catch (e) { r = null; }
    const box = $("take-report");
    if (!r || !box || r.score !== data.score) return;
    const el = (tag, cls, text) => { const x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; };
    const meter = (label, value, pct, sub) => {
      const m = el("div", "vx-takebar-item");
      m.append(el("div", "vx-takebar-label", label));
      const row = el("div", "vx-takebar-row");
      row.append(el("div", "vx-takebar-value vx-mono", value));
      const bar = el("div", "vx-takebar-bar"), fill = el("div");
      fill.style.width = Math.max(0, Math.min(100, pct || 0)) + "%";
      bar.append(fill); row.append(bar);
      m.append(row);
      if (sub) m.append(el("div", "vx-takebar-sub", sub));
      return m;
    };
    const tm = r.timing, tn = r.tone;
    const head = el("div", "vx-takebar-head");
    head.append(el("span", "vx-takebar-title", "This take"));
    head.append(el("span", "vx-takebar-chip", r.latency_ms ? `${r.latency_ms} ms delay subtracted` : "timing not calibrated"));
    const items = el("div", "vx-takebar-items");
    items.append(meter("Pitch", r.pitch == null ? "–" : `${Math.round(r.pitch)}%`, r.pitch, "within 25¢ of a note"));
    items.append(meter("Timing", tm ? Vox.timingLabel(tm.bias_ms) : "–", tm ? tm.perfect : 0,
      tm ? `±${tm.spread_ms} ms · ${Math.abs(tm.drift_ms) < 15 ? "steady tempo" : tm.drift_ms > 0 ? "dragging" : "rushing"}` : "sing 3+ notes"));
    const tu = r.tuning;
    if (tu && tu.take_cents != null) {
      head.append(el("span", "vx-takebar-chip", tu.corrected ? "pitch profile applied" : "pitch not calibrated"));
    }
    items.append(meter("Tone", tn ? `${Math.round(tn.steadiness)}%` : "–", tn ? tn.steadiness : 0,
      tn ? (tn.vibrato ? `vibrato ${tn.vibrato.rate_hz.toFixed(1)} Hz ±${Math.round(tn.vibrato.extent_cents)}¢` : "straight tone") : "hold a note ½ s"));
    let tip;
    if (!r.latency_ms) tip = "Calibrate timing once so speaker delay isn't counted against you.";
    else if (tm && Math.abs(tm.bias_ms) > 50) tip = tm.bias_ms > 0 ? "Behind the click: breathe before the beat, not on it." : "Ahead of the click: let the click lead.";
    else if (tm && tm.spread_ms > 60) tip = "Timing varies note to note: speak the rhythm on “ta” first.";
    else if (r.pitch != null && r.pitch < 70) tip = "Tune long notes against the drone in Practice.";
    else if (tn && tn.steadiness < 70) tip = "Support the breath to the end of each held note.";
    else tip = "Solid take. Edit any note on the staff, or record the next part.";
    const tipBox = el("div", "vx-takebar-tip", tip);
    if (!r.latency_ms) { const a = el("a", null, " Calibrate"); a.href = box.dataset.studioUrl; tipBox.append(a); }
    const close = el("button", "vx-takebar-close", "×");
    close.type = "button"; close.setAttribute("aria-label", "Dismiss");
    close.onclick = () => { box.hidden = true; };
    box.replaceChildren(head, items, tipBox, close);
    box.hidden = false;
  }

  renderSheet();
  refresh();
  showPos(0);
  takeReport();
})();
