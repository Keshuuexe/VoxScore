"""
python manage.py evaluate_transcription [--takes 60] [--seed 7] [--frame 0.016]

Offline evaluation of the sing-to-sheet-music pipeline (voxscore/music.py), with no AI model
and no network, so anyone can reproduce the numbers.

How it works
  1. Write a test set of melodies with known notes (seeded, so every run is identical):
     major and minor keys, 4/4 and 3/4, at 72, 96 and 120 BPM, with quarter, eighth, half and
     dotted rhythms.
  2. "Sing" each melody as the browser's pitch detector would report it: one frame every
     16 ms (the AudioWorklet detector; --frame 0.033 simulates the older 30-frame clients), with the imperfections of a real singer at three levels (clean, typical, messy):
     notes slightly off pitch, vibrato, a scoop up into each note, loose timing, a breath
     before the next note, dropped frames and occasional octave errors.
  3. Transcribe every take with frames_to_notes(), with the legato (breath-gap) rule ON and
     OFF, and compare the result with the written melody.

Metrics
  note F1        a note counts as found if its pitch is right and it starts within an
                 eighth of a beat of the written note (precision and recall combined)
  pitch          of the written notes whose onset was found, % with the right pitch
  rhythm         of the found notes, % whose written length came out exactly right
  key            % of takes whose estimated key equals the written key
  latency        server time per take: transcription + key + notation
Results print as a table and are saved to docs/evaluation/transcription_eval.json.
"""

import json
import math
import random
import statistics
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from voxscore import music

FRAME = 0.033  # seconds between pitch frames; set by --frame (default 0.016, as in static/js/audio.js)

KEYS = ["C major", "G major", "D major", "F major", "Bb major", "A minor", "E minor", "D minor"]

# Singer imperfections per level.
LEVELS = {
    "clean":   dict(detune=8,  vib=10, scoop=30,  jitter=0.015, breath=(0.04, 0.08), drop=0.01, octave=0.000),
    "typical": dict(detune=18, vib=25, scoop=70,  jitter=0.035, breath=(0.06, 0.13), drop=0.04, octave=0.005),
    "messy":   dict(detune=30, vib=40, scoop=110, jitter=0.060, breath=(0.08, 0.18), drop=0.08, octave=0.015),
}

# Fast runs (eighths and sixteenths at 100-132 BPM, sung legato on one vowel): no breath between
# notes, and the voice GLIDES from one pitch to the next over `glide` seconds, so the frames in
# between pass through notes nobody meant to sing. This is what the key-aware decoder is for.
FAST_LEVELS = {
    "fast":       dict(detune=15, vib=8,  scoop=0, jitter=0.015, breath=(0.0, 0.0), drop=0.02, octave=0.003, glide=0.04),
    "fast-messy": dict(detune=28, vib=15, scoop=0, jitter=0.025, breath=(0.0, 0.0), drop=0.05, octave=0.010, glide=0.06),
}
LEVELS.update(FAST_LEVELS)

# Singers whose habits used to fool the transcriber (and the pitch profile is for):
#   scoopy  slides up into almost every note from 1.6 semitones below, over 120 ms
#   legato  slides slowly (90 ms) from each note to the next instead of stepping
#   flat    sings 40 cents flat everywhere and another 25 cents flatter on high notes (G4 up);
#           `profile` is what pitch calibration would learn about this singer
HABIT_LEVELS = {
    "scoopy": dict(detune=12, vib=20, scoop=160, scoop_t=0.12, jitter=0.03, breath=(0.03, 0.08), drop=0.02, octave=0.003),
    "legato": dict(detune=12, vib=20, scoop=0, jitter=0.03, breath=(0.0, 0.0), drop=0.02, octave=0.003, glide=0.09),
    "flat":   dict(detune=12, vib=20, scoop=40, jitter=0.03, breath=(0.04, 0.1), drop=0.02, octave=0.003,
                   bias=-40, bias_high=-25),
}
LEVELS.update(HABIT_LEVELS)
FLAT_PROFILE = {"bands": {"low": {"midi": 55, "cents": -40.0, "n": 20}, "mid": {"midi": 62, "cents": -40.0, "n": 20},
                          "high": {"midi": 70, "cents": -65.0, "n": 20}}, "spread": 15.0}
