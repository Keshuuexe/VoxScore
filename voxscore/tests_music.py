"""Unit tests for voxscore/music.py: no database, no browser, just the music logic."""

import math
import random
import struct
import xml.etree.ElementTree as ET

from django.test import SimpleTestCase

from . import music


def sung_frames(midis, bpm=120, count_in_beats=0, beats_each=1, detune_cents=0, step=0.033):
    """Fake pitch frames as the browser would send them: one held note per beat, short gaps."""
    spb = 60 / bpm
    frames, t = [], 0.0
    while t < count_in_beats * spb:
        frames.append({"t": round(t, 3), "f": 0})
        t += step
    for i, m in enumerate(midis):
        start = (count_in_beats + i * beats_each) * spb
        t = start + 0.02
        while t < start + beats_each * spb - 0.06:
            frames.append({"t": round(t, 3), "f": music.midi_to_freq(m + detune_cents / 100)})
            t += step
    return frames


class PitchBasicsTests(SimpleTestCase):
    def test_a440_is_midi_69(self):
        self.assertAlmostEqual(music.freq_to_midi(440), 69)
        self.assertEqual(music.midi_to_name(69), "A4")
        self.assertEqual(music.midi_to_name(60), "C4")
        self.assertEqual(music.midi_to_name(61, flats=True), "Db4")

    def test_nearest_note_reports_cents(self):
        midi, cents = music.nearest_note(music.midi_to_freq(64.2))
        self.assertEqual(midi, 64)
        self.assertAlmostEqual(cents, 20, delta=0.5)


class TranscriptionTests(SimpleTestCase):
    def test_melody_is_transcribed_on_the_beat(self):
        melody = [67, 69, 71, 67]
        notes = music.frames_to_notes(sung_frames(melody), bpm=120)
        self.assertEqual([n["midi"] for n in notes], melody)
        self.assertEqual([n["start"] for n in notes], [0.0, 1.0, 2.0, 3.0])
        self.assertTrue(all(n["dur"] == 1.0 for n in notes))

    def test_count_in_is_skipped(self):
        notes = music.frames_to_notes(sung_frames([60, 62], count_in_beats=4), bpm=120,
                                      count_in_beats=4)
        self.assertEqual(notes[0]["start"], 0.0)
        self.assertEqual([n["midi"] for n in notes], [60, 62])

    def test_slightly_flat_singing_rounds_to_the_intended_note(self):
        notes = music.frames_to_notes(sung_frames([65], detune_cents=-30), bpm=100)
        self.assertEqual(notes[0]["midi"], 65)

    def test_a_single_glitch_frame_does_not_split_a_note(self):
        frames = sung_frames([64], bpm=60)
        frames[10]["f"] = music.midi_to_freq(76)  # one octave-error frame
        notes = music.frames_to_notes(frames, bpm=60)
        self.assertEqual(len(notes), 1)

    def test_silence_gives_no_notes(self):
        self.assertEqual(music.frames_to_notes([{"t": 0.1, "f": 0}] * 20, bpm=90), [])

    def test_malformed_frames_are_ignored(self):
        self.assertEqual(music.frames_to_notes([{"t": "x"}, None, {"f": 300}], bpm=90), [])

    def test_bad_tempo_raises(self):
        with self.assertRaises(ValueError):
            music.frames_to_notes([], bpm=0)


class KeyTests(SimpleTestCase):
    def test_g_major_melody(self):
        notes = [{"midi": m, "start": i, "dur": 1} for i, m in enumerate([67, 71, 74, 72, 69, 66, 67])]
        self.assertEqual(music.estimate_key(notes), "G major")

    def test_a_minor_melody(self):
        notes = [{"midi": m, "start": i, "dur": d}
                 for i, (m, d) in enumerate([(69, 2), (72, 1), (76, 2), (74, 1), (72, 1), (71, 1), (69, 3)])]
        self.assertEqual(music.estimate_key(notes), "A minor")

    def test_empty(self):
        self.assertEqual(music.estimate_key([]), "")

    def test_parse_key_falls_back_to_c_major(self):
        self.assertEqual(music.parse_key("nonsense"), (0, "major"))
        self.assertEqual(music.parse_key("Bb major"), (10, "major"))


