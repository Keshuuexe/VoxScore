"""
Music logic, in plain Python with no audio libraries, so every piece is unit-testable.

The browser does the real-time part: static/js/audio.js detects the pitch of the microphone
about 60 times a second (older clients: 30) and sends a list of frames to the server:

    [{"t": 0.031, "f": 196.2}, {"t": 0.064, "f": 0}, ...]     t in seconds, f in Hz (0 = silence)

This module turns those frames into music:

    frames_to_notes()   pitch frames -> notes snapped to the beat grid ("transcription")
    estimate_key()      notes -> "G major" (Krumhansl-Schmuckler key finding)
    notes_to_abc()      notes -> ABC notation, which abcjs draws as sheet music in the browser
    pitch_accuracy(), rhythm_accuracy(), tone_stability()   the live-feedback scores
    tone_report()       steadiness with vibrato set aside, plus vibrato rate / extent
    timing_report()     early/late, consistency and tempo drift of a take, in milliseconds
    notes_to_musicxml(), notes_to_midi()   exports for MuseScore, Sibelius, Dorico, DAWs
    harmony_line()      the rule-based harmony used when the AI assistant is off or unavailable

A note everywhere in VoxScore is {"midi": int, "start": float, "dur": float}, start and dur in
beats from the first downbeat.
"""

import math
import statistics

NOTE_NAMES_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
NOTE_NAMES_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]

MIN_MIDI, MAX_MIDI = 21, 108          # piano range; anything outside is a detection error
MIN_VOICE_HZ, MAX_VOICE_HZ = 60, 1400  # generous human singing range
MAX_NOTES = 512


# ------------------------------------------------------------------------------ pitch basics

def freq_to_midi(freq):
    """Fractional MIDI number for a frequency: 440 Hz -> 69.0, 466.16 Hz -> 70.0."""
    return 69 + 12 * math.log2(freq / 440.0)


def midi_to_freq(midi):
    return 440.0 * 2 ** ((midi - 69) / 12)


def midi_to_name(midi, flats=False):
    """60 -> 'C4', 61 -> 'C#4' (or 'Db4' with flats=True)."""
    midi = int(round(midi))
    names = NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP
    return f"{names[midi % 12]}{midi // 12 - 1}"


def nearest_note(freq):
    """(nearest MIDI note, cents off it) for a frequency. +cents = sharp."""
    m = freq_to_midi(freq)
    nearest = int(round(m))
    return nearest, round((m - nearest) * 100, 1)


def _voiced(frames):
    out = []
    for fr in frames or []:
        try:
            t, f = float(fr["t"]), float(fr["f"])
        except (KeyError, TypeError, ValueError):
            continue
        if MIN_VOICE_HZ <= f <= MAX_VOICE_HZ and t >= 0:
            out.append((t, f))
    return out


# ---------------------------------------------------------------------------- transcription

def _frames(frames):
    """Clean (t, f, a) tuples sorted by time; f = 0 for silence or noise, a = loudness or None."""
    out = []
    for fr in frames or []:
        try:
            t, f = float(fr["t"]), float(fr["f"])
        except (KeyError, TypeError, ValueError):
            continue
        if t < 0:
            continue
        try:
            a = float(fr["a"]) if fr.get("a") is not None else None
        except (TypeError, ValueError):
            a = None
        out.append((t, f if MIN_VOICE_HZ <= f <= MAX_VOICE_HZ else 0.0, a))
    return sorted(out)


def frame_step(frames):
    """Seconds between pitch frames: the median gap between frames (0.033 for old clients)."""
    times = [t for t, _, _ in _frames(frames)]
    gaps = [b - a for a, b in zip(times, times[1:]) if 0 < b - a < 0.1]
    return statistics.median(gaps) if len(gaps) >= 3 else 0.033


def _segments(frames, max_gap=None, split_semitones=0.8, min_len=0.08, dip_ratio=0.55,
              noisy_len=0.15, noisy_spread=0.7, with_times=False):
    """
    Group frames into held notes: (start_s, end_s, midi_floats).

    A new note starts when:
      * there is a silence longer than max_gap: 75 ms at ~60 frames a second, 120 ms for older
        30-frame clients, where one dropped frame alone already leaves a 66 ms hole. Measured on
        the simulated-singer set, 75 ms at 60 fps separates re-sung notes far better (clean
        note F1 92.0 -> 96.5, typical 88.6 -> 94.2, messy 67.2 -> 70.8), or
      * the pitch moves more than split_semitones from the current note for two frames in a row
        (one stray frame is usually a detection glitch, not a new note), or
      * the singer RE-SINGS the same pitch: the loudness `a` suddenly drops below dip_ratio of
        the note's recent level, then comes back. Without this, two Gs sung in a row
        ("Twinkle, Twinkle") merge into one long G. Frames from older clients have no `a`,
        and then this rule simply does not apply.
    Segments shorter than min_len are dropped, and so are short ones whose pitch wanders by
    more than noisy_spread semitones: those are noise (a breath, a consonant), not a sung note.
    All durations are in seconds, so the rules work the same at 30 or 60 frames a second.
    with_times=True adds the frame times: (start_s, end_s, midi_floats, times).
    """
    clean = _frames(frames)
    voiced_idx = [k for k, (_, f, _) in enumerate(clean) if f]
    # A jump must be confirmed by the next voiced frames covering ~33 ms (one frame at 30 fps,
    # two at 60 fps), so a glitch is ignored for the same length of time at any frame rate.
    step = frame_step(frames)
    confirm = max(1, round(0.033 / step))
    if max_gap is None:
        max_gap = 0.075 if step < 0.025 else 0.12
    next_voiced = {}
    for pos, a_i in enumerate(voiced_idx):
        ahead = voiced_idx[pos + 1:pos + 1 + confirm]
        if len(ahead) == confirm:
            next_voiced[a_i] = ahead

    segments, current, levels = [], [], []
    dipped = False
    for k, (t, f, a) in enumerate(clean):
        # A sudden drop in loudness inside a note marks a possible re-articulation.
        if current and a is not None and len(levels) >= 3:
            ref = statistics.median(levels[-8:])
            if a < dip_ratio * ref:
                dipped = True
                continue
        if not f:
            continue
        m = freq_to_midi(f)
        if not current:
            current, levels, dipped = [(t, m)], ([a] if a is not None else []), False
            continue
        gap = t - current[-1][0]
        center = statistics.median(x[1] for x in current)
        jumped = abs(m - center) > split_semitones
        if jumped and k in next_voiced:
            # Only split if the NEXT voiced frame(s) agree with the jump.
            for j in next_voiced[k]:
                m_next = freq_to_midi(clean[j][1])
                if not (abs(m_next - center) > split_semitones and abs(m_next - m) <= split_semitones):
                    jumped = False
                    break
        if gap > max_gap or jumped or dipped:
            segments.append(current)
            current, levels = [(t, m)], ([a] if a is not None else [])
        elif abs(m - center) > split_semitones:
            pass  # a single stray frame: ignore it
        else:
            current.append((t, m))
            if a is not None:
                levels.append(a)
        dipped = False
    if current:
        segments.append(current)

    out = []
    for seg in segments:
        length = seg[-1][0] + step - seg[0][0]
        if length < min_len:
            continue
        midis = [x[1] for x in seg]
        if length < noisy_len and len(midis) > 1 and statistics.pstdev(midis) > noisy_spread:
            continue
        if with_times:
            out.append((seg[0][0], seg[-1][0] + step, midis, [x[0] for x in seg]))
        else:
            out.append((seg[0][0], seg[-1][0] + step, midis))
    return out


# ------------------------------------------------------------- key-aware note decoding
#
# Fast singing is hard to write down note by note: the voice glides between pitches, so the
# frames in between land on notes nobody meant to sing, and short notes are only a few frames
# long. Voice-to-MIDI tools such as Vochlea's Dubler 2 handle this with key/scale "stickiness":
# the pitch is pulled toward the notes that make sense in the chosen key. VoxScore does the same
# with a Viterbi decoder (an HMM, as in Ryynänen & Klapuri's singing transcription and Tony's
# note model), which picks the most likely sequence of notes for a whole phrase at once from:
#   * how close each frame's pitch is to each note (a Gaussian in cents, capped so a stray
#     octave error costs little),
#   * whether the note is in the key (scale notes are preferred; a chromatic note is still
#     chosen when it is clearly and steadily sung),
#   * whether it is a chord tone of the other parts sounding at that moment (when recording
#     a part over an arrangement),
#   * a cost for changing note (the "stickiness": vibrato and glides don't flicker between
#     notes), slightly higher for bigger leaps.
# Costs are per second, so the decoder behaves the same at 30 or 60 frames a second.

