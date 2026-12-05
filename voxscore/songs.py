"""
Song recognition from a sung melody ("what am I singing?"), part 1: the built-in catalog.

The catalog holds the opening phrase of well-known PUBLIC-DOMAIN songs (all written before
1929, or traditional), as {midi, dur-in-beats} pairs. Because they are public domain, VoxScore
can also show the original melody next to the user's cover for comparison.

Matching is key- and tempo-independent, with two matchers whose scores are combined:
  * intervals: semitone steps between notes and duration ratios, local alignment
    (Smith-Waterman). Blind to the key by construction.
  * notes after transposition: the notes themselves, trying all 12 keys and ignoring octave
    slips. One wrong note costs one note here instead of two intervals, which helps most with
    singers who misremember a note (query-by-humming systems use both ideas; see
    Dannenberg & Hu, ISMIR 2004).
The user can sing any part of the phrase, in any key, at any speed, with a wrong note or two.

Songs outside the catalog are handled by voxscore/ai/song_search.py (an AI guess, checked
against Apple's music catalog so it can never invent a song).
"""

import math
import re

# (slug, title, credit, melody as (midi, beats)). Opening phrases, mostly written in C.
_RAW = [
    ("twinkle", "Twinkle, Twinkle, Little Star", "Traditional (French melody, 1761)",
     [(60, 1), (60, 1), (67, 1), (67, 1), (69, 1), (69, 1), (67, 2), (65, 1), (65, 1), (64, 1), (64, 1),
      (62, 1), (62, 1), (60, 2)]),
    ("mary-lamb", "Mary Had a Little Lamb", "Traditional (1830)",
     [(64, 1), (62, 1), (60, 1), (62, 1), (64, 1), (64, 1), (64, 2), (62, 1), (62, 1), (62, 2), (64, 1),
      (67, 1), (67, 2)]),
    ("happy-birthday", "Happy Birthday to You", "Mildred & Patty Hill (1893 melody)",
     [(67, .75), (67, .25), (69, 1), (67, 1), (72, 1), (71, 2), (67, .75), (67, .25), (69, 1), (67, 1),
      (74, 1), (72, 2)]),
    ("ode-to-joy", "Ode to Joy", "Ludwig van Beethoven (1824)",
     [(64, 1), (64, 1), (65, 1), (67, 1), (67, 1), (65, 1), (64, 1), (62, 1), (60, 1), (60, 1), (62, 1),
      (64, 1), (64, 1.5), (62, .5), (62, 2)]),
    ("amazing-grace", "Amazing Grace", "Traditional (tune New Britain, 1829)",
     [(62, 1), (67, 2), (71, .5), (67, .5), (71, 2), (69, 1), (67, 2), (64, 1), (62, 2), (62, 1),
      (67, 2), (71, .5), (67, .5), (71, 2), (69, 1), (74, 3)]),
    ("auld-lang-syne", "Auld Lang Syne", "Traditional Scottish",
     [(60, 1), (65, 1.5), (65, .5), (65, 1), (69, 1), (67, 1.5), (65, .5), (67, 1), (69, 1), (65, 1.5),
      (65, .5), (69, 1), (72, 1), (74, 3)]),
    ("jingle-bells", "Jingle Bells", "James Lord Pierpont (1857)",
     [(64, 1), (64, 1), (64, 2), (64, 1), (64, 1), (64, 2), (64, 1), (67, 1), (60, 1.5), (62, .5),
      (64, 4), (65, 1), (65, 1), (65, 1.5), (65, .5), (65, 1), (64, 1), (64, 1), (64, 1)]),
    ("frere-jacques", "Frère Jacques (Brother John)", "Traditional French",
     [(60, 1), (62, 1), (64, 1), (60, 1), (60, 1), (62, 1), (64, 1), (60, 1), (64, 1), (65, 1), (67, 2),
      (64, 1), (65, 1), (67, 2)]),
    ("saints", "When the Saints Go Marching In", "Traditional spiritual",
     [(60, 1), (64, 1), (65, 1), (67, 4), (60, 1), (64, 1), (65, 1), (67, 4), (60, 1), (64, 1), (65, 1),
      (67, 2), (64, 2), (60, 2), (64, 2), (62, 4)]),
    ("row-boat", "Row, Row, Row Your Boat", "Traditional (1852)",
     [(60, 1.5), (60, 1.5), (60, 1), (62, .5), (64, 1.5), (64, 1), (62, .5), (64, 1), (65, .5), (67, 3)]),
    ("london-bridge", "London Bridge Is Falling Down", "Traditional",
     [(67, 1.5), (69, .5), (67, 1), (65, 1), (64, 1), (65, 1), (67, 2), (62, 1), (64, 1), (65, 2),
      (64, 1), (65, 1), (67, 2)]),
    ("silent-night", "Silent Night", "Franz Xaver Gruber (1818)",
     [(67, 1.5), (69, .5), (67, 1), (64, 3), (67, 1.5), (69, .5), (67, 1), (64, 3), (74, 2), (74, 1),
      (71, 3), (72, 2), (72, 1), (67, 3)]),
    ("oh-susanna", "Oh! Susanna", "Stephen Foster (1848)",
     [(60, .5), (62, .5), (64, 1), (67, 1), (67, 1.5), (69, .5), (67, 1), (64, 1), (60, 1.5), (62, .5),
      (64, 1), (64, 1), (62, 1), (60, 1), (62, 3)]),
    ("yankee-doodle", "Yankee Doodle", "Traditional",
     [(60, .5), (60, .5), (62, .5), (64, .5), (60, .5), (64, .5), (62, 1), (60, .5), (60, .5), (62, .5),
      (64, .5), (60, 1), (59, 1)]),
    ("brahms-lullaby", "Lullaby (Wiegenlied)", "Johannes Brahms (1868)",
     [(64, .5), (64, .5), (67, 2), (64, .5), (64, .5), (67, 2), (64, .5), (67, .5), (72, 1), (71, 1.5),
      (69, .5), (69, 1), (67, 1)]),
    ("greensleeves", "Greensleeves", "Traditional English",
     [(57, 1), (60, 2), (62, 1), (64, 1.5), (65, .5), (64, 1), (62, 2), (59, 1), (55, 1.5), (57, .5),
      (59, 1), (60, 2), (57, 1), (57, 1.5), (56, .5), (57, 1), (59, 2), (56, 1), (52, 2)]),
    ("scarborough-fair", "Scarborough Fair", "Traditional English",
     [(62, 2), (62, 1), (69, 2), (69, 1), (64, 1.5), (65, .5), (64, 1), (62, 3), (69, 1), (72, 2),
      (74, 2), (72, 1), (69, 1), (71, 1), (67, 1), (69, 3)]),
    ("joy-to-the-world", "Joy to the World", "Lowell Mason (1839)",
     [(72, 2), (71, 1.5), (69, .5), (67, 3), (65, 1), (64, 2), (62, 2), (60, 3)]),
    ("deck-the-halls", "Deck the Halls", "Traditional Welsh",
     [(67, 1.5), (65, .5), (64, 1), (62, 1), (60, 1), (62, 1), (64, 1), (60, 1), (62, .5), (64, .5),
      (65, .5), (62, .5), (64, 1.5), (62, .5), (60, 1), (59, 1), (60, 2)]),
    ("old-macdonald", "Old MacDonald Had a Farm", "Traditional (1917)",
     [(67, 1), (67, 1), (67, 1), (62, 1), (64, 1), (64, 1), (62, 2), (71, 1), (71, 1), (69, 1), (69, 1),
      (67, 3)]),
    ("itsy-bitsy-spider", "The Itsy Bitsy Spider", "Traditional",
     [(55, .5), (60, 1), (60, .5), (60, 1), (62, .5), (64, 1.5), (64, 1), (64, .5), (62, 1), (60, .5),
      (62, 1), (64, .5), (60, 1.5)]),
    ("ball-game", "Take Me Out to the Ball Game", "Albert Von Tilzer (1908)",
     [(60, 2), (72, 1), (69, 1), (67, 1), (64, 1), (67, 3), (62, 3), (60, 2), (72, 1), (69, 1), (67, 1),
      (64, 1), (67, 3)]),
    ("sakura", "Sakura Sakura", "Traditional Japanese",
     [(69, 1), (69, 1), (71, 2), (69, 1), (69, 1), (71, 2), (69, 1), (71, 1), (72, 1), (71, 1), (69, 1),
      (71, .5), (69, .5), (65, 2)]),
    ("hot-cross-buns", "Hot Cross Buns", "Traditional",
     [(64, 1), (62, 1), (60, 2), (64, 1), (62, 1), (60, 2), (60, .5), (60, .5), (60, .5), (60, .5),
      (62, .5), (62, .5), (62, .5), (62, .5), (64, 1), (62, 1), (60, 2)]),
    ("merry-christmas", "We Wish You a Merry Christmas", "Traditional English",
     [(55, 1), (60, 1), (60, .5), (62, .5), (60, .5), (59, .5), (57, 1), (57, 1), (57, 1), (62, 1),
      (62, .5), (64, .5), (62, .5), (60, .5), (59, 1), (55, 1), (55, 1), (64, 1), (64, .5), (65, .5),
      (64, .5), (62, .5), (60, 1), (57, 1)]),
    ("camptown-races", "Camptown Races", "Stephen Foster (1850)",
     [(67, .5), (67, .5), (64, .5), (67, .5), (69, .5), (67, .5), (64, 1), (64, .5), (62, 1.5),
      (64, .5), (62, 1.5)]),
]


