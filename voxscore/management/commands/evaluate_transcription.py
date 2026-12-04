"""
python manage.py evaluate_transcription [--takes 60] [--seed 7]

Offline evaluation of the sing-to-sheet-music pipeline (voxscore/music.py), with no AI model
and no network, so anyone can reproduce the numbers.

How it works
  1. Write a test set of melodies with known notes (seeded, so every run is identical):
     major and minor keys, 4/4 and 3/4, at 72, 96 and 120 BPM, with quarter, eighth, half and
     dotted rhythms.
  2. "Sing" each melody as the browser's pitch detector would report it: one frame every
     33 ms, with the imperfections of a real singer at three levels (clean, typical, messy):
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

FRAME = 0.033  # seconds between pitch frames, as in static/js/audio.js

KEYS = ["C major", "G major", "D major", "F major", "Bb major", "A minor", "E minor", "D minor"]

# Singer imperfections per level.
LEVELS = {
    "clean":   dict(detune=8,  vib=10, scoop=30,  jitter=0.015, breath=(0.04, 0.08), drop=0.01, octave=0.000),
    "typical": dict(detune=18, vib=25, scoop=70,  jitter=0.035, breath=(0.06, 0.13), drop=0.04, octave=0.005),
    "messy":   dict(detune=30, vib=40, scoop=110, jitter=0.060, breath=(0.08, 0.18), drop=0.08, octave=0.015),
}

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


def sing(notes, bpm, level, rng, count_in_beats):
    """Pitch frames for a sung take of `notes`, with this level's imperfections."""
    p = LEVELS[level]
    spb = 60.0 / bpm
    frames = []
    t = 0.0
    end_time = (count_in_beats + notes[-1]["start"] + notes[-1]["dur"]) * spb + 0.5
    # Precompute each note's sung window.
    windows = []
    for n in notes:
        onset = (count_in_beats + n["start"]) * spb + rng.gauss(0, p["jitter"])
        release = (count_in_beats + n["start"] + n["dur"]) * spb - rng.uniform(*p["breath"])
        detune = rng.gauss(0, p["detune"]) / 100
        windows.append((onset, release, n["midi"] + detune))
    while t < end_time:
        f = 0.0
        for onset, release, target in windows:
            if onset <= t < release:
                since = t - onset
                scoop = -p["scoop"] / 100 * max(0.0, 1 - since / 0.08)          # slide up into the note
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

    def handle(self, *args, **opts):
        rng = random.Random(opts["seed"])
        results = {"seed": opts["seed"], "takes_per_level": opts["takes"], "levels": {}, "by_tempo": {}}
        rows_all = {True: [], False: []}
        for level in LEVELS:
            rows = {True: [], False: []}
            for _ in range(opts["takes"]):
                truth, key, bpm, bpb = make_melody(rng)
                count_in = bpb
                frames = sing(truth, bpm, level, rng, count_in)
                for legato in (False, True):
                    t0 = time.perf_counter()
                    pred = music.frames_to_notes(frames, bpm, bpb, 4, count_in, legato=legato)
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

        self.stdout.write(f"\nTranscription evaluation · seed {opts['seed']} · {opts['takes']} takes per level\n")
        header = f"{'level':<10}{'version':<15}{'notes':>6}{'note F1':>9}{'pitch':>8}{'rhythm':>8}{'key':>7}{'ms':>7}"
        self.stdout.write(header)
        self.stdout.write("-" * len(header))
        for level, r in list(results["levels"].items()) + [("OVERALL", results["overall"])]:
            for label, k in (("before legato", "before_legato"), ("after legato", "after_legato")):
                s = r[k]
                self.stdout.write(f"{level:<10}{label:<15}{s['notes']:>6}{s['note_f1']:>8}%{s['pitch']:>7}%"
                                  f"{s['rhythm']:>7}%{s['key']:>6}%{s['latency_ms_median']:>7}")
        out = Path(settings.BASE_DIR) / "docs" / "evaluation" / "transcription_eval.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2))
        self.stdout.write(self.style.SUCCESS(f"\nSaved {out.relative_to(settings.BASE_DIR)}"))