DECODER = {
    "sigma": 0.32,        # semitones: how far a sung frame typically strays from its note
    "cap": 6.0,           # most a single frame can cost (octave errors, consonants)
    "scale_cost": 1.6,    # extra per frame (at 60 fps) for a note outside the key
    "chord_bonus": 0.6,   # less per frame for a chord tone of the other parts
    "switch_cost": 7.0,   # changing note
    "leap_cost": 0.15,    # extra per semitone of the leap
    "min_note": 0.05,     # seconds: shorter "notes" are glides and are merged into a neighbour
    "scoop_note": None,   # seconds: a note this short that under/overshoots the next is a scoop
    "transition_weight": 0.3,   # how much a frame in a scoop or slide counts (stable frames = 1)
    "transition_window": 0.10,  # seconds of steady pitch looked at on each side of a frame
    "transition_step": 0.6,     # semitones the steady pitch must move for it to be a transition
    "onset_at_scoop": True,     # start a note where the scoop into it began
}


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return (xs[n // 2] + xs[(n - 1) // 2]) / 2 if n else None


def transition_mask(times, midis, window=0.10, min_step=0.6):
    """
    Which frames are the voice MOVING between notes (a scoop, a slide, a fall-off) rather than
    sitting on one: the "attack" part of the note model in Tony / pYIN note tracking (Mauch et
    al. 2015), where every note is an attack followed by a stable part.

    A frame is a transition when the steady pitch just before it and just after it (medians over
    `window` seconds) differ by at least `min_step` semitones and the frame lies between them,
    away from both, and the step is large next to the wobble inside those stretches. Vibrato
    wobbles around one centre, so it is never a transition. At the very start of a run, frames heading toward the first steady
    pitch (a scoop from silence) count too, and so do frames falling away at the end.
    """
    n = len(midis)
    mask = [False] * n
    if n < 5:
        return mask
    gap = 0.012
    j0 = j1 = 0
    for i in range(n):
        t = times[i]
        before = [m for tt, m in zip(times[max(0, i - 40):i], midis[max(0, i - 40):i]) if t - window <= tt < t - gap]
        after = [m for tt, m in zip(times[i + 1:i + 41], midis[i + 1:i + 41]) if t + gap < tt <= t + window]
        if len(before) >= 2 and len(after) >= 2:
            a, b = _median(before), _median(after)
            m = midis[i]
            # Between two STEADY stretches: the step must be big next to the wobble on either
            # side, which is what tells a slide from the rising half of a vibrato cycle.
            wobble = _median([abs(x - a) for x in before]) + _median([abs(x - b) for x in after])
            if abs(b - a) >= max(min_step, 2.5 * wobble) and min(a, b) - 0.25 <= m <= max(a, b) + 0.25 \
                    and min(abs(m - a), abs(m - b)) >= 0.2:
                mask[i] = True
    # Run start: frames gliding toward the first steady pitch.
    first = [m for tt, m in zip(times, midis) if times[0] + window <= tt <= times[0] + 2 * window]
    if len(first) >= 2:
        target = _median(first)
        for i in range(n):
            if times[i] - times[0] > 1.5 * window or abs(midis[i] - target) < 0.35:
                break
            mask[i] = True
    # Run end: frames falling away from the last steady pitch (a release).
    last = [m for tt, m in zip(times, midis) if times[-1] - 2 * window <= tt <= times[-1] - window]
    if len(last) >= 2:
        target = _median(last)
        for i in range(n - 1, -1, -1):
            if times[-1] - times[i] > 1.5 * window or abs(midis[i] - target) < 0.35:
                break
            mask[i] = True
    return mask


def _runs(frames, max_gap=None, dip_ratio=0.55):
    """
    Voiced stretches split only where the singer stopped (a silence longer than max_gap) or
    re-sang (a sudden dip in loudness, as in _segments). Pitch changes are left to the decoder.
    Returns [(times, midis)].
    """
    clean = _frames(frames)
    step = frame_step(frames)
    if max_gap is None:
        max_gap = 0.075 if step < 0.025 else 0.12
    runs, cur_t, cur_m, levels, dipped = [], [], [], [], False
    for t, f, a in clean:
        if cur_t and a is not None and len(levels) >= 3:
            if a < dip_ratio * statistics.median(levels[-8:]):
                dipped = True
                continue
        if not f:
            continue
        if cur_t and (t - cur_t[-1] > max_gap or dipped):
            runs.append((cur_t, cur_m))
            cur_t, cur_m, levels = [], [], []
        cur_t.append(t)
        cur_m.append(freq_to_midi(f))
        if a is not None:
            levels.append(a)
        dipped = False
    if cur_t:
        runs.append((cur_t, cur_m))
    out = []
    for times, midis in runs:
        length = times[-1] + step - times[0]
        if length < 0.06:
            continue
        if length < 0.3 and len(midis) > 2:
            # Noise (a breath, a consonant) jumps around frame to frame; a sung run is smooth.
            jumps = sum(abs(b - a) > 1.5 for a, b in zip(midis, midis[1:]))
            if jumps / (len(midis) - 1) > 0.5:
                continue
        out.append((times, midis))
    return out


def _decode_run(times, midis, key_pcs, chord_at=None, params=None):
    """Viterbi over one run: [(start_s, end_s, midi)] notes."""
    p = dict(DECODER, **(params or {}))
    step = frame_step([{"t": t, "f": 440} for t in times]) if len(times) > 3 else 0.033
    w = step / (1 / 60)                          # per-second costs: a 30 fps frame counts double
    ordered = sorted(midis)
    lo = int(math.floor(ordered[len(ordered) // 20])) - 1
    hi = int(math.ceil(ordered[-1 - len(ordered) // 20])) + 1
    states = list(range(max(MIN_MIDI, lo), min(MAX_MIDI, hi) + 1))
    n_s = len(states)
    two_sig2 = 2 * p["sigma"] ** 2
    prior = [0.0 if s % 12 in key_pcs else p["scale_cost"] for s in states]
    moving = transition_mask(times, midis, p["transition_window"], p["transition_step"])

    def emission(i):
        m = midis[i]
        chord = chord_at(times[i]) if chord_at else None
        # A frame in a scoop or slide says little about WHICH note is meant: it counts for little,
        # so the steady part of each note decides its pitch and a scoop can't become a note.
        wt = w * (p["transition_weight"] if moving[i] else 1.0)
        out = []
        for k, s in enumerate(states):
            c = min((m - s) ** 2 / two_sig2, p["cap"]) + prior[k]
            if chord and s % 12 in chord:
                c -= p["chord_bonus"]
            out.append(c * wt)
        return out

    cost = emission(0)
    back = []
    for i in range(1, len(midis)):
        e = emission(i)
        new, ptr = [], []
        for k in range(n_s):
            best, arg = cost[k], k                # staying on the same note is free
            for j in range(n_s):
                if j != k:
                    c = cost[j] + p["switch_cost"] + p["leap_cost"] * abs(states[k] - states[j])
                    if c < best:
                        best, arg = c, j
            new.append(best + e[k])
            ptr.append(arg)
        cost = new
        back.append(ptr)
    k = min(range(n_s), key=lambda j: cost[j])
    path = [k]
    for ptr in reversed(back):
        k = ptr[k]
        path.append(k)
    path.reverse()

    # Group frames into notes, then fold glides (too short to be notes) into a neighbour.
    segs = []
    for i, k in enumerate(path):
        if segs and segs[-1][2] == states[k]:
            segs[-1][1] = i
        else:
            segs.append([i, i, states[k]])
    # A scoop or slide belongs to the note it is heading for: singers start it ON the beat, so the
    # new note begins where the movement began (this keeps the rhythm right).
    # Only frames that have left the previous note and keep heading toward the new one move:
    # a vibrato wobble at the end of the previous note never does.
    for k in range(1, len(segs) if p["onset_at_scoop"] else 1):
        a = segs[k][0]
        direction = 1 if segs[k][2] > segs[k - 1][2] else -1
        while (a - 1 > segs[k - 1][0] and moving[a - 1]
               and (midis[a] - midis[a - 1]) * direction > 0.02
               and (segs[k][2] - midis[a - 1]) * direction > 0
               and abs(midis[a - 1] - segs[k - 1][2]) > 0.35):     # has left the previous note
            a -= 1
        segs[k - 1][1], segs[k][0] = a - 1, a
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for idx, (a, b, s) in enumerate(segs):
            if times[b] + step - times[a] >= p["min_note"]:
                continue
            if idx == 0:
                target = 1
            elif idx == len(segs) - 1:
                target = idx - 1
            else:
                target = idx - 1 if abs(segs[idx - 1][2] - s) <= abs(segs[idx + 1][2] - s) else idx + 1
            t_seg = segs[target]
            t_seg[0], t_seg[1] = min(t_seg[0], a), max(t_seg[1], b)
            del segs[idx]
            # Merge neighbours that now hold the same note.
            merged = []
            for sg in segs:
                if merged and merged[-1][2] == sg[2]:
                    merged[-1][1] = sg[1]
                else:
                    merged.append(sg)
            segs = merged
            changed = True
            break
    # Scoops and overshoots: singers often dip below a note (or overshoot it) on the way in, e.g.
    # C -> (Bb) -> B. A short note that lies PAST the next note, on the opposite side from where
    # the voice came from, within a whole tone, is that approach, not a note: fold it into the
    # next one. A genuine neighbour figure (C -> B -> C) is left alone because it returns.
    if p["scoop_note"]:
        out = []
        for idx, (a, b, s) in enumerate(segs):
            nxt = segs[idx + 1] if idx + 1 < len(segs) else None
            prev = out[-1] if out else None
            short = times[b] + step - times[a] < p["scoop_note"]
            if short and nxt and abs(s - nxt[2]) <= 2 and s != nxt[2]:
                side = (s - nxt[2]) * ((prev[2] - nxt[2]) if prev else 0)
                if side < 0 or (prev is None and a == 0):
                    nxt[0] = a                         # the next note starts where the scoop began
                    continue
            out.append([a, b, s])
        segs = out
    return [(times[a], times[b] + step, s) for a, b, s in segs]


def best_scale(share):
    """The major-scale pitch-class set (7 notes) covering the largest share of the singing."""
    best, best_cov = None, -1.0
    for tonic in range(12):
        pcs = [(tonic + st) % 12 for st in (0, 2, 4, 5, 7, 9, 11)]
        cov = sum(share[pc] for pc in pcs)
        if cov > best_cov + 1e-9:
            best, best_cov = pcs, cov
    return best


def p_share(x):
    """Share-of-singing thresholds (a function so tests and tuning can see one place)."""
    return x


def decode_notes(frames, key_name=None, chord_at=None, params=None):
    """
    Key-aware transcription to notes in seconds: [(start_s, end_s, midi)], plus the key used.
    key_name: the key the user chose, or None to estimate it from a quick first pass.
    chord_at(t_seconds) -> set of pitch classes sounding in the other parts, or None.
    """
    # A quick first pass: which pitch classes does this take actually hold, and for how long?
    rough = [{"midi": int(round(statistics.median(m))), "dur": e - s} for s, e, m in _segments(frames)]
    weight = [0.0] * 12
    for n in rough:
        weight[n["midi"] % 12] += n["dur"]
    total = sum(weight) or 1.0
    share = [w / total for w in weight]
    if key_name:
        # The user's key, plus any chromatic note they clearly hold (a deliberate accidental).
        key_pcs = set(scale_pitch_classes(key_name)) | {pc for pc in range(12) if share[pc] >= p_share(0.10)}
    else:
        # No key chosen: short melodies often fool key-finding (Bb major read as C minor), so the
        # scale is the 7-note major/minor scale that covers the most of what was SUNG (relative
        # major and minor share one), plus any note held for 10%+ of the take. Glides between
        # notes are too brief to count. The key name is still estimated for the score.
        key_name = estimate_key(rough) or "C major"
        key_pcs = set(best_scale(share)) | {pc for pc in range(12) if share[pc] >= p_share(0.10)}
    key_pcs = key_pcs or set(scale_pitch_classes(key_name))
    notes = []
    for times, midis in _runs(frames):
        notes.extend(_decode_run(times, midis, key_pcs, chord_at, params))
    return notes, key_name


def chord_lookup(parts, bpm, count_in_beats=0):
    """chord_at(t) for decode_notes: pitch classes the other parts sound at time t (seconds)."""
    spb = 60.0 / bpm
    flat = [(float(n["start"]), float(n["start"]) + float(n["dur"]), int(n["midi"]) % 12)
            for part in parts or [] for n in part]
    if not flat:
        return None

    def chord_at(t):
        beat = t / spb - count_in_beats
        return {pc for s, e, pc in flat if s <= beat < e} or None
    return chord_at


def frames_to_notes(frames, bpm, beats_per_bar=4, beat_unit=4, count_in_beats=0, grid=None,
                    legato=True, breath_beats=1.0, method="key", key_name=None, context=None,
                    decoder_params=None, singer=None):
    """
    Transcribe pitch frames into notes on the beat grid.

    `t` in the frames counts from the moment recording started, including any count-in bar,
    so count_in_beats is subtracted to put beat 0 on the first downbeat the user sang on.
    The grid is a sixteenth note by default (0.25 of a quarter-note beat).

    Breaths: singers breathe by cutting a held note short, which used to be written as a shorter
    note plus a rest. A silent gap of up to `breath_beats` after a note is treated as a breath,
    and the note is held through it. The Studio lets the user choose 1 beat (default), half a
    beat, or 0 = write every gap longer than a sixteenth as a rest.

    legato=False turns off gap filling entirely; it exists only so
    `manage.py evaluate_transcription` can measure the rule's effect (before vs after).

    method="key" (default) decodes notes with decode_notes(): key-aware, built for fast singing,
    using key_name if the user chose one and context = the other parts' notes (chord tones).
    method="classic" is the first version (median pitch of each segment), kept for comparison.
    singer = the user's pitch profile (see SINGER PROFILE below): their habitual sharpness or
    flatness in each register is taken out before decoding, and their scoops set how long a
    transition the decoder expects.
    """
    if bpm <= 0:
        raise ValueError("Tempo must be positive.")
    sec_per_beat = 60.0 / bpm
    if grid is None:
        grid = 0.25 * beat_unit / 4  # one sixteenth, expressed in beats
    fill = max(grid, float(breath_beats)) if legato else 0.0
    if singer:
        frames = correct_for_singer(frames, singer)
    notes = []
    if method == "classic":
        found = [(s, e, int(round(statistics.median(m)))) for s, e, m in _segments(frames)]
    else:
        chord_at = chord_lookup(context, bpm, count_in_beats) if context else None
        # Tempo-aware stickiness: the shortest note worth writing is ~40% of a sixteenth, so a
        # slow singer's scoop into a note is folded in, while fast runs keep their short notes.
        sixteenth = grid * sec_per_beat
        params = {"min_note": max(DECODER["min_note"], 0.4 * sixteenth),
                  "scoop_note": 0.75 * sixteenth,
                  # Look ~60% of a sixteenth either side for steady pitch (50-100 ms), longer for
                  # a singer whose scoops are known to be slow.
                  "transition_window": max(0.05, min(0.1, 0.6 * sixteenth),
                                           min(0.15, (singer or {}).get("scoop_ms", 0) / 1000 * 0.8))}
        if singer and singer.get("spread", 0) > 25:
            params["sigma"] = 0.4                  # a less steady voice: be more tolerant per frame
        params.update(decoder_params or {})
        found, _ = decode_notes(frames, key_name, chord_at, params)
    for start_s, end_s, midi in found:
        if not MIN_MIDI <= midi <= MAX_MIDI:
            continue
        start = start_s / sec_per_beat - count_in_beats
        end = end_s / sec_per_beat - count_in_beats
        if end <= 0:
            continue  # sung during the count-in
        q_start = max(0.0, round(start / grid) * grid)
        q_end = round(end / grid) * grid
        dur = max(grid, q_end - q_start)
        notes.append({"midi": midi, "start": round(q_start, 4), "dur": round(dur, 4),
                      "raw_start": round(start, 4)})
    # Snapping can make neighbours overlap: shorten the earlier note, drop it if nothing is left.
    # A short gap (a breath or a consonant) is held over by the earlier note, as above.
    cleaned = []
    for n in sorted(notes, key=lambda n: n["start"]):
        if cleaned:
            prev = cleaned[-1]
            gap = n["start"] - (prev["start"] + prev["dur"])
            if gap < 0 or (0 < gap <= fill + 1e-9):
                prev["dur"] = round(n["start"] - prev["start"], 4)
                if prev["dur"] <= 0:
                    cleaned.pop()
        cleaned.append(n)
    return cleaned[:MAX_NOTES]


def strip_raw(notes):
    """The notes without the raw_start field kept for rhythm scoring."""
    return [{"midi": n["midi"], "start": n["start"], "dur": n["dur"]} for n in notes]


def validate_notes(value):
    """
    A clean list of notes, or ValueError. Used for anything the browser or an AI model sends,
    so a malformed edit can never be saved.
    """
    if not isinstance(value, list):
        raise ValueError("Notes must be a list.")
    if len(value) > MAX_NOTES:
        raise ValueError(f"A part can hold at most {MAX_NOTES} notes.")
    clean = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each note must be an object.")
        try:
            midi = int(item["midi"])
            start = float(item["start"])
            dur = float(item["dur"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Each note needs midi, start and dur.")
        if not MIN_MIDI <= midi <= MAX_MIDI:
            raise ValueError(f"Note {midi} is outside the supported range.")
        if start < 0 or not 0 < dur <= 64 or start > 4096:
            raise ValueError("Note timing is out of range.")
        clean.append({"midi": midi, "start": round(start, 4), "dur": round(dur, 4)})
    return sorted(clean, key=lambda n: n["start"])


# ------------------------------------------------------------------------------- key finding

# Krumhansl-Kessler key profiles: how strongly each scale degree belongs to a major/minor key.
_MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MINOR_PROFILE = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
_FLAT_MAJOR_TONICS = {5, 10, 3, 8, 1}       # F, Bb, Eb, Ab, Db
_FLAT_MINOR_TONICS = {2, 7, 0, 5, 10}       # D, G, C, F, Bb minor


def _correlation(xs, ys):
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return num / den if den else 0.0


def estimate_key(notes):
    """
    The most likely key for a melody, e.g. "G major" or "E minor"; "" if there are no notes.
    Each pitch class is weighted by how long it is held, then correlated with all 24 keys.
    """
    if not notes:
        return ""
    weights = [0.0] * 12
    for n in notes:
        weights[int(n["midi"]) % 12] += float(n["dur"])
    if not any(weights):
        return ""
    best, best_r = "", -2.0
    for tonic in range(12):
        rotated = weights[tonic:] + weights[:tonic]
        for mode, profile in (("major", _MAJOR_PROFILE), ("minor", _MINOR_PROFILE)):
            r = _correlation(rotated, profile)
            if r > best_r:
                best_r, best = r, (tonic, mode)
    tonic, mode = best
    return f"{key_tonic_name(tonic, mode)} {mode}"


def key_tonic_name(tonic, mode):
    flats = tonic in (_FLAT_MAJOR_TONICS if mode == "major" else _FLAT_MINOR_TONICS)
    return (NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP)[tonic]


def parse_key(key_name):
    """'G major' -> (7, 'major'); anything unreadable -> (0, 'major')."""
    try:
        name, mode = key_name.split()
        mode = mode.lower()
        if mode not in ("major", "minor"):
            raise ValueError
        names = {n: i for i, n in enumerate(NOTE_NAMES_SHARP)}
        names.update({n: i for i, n in enumerate(NOTE_NAMES_FLAT)})
        return names[name], mode
    except (ValueError, KeyError, AttributeError):
        return 0, "major"


def scale_pitch_classes(key_name):
    tonic, mode = parse_key(key_name)
    steps = [0, 2, 4, 5, 7, 9, 11] if mode == "major" else [0, 2, 3, 5, 7, 8, 10]
    return [(tonic + s) % 12 for s in steps]


def key_uses_flats(key_name):
    tonic, mode = parse_key(key_name)
    return tonic in (_FLAT_MAJOR_TONICS if mode == "major" else _FLAT_MINOR_TONICS)


# ---------------------------------------------------------------------------- ABC notation

_ABC_LENGTHS = [16, 12, 8, 6, 4, 3, 2, 1]  # sixteenth-note units abcjs draws as one symbol


def _abc_split(units):
    out = []
    for size in _ABC_LENGTHS:
        while units >= size:
            out.append(size)
            units -= size
    return out


def _abc_len(units):
    return "" if units == 1 else str(units)


def _abc_pitch(midi, flats, key_pcs, bar_accidentals):
    """One ABC pitch token, always explicit about accidentals so bar carry-over cannot lie."""
    names = NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP
    name = names[midi % 12]
    letter, acc = name[0], name[1:]
    octave = midi // 12 - 1
    if acc == "#":
        prefix = "^"
    elif acc == "b":
        prefix = "_"
    else:
        # A natural note: needs "=" if the key signature or an earlier note in this bar
        # altered the same letter.
        letter_altered_in_key = any(
            (NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP)[pc][0] == letter
            and len((NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP)[pc]) > 1
            for pc in key_pcs
        )
        prefix = "=" if (letter_altered_in_key or bar_accidentals.get(letter)) else ""
    bar_accidentals[letter] = prefix not in ("", "=")
    if octave >= 5:
        token = letter.lower() + "'" * (octave - 5)
    else:
        token = letter + "," * (4 - octave)
    return prefix + token


def notes_to_abc(notes, title="Melody", bpm=96, beats_per_bar=4, beat_unit=4, key_name=""):
    """
    ABC notation for one part. Notes are snapped to sixteenths, rests fill the gaps, notes
    that cross a bar line are split and tied, and the key signature comes from key_name.
    """
    units_per_beat = 16 // beat_unit
    bar_units = beats_per_bar * units_per_beat
    key_name = key_name or "C major"
    tonic, mode = parse_key(key_name)
    flats = key_uses_flats(key_name)
    key_pcs = scale_pitch_classes(key_name)
    abc_key = key_tonic_name(tonic, mode) + ("m" if mode == "minor" else "")
    header = [
        "X:1",
        f"T:{title}",
        f"M:{beats_per_bar}/{beat_unit}",
        "L:1/16",
        f"Q:1/{beat_unit}={bpm}",
        f"K:{abc_key}",
    ]

    # Build a timeline of (start_unit, length_units, midi or None for rest).
    events, cursor = [], 0
    for n in sorted(notes or [], key=lambda n: n["start"]):
        s = int(round(float(n["start"]) * units_per_beat))
        d = max(1, int(round(float(n["dur"]) * units_per_beat)))
        if s < cursor:
            s = cursor
        if s > cursor:
            events.append((cursor, s - cursor, None))
        events.append((s, d, int(n["midi"])))
        cursor = s + d
    total = max(bar_units, math.ceil(cursor / bar_units) * bar_units)
    if cursor < total:
        events.append((cursor, total - cursor, None))

    body, bar_accidentals, pos = [], {}, 0
    for start, length, midi in events:
        remaining = length
        while remaining > 0:
            room = bar_units - (pos % bar_units)
            take = min(room, remaining)
            pieces = _abc_split(take)
            for i, piece in enumerate(pieces):
                if midi is None:
                    body.append("z" + _abc_len(piece))
                else:
                    tie = "-" if (i < len(pieces) - 1 or remaining - take > 0) else ""
                    body.append(_abc_pitch(midi, flats, key_pcs, bar_accidentals)
                                + _abc_len(piece) + tie)
            pos += take
            remaining -= take
            if pos % bar_units == 0:
                body.append("|")
                bar_accidentals = {}
    if body and body[-1] == "|":
        body[-1] = "|]"
    return "\n".join(header) + "\n" + " ".join(body) + "\n"


# --------------------------------------------------------------------------- feedback scores

def pitch_accuracy(frames, targets=None, tolerance_cents=25):
    """
    Percent of voiced frames that are in tune.

    Without targets: in tune = within tolerance of the NEAREST semitone (tuner mode).
    With targets (a list of MIDI numbers, e.g. a warmup's notes): in tune = within tolerance
    of the nearest TARGET note, so singing a confident wrong note does not count.
    """
    voiced = _voiced(frames)
    if not voiced:
        return None
    good = 0
    for _, f in voiced:
        m = freq_to_midi(f)
        if targets:
            off = min(abs(m - t) for t in targets) * 100
        else:
            off = abs(m - round(m)) * 100
        good += off <= tolerance_cents
    return round(100 * good / len(voiced), 1)


def rhythm_accuracy(notes, grid=0.5):
    """
    Percent score for how close each sung note started to the beat grid (eighth notes by
    default). A note exactly on a grid line scores 100; half a grid step off scores 0.
    """
    offsets = []
    for n in notes or []:
        raw = n.get("raw_start")
        if raw is None or raw < 0:
            continue
        off = abs(raw - round(raw / grid) * grid) / (grid / 2)
        offsets.append(max(0.0, 1 - off))
    if not offsets:
        return None
    return round(100 * sum(offsets) / len(offsets), 1)


def _moving_average(xs, width):
    half, out = width // 2, []
    for i in range(len(xs)):
        window = xs[max(0, i - half):i + half + 1]
        out.append(sum(window) / len(window))
    return out


def _lag_corr(xs, lag):
    num = sum(xs[i] * xs[i + lag] for i in range(len(xs) - lag))
    a = sum(xs[i] ** 2 for i in range(len(xs) - lag))
    b = sum(xs[i + lag] ** 2 for i in range(len(xs) - lag))
    return num / math.sqrt(a * b) if a and b else 0.0


def analyze_held_note(cents, dt):
    """
    Steadiness and vibrato of ONE held note (pitch in cents, one value every dt seconds).
    The same method as Vox.analyzeTone() in static/js/audio.js, so live and saved scores agree.

      1. Skip the first 80 ms (the scoop into the note) and the last 50 ms (the release).
      2. Vibrato = a regular 4-8 Hz wave (Prame 1994; Sundberg 1995). Remove a slow 0.4 s
         trend, then look for a strong autocorrelation peak at a lag of 1/8 to 1/4 s.
      3. With vibrato: average over exactly one vibrato cycle, which cancels the wave and leaves
         the slow drift. Steadiness = drift + any irregular part of the wave. Without vibrato:
         steadiness = the whole spread, as before. Wobble of 0 cents = 100, 40+ cents = 0.

    Returns {"steadiness": 0-100, "vibrato": None or {"rate_hz", "extent_cents", "regularity"}},
    or None when the note is shorter than 0.35 s. extent_cents is the half-width (+/- cents).
    """
    if not cents or dt <= 0 or len(cents) * dt < 0.35:
        return None
    c = cents[round(0.08 / dt):len(cents) - round(0.05 / dt)]
    if len(c) * dt < 0.25:
        return None
    long_trend = _moving_average(c, max(3, round(0.4 / dt)))
    resid1 = [v - t for v, t in zip(c, long_trend)]
    lo, hi = max(2, math.floor(1 / (8 * dt))), math.ceil(1 / (4 * dt))
    best_r, best_lag = -1.0, 0
    for lag in range(lo, min(hi, len(c) - 3) + 1):
        r = _lag_corr(resid1, lag)
        if r > best_r:
            best_r, best_lag = r, lag
    vibrato, wobble = None, statistics.pstdev(c)
    if best_lag and best_r >= 0.45 and statistics.pstdev(resid1) >= 6 and len(c) >= 2 * best_lag:
        r0, r2 = _lag_corr(resid1, best_lag - 1), _lag_corr(resid1, best_lag + 1)
        den = r0 - 2 * best_r + r2
        lag = best_lag + (0.5 * (r0 - r2) / den if den else 0.0)
        width = max(1, round(lag))
        half = width // 2
        trend = _moving_average(c, width)[half:len(c) - half]
        core = c[half:len(c) - half]
        resid = [v - t for v, t in zip(core, trend)]
        rms = math.sqrt(sum(v * v for v in resid) / len(resid))
        regularity = min(1.0, best_r)
        vibrato = {"rate_hz": round(1 / (lag * dt), 2), "extent_cents": round(rms * math.sqrt(2), 1),
                   "regularity": round(regularity, 2)}
        wobble = math.sqrt(statistics.pstdev(trend) ** 2 + ((1 - regularity) * rms) ** 2)
    return {"steadiness": round(max(0.0, min(100.0, 100 - wobble * 2.5)), 1), "vibrato": vibrato}


def tone_report(frames):
    """
    Tone of a whole take: average steadiness of its held notes, and its vibrato.

    Research on singing quality finds vibrato is one of the strongest signs of a trained voice
    (Nakano et al. 2006), so steadiness here sets a regular vibrato aside instead of counting
    it as wobble. Returns None without held notes, else:
      {"steadiness": 0-100, "held_notes": n,
       "vibrato": None or {"share": fraction of held notes with vibrato, "rate_hz",
                           "extent_cents", "regularity"}  (medians over the notes with vibrato)}
    """
    step = frame_step(frames)
    results = []
    for _, _, midis, _ in _segments(frames, with_times=True):
        r = analyze_held_note([m * 100 for m in midis], step)
        if r:
            results.append(r)
    if not results:
        return None
    with_vib = [r["vibrato"] for r in results if r["vibrato"]]
    vibrato = None
    if with_vib:
        vibrato = {
            "share": round(len(with_vib) / len(results), 2),
            "rate_hz": round(statistics.median(v["rate_hz"] for v in with_vib), 2),
            "extent_cents": round(statistics.median(v["extent_cents"] for v in with_vib), 1),
            "regularity": round(statistics.median(v["regularity"] for v in with_vib), 2),
        }
    return {"steadiness": round(sum(r["steadiness"] for r in results) / len(results), 1),
            "held_notes": len(results), "vibrato": vibrato}


def tone_stability(frames):
    """
    The "tone" score saved with each session: steadiness of held notes, with vibrato set aside
    (see tone_report). The first version counted vibrato as wobble, which marked trained singers
    down; held notes shorter than 0.35 s are now left out because their steadiness is unreliable.
    """
    report = tone_report(frames)
    return report["steadiness"] if report else None


# Timing tiers for singing (milliseconds). Ensemble musicians are naturally 30-50 ms apart on
# "together" notes (see the research report), so the windows are generous on purpose.
TIMING_PERFECT_MS = 50
TIMING_GOOD_MS = 100


def timing_report(notes, bpm, grid=0.5):
    """
    How a take sat against the click, from each note's raw (unsnapped) start in beats.

      offset      each start minus the nearest grid line (eighth notes by default), in ms
      bias_ms     the average offset: + = behind the beat (late), - = ahead (rushing)
      spread_ms   the standard deviation: how consistent the timing is, whatever the bias
      drift_ms    change in offset per bar of 4 beats (linear fit): + = dragging, - = rushing
      perfect, good   % of starts within 50 ms / 100 ms of the grid

    Bias, consistency and drift are reported separately because a steady singer who is 40 ms
    late everywhere needs different advice from one who is erratic. None if fewer than 3 notes.
    """
    if bpm <= 0:
        return None
    ms_per_beat = 60000.0 / bpm
    points = []
    for n in notes or []:
        raw = n.get("raw_start")
        if raw is None or raw < 0:
            continue
        offset = (raw - round(raw / grid) * grid) * ms_per_beat
        points.append((raw, offset))
    if len(points) < 3:
        return None
    offsets = [o for _, o in points]
    xs = [x for x, _ in points]
    mx, my = sum(xs) / len(xs), sum(offsets) / len(offsets)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in points) / sxx if sxx else 0.0
    return {
        "notes": len(points),
        "bias_ms": round(my),
        "spread_ms": round(statistics.pstdev(offsets)),
        "drift_ms": round(slope * 4),
        "perfect": round(100 * sum(abs(o) <= TIMING_PERFECT_MS for o in offsets) / len(offsets)),
        "good": round(100 * sum(abs(o) <= TIMING_GOOD_MS for o in offsets) / len(offsets)),
    }


# ------------------------------------------------------------------------- range and warmups

def voice_type_for_range(low, high):
    """A rough voice type from the lowest and highest comfortable notes (MIDI)."""
    mid = (low + high) / 2
    if mid < 52:
        return "bass"
    if mid < 56:
        return "baritone"
    if mid < 60:
        return "tenor"
    if mid < 64:
        return "alto"
    if mid < 67:
        return "mezzo"
    return "soprano"


def fit_pattern_start(pattern, steps, default_start, low=None, high=None):
    """
    The starting note for a warmup so that the pattern, repeated `steps` times a semitone
    higher each time, stays inside [low, high]. Falls back to default_start without a range.
    """
    if low is None or high is None or not pattern:
        return default_start
    span = max(pattern) - min(pattern) + max(0, steps - 1)
    room = high - low
    if span >= room:
        return low - min(pattern)
    # Start a little above the bottom of the range so the first repetition is comfortable.
    return low - min(pattern) + min(2, room - span)


def pattern_notes(pattern, start_midi, step_index=0):
    return [start_midi + step_index + p for p in pattern]


# --------------------------------------------------------------------------------- harmony

def harmony_line(notes, key_name, interval="third_below"):
    """
    The rule-based harmony: each melody note moved a diatonic third (or sixth) within the key.
    Used when the AI assistant is off, unavailable, or returns something invalid. Same rhythm
    as the melody, so it always lines up.
    """
    pcs = scale_pitch_classes(key_name or estimate_key(notes) or "C major")
    degree_steps = {"third_below": -2, "third_above": 2, "sixth_below": -5}[interval]
    out = []
    for n in notes:
        midi = int(n["midi"])
        # Find the nearest scale degree at or below the melody note.
        m = midi
        while m % 12 not in pcs:
            m -= 1
        idx = pcs.index(m % 12)
        target_pc = pcs[(idx + degree_steps) % 7]
        target = m - (m % 12) + target_pc
        # Put the target on the correct side of the melody note, less than an octave away.
        if degree_steps < 0:
            while target >= m:
                target -= 12
            while target < m - 12:
                target += 12
        else:
            while target <= m:
                target += 12
            while target > m + 12:
                target -= 12
        if MIN_MIDI <= target <= MAX_MIDI:
            out.append({"midi": target, "start": n["start"], "dur": n["dur"]})
    return out


def describe_notes(notes, limit=24, flats=False):
    """A short text version of a melody for AI prompts: 'G4 (1 beat), A4 (0.5 beat), ...'."""
    parts = []
    for n in (notes or [])[:limit]:
        d = n["dur"]
        parts.append(f"{midi_to_name(n['midi'], flats)} ({d:g} beat{'s' if d != 1 else ''})")
    more = len(notes or []) - limit
    return ", ".join(parts) + (f", ... and {more} more" if more > 0 else "")


# ---------------------------------------------------------------------------------- export

_TYPES = {16: ("whole", 0), 12: ("half", 1), 8: ("half", 0), 6: ("quarter", 1), 4: ("quarter", 0),
          3: ("eighth", 1), 2: ("eighth", 0), 1: ("16th", 0)}


def key_fifths(key_name):
    """Sharps (+) or flats (-) in the key signature: 'G major' -> 1, 'D minor' -> -1."""
    tonic, mode = parse_key(key_name or "C major")
    major_tonic = tonic if mode == "major" else (tonic + 3) % 12
    fifths = (major_tonic * 7) % 12
    return fifths - 12 if fifths > 6 else fifths


def _timeline(notes, units_per_beat, bar_units):
    """[(midi or None, length_units, tie_start, tie_stop, bar_index)] split at bar lines."""
    events, cursor = [], 0
    for n in sorted(notes or [], key=lambda n: n["start"]):
        start = int(round(float(n["start"]) * units_per_beat))
        dur = max(1, int(round(float(n["dur"]) * units_per_beat)))
        start = max(start, cursor)
        if start > cursor:
            events.append((cursor, start - cursor, None))
        events.append((start, dur, int(n["midi"])))
        cursor = start + dur
    total = max(bar_units, math.ceil(cursor / bar_units) * bar_units)
    if cursor < total:
        events.append((cursor, total - cursor, None))
    out, pos = [], 0
    for _, length, midi in events:
        remaining, first = length, True
        while remaining > 0:
            take = min(bar_units - pos % bar_units, remaining)
            pieces = _abc_split(take)
            for i, piece in enumerate(pieces):
                last_piece = i == len(pieces) - 1 and remaining - take == 0
                out.append((midi, piece, midi is not None and not first,
                            midi is not None and not last_piece, pos // bar_units))
                first = False
                pos += piece
            remaining -= take
    return out


def _xml_escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def notes_to_musicxml(parts, title="Melody", bpm=96, beats_per_bar=4, beat_unit=4, key_name=""):
    """
    MusicXML 4.0 (score-partwise) for a whole score: parts = [(name, notes), ...].
    Opens in MuseScore, Sibelius, Finale, Dorico, Logic and most notation apps. Rhythm is on
    the same sixteenth grid as the ABC, ties cross bar lines, and each part gets a treble or
    bass clef from its median pitch. Accidentals are left for the reader to spell from the key.
    """
    units_per_beat = 16 // beat_unit
    bar_units = beats_per_bar * units_per_beat
    flats = key_uses_flats(key_name or "C major")
    _, mode = parse_key(key_name or "C major")
    quarter_bpm = bpm * 4 / beat_unit
    beat_type = "quarter" if beat_unit == 4 else "eighth"
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">',
        '<score-partwise version="4.0">',
        f"  <work><work-title>{_xml_escape(title)}</work-title></work>",
        "  <identification><encoding><software>VoxScore</software></encoding></identification>",
        "  <part-list>",
    ]
    for i, (name, _) in enumerate(parts, 1):
        lines.append(f'    <score-part id="P{i}"><part-name>{_xml_escape(name)}</part-name></score-part>')
    lines.append("  </part-list>")
    for i, (_, notes) in enumerate(parts, 1):
        midis = sorted(int(n["midi"]) for n in notes) or [60]
        bass = midis[len(midis) // 2] < 55
        lines.append(f'  <part id="P{i}">')
        bar = -1
        for midi, units, tie_stop, tie_start, bar_index in _timeline(notes, units_per_beat, bar_units):
            if bar_index != bar:
                if bar >= 0:
                    lines.append("    </measure>")
                bar = bar_index
                lines.append(f'    <measure number="{bar + 1}">')
                if bar == 0:
                    lines += [
                        "      <attributes>",
                        "        <divisions>4</divisions>",
                        f"        <key><fifths>{key_fifths(key_name)}</fifths><mode>{mode}</mode></key>",
                        f"        <time><beats>{beats_per_bar}</beats><beat-type>{beat_unit}</beat-type></time>",
                        f"        <clef><sign>{'F' if bass else 'G'}</sign><line>{4 if bass else 2}</line></clef>",
                        "      </attributes>",
                    ]
                    if i == 1:
                        lines.append(
                            '      <direction placement="above"><direction-type><metronome>'
                            f"<beat-unit>{beat_type}</beat-unit><per-minute>{bpm}</per-minute>"
                            f'</metronome></direction-type><sound tempo="{quarter_bpm:g}"/></direction>')
            kind, dots = _TYPES[units]
            dur = units * 4 // 4  # divisions are sixteenths: 4 per quarter note
            if midi is None:
                lines.append(f"      <note><rest/><duration>{dur}</duration><type>{kind}</type>"
                             + "<dot/>" * dots + "</note>")
                continue
            name = (NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP)[midi % 12]
            alter = {"#": 1, "b": -1}.get(name[1:], 0)
            pitch = f"<step>{name[0]}</step>" + (f"<alter>{alter}</alter>" if alter else "") + \
                    f"<octave>{midi // 12 - 1}</octave>"
            ties = ("<tie type=\"stop\"/>" if tie_stop else "") + ("<tie type=\"start\"/>" if tie_start else "")
            tied = ("<tied type=\"stop\"/>" if tie_stop else "") + ("<tied type=\"start\"/>" if tie_start else "")
            lines.append(f"      <note><pitch>{pitch}</pitch><duration>{dur}</duration>{ties}"
                         f"<type>{kind}</type>" + "<dot/>" * dots
                         + (f"<notations>{tied}</notations>" if tied else "") + "</note>")
        if bar >= 0:
            lines.append('      <barline location="right"><bar-style>light-heavy</bar-style></barline>')
            lines.append("    </measure>")
        lines.append("  </part>")
    lines.append("</score-partwise>")
    return "\n".join(lines) + "\n"


def _vlq(value):
    """A MIDI variable-length quantity."""
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.insert(0, (value & 0x7F) | 0x80)
        value >>= 7
    return bytes(out)


def _track(events):
    """events: [(tick, bytes, order)] -> an MTrk chunk; at the same tick, lower order goes first."""
    body, last = bytearray(), 0
    for tick, data, _ in sorted(events, key=lambda e: (e[0], e[2])):
        body += _vlq(tick - last) + data
        last = tick
    body += b"\x00\xff\x2f\x00"
    return b"MTrk" + len(body).to_bytes(4, "big") + bytes(body)


def notes_to_midi(parts, bpm=96, beats_per_bar=4, beat_unit=4, key_name="", title="Melody",
                  ppq=480):
    """
    A Standard MIDI File (type 1) for a whole score: one conductor track with the tempo, time
    and key signature, then one track per part on its own channel, all as piano (program 0) so
    it sounds like VoxScore's playback. Drag it into GarageBand, Logic, Ableton, FL Studio, etc.
    """
    ticks_per_beat = ppq * 4 // beat_unit
    us_per_quarter = round(60_000_000 / (bpm * 4 / beat_unit))
    _, mode = parse_key(key_name or "C major")
    sf = key_fifths(key_name) & 0xFF
    title_bytes = str(title).encode("utf-8")[:120]
    conductor = [
        (0, b"\xff\x03" + _vlq(len(title_bytes)) + title_bytes, 0),
        (0, b"\xff\x51\x03" + us_per_quarter.to_bytes(3, "big"), 0),
        (0, bytes([0xFF, 0x58, 0x04, beats_per_bar, {2: 1, 4: 2, 8: 3, 16: 4}.get(beat_unit, 2), 24, 8]), 0),
        (0, bytes([0xFF, 0x59, 0x02, sf, 1 if mode == "minor" else 0]), 0),
    ]
    tracks = [_track(conductor)]
    for i, (name, notes) in enumerate(parts):
        ch = i if i < 9 else i + 1          # skip channel 10, which is drums
        ch &= 0x0F
        name_bytes = str(name).encode("utf-8")[:60]
        events = [(0, b"\xff\x03" + _vlq(len(name_bytes)) + name_bytes, 0),
                  (0, bytes([0xC0 | ch, 0]), 0)]
        for n in notes:
            on = int(round(float(n["start"]) * ticks_per_beat))
            off = on + max(1, int(round(float(n["dur"]) * ticks_per_beat)))
            midi = int(n["midi"]) & 0x7F
            events.append((on, bytes([0x90 | ch, midi, 80]), 1))
            events.append((off, bytes([0x80 | ch, midi, 0]), 0))   # offs before ons at a tie
        tracks.append(_track(events))
    header = b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") + \
        len(tracks).to_bytes(2, "big") + ppq.to_bytes(2, "big")
    return header + b"".join(tracks)


# ------------------------------------------------------------------ full score (all parts)

def _key_alterations(key_name):
    """{letter: -1/0/+1} from the key signature, e.g. G minor -> {"B": -1, "E": -1, ...}."""
    names = NOTE_NAMES_FLAT if key_uses_flats(key_name) else NOTE_NAMES_SHARP
    alt = {letter: 0 for letter in "CDEFGAB"}
    for pc in scale_pitch_classes(key_name):
        name = names[pc]
        if len(name) > 1:
            alt[name[0]] = 1 if name[1] == "#" else -1
    return alt


def _spell(midi, flats, leading_pc=None):
    """Note name in the key's spelling; in minor keys the raised 7th is a sharp (F# in G minor)."""
    if leading_pc is not None and midi % 12 == leading_pc:
        return NOTE_NAMES_SHARP[midi % 12] if len(NOTE_NAMES_SHARP[midi % 12]) > 1 else (
            NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP)[midi % 12]
    return (NOTE_NAMES_FLAT if flats else NOTE_NAMES_SHARP)[midi % 12]


def _engraved_pitch(midi, flats, key_alt, bar_state, leading_pc=None):
    """
    One ABC pitch, written the way an engraver would: no accidental when the key signature (or an
    earlier accidental on the same line and octave in this bar) already gives the right pitch,
    and a natural sign when one must be cancelled.
    """
    name = _spell(midi, flats, leading_pc)
    letter, alter = name[0], {"#": 1, "b": -1}.get(name[1:], 0)
    octave = midi // 12 - 1
    in_effect = bar_state.get((letter, octave), key_alt[letter])
    prefix = "" if alter == in_effect else {1: "^", -1: "_", 0: "="}[alter]
    bar_state[(letter, octave)] = alter
    token = letter.lower() + "'" * (octave - 5) if octave >= 5 else letter + "," * (4 - octave)
    return prefix + token


def _voice_bars(notes, flats, key_pcs, units_per_beat, bar_units, total_units, key_alt=None,
                leading_pc=None):
    """One part as bars of ABC tokens: [[(token, note_index or None), ...], ...]."""
    events, cursor = [], 0
    ordered = sorted(enumerate(notes or []), key=lambda p: p[1]["start"])
    for idx, n in ordered:
        s = int(round(float(n["start"]) * units_per_beat))
        d = max(1, int(round(float(n["dur"]) * units_per_beat)))
        s = max(s, cursor)
        if s > cursor:
            events.append((cursor, s - cursor, None, None))
        events.append((s, d, int(n["midi"]), idx))
        cursor = s + d
    if cursor < total_units:
        events.append((cursor, total_units - cursor, None, None))
    bars, bar, accidentals, pos = [], [], {}, 0
    for _, length, midi, idx in events:
        remaining = length
        while remaining > 0:
            take = min(bar_units - pos % bar_units, remaining)
            pieces = _abc_split(take)
            for i, piece in enumerate(pieces):
                if midi is None:
                    bar.append(("z" + _abc_len(piece), None))
                else:
                    tie = "-" if (i < len(pieces) - 1 or remaining - take > 0) else ""
                    pitch = (_engraved_pitch(midi, flats, key_alt, accidentals, leading_pc) if key_alt
                             else _abc_pitch(midi, flats, key_pcs, accidentals))
                    bar.append((pitch + _abc_len(piece) + tie, idx))
            pos += take
            remaining -= take
            if pos % bar_units == 0:
                bars.append(bar)
                bar, accidentals = [], {}
    if bar:
        bars.append(bar)
    return bars


def score_to_abc(parts, title="Untitled song", bpm=96, beats_per_bar=4, beat_unit=4, key_name="",
                 composer="", bars_per_line=4, names=False):
    """
    The whole score as ONE multi-voice ABC tune, engraved like a notation program's page: title,
    credit, tempo, every part on its own named staff (bracketed together when there are several),
    systems of `bars_per_line` bars, and a final barline.

    parts = [(name, notes), ...]. Returns (abc, note_map): note_map lists
    [start_char, end_char, part_index, note_index] for every written note, so a click on the
    sheet music (abcjs reports the character it came from) selects the right note to edit.
    Notes tied over a bar line appear once per written piece.
    names=True writes each note's letter name under it (a lyric line), for readers who don't
    read notation yet; tied continuations get no name.
    """
    units_per_beat = 16 // beat_unit
    bar_units = beats_per_bar * units_per_beat
    key_name = key_name or "C major"
    tonic, mode = parse_key(key_name)
    flats, key_pcs = key_uses_flats(key_name), scale_pitch_classes(key_name)
    parts = list(parts) or [("Melody", [])]
    ends = [max((int(round(float(n["start"]) * units_per_beat)) + max(1, int(round(float(n["dur"]) * units_per_beat)))
                 for n in notes), default=0) for _, notes in parts]
    total = max(bar_units, math.ceil(max(ends) / bar_units) * bar_units)
    key_alt = _key_alterations(key_name)
    leading = (tonic - 1) % 12 if mode == "minor" else None
    voices = [_voice_bars(notes, flats, key_pcs, units_per_beat, bar_units, total, key_alt, leading)
              for _, notes in parts]

    def clean(text):
        return str(text).replace("\n", " ").replace('"', "'").strip()

    out, note_map = [], []

    def write(text):
        out.append(text)

    write("X:1\n")
    if title is not None and clean(title):
        write(f"T:{clean(title)}\n")
    if composer:
        write(f"C:{clean(composer)}\n")
    write(f"M:{beats_per_bar}/{beat_unit}\nL:1/16\nQ:1/{beat_unit}={bpm}\n")
    ids = [f"P{i + 1}" for i in range(len(parts))]
    if len(parts) > 1:
        write("%%score [" + " ".join(ids) + "]\n")
    for vid, (name, notes) in zip(ids, parts):
        midis = sorted(int(n["midi"]) for n in notes) or [60]
        clef = "bass" if midis[len(midis) // 2] < 55 else "treble"
        short = clean(name)[:4] + ("." if len(clean(name)) > 4 else "")
        write(f'V:{vid} clef={clef} name="{clean(name)}" snm="{short}"\n')
    write(f"K:{key_tonic_name(tonic, mode)}{'m' if mode == 'minor' else ''}\n")
    n_bars = len(voices[0])
    for first in range(0, n_bars, bars_per_line):
        for p_idx, (vid, bars) in enumerate(zip(ids, voices)):
            write(f"[V:{vid}] ")
            syllables, tied = [], False
            for b_idx in range(first, min(first + bars_per_line, n_bars)):
                for token, note_idx in bars[b_idx]:
                    start = sum(len(x) for x in out)
                    write(token)
                    if note_idx is not None:
                        note_map.append([start, start + len(token.rstrip("-")), p_idx, note_idx])
                        midi = int(parts[p_idx][1][note_idx]["midi"])
                        syllables.append("*" if tied else _spell(midi, flats, leading))
                        tied = token.endswith("-")
                    write(" ")
                write("|] " if b_idx == n_bars - 1 else "| ")
            write("\n")
            if names and syllables:
                write("w: " + " ".join(syllables) + "\n")
    return "".join(out), note_map


# ------------------------------------------------------------------------ SINGER PROFILE
#
# How one singer tends to be off, learned from "Calibrate your pitch" (VoxScore plays a note,
# the singer sings it) and refined after every warmup and Studio take, so it follows them as
# they improve. Stored on Profile.pitch_profile:
#   {"bands": {"low"|"mid"|"high": {"midi": centre, "cents": bias, "n": evidence}},
#    "spread": cents (how much the pitch wanders on a held note), "scoop_ms", "scoop_cents",
#    "updated", "calibrated", "history": [{"at", "bias", "spread", "source", "notes"}, ...]}
# Transcription takes the bias out before choosing notes, so a singer who is always 40 cents
# flat on high notes still gets the notes they meant. Scores (pitch accuracy) are NOT
# corrected: practice feedback should still show the habit so it can be worked on.

PROFILE_MIN_EVIDENCE = 6           # notes of evidence before a band's bias is used
PROFILE_SOURCES = {"calibration": 1.0, "warmup": 0.6, "tutor": 0.6, "studio": 0.3}   # how far one session moves it
PROFILE_EVIDENCE = {"calibration": 3, "warmup": 2, "tutor": 2, "studio": 1}       # what one note counts as


def band_edges(range_low=None, range_high=None):
    """MIDI edges between low / mid / high: thirds of the singer's range, or around A3-G4."""
    if range_low is not None and range_high is not None and range_high - range_low >= 6:
        third = (range_high - range_low) / 3
        return range_low + third, range_low + 2 * third
    return 57, 67


def _band(midi, edges):
    return "low" if midi < edges[0] else ("mid" if midi < edges[1] else "high")


def singer_bias(profile, midi):
    """The singer's usual offset in cents near this note (interpolated between registers)."""
    bands = [b for b in ((profile or {}).get("bands") or {}).values()
             if b.get("n", 0) >= PROFILE_MIN_EVIDENCE]
    if not bands:
        return 0.0
    anchors = sorted((b["midi"], b["cents"]) for b in bands)
    if midi <= anchors[0][0]:
        return anchors[0][1]
    for (m0, c0), (m1, c1) in zip(anchors, anchors[1:]):
        if midi <= m1:
            return c0 + (c1 - c0) * (midi - m0) / ((m1 - m0) or 1)
    return anchors[-1][1]


def correct_for_singer(frames, profile):
    """Frames with the singer's usual offset taken out (pitch only; times and loudness kept)."""
    out = []
    for fr in frames or []:
        try:
            f = float(fr.get("f") or 0)
        except (TypeError, ValueError, AttributeError):
            out.append(fr)
            continue
        if f > 0:
            bias = singer_bias(profile, freq_to_midi(f))
            fr = dict(fr, f=f * 2 ** (-bias / 1200))
        out.append(fr)
    return out


def intonation_samples(frames, singer=None, targets=None, max_cents=45):
    """
    Evidence for the profile from a take: for each held note (0.25 s or longer), how far its
    steady part sat from the note it was meant to be, in cents, and how much it wandered.

    targets (a warmup's notes) = the intended notes are known: each held note is compared with
    the nearest target within 1.5 semitones, and offsets up to 90 cents count. Without targets
    (a Studio take), the intended note is the one the transcriber chose (after the current
    profile's correction), and only offsets under max_cents count, because a bigger one could
    just as well belong to the neighbouring note. Returns [{"midi", "cents", "spread"}].
    """
    corrected = correct_for_singer(frames, singer) if singer else frames
    notes, _ = decode_notes(corrected)
    raw = [(t, freq_to_midi(f)) for t, f, _ in _frames(frames) if f]
    out = []
    for start, end, midi in notes:
        if end - start < 0.25:
            continue
        seg = [(t, m) for t, m in raw if start + 0.08 <= t < end - 0.05]
        if len(seg) < 8:
            continue
        times, midis = [t for t, _ in seg], [m for _, m in seg]
        moving = transition_mask(times, midis)
        steady = [m for m, mv in zip(midis, moving) if not mv]
        if len(steady) < 6:
            continue
        centre = _median(steady)
        if targets:
            near = [t for t in targets if abs(t - centre) <= 1.5]
            if not near:
                continue
            meant = min(near, key=lambda t: abs(t - centre))
            if abs(centre - meant) * 100 > 90:
                continue
        else:
            # The note was chosen AFTER the current profile's correction, so the ambiguity limit
            # applies to what is left over; the evidence stored is still the raw offset.
            meant = midi
            residual = centre - singer_bias(singer, centre) / 100 - meant
            if abs(residual) * 100 > max_cents:
                continue
        cents = (centre - meant) * 100
        mad = _median([abs(m - centre) for m in steady]) * 100 * 1.4826
        out.append({"midi": int(meant), "cents": round(cents, 1), "spread": round(mad, 1)})
    return out


def update_singer_profile(profile, samples, source="studio", edges=(57, 67), when=None,
                          scoop=None):
    """
    The profile after one more session of evidence. Each register's bias moves toward this
    session's median by a step that grows with the amount of evidence and with how reliable
    the source is (calibration > warmup > Studio take), so one odd take can't undo the
    calibration, but steady improvement shows up within a few sessions.
    """
    p = dict(profile or {})
    bands = {k: dict(v) for k, v in (p.get("bands") or {}).items()}
    weight = PROFILE_SOURCES.get(source, 0.3)
    grouped = {}
    for s_ in samples or []:
        grouped.setdefault(_band(s_["midi"], edges), []).append(s_)
    for name, group in grouped.items():
        cents = _median([g["cents"] for g in group])
        centre = round(_median([g["midi"] for g in group]))
        m = len(group) * PROFILE_EVIDENCE.get(source, 1)
        b = bands.get(name)
        if not b or not b.get("n"):
            # First evidence: trusted fully from calibration, shrunk toward 0 from a single take.
            shrink = 1.0 if source == "calibration" else m / (m + 2)
            bands[name] = {"midi": centre, "cents": round(cents * shrink, 1), "n": m}
        else:
            alpha = min(0.7, weight * m / (m + 4))
            b["cents"] = round(b["cents"] + alpha * (cents - b["cents"]), 1)
            b["midi"] = round(b["midi"] + alpha * (centre - b["midi"]))
            b["n"] = min(200, b["n"] + m)
            bands[name] = b
    if samples:
        spread = _median([g["spread"] for g in samples])
        old = p.get("spread")
        p["spread"] = round(spread if old is None else old + min(0.7, weight * 0.5) * (spread - old), 1)
    if scoop:
        for key in ("scoop_ms", "scoop_cents"):
            if scoop.get(key) is not None:
                old = p.get(key)
                p[key] = round(scoop[key] if old is None else old + 0.5 * (scoop[key] - old), 1)
    p["bands"] = bands
    stamp = (when or "")[:19]
    p["updated"] = stamp
    if source == "calibration":
        p["calibrated"] = stamp
    if samples:
        total = sum(b["n"] for b in bands.values()) or 1
        overall = sum(b["cents"] * b["n"] for b in bands.values()) / total
        p["history"] = (list(p.get("history") or []) + [{
            "at": stamp, "bias": round(overall, 1), "spread": p.get("spread"), "source": source,
            "notes": len(samples)}])[-40:]
    return p


def describe_singer(profile):
    """One plain sentence about the profile, for the Studio and Profile screens."""
    bands = (profile or {}).get("bands") or {}
    parts = []
    for name in ("low", "mid", "high"):
        b = bands.get(name)
        if not b or b.get("n", 0) < PROFILE_MIN_EVIDENCE:
            continue
        c = b["cents"]
        word = "right on pitch" if abs(c) < 10 else f"about {abs(round(c))}¢ {'sharp' if c > 0 else 'flat'}"
        parts.append(f"{word} on {name} notes")
    if not parts:
        return "Not calibrated yet."
    return "You sing " + ", ".join(parts) + "."