def _notes(melody):
    out, t = [], 0.0
    for midi, dur in melody:
        out.append({"midi": midi, "start": t, "dur": float(dur)})
        t += dur
    return out


CATALOG = [{"slug": s, "title": t, "credit": c, "notes": _notes(m)} for s, t, c, m in _RAW]
BY_SLUG = {song["slug"]: song for song in CATALOG}


def get(slug):
    return BY_SLUG.get(slug)


# ----------------------------------------------------------------------------- matching

MIN_NOTES = 4          # fewer sung notes than this is too little to recognise anything
LIKELY, POSSIBLE = 0.72, 0.5
AGREE = 0.6            # "Likely" also needs BOTH matchers to score at least this
AGREE_SHORT = 0.7      # ... or this, for phrases of fewer than 8 notes


def collapse_repeats(notes):
    """
    Merge runs of the same pitch into one note ("E E E" -> one long E). A repeated note is
    easy to merge or split by accident when singing or transcribing, so recognition compares
    melodies without them; the shape of the tune is in its changes of pitch.
    """
    out = []
    for n in notes:
        if out and round(n["midi"]) == round(out[-1]["midi"]):
            out[-1] = {**out[-1], "dur": n["start"] + n["dur"] - out[-1]["start"]}
        else:
            out.append(dict(n))
    return out