RHYTHMS_FAST = [[0.25, 0.25, 0.25, 0.25], [0.5, 0.25, 0.25], [0.25, 0.25, 0.5], [0.5, 0.5], [0.75, 0.25]]

RHYTHMS_44 = [[1, 1, 1, 1], [0.5, 0.5, 1, 1, 1], [2, 1, 1], [1.5, 0.5, 1, 1], [1, 1, 2], [0.5, 0.5, 0.5, 0.5, 2]]
RHYTHMS_34 = [[1, 1, 1], [2, 1], [1.5, 0.5, 1], [0.5, 0.5, 1, 1], [3]]


def make_melody(rng):
    """A melody with known notes: (notes, key, bpm, beats_per_bar)."""
    key = rng.choice(KEYS)
    bpm = rng.choice([72, 96, 120])
    beats_per_bar = rng.choice([4, 4, 3])
    scale = music.scale_pitch_classes(key)
    tonic, _ = music.parse_key(key)
    # Scale notes in a comfortable singing range around the tonic.
    pool = [m for m in range(55, 77) if m % 12 in scale]
    idx = min(range(len(pool)), key=lambda i: abs(pool[i] - (60 + tonic % 12)))
    notes, beat = [], 0.0
    bars = rng.choice([2, 3, 4])
    for _ in range(bars):
        for dur in rng.choice(RHYTHMS_44 if beats_per_bar == 4 else RHYTHMS_34):
            idx = max(0, min(len(pool) - 1, idx + rng.choice([-2, -1, -1, 0, 1, 1, 2])))
            notes.append({"midi": pool[idx], "start": beat, "dur": float(dur)})
            beat += dur
    # End on the tonic so the key is musically clear, as most real phrases do.
    notes[-1]["midi"] = min((m for m in pool if m % 12 == tonic % 12), key=lambda m: abs(m - notes[-1]["midi"]))
    return notes, key, bpm, beats_per_bar


def make_fast_melody(rng):
    """A fast, stepwise run with known notes: (notes, key, bpm, beats_per_bar)."""
    key = rng.choice(KEYS)
    bpm = rng.choice([100, 116, 132])
    scale = music.scale_pitch_classes(key)
    tonic, _ = music.parse_key(key)
    pool = [m for m in range(55, 79) if m % 12 in scale]
    idx = min(range(len(pool)), key=lambda i: abs(pool[i] - (60 + tonic % 12)))
    notes, beat = [], 0.0
    for _ in range(rng.choice([2, 3])):
        for _ in range(4):
            for dur in rng.choice(RHYTHMS_FAST):
                idx = max(0, min(len(pool) - 1, idx + rng.choice([-2, -1, -1, 1, 1, 2])))
                notes.append({"midi": pool[idx], "start": beat, "dur": float(dur)})
                beat += dur
    return notes, key, bpm, 4


def sing(notes, bpm, level, rng, count_in_beats):
    """Pitch frames for a sung take of `notes`, with this level's imperfections."""
    p = LEVELS[level]
    spb = 60.0 / bpm
    frames = []
    t = 0.0
    end_time = (count_in_beats + notes[-1]["start"] + notes[-1]["dur"]) * spb + 0.5
    # Precompute each note's sung window.
    windows = []
    glide = p.get("glide", 0.0)
    for n in notes:
        onset = (count_in_beats + n["start"]) * spb + rng.gauss(0, p["jitter"])
        release = (count_in_beats + n["start"] + n["dur"]) * spb - rng.uniform(*p["breath"])
        detune = rng.gauss(0, p["detune"]) / 100
        windows.append((onset, release, n["midi"] + detune))
    while t < end_time:
        f = 0.0
        for w, (onset, release, target) in enumerate(windows):
            if onset <= t < release:
                since = t - onset
                scoop = -p["scoop"] / 100 * max(0.0, 1 - since / p.get("scoop_t", 0.08))  # slide up into the note
                if p.get("bias"):
                    scoop += (p["bias"] + (p.get("bias_high", 0) if target >= 67 else 0)) / 100
                if glide and w and since < glide:
                    # Legato: slide from the previous note's pitch instead of jumping.
                    prev = windows[w - 1][2]
                    scoop = (prev - target) * (1 - since / glide)
                vib = p["vib"] / 100 * math.sin(2 * math.pi * 5.5 * t) * min(1, since / 0.3)
                m = target + scoop + vib
                if rng.random() < p["octave"]:
                    m += rng.choice([-12, 12])
                f = 0.0 if rng.random() < p["drop"] else music.midi_to_freq(m)
                break
        frames.append({"t": round(t, 3), "f": round(f, 1)})
        t += FRAME
    return frames


