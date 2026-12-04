/*
  "What song is this?" on the score editor (AI feature 4).

  - On opening a score that has a sung melody and no song yet, VoxScore asks the server which
    song it might be (melody match against the built-in catalog, then checked AI guesses) and
    asks one at a time: "Were you singing ...?"  Yes = mark this score as a cover of it.
  - The search box finds a song by title, artist or description (Apple's catalog + catalog).
  Results are built with textContent, never innerHTML, so song data can't inject markup.
*/
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const card = $("songcard");
  if (!card || !$("song-search")) return;          // a song is already chosen
  const data = Vox.readJSON("editor-data");
  const URLS = window.VOX_SONG_URLS;
  const ask = $("song-ask"), list = $("song-results");
  const dismissKey = "vx-song-asked-" + data.score;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function art(r) {
    if (r.artwork) {
      const img = el("img", "vx-song-art"); img.src = r.artwork; img.alt = ""; img.width = 64; img.height = 64;
      return img;
    }
    const g = el("div", "vx-song-art vx-song-art--glyph", "\u{1D11E}"); g.setAttribute("aria-hidden", "true");
    return g;
  }

  function badge(r) {
    if (r.via === "melody") return `${r.label} match · ${Math.round(r.confidence * 100)}%`;
    if (r.via === "ai") return r.label || "AI suggestion";
    if (r.source === "catalog") return "Built-in song";
    return "";
  }

  function preview(r) {
    if (!r.preview) return null;
    const a = el("audio", "vx-song-audio"); a.controls = true; a.preload = "none"; a.src = r.preview;
    a.setAttribute("aria-label", "30-second preview");
    return a;
  }

  async function choose(r, btn) {
    btn.disabled = true; btn.textContent = "Saving…";
    try {
      await Vox.postJSON(URLS.choose, { source: r.source, ref: r.ref });
      try { sessionStorage.setItem(dismissKey, "1"); } catch (e) { /* fine */ }
      location.reload();
    } catch (err) {
      btn.disabled = false; btn.textContent = "Try again";
      showNote(list, err.message);
    }
  }

  function showNote(where, text) {
    const p = el("p", "small vx-sub mb-0 mt-1", text);
    where.appendChild(p);
  }

  // ---------------------------------------------------------------- "Were you singing...?"
  function askAbout(results, i) {
    ask.hidden = false; ask.innerHTML = "";
    if (i >= results.length) {
      ask.appendChild(el("p", "mb-0", results.length ? "No problem. Search for the song below and pick it."
                                                       : "I couldn't recognise this one. Search for the song below."));
      $("song-q").focus();
      return;
    }
    const r = results[i];
    const row = el("div", "vx-song-row vx-song-row--ask");
    row.appendChild(art(r));
    const text = el("div", "flex-grow-1");
    const q = el("div", "vx-song-question");
    q.append("Were you singing ", el("strong", "", r.title), "?");
    text.append(q, el("div", "small vx-sub", r.artist + (r.album ? " · " + r.album : "")));
    const b = badge(r); if (b) text.appendChild(el("span", "vx-pill mt-1", b));
    row.appendChild(text);
    const p = preview(r); if (p) row.appendChild(p);
    const yes = el("button", "btn btn-vx", "Yes, that's it"); yes.type = "button";
    const no = el("button", "btn btn-outline-vx", "No"); no.type = "button";
    yes.onclick = () => choose(r, yes);
    no.onclick = () => askAbout(results, i + 1);
    const btns = el("div", "d-flex gap-2"); btns.append(yes, no);
    row.appendChild(btns);
    ask.appendChild(row);
    if (results.length > 1) ask.appendChild(el("div", "small vx-sub mt-1", `Suggestion ${i + 1} of ${results.length}`));
  }

  async function identify() {
    ask.hidden = false; ask.innerHTML = "";
    ask.appendChild(el("p", "mb-0 vx-listening", "Listening back to your melody…"));
    $("song-identify").disabled = true;
    try {
      const r = await Vox.postJSON(URLS.identify, {});
      if (r.note && !r.results.length) { ask.innerHTML = ""; ask.appendChild(el("p", "mb-0", r.note)); return; }
      askAbout(r.results, 0);
      if (r.ai === "unavailable") showNote(ask, "The AI couldn't be reached, so only VoxScore's built-in songs were checked.");
    } catch (err) {
      ask.innerHTML = ""; ask.appendChild(el("p", "mb-0", err.message));
    } finally {
      $("song-identify").disabled = false;
      try { sessionStorage.setItem(dismissKey, "1"); } catch (e) { /* fine */ }
    }
  }

  // ---------------------------------------------------------------- search
  async function search(q) {
    list.innerHTML = "";
    list.appendChild(el("p", "small vx-sub mb-0", "Searching…"));
    let r;
    try {
      const resp = await fetch(URLS.search + "?q=" + encodeURIComponent(q), { headers: { Accept: "application/json" } });
      r = await resp.json();
      if (!resp.ok && !r.results) throw new Error(r.error || "Search failed.");
    } catch (err) {
      list.innerHTML = ""; showNote(list, err.message || "Search failed."); return;
    }
    list.innerHTML = "";
    if (!r.results.length) showNote(list, r.note || r.error || "No songs found. Try the artist's name too.");
    r.results.forEach((s) => {
      const row = el("div", "vx-song-row");
      row.appendChild(art(s));
      const text = el("div", "flex-grow-1");
      text.append(el("div", "fw-semibold", s.title), el("div", "small vx-sub", s.artist + (s.year ? " · " + s.year : "")));
      const b = badge(s); if (b) text.appendChild(el("span", "vx-pill mt-1", b));
      row.appendChild(text);
      const p = preview(s); if (p) row.appendChild(p);
      const pick = el("button", "btn btn-outline-vx btn-sm", "This one"); pick.type = "button";
      pick.onclick = () => choose(s, pick);
      row.appendChild(pick);
      list.appendChild(row);
    });
    if (r.note && r.results.length) showNote(list, r.note);
    if (r.results.some((s) => s.source === "itunes")) showNote(list, "Song info and previews from Apple Music.");
  }

  $("song-search").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("song-q").value.trim();
    if (q) search(q);
  });
  $("song-identify").addEventListener("click", identify);

  // Ask automatically once per score, right after a take.
  let asked = false;
  try { asked = sessionStorage.getItem(dismissKey) === "1"; } catch (e) { /* fine */ }
  if (!asked && data.sungNotes >= data.minNotes) identify();
})();