class AbcTests(SimpleTestCase):
    def test_header_and_bar_lines(self):
        abc = music.notes_to_abc([{"midi": 60, "start": 0, "dur": 4}], bpm=100, key_name="C major")
        self.assertIn("M:4/4", abc)
        self.assertIn("K:C", abc)
        self.assertIn("Q:1/4=100", abc)
        self.assertIn("C16 |]", abc)

    def test_gaps_become_rests_and_long_notes_are_tied_over_the_bar(self):
        abc = music.notes_to_abc([{"midi": 62, "start": 1, "dur": 5}], key_name="C major")
        self.assertIn("z4 D12- | D8", abc)

    def test_accidental_is_cancelled_later_in_the_bar(self):
        abc = music.notes_to_abc([{"midi": 61, "start": 0, "dur": 1}, {"midi": 60, "start": 1, "dur": 1}],
                                 key_name="C major")
        self.assertIn("^C4 =C4", abc)

    def test_octaves(self):
        abc = music.notes_to_abc([{"midi": 72, "start": 0, "dur": 1}, {"midi": 48, "start": 1, "dur": 1}],
                                 key_name="C major")
        self.assertIn("c4 C,4", abc)

    def test_minor_key_signature(self):
        self.assertIn("K:Em", music.notes_to_abc([], key_name="E minor"))


class FeedbackScoreTests(SimpleTestCase):
    def test_in_tune_singing_scores_high(self):
        self.assertEqual(music.pitch_accuracy(sung_frames([60, 64])), 100.0)

    def test_out_of_tune_singing_scores_low(self):
        self.assertEqual(music.pitch_accuracy(sung_frames([60], detune_cents=45)), 0.0)

    def test_targets_catch_a_confident_wrong_note(self):
        frames = sung_frames([62])
        self.assertEqual(music.pitch_accuracy(frames), 100.0)
        self.assertEqual(music.pitch_accuracy(frames, targets=[60]), 0.0)

    def test_no_voice_gives_none(self):
        self.assertIsNone(music.pitch_accuracy([]))
        self.assertIsNone(music.tone_stability([]))
        self.assertIsNone(music.rhythm_accuracy([]))

    def test_rhythm_is_perfect_on_the_grid(self):
        self.assertEqual(music.rhythm_accuracy([{"raw_start": 1.0}, {"raw_start": 2.5}]), 100.0)

    def test_steady_tone_scores_high(self):
        self.assertGreaterEqual(music.tone_stability(sung_frames([60], bpm=40)), 95)


class RangeAndHarmonyTests(SimpleTestCase):
    def test_voice_types(self):
        self.assertEqual(music.voice_type_for_range(40, 62), "bass")
        self.assertEqual(music.voice_type_for_range(57, 79), "soprano")

    def test_warmup_fits_the_users_range(self):
        pattern, steps = [0, 4, 7, 12], 5
        start = music.fit_pattern_start(pattern, steps, 60, low=48, high=67)
        self.assertGreaterEqual(start, 48)
        self.assertLessEqual(start + 12 + steps - 1, 67)

    def test_no_range_uses_default(self):
        self.assertEqual(music.fit_pattern_start([0, 2], 3, 57), 57)

    def test_third_below_in_c_major(self):
        melody = [{"midi": m, "start": i, "dur": 1} for i, m in enumerate([64, 65, 67, 72])]
        harmony = music.harmony_line(melody, "C major")
        self.assertEqual([n["midi"] for n in harmony], [60, 62, 64, 69])
        self.assertEqual([n["start"] for n in harmony], [0, 1, 2, 3])

    def test_third_below_stays_in_key_with_sharps(self):
        melody = [{"midi": 71, "start": 0, "dur": 1}, {"midi": 67, "start": 1, "dur": 1}]
        harmony = music.harmony_line(melody, "G major")
        self.assertEqual([n["midi"] for n in harmony], [67, 64])


