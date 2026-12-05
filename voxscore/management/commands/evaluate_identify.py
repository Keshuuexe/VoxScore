"""
python manage.py evaluate_identify [--trials 6] [--seed 11] [--ai]

Offline evaluation of "What song is this?" (voxscore/songs.py), through the WHOLE pipeline:
a simulated singer -> 33 ms pitch frames -> frames_to_notes() -> identify(). No network.

How it works
  For every song in the built-in catalog, at three singer levels (clean, typical, messy, the
  same imperfections as evaluate_transcription), sing a random fragment of 6 or 10 notes:
  random starting note, random key (up to 5 semitones either way), random tempo 72-120 BPM,
  and at the messier levels some misremembered notes (a semitone or tone off).
  Also sing 150 random melodies that are NOT in the catalog, to measure false alarms.

Metrics
  top-1 / top-3       the right song is first / in the first three suggestions
  likely precision    when VoxScore says "Likely", how often it is right
  false alarm         random melodies that get a "Likely" match (should be ~0)
  latency             server time per identification

--ai additionally asks the live AI (Groq) to name catalog fragments with the catalog switched
off, and checks its answers against Apple's catalog; this needs GROQ_API_KEY and internet.

Results print as a table and are saved to docs/evaluation/identify_eval.json.
"""

import json
import random
import statistics
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from voxscore import music, songs
from voxscore.management.commands.evaluate_transcription import sing

WRONG = {"clean": 0.0, "typical": 0.06, "messy": 0.12}


MAX_SHIFT = 5   # set by --max-shift: how far from the catalog key the simulated singer may be


def fragment(song, length, rng, wrong):
    notes = song["notes"]
    n = min(length, len(notes))
    i = rng.randint(0, len(notes) - n)
    shift = rng.randint(-MAX_SHIFT, MAX_SHIFT)
    out = []
    for x in notes[i:i + n]:
        midi = x["midi"] + shift + (rng.choice([-2, -1, 1, 2]) if rng.random() < wrong else 0)
        out.append({"midi": midi, "start": x["start"] - notes[i]["start"], "dur": x["dur"]})
    return out


def pct(a, b):
    return round(100 * a / b, 1) if b else None


class Command(BaseCommand):
    help = "Evaluate song identification from singing (built-in catalog, full pipeline)."

    def add_arguments(self, parser):
        parser.add_argument("--trials", type=int, default=6)
        parser.add_argument("--max-shift", type=int, default=11,
                            help="Sing each fragment up to this many semitones from the catalog key (11 = any key).")
        parser.add_argument("--seed", type=int, default=11)
        parser.add_argument("--ai", action="store_true", help="Also evaluate the live AI guesses (needs Groq + internet).")

    def handle(self, *args, **opts):
        global MAX_SHIFT
        MAX_SHIFT = opts["max_shift"]
        rng = random.Random(opts["seed"])
        results, timings = {}, []
        self.stdout.write(f"\nSONG IDENTIFICATION · {len(songs.CATALOG)} catalog songs · {opts['trials']} takes each per cell\n")
        self.stdout.write(f"  {'level':<8} {'notes':>5}  {'top-1':>6} {'top-3':>6} {'likely prec.':>12}")
        for level in ("clean", "typical", "messy"):
            for length in (6, 10):
                top1 = top3 = likely = likely_ok = total = 0
                for song in songs.CATALOG:
                    for _ in range(opts["trials"]):
                        truth = fragment(song, length, rng, WRONG[level])
                        bpm = rng.choice([72, 96, 120])
                        frames = sing(truth, bpm, level, rng, count_in_beats=0)
                        t0 = time.perf_counter()
                        found = songs.identify(music.frames_to_notes(frames, bpm=bpm))
                        timings.append((time.perf_counter() - t0) * 1000)
                        slugs = [r["slug"] for r in found]
                        total += 1
                        top1 += bool(slugs) and slugs[0] == song["slug"]
                        top3 += song["slug"] in slugs
                        if found and found[0]["label"] == "Likely":
                            likely += 1
                            likely_ok += slugs[0] == song["slug"]
                row = dict(takes=total, top1=pct(top1, total), top3=pct(top3, total),
                           likely_precision=pct(likely_ok, likely), likely_rate=pct(likely, total))
                results[f"{level}_{length}"] = row
                self.stdout.write(f"  {level:<8} {length:>5}  {row['top1']:>5}% {row['top3']:>5}% {row['likely_precision']:>11}%")

        false_alarm = 0
        for _ in range(150):
            m, t, notes = rng.randint(55, 67), 0.0, []
            for _ in range(rng.choice([6, 10])):
                m = max(48, min(84, m + rng.choice([-5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 7])))
                d = rng.choice([0.5, 1, 1, 1.5, 2]); notes.append({"midi": m, "start": t, "dur": d}); t += d
            bpm = rng.choice([72, 96, 120])
            found = songs.identify(music.frames_to_notes(sing(notes, bpm, "typical", rng, 0), bpm=bpm))
            false_alarm += bool(found) and found[0]["label"] == "Likely"
        results["false_alarm_pct"] = pct(false_alarm, 150)
        results["latency_ms_median"] = round(statistics.median(timings), 2)
        self.stdout.write(f"\n  Random melodies called 'Likely': {results['false_alarm_pct']}% of 150")
        self.stdout.write(f"  Median time per identification: {results['latency_ms_median']} ms")

        if opts["ai"]:
            results["ai"] = self.evaluate_ai(rng)

        results.update(catalog_size=len(songs.CATALOG), trials=opts["trials"], seed=opts["seed"], max_shift=MAX_SHIFT)
        out = Path(settings.BASE_DIR) / "docs" / "evaluation" / "identify_eval.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2))
        self.stdout.write(f"\nSaved {out.relative_to(settings.BASE_DIR)}")

    def evaluate_ai(self, rng):
        """The AI alone (catalog off): does its Apple-verified first guess name the right song?"""
        from voxscore.ai import groq_client, guardrails, prompts, song_search
        if not groq_client.is_configured():
            self.stdout.write(self.style.WARNING("\n  --ai skipped: GROQ_API_KEY is not set."))
            return None
        self.stdout.write("\nAI GUESSES (catalog off, 8-note clean fragments, first verified guess)")
        right = asked = verified = 0
        for song in songs.CATALOG:
            notes = fragment(song, 8, rng, 0.0)
            try:
                reply = groq_client.chat(prompts.build_identify_messages(*song_search._describe(notes)), max_tokens=300)
            except groq_client.GroqUnavailable as exc:
                self.stdout.write(self.style.WARNING(f"  stopped: {exc}"))
                break
            asked += 1
            guesses = guardrails.validate_song_list(guardrails.parse_json_object(reply["text"]), "guesses")
            first = next((g for g in guesses if song_search.verify(g["title"], g["artist"])), None)
            verified += first is not None
            ok = bool(first) and song_search._norm(song["title"])[:8] in song_search._norm(first["title"])
            right += ok
            self.stdout.write(f"  {'RIGHT' if ok else '  -  '}  {song['title'][:34]:<34} -> {first['title'] if first else '(no verified guess)'}")
        row = dict(asked=asked, verified_pct=pct(verified, asked), right_pct=pct(right, asked))
        self.stdout.write(f"  AI named the right song {row['right_pct']}% of the time ({asked} songs)")
        return row