def _features(notes):
    """(interval, log duration ratio) between each pair of neighbouring notes."""
    feats = []
    for a, b in zip(notes, notes[1:]):
        step = max(-12, min(12, round(b["midi"] - a["midi"])))
        ratio = math.log2(max(b["dur"], 0.05) / max(a["dur"], 0.05))
        feats.append((step, ratio))
    return feats


def _pair_score(q, s):
    dq, ds = abs(q[0] - s[0]), abs(q[1] - s[1])
    if dq == 0:
        pitch = 2.0
    elif dq == 1:
        pitch = 0.6          # a semitone slip
    elif dq == 12:
        pitch = 0.8          # an octave jump (the pitch detector or the singer changing octave)
    elif dq == 2 and (q[0] == 0) == (s[0] == 0):
        pitch = -0.3         # right direction, wrong size
    else:
        pitch = -2.0
    rhythm = 0.4 if ds < 0.35 else (0.0 if ds < 1.0 else -0.3)
    return pitch + rhythm


GAP = -1.4


def align(query, song_notes):
    """
    Best local alignment of the sung intervals against a song's intervals.
    Returns (score 0-1, query span (i0, i1), song span (j0, j1), matched pairs [(qi, sj)]).
    Indexes are NOTE indexes (interval k lies between notes k and k+1).
    """
    q, s = _features(query), _features(song_notes)
    if not q or not s:
        return 0.0, None, None, []
    n, m = len(q), len(s)
    H = [[0.0] * (m + 1) for _ in range(n + 1)]
    back = [[0] * (m + 1) for _ in range(n + 1)]   # 0 stop, 1 diag, 2 up (gap in song), 3 left
    best, bi, bj = 0.0, 0, 0
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            options = (0.0, H[i - 1][j - 1] + _pair_score(q[i - 1], s[j - 1]),
                       H[i - 1][j] + GAP, H[i][j - 1] + GAP)
            k = max(range(4), key=options.__getitem__)
            H[i][j], back[i][j] = options[k], k
            if H[i][j] > best:
                best, bi, bj = H[i][j], i, j
    pairs, i, j = [], bi, bj
    while i > 0 and j > 0 and back[i][j]:
        k = back[i][j]
        if k == 1:
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif k == 2:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    # Normalise by the best possible score for the shorter of the two melodies.
    perfect = 2.4 * min(n, m)
    return min(1.0, best / perfect), (i, bi), (j, bj), pairs