def score_take(truth, pred, beat_tol=0.125):
    """Match predicted notes to written ones by onset; return counts for the metrics."""
    used = set()
    onset_matched, pitch_right, dur_right, found = 0, 0, 0, 0
    for w in truth:
        best = None
        for j, n in enumerate(pred):
            if j in used:
                continue
            if abs(n["start"] - w["start"]) <= beat_tol and (best is None or abs(n["start"] - w["start"]) < abs(pred[best]["start"] - w["start"])):
                best = j
        if best is None:
            continue
        used.add(best)
        onset_matched += 1
        if pred[best]["midi"] == w["midi"]:
            pitch_right += 1
            found += 1
            if abs(pred[best]["dur"] - w["dur"]) < 1e-6:
                dur_right += 1
    return dict(truth=len(truth), pred=len(pred), onset=onset_matched, pitch=pitch_right,
                found=found, dur=dur_right)


def summarise(rows):
    t = {k: sum(r[k] for r in rows) for k in ("truth", "pred", "onset", "pitch", "found", "dur")}
    precision = t["found"] / t["pred"] if t["pred"] else 0
    recall = t["found"] / t["truth"] if t["truth"] else 0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0
    return {
        "takes": len(rows), "notes": t["truth"],
        "note_f1": round(100 * f1, 1),
        "pitch": round(100 * t["pitch"] / t["onset"], 1) if t["onset"] else 0,
        "rhythm": round(100 * t["dur"] / t["found"], 1) if t["found"] else 0,
        "key": round(100 * sum(r["key_ok"] for r in rows) / len(rows), 1),
        "latency_ms_median": round(statistics.median(r["ms"] for r in rows), 2),
        "latency_ms_max": round(max(r["ms"] for r in rows), 2),
    }