class ValidateNotesTests(SimpleTestCase):
    def test_accepts_and_sorts(self):
        notes = music.validate_notes([{"midi": "62", "start": 1, "dur": 1}, {"midi": 60, "start": 0, "dur": 1}])
        self.assertEqual([n["midi"] for n in notes], [60, 62])

    def test_rejects_bad_input(self):
        for bad in ["x", [1], [{"midi": 200, "start": 0, "dur": 1}],
                    [{"midi": 60, "start": -1, "dur": 1}], [{"midi": 60, "start": 0, "dur": 0}],
                    [{"midi": 60}]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                music.validate_notes(bad)


def frames_from(spec, step=0.033):
    """Frames from [(seconds, midi or None, loudness)] runs; None = silence."""
    frames, t = [], 0.0
    for secs, midi, a in spec:
        end = t + secs
        while t < end - 1e-9:
            f = music.midi_to_freq(midi) if midi is not None else 0
            frames.append({"t": round(t, 3), "f": round(f, 1), "a": a})
            t += step
    return frames


class BreathTests(SimpleTestCase):
    """Breathing, re-sung notes and noise (the fixes from real recordings)."""

    # At 60 BPM one beat = 1 second, so the numbers below read directly in beats.

    def test_breath_inside_a_held_note_is_held_by_default(self):
        # G held 1.4 s, then a 0.6 s breath (silence), then A: written as G for 2 beats.
        frames = frames_from([(1.4, 67, 0.15), (0.6, None, 0.01), (1.0, 69, 0.15)])
        notes = music.frames_to_notes(frames, bpm=60)
        self.assertEqual([(n["midi"], n["start"], n["dur"]) for n in notes], [(67, 0, 2.0), (69, 2.0, 1.0)])

    def test_rests_option_writes_the_gap(self):
        frames = frames_from([(1.4, 67, 0.15), (0.6, None, 0.01), (1.0, 69, 0.15)])
        notes = music.frames_to_notes(frames, bpm=60, breath_beats=0)
        self.assertLess(notes[0]["dur"], 2.0)   # the gap stays a rest

    def test_repeated_note_is_split_by_the_loudness_dip(self):
        frames = frames_from([(0.95, 67, 0.15), (0.05, 67, 0.03), (1.0, 67, 0.15)])
        notes = music.frames_to_notes(frames, bpm=60)
        self.assertEqual([(n["midi"], n["start"]) for n in notes], [(67, 0), (67, 1.0)])

    def test_tremolo_does_not_split_a_held_note(self):
        # Loudness swelling and fading +-35% at 5.5 Hz (a strong tremolo) must stay one note.
        import math
        frames = [{"t": round(i * 0.033, 3), "f": round(music.midi_to_freq(67), 1),
                   "a": 0.15 * (1 + 0.35 * math.sin(2 * math.pi * 5.5 * i * 0.033))} for i in range(90)]
        notes = music.frames_to_notes(frames, bpm=60)
        self.assertEqual(len(notes), 1)

    def test_old_frames_without_loudness_still_work(self):
        frames = [{"t": f["t"], "f": f["f"]} for f in frames_from([(1.0, 60, 0.1), (1.0, 62, 0.1)])]
        self.assertEqual([n["midi"] for n in music.frames_to_notes(frames, bpm=60)], [60, 62])

    def test_short_noisy_burst_is_not_a_note(self):
        # What a breath looked like before the clarity gate: a few frames of random pitch.
        burst = [{"t": 2.0 + i * 0.033, "f": f, "a": 0.08} for i, f in enumerate([306.9, 1118.9, 579.9, 1378.5])]
        frames = frames_from([(1.0, 60, 0.15)]) + burst
        self.assertEqual([n["midi"] for n in music.frames_to_notes(frames, bpm=60)], [60])


def held_note(cents_at, seconds=1.5, step=0.016, midi=67):
    """Frames for one held note whose pitch is midi + cents_at(t) / 100."""
    return [{"t": round(i * step, 3), "f": round(music.midi_to_freq(midi + cents_at(i * step) / 100), 2),
             "a": 0.1} for i in range(int(seconds / step))]


class ToneReportTests(SimpleTestCase):
    """Steadiness sets vibrato aside; vibrato itself is measured (rate, extent, regularity)."""

    def test_vibrato_is_measured_and_not_counted_as_wobble(self):
        report = music.tone_report(held_note(lambda t: 50 * math.sin(2 * math.pi * 5.6 * t)))
        self.assertGreaterEqual(report["steadiness"], 90)
        vib = report["vibrato"]
        self.assertAlmostEqual(vib["rate_hz"], 5.6, delta=0.3)
        self.assertAlmostEqual(vib["extent_cents"], 50, delta=8)
        self.assertEqual(vib["share"], 1.0)

    def test_vibrato_is_found_at_the_old_30_frame_rate_too(self):
        report = music.tone_report(held_note(lambda t: 40 * math.sin(2 * math.pi * 6 * t), step=0.033))
        self.assertAlmostEqual(report["vibrato"]["rate_hz"], 6.0, delta=0.4)

    def test_irregular_wobble_scores_low_and_is_not_vibrato(self):
        rng, drift = random.Random(3), [0.0]

        def wobble(_):
            drift[0] += rng.uniform(-6, 6)
            return drift[0]
        report = music.tone_report(held_note(wobble))
        self.assertIsNone(report["vibrato"])
        self.assertLess(report["steadiness"], 70)

    def test_slow_drift_scores_lower_than_a_steady_note(self):
        steady = music.tone_report(held_note(lambda t: 0))["steadiness"]
        drifting = music.tone_report(held_note(lambda t: 40 * t))["steadiness"]
        self.assertGreaterEqual(steady, 95)
        self.assertLess(drifting, 75)

    def test_scoop_into_the_note_is_ignored(self):
        report = music.tone_report(held_note(lambda t: -60 * max(0.0, 1 - t / 0.07)))
        self.assertGreaterEqual(report["steadiness"], 95)

    def test_short_notes_are_left_out(self):
        self.assertIsNone(music.tone_report(held_note(lambda t: 0, seconds=0.25)))


class TimingReportTests(SimpleTestCase):
    def test_consistently_late_singer(self):
        r = music.timing_report([{"raw_start": b + 0.08} for b in range(8)], bpm=120)  # 40 ms late
        self.assertEqual((r["bias_ms"], r["spread_ms"], r["perfect"]), (40, 0, 100))

    def test_dragging_is_reported_as_drift(self):
        r = music.timing_report([{"raw_start": b + 0.02 * b} for b in range(12)], bpm=120)
        self.assertGreater(r["drift_ms"], 30)

    def test_too_few_notes(self):
        self.assertIsNone(music.timing_report([{"raw_start": 1.0}], bpm=100))


class FrameRateTests(SimpleTestCase):
    """The AudioWorklet detector sends ~60 frames a second; old clients send ~30."""

    def test_frame_step_is_measured(self):
        self.assertAlmostEqual(music.frame_step(held_note(lambda t: 0)), 0.016, places=3)
        self.assertEqual(music.frame_step([]), 0.033)

    def test_melody_at_60_frames_a_second(self):
        frames = sung_frames([60, 62, 64, 65, 67], bpm=100, step=0.016)
        self.assertEqual([n["midi"] for n in music.frames_to_notes(frames, bpm=100)], [60, 62, 64, 65, 67])

    def test_repeated_note_with_a_short_gap_is_split_at_60_fps(self):
        frames = frames_from([(0.6, 62, None), (0.08, None, None), (0.6, 62, None)], step=0.016)
        notes = music.frames_to_notes(frames, bpm=60, breath_beats=0)
        self.assertEqual([n["midi"] for n in notes], [62, 62])

    def test_one_glitch_frame_does_not_split_at_60_fps(self):
        frames = held_note(lambda t: 0)
        frames[40]["f"] = round(music.midi_to_freq(79), 2)
        self.assertEqual(len(music.frames_to_notes(frames, bpm=60)), 1)


class MusicXmlTests(SimpleTestCase):
    MELODY = [{"midi": 67, "start": 0, "dur": 1}, {"midi": 69, "start": 1, "dur": 0.5},
              {"midi": 70, "start": 1.5, "dur": 3.5}, {"midi": 66, "start": 5, "dur": 1.5}]

    def parse(self, **kw):
        xml = music.notes_to_musicxml([("Melody", self.MELODY), ("Bass", [{"midi": 43, "start": 0, "dur": 4}])], **kw)
        return ET.fromstring(xml.split("\n", 2)[2])

    def test_every_bar_is_full_and_parts_are_named(self):
        root = self.parse(title="Test & <me>", key_name="G minor")
        self.assertEqual([p.text for p in root.iter("part-name")], ["Melody", "Bass"])
        self.assertEqual(root.find(".//work-title").text, "Test & <me>")
        for part in root.findall("part"):
            for bar in part.findall("measure"):
                self.assertEqual(sum(int(n.find("duration").text) for n in bar.findall("note")), 16)

    def test_key_clef_ties_and_flats(self):
        root = self.parse(key_name="G minor")
        self.assertEqual(root.find(".//fifths").text, "-2")
        clefs = [c.find("sign").text for c in root.iter("clef")]
        self.assertEqual(clefs, ["G", "F"])
        bflat = [n for n in root.iter("note") if n.find("pitch/step") is not None
                 and n.find("pitch/step").text == "B"]
        self.assertTrue(all(n.find("pitch/alter").text == "-1" for n in bflat))
        self.assertEqual([t.get("type") for t in bflat[0].findall("tie")], ["start"])

    def test_six_eight(self):
        xml = music.notes_to_musicxml([("M", [{"midi": 60, "start": 0, "dur": 6}])], bpm=60,
                                      beats_per_bar=6, beat_unit=8)
        root = ET.fromstring(xml.split("\n", 2)[2])
        self.assertEqual(root.find(".//beat-type").text, "8")
        self.assertEqual(root.find(".//sound").get("tempo"), "30")

    def test_key_fifths(self):
        self.assertEqual([music.key_fifths(k) for k in ("C major", "D major", "Bb major", "E minor", "C minor")],
                         [0, 2, -2, 1, -3])


class MidiTests(SimpleTestCase):
    def test_header_tracks_and_note_times(self):
        data = music.notes_to_midi([("Melody", MusicXmlTests.MELODY), ("Bass", [{"midi": 43, "start": 0, "dur": 2}])],
                                   bpm=120, key_name="G major")
        self.assertEqual(data[:4], b"MThd")
        fmt, ntracks, ppq = struct.unpack(">HHH", data[8:14])
        self.assertEqual((fmt, ntracks, ppq), (1, 3, 480))
        self.assertIn(bytes([0xFF, 0x51, 0x03]) + (500000).to_bytes(3, "big"), data)   # 120 BPM
        self.assertIn(bytes([0xFF, 0x59, 0x02, 1, 0]), data)                             # G major
        self.assertEqual(data.count(b"MTrk"), 3)


def glided_run(midis, note_s=0.12, glide=0.04, step=0.016, detune=None):
    """A fast legato run: each note held note_s seconds, the voice sliding glide seconds between."""
    frames, t = [], 0.0
    for i, m in enumerate(midis):
        end = t + note_s
        start = t
        while t < end - 1e-9:
            since = t - start
            pitch = m + (detune or {}).get(i, 0)
            if i and since < glide:
                pitch = midis[i - 1] + (m - midis[i - 1]) * since / glide
            frames.append({"t": round(t, 3), "f": round(music.midi_to_freq(pitch), 2), "a": 0.1})
            t += step
    return frames


class KeyAwareDecoderTests(SimpleTestCase):
    """music.decode_notes: Dubler-style key stickiness for fast singing."""

    RUN = [67, 69, 71, 72, 74, 72, 71, 69, 67, 64, 62, 60]      # G major / C major scale run

    def test_fast_glided_run_is_written_note_for_note(self):
        frames = glided_run(self.RUN)                         # 16ths at 125 BPM, 40 ms glides
        notes = music.frames_to_notes(frames, bpm=125, key_name="C major")
        self.assertEqual([n["midi"] for n in notes], self.RUN)

    def test_classic_decoder_is_kept_for_comparison(self):
        frames = glided_run([60, 64, 67])
        notes = music.frames_to_notes(frames, bpm=60, method="classic")
        self.assertEqual(notes[0]["midi"], 60)

    def test_scoop_into_a_note_is_not_written(self):
        # C, then B approached from below (dipping toward Bb) on a slow beat.
        frames = frames_from([(0.9, 60, 0.1)], step=0.016)
        t0 = frames[-1]["t"] + 0.016
        for i in range(60):
            t = t0 + i * 0.016
            dip = -0.8 * max(0.0, 1 - (t - t0) / 0.09)
            frames.append({"t": round(t, 3), "f": round(music.midi_to_freq(59 + dip), 2), "a": 0.1})
        notes = music.frames_to_notes(frames, bpm=60, key_name="C major")
        self.assertEqual([n["midi"] for n in notes], [60, 59])

    def test_ambiguous_pitch_goes_to_the_chord_tone(self):
        # Halfway between E and F, both in C major: the other part holds a C major chord.
        frames = glided_run([64.5], note_s=0.6)
        chord = music.chord_lookup([[{"midi": 48, "start": 0, "dur": 4}, ], [{"midi": 52, "start": 0, "dur": 4}]], bpm=60)
        notes, _ = music.decode_notes(frames, "C major", chord)
        self.assertEqual([n[2] for n in notes], [64])

    def test_a_held_chromatic_note_is_kept(self):
        # F# in C major, sung clearly and long: a deliberate accidental, not a glide.
        frames = glided_run([64, 66, 67], note_s=0.5)
        notes = music.frames_to_notes(frames, bpm=60, key_name="C major")
        self.assertEqual([n["midi"] for n in notes], [64, 66, 67])

    def test_scale_is_found_from_what_was_sung(self):
        share = [0.0] * 12
        for pc, w in ((7, 3), (9, 2), (11, 2), (0, 1), (2, 2), (4, 1), (6, 1)):
            share[pc] = w
        self.assertEqual(sorted(music.best_scale(share)), [0, 2, 4, 6, 7, 9, 11])   # G major


class FullScoreTests(SimpleTestCase):
    """music.score_to_abc: every part on one engraved page, plus the click-to-edit note map."""

    def test_parts_are_voices_with_names_and_a_bracket(self):
        abc, note_map = music.score_to_abc([("Soprano", [{"midi": 72, "start": 0, "dur": 4}]),
                                            ("Bass", [{"midi": 43, "start": 0, "dur": 4}])],
                                           title="Hymn", composer="Arranged by me")
        self.assertIn("%%score [P1 P2]", abc)
        self.assertIn('V:P1 clef=treble name="Soprano"', abc)
        self.assertIn('V:P2 clef=bass name="Bass"', abc)
        self.assertIn("C:Arranged by me", abc)
        self.assertEqual([(p, n) for _, _, p, n in note_map], [(0, 0), (1, 0)])

    def test_note_map_points_at_each_written_note(self):
        notes = [{"midi": 67, "start": 0, "dur": 1}, {"midi": 69, "start": 1, "dur": 4}]   # 2nd crosses the bar
        abc, note_map = music.score_to_abc([("Melody", notes)])
        written = [(abc[s:e], n) for s, e, _, n in note_map]
        self.assertEqual(written, [("G4", 0), ("A12", 1), ("A4", 1)])

    def test_accidentals_follow_the_key_signature_like_an_engraver(self):
        notes = [{"midi": m, "start": i, "dur": 1} for i, m in enumerate([70, 71, 70, 70])]
        abc, _ = music.score_to_abc([("M", notes)], key_name="G minor")
        self.assertIn("B4 =B4 _B4 B4", abc.splitlines()[-1])     # Bb is in the key: no flat sign

    def test_systems_hold_four_bars(self):
        notes = [{"midi": 60, "start": b * 4, "dur": 4} for b in range(6)]
        abc, _ = music.score_to_abc([("A", notes), ("B", notes)])
        self.assertEqual([line[:6] for line in abc.splitlines() if line.startswith("[V:")],
                         ["[V:P1]", "[V:P2]", "[V:P1]", "[V:P2]"])


class NoteNamesAndSpellingTests(SimpleTestCase):
    def test_note_names_line_skips_tied_continuations(self):
        abc, _ = music.score_to_abc([("M", [{"midi": 67, "start": 0, "dur": 1}, {"midi": 69, "start": 1, "dur": 4}])],
                                    names=True)
        self.assertIn("w: G A *", abc)

    def test_minor_key_leading_note_is_a_sharp(self):
        abc, _ = music.score_to_abc([("M", [{"midi": 66, "start": 0, "dur": 1}, {"midi": 67, "start": 1, "dur": 1}])],
                                    key_name="G minor", names=True)
        self.assertIn("^F4 G4", abc)
        self.assertIn("w: F# G", abc)


def contour(pieces, step=0.016):
    """Frames from [(seconds, from_midi, to_midi)]: each piece glides linearly (from == to: held)."""
    frames, t = [], 0.0
    for secs, a, b in pieces:
        n = int(round(secs / step))
        for i in range(n):
            m = a + (b - a) * i / max(1, n - 1)
            frames.append({"t": round(t, 3), "f": round(music.midi_to_freq(m), 2), "a": 0.1})
            t += step
    return frames


class TransitionModelTests(SimpleTestCase):
    """Scoops and slides: the attack part of each note (Tony / pYIN note model)."""

    def test_vibrato_is_not_a_transition(self):
        frames = held_note(lambda t: 45 * math.sin(2 * math.pi * 5.5 * t), seconds=1.5)
        times = [f["t"] for f in frames]
        midis = [music.freq_to_midi(f["f"]) for f in frames]
        flagged = sum(music.transition_mask(times, midis)[10:-10])
        self.assertLessEqual(flagged, 2)            # at most a stray frame (it only lowers its weight)

    def test_a_slide_between_notes_is_a_transition(self):
        frames = contour([(0.5, 60, 60), (0.12, 60, 64), (0.5, 64, 64)])
        times = [f["t"] for f in frames]
        midis = [music.freq_to_midi(f["f"]) for f in frames]
        mask = music.transition_mask(times, midis)
        self.assertTrue(any(mask[33:38]))           # inside the slide
        self.assertFalse(any(mask[5:25]))           # the held C

    def test_deep_scoop_is_one_note_starting_where_the_scoop_began(self):
        # C held for a beat, then a scoop from Bb up to E over 120 ms, E held (60 BPM: 1 beat = 1 s).
        frames = contour([(0.88, 60, 60), (0.12, 62.5, 64), (0.9, 64, 64)])
        notes = music.frames_to_notes(frames, bpm=60, key_name="C major")
        self.assertEqual([(n["midi"], n["start"], n["dur"]) for n in notes], [(60, 0.0, 1.0), (64, 1.0, 1.0)])

    def test_slow_legato_slide_keeps_both_notes_and_the_rhythm(self):
        frames = contour([(0.9, 67, 67), (0.1, 67, 72), (0.9, 72, 72), (0.1, 72, 69), (0.9, 69, 69)])
        notes = music.frames_to_notes(frames, bpm=60, key_name="C major")
        self.assertEqual([(n["midi"], n["start"]) for n in notes], [(67, 0.0), (72, 1.0), (69, 2.0)])


FLAT = {"bands": {"low": {"midi": 55, "cents": -45.0, "n": 20}, "mid": {"midi": 62, "cents": -45.0, "n": 20},
                  "high": {"midi": 70, "cents": -70.0, "n": 20}}, "spread": 12.0}


class SingerProfileTests(SimpleTestCase):
    """The singer's pitch profile: learned, kept up to date, and used by transcription."""

    def test_bias_is_interpolated_between_registers(self):
        self.assertEqual(music.singer_bias(FLAT, 55), -45.0)
        self.assertEqual(music.singer_bias(FLAT, 66), -57.5)
        self.assertEqual(music.singer_bias(FLAT, 80), -70.0)
        self.assertEqual(music.singer_bias({}, 60), 0.0)

    def test_a_flat_singer_gets_the_notes_they_meant(self):
        sung = [67, 69, 71, 72]
        frames = [dict(f, f=f["f"] * 2 ** (-70 / 1200)) for f in sung_frames(sung, bpm=60, step=0.016)]
        without = [n["midi"] for n in music.frames_to_notes(frames, bpm=60, key_name="C major")]
        with_profile = [n["midi"] for n in music.frames_to_notes(frames, bpm=60, key_name="C major", singer=FLAT)]
        self.assertNotEqual(without, sung)
        self.assertEqual(with_profile, sung)

    def test_calibration_is_trusted_and_takes_nudge_it(self):
        cal = [{"midi": m, "cents": -40.0, "spread": 10.0} for m in (52, 55, 60, 62, 64, 69, 71)]
        p = music.update_singer_profile({}, cal, "calibration", when="2026-12-04T18:00:00")
        self.assertEqual(p["bands"]["mid"]["cents"], -40.0)
        self.assertEqual(p["calibrated"], "2026-12-04T18:00:00")
        self.assertIn("flat", music.describe_singer(p))
        # One Studio take that says "-10" moves it only a little; several move it a lot.
        once = music.update_singer_profile(p, [{"midi": 62, "cents": -10.0, "spread": 10.0}] * 4, "studio")
        self.assertTrue(-40 < once["bands"]["mid"]["cents"] < -33)
        for _ in range(12):
            once = music.update_singer_profile(once, [{"midi": 62, "cents": -10.0, "spread": 10.0}] * 6, "studio")
        self.assertGreater(once["bands"]["mid"]["cents"], -15)
        self.assertLessEqual(len(once["history"]), 40)

    def test_evidence_from_a_take_against_known_targets(self):
        notes = [{"midi": m, "start": i * 2, "dur": 1.5} for i, m in enumerate((60, 64, 67))]
        frames = [dict(f, f=f["f"] * 2 ** (-30 / 1200)) for f in sung_frames([60, 64, 67], bpm=60, beats_each=2, step=0.016)]
        samples = music.intonation_samples(frames, targets=[n["midi"] for n in notes])
        self.assertEqual([s["midi"] for s in samples], [60, 64, 67])
        self.assertTrue(all(abs(s["cents"] + 30) < 3 for s in samples))