def _note_features(notes):
    """(MIDI note, log duration relative to the melody's median note) for each note."""
    durs = [max(float(n["dur"]), 0.05) for n in notes]
    med = sorted(durs)[len(durs) // 2]
    return [(round(n["midi"]), math.log2(d / med)) for n, d in zip(notes, durs)]


def _note_pair_score(q, s, shift):
    # Distance in semitones after moving the song into the singer's key, ignoring octaves
    # (a singer, or the pitch detector, jumping an octave is still the same note).
    d = (q[0] - s[0] - shift) % 12
    d = min(d, 12 - d)
    pitch = 2.0 if d == 0 else (0.5 if d == 1 else -2.0)
    dr = abs(q[1] - s[1])
    rhythm = 0.4 if dr < 0.4 else (0.0 if dr < 1.0 else -0.3)
    return pitch + rhythm


def align_notes(query, song_notes):
    """
    Note-by-note local alignment after trying all 12 transpositions (the singer's key against the
    song's). The interval matcher (align) is blind to the key by design, but one wrong note spoils
    TWO intervals; here it costs one note, which is why query-by-humming systems often search
    over transpositions instead (Dannenberg & Hu 2004 compare both). Returns (score 0-1, shift).
    """
    q, s = _note_features(query), _note_features(song_notes)
    if len(q) < 2 or len(s) < 2:
        return 0.0, 0
    n, m = len(q), len(s)
    best_all, best_shift = 0.0, 0
    for shift in range(12):
        prev = [0.0] * (m + 1)
        best = 0.0
        for i in range(1, n + 1):
            cur = [0.0] * (m + 1)
            for j in range(1, m + 1):
                v = max(0.0, prev[j - 1] + _note_pair_score(q[i - 1], s[j - 1], shift),
                        prev[j] + GAP, cur[j - 1] + GAP)
                cur[j] = v
                if v > best:
                    best = v
            prev = cur
        if best > best_all:
            best_all, best_shift = best, shift
    # One fewer note than intervals would make short queries look stronger: normalise on the
    # same footing as align() (intervals = notes - 1).
    perfect = 2.4 * min(n, m)
    return min(1.0, best_all / perfect), best_shift


def compare(sung, song_notes):
    """
    How a cover lines up with the original melody: the matched note pairs, how many sung notes
    hit the original pitch (after moving the original into the singer's key), and the transposition.
    """
    score, qspan, sspan, pairs = align(sung, song_notes)
    if not pairs:
        return {"score": 0.0, "matched": 0, "exact": 0, "transpose": 0, "sung_start": 0, "song_start": 0}
    # Interval k joins notes k and k+1, so the matched NOTES are the interval ends.
    note_pairs = sorted({(qi, sj) for qi, sj in pairs} | {(qi + 1, sj + 1) for qi, sj in pairs})
    diffs = sorted(sung[qi]["midi"] - song_notes[sj]["midi"] for qi, sj in note_pairs)
    transpose = diffs[len(diffs) // 2]
    exact = sum(1 for qi, sj in note_pairs if round(sung[qi]["midi"] - song_notes[sj]["midi"]) == transpose)
    return {"score": round(score, 3), "matched": len(note_pairs), "exact": exact, "transpose": int(transpose),
            "sung_start": note_pairs[0][0], "song_start": note_pairs[0][1]}


_COLLAPSED = {}


def identify(notes, limit=3):
    """Catalog songs whose melody matches the sung notes, best first: [{slug, title, credit, confidence}]."""
    notes = [n for n in notes if isinstance(n, dict) and "midi" in n]
    if len(notes) < MIN_NOTES:
        return []
    query = collapse_repeats(notes)
    if len(query) < MIN_NOTES - 1:
        return []
    results = []
    for song in CATALOG:
        by_interval = align(query, _COLLAPSED[song["slug"]])[0]
        by_note = align_notes(query, _COLLAPSED[song["slug"]])[0]
        score = max(by_interval, by_note)
        if score >= POSSIBLE:
            # Short phrases match by chance more easily, so they need closer agreement.
            agree = AGREE if len(query) >= 8 else AGREE_SHORT
            likely = score >= LIKELY and min(by_interval, by_note) >= agree
            results.append({"slug": song["slug"], "title": song["title"], "credit": song["credit"],
                            "confidence": round(score, 3),
                            "label": "Likely" if likely else "Possible"})
    results.sort(key=lambda r: -r["confidence"])
    return results[:limit]


_COLLAPSED.update({song["slug"]: collapse_repeats(song["notes"]) for song in CATALOG})


_WORD = re.compile(r"[a-z0-9]+")


def search_text(query, limit=5):
    """Catalog songs whose title or credit contains the words typed."""
    words = _WORD.findall((query or "").lower())
    if not words:
        return []
    hits = []
    for song in CATALOG:
        hay = (song["title"] + " " + song["credit"]).lower()
        found = sum(1 for w in words if w in hay)
        if found and found >= max(1, len(words) // 2):
            hits.append((found, song))
    hits.sort(key=lambda h: -h[0])
    return [{"slug": s["slug"], "title": s["title"], "credit": s["credit"]} for _, s in hits[:limit]]


def reference_part_notes(sung, slug):
    """
    The original melody moved into the singer's key and lined up with where they started
    singing it, ready to save as a reference part under their own.
    """
    song = get(slug)
    if not song or not sung:
        return []
    c = compare(sung, song["notes"])
    if not c["matched"]:
        return []
    offset = sung[c["sung_start"]]["start"] - song["notes"][c["song_start"]]["start"]
    out = []
    for n in song["notes"]:
        start = n["start"] + offset
        if start < 0:
            continue
        midi = n["midi"] + c["transpose"]
        if 21 <= midi <= 108:
            out.append({"midi": midi, "start": round(start, 4), "dur": n["dur"]})
    return out