class Command(BaseCommand):
    help = "Measure transcription accuracy on a seeded synthetic test set (legato rule on vs off)."

    def add_arguments(self, parser):
        parser.add_argument("--takes", type=int, default=60, help="Melodies per singer level.")
        parser.add_argument("--seed", type=int, default=7)
        parser.add_argument("--frame", type=float, default=0.016,
                            help="Seconds between pitch frames (0.016 now, 0.033 for older clients).")
        parser.add_argument("--method", choices=["key", "classic"], default="key",
                            help="Note decoder for the main table (the comparison runs both).")

    def handle(self, *args, **opts):
        global FRAME
        FRAME = opts["frame"]
        rng = random.Random(opts["seed"])
        results = {"seed": opts["seed"], "takes_per_level": opts["takes"], "frame_seconds": FRAME,
                   "levels": {}, "by_tempo": {}}
        rows_all = {True: [], False: []}
        for level in LEVELS:
            if level in FAST_LEVELS or level in HABIT_LEVELS:
                continue
            rows = {True: [], False: []}
            for _ in range(opts["takes"]):
                truth, key, bpm, bpb = make_melody(rng)
                count_in = bpb
                frames = sing(truth, bpm, level, rng, count_in)
                for legato in (False, True):
                    t0 = time.perf_counter()
                    pred = music.frames_to_notes(frames, bpm, bpb, 4, count_in, legato=legato,
                                                 method=opts["method"])
                    est = music.estimate_key(pred)
                    music.notes_to_abc(music.strip_raw(pred), bpm=bpm, beats_per_bar=bpb, key_name=est)
                    ms = (time.perf_counter() - t0) * 1000
                    row = score_take(truth, pred)
                    row.update(key_ok=est == key, ms=ms, bpm=bpm, level=level)
                    rows[legato].append(row)
                    rows_all[legato].append(row)
            results["levels"][level] = {"before_legato": summarise(rows[False]), "after_legato": summarise(rows[True])}
        for bpm in (72, 96, 120):
            results["by_tempo"][bpm] = {
                "before_legato": summarise([r for r in rows_all[False] if r["bpm"] == bpm]),
                "after_legato": summarise([r for r in rows_all[True] if r["bpm"] == bpm]),
            }
        results["overall"] = {"before_legato": summarise(rows_all[False]), "after_legato": summarise(rows_all[True])}

        self.stdout.write(f"\nTranscription evaluation · seed {opts['seed']} · {opts['takes']} takes per level"
                          f" · one frame every {FRAME * 1000:g} ms\n")
        header = f"{'level':<10}{'version':<15}{'notes':>6}{'note F1':>9}{'pitch':>8}{'rhythm':>8}{'key':>7}{'ms':>7}"
        self.stdout.write(header)
        self.stdout.write("-" * len(header))
        for level, r in list(results["levels"].items()) + [("OVERALL", results["overall"])]:
            for label, k in (("before legato", "before_legato"), ("after legato", "after_legato")):
                s = r[k]
                self.stdout.write(f"{level:<10}{label:<15}{s['notes']:>6}{s['note_f1']:>8}%{s['pitch']:>7}%"
                                  f"{s['rhythm']:>7}%{s['key']:>6}%{s['latency_ms_median']:>7}")
        # ---- Decoder comparison: classic (median per segment) vs key-aware (auto key / known key),
        # on the same takes, for every level including the fast runs.
        results["method"] = opts["method"]
        results["decoders"] = {}
        cmp_rng = random.Random(opts["seed"] + 1)
        self.stdout.write("\nDecoder comparison (same takes; legato on): note F1 / pitch / rhythm")
        self.stdout.write(f"{'level':<12}{'classic':>22}{'key (auto key)':>22}{'key (known key)':>22}")
        for level in LEVELS:
            rows = {"classic": [], "key_auto": [], "key_known": []}
            for _ in range(opts["takes"]):
                fast = level in FAST_LEVELS
                truth, key, bpm, bpb = (make_fast_melody if fast else make_melody)(cmp_rng)
                frames = sing(truth, bpm, level, cmp_rng, bpb)
                for name, kw in (("classic", {"method": "classic"}), ("key_auto", {}),
                                 ("key_known", {"key_name": key})):
                    pred = music.frames_to_notes(frames, bpm, bpb, 4, bpb, **kw)
                    row = score_take(truth, pred)
                    row.update(key_ok=music.estimate_key(pred) == key, ms=0, bpm=bpm, level=level)
                    rows[name].append(row)
            summ = {k: summarise(v) for k, v in rows.items()}
            results["decoders"][level] = summ
            cell = lambda x: f"{x['note_f1']:>6}/{x['pitch']:>5}/{x['rhythm']:>5}"
            self.stdout.write(f"{level:<12}{cell(summ['classic']):>22}{cell(summ['key_auto']):>22}"
                              f"{cell(summ['key_known']):>22}")

        # ---- Pitch profile: the flat singer, transcribed without and with what calibration learns.
        prof_rng = random.Random(opts["seed"] + 2)
        rows = {"without": [], "with": []}
        for _ in range(opts["takes"]):
            truth, key, bpm, bpb = make_melody(prof_rng)
            frames = sing(truth, bpm, "flat", prof_rng, bpb)
            for name, singer in (("without", None), ("with", FLAT_PROFILE)):
                row = score_take(truth, music.frames_to_notes(frames, bpm, bpb, 4, bpb, singer=singer))
                row.update(key_ok=True, ms=0, bpm=bpm, level="flat")
                rows[name].append(row)
        results["pitch_profile"] = {k: summarise(v) for k, v in rows.items()}
        w, wo = results["pitch_profile"]["with"], results["pitch_profile"]["without"]
        self.stdout.write(f"\nFlat singer (40-65 cents flat): without profile {wo['note_f1']}% F1 / {wo['pitch']}% pitch;"
                          f" with profile {w['note_f1']}% F1 / {w['pitch']}% pitch")

        out = Path(settings.BASE_DIR) / "docs" / "evaluation" / "transcription_eval.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2))
        self.stdout.write(self.style.SUCCESS(f"\nSaved {out.relative_to(settings.BASE_DIR)}"))
