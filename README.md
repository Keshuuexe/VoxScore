# VoxScore

**Train your voice, score your songs.** INFO 490 startup project by Keshav Arya.

VoxScore is an all-in-one web app for singers: a tuner with live pitch, rhythm and tone feedback,
a metronome, tuning drones, a warmup library from a cappella, Western, Indian classical and
other traditions, and a Studio that turns a sung melody into sheet music you can edit and build
into an arrangement. An AI theory tutor and practice coach help along the way, and AI harmony
suggestions are available as an **optional** feature that is off by default.

- Django project: `voxsite` (settings, URLs)
- Django app: `voxscore` (models, views, music logic, AI layer)
- Built with the same structure as Unopsis: split settings, secrets in `.env`, a committed
  seeded `db.sqlite3`, an `ai/` package with guardrails and fallbacks, and GitHub Actions CI.

---

## Setup

Requires **Python 3.11+**.

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # Mac / Linux

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create your local .env (git-ignored, never committed)
copy .env.example .env            # Windows
# cp .env.example .env            # Mac / Linux
#    then replace SECRET_KEY with a fresh value:
python -c "import secrets; print(secrets.token_urlsafe(50))"

# 4. The database is already in the repo (warmup library + demo account). Apply any newer migrations:
python manage.py migrate

# 5. Run it
python manage.py runserver
```

Open http://127.0.0.1:8000/ and log in with the demo account, or create your own:

| Username | Password |
|---|---|
| `demo` | `voxscore-demo` |

`python manage.py seed_demo` resets the demo account at any time.

> **Microphone:** browsers only allow the microphone on `https://` sites or on `localhost` /
> `127.0.0.1`. Use one of those addresses when testing locally.

---

## The screens (from the wireframes)

| # | Screen | URL | What works |
|---|---|---|---|
| 1 | Log in / Sign up | `/accounts/login/`, `/accounts/signup/` | Django auth with VoxScore's templates; sign-up creates a profile and logs in |
| 2 | Dashboard | `/dashboard/` | Practice and Studio cards, recent work, practice streak, quick tuner |
| 3 | Practice: Tuner | `/practice/` | Live note + cents needle, pitch/rhythm/tone bars (tone measures vibrato separately), metronome, drone, note player, timing calibration; saves the session and offers AI coach tips |
| 4 | Warmup library | `/practice/warmups/` | 11 warmups, search, filter by tradition and focus |
| 5 | Warmup session | `/practice/warmups/<slug>/` | Plays each step, transposed to your range; live pitch line vs target notes; scores against the targets |
| 6 | Studio: Record | `/studio/` | Tempo, meter, key, count-in, timing and pitch calibration; REC records and pauses (each restart has a one-bar count-in and carries on on the beat), a DAW-style arrange view and transport to listen back, then **Transcribe** |
| 6b | Studio: Arrangements | `/studio/arrangements/` | Every score the user has recorded, with an engraved preview of its opening bars; search, sort, open, record a part, export, delete |
| 7 | Score page | `/studio/<id>/` | Laid out like MuseScore: a transport bar (play / pause / stop, position, 50–125% speed, mute per part), every part engraved on white A4 pages on a grey desk (paper stays white in dark mode) with zoom and a status bar, click a note to select it, **drag it up or down to change its pitch**, or edit it with the palette or MuseScore's shortcuts (↑↓ pitch, Ctrl+↑↓ octave, 3–7 length, `.` dot, Del, Ctrl+Z/Y, Space), a one-line report on the take just recorded, tools for fixing transcription slips (Join `+`, Split `/`, insert `N`, letters A–G for pitch, Alt+←→ to nudge), **Quick fixes** that spot likely slips (a long note split by a breath, a slide between notes, a note just outside the key, a tiny rest) and fix them in one click, a **Note names** switch that writes C, D, E… under the staff, export to MusicXML, MIDI, ABC or JSON; "What song is this?" (recognise or search the song you covered, compare with the original melody); optional AI harmony panel |
| 8 | Learn | `/learn/<topic>/` | 7 short lessons with playable examples; starter questions that open the Tutor on that topic |
| 8b | Tutor | `/tutor/` | A coach, not just a Q&A: each answer comes with **Your voice** (your measured numbers), **Why it happens**, a **drill** in your range to play and **Sing it back**, **Listen for** and **Next time**; a **What I know about your voice** card (range, tuning by register, accuracy and steadiness trends, timing, practice, editable goals) and **Today's practice**; saved question history |
| 9 | Profile | `/profile/` | Range test and voice type, pitch profile (calibrate your pitch), accuracy chart, practice history, saved scores, AI settings |

---

## Look and feel

- **Theme ("Chrome & Ink"):** sheet music on manuscript paper, framed like a black-and-white
  electric guitar: a gloss-black top bar with chrome binding, black-lacquer and chrome-plate
  buttons, an amp-style VU meter in the tuner, and deep shadows (`static/css/voxscore.css`).
- **Logo:** the V is a quarter rest and a quarter note, the S is a treble clef
  (`templates/voxscore/_wordmark.html`, `static/img/voxscore-logo.svg`).
- **Microphones:** everything that listens is drawn as a mic; the Studio record button is a
  studio mic with an "ON AIR" sign that lights up while recording.
- **Piano:** every note the app plays (homepage, note player, score editor, warmups, Learn,
  Tutor, Studio backing parts) is a sampled grand piano, one recording per key, loaded on
  first use and cached by the browser. Samples: FatBoy soundfont, CC BY-SA 3.0
  (`static/audio/piano/README.md`).
- **Section transitions** (`static/js/transitions.js`): moving to another section wipes a
  curtain across with that section's instrument on a staff, and the instrument plays a short
  phrase synthesised with the Web Audio API: piano (Dashboard), electric guitar (Practice),
  drums (Studio), harp (Learn), glockenspiel (Tutor), bass guitar (Profile). The curtain slides
  in (a GPU transform, not a clip) with a chrome leading edge and a soft shadow, then fades away
  at once on the new page (0.18 s), and the sounds pass
  through a compressor and soft limiter so loud hits don't crackle on laptop speakers. The speaker
  button in the top bar mutes them; reduced-motion users get plain page loads.
- **Light and dark mode** (`static/js/theme.js`): the moon / sun button in the top bar. Dark mode
  turns the page into the guitar's black body: white text, chrome-plate primary buttons, gunmetal
  secondary buttons, white-on-dark engraving. It follows the system setting until you choose, is
  set before the first paint (no white flash), and opens out in a circle from the button.
- **Glow:** titles catch a slow glint of light; titles, headings, scores and labels glow when
  clicked (`static/js/notes-fx.js`); live pitch traces glow, with a pulsing light on the newest
  point while recording. Ink bloom in light mode, white light in dark mode.
- **On pitch:** the tuner shows a green check (and the needle turns green) while you are within
  ±10 cents of a note; warmups show a small one beside "Now" when you are on the target note.

---

## How the sing-to-sheet-music pipeline works

1. **Browser** (`static/js/audio.js`, `static/js/pitch-worklet.js`): an **AudioWorklet** copies the
   microphone samples off the audio thread, stamped with the audio clock, and the page runs the
   **McLeod Pitch Method** (MPM, as in most modern tuners; computed with an FFT) on a ~43 ms
   window every 16 ms, giving about 60 frames a second: `{"t": seconds, "f": Hz, "a": loudness}`.
   MPM picks the first strong repeat of the wave, which avoids the octave errors plain
   autocorrelation makes. A **clarity gate** (the height of that repeat, 0-1) marks breaths and
   other noise as silence instead of a random pitch. Browsers without AudioWorklet fall back to an
   AnalyserNode. Only these numbers are sent to the server, never audio.
   - Frame times are on the same clock the metronome schedules its clicks on, so t = 0 is the
     first click to the sample. The device's **calibrated audio delay** is subtracted (below).
2. **Server** (`voxscore/music.py`):
   - `frames_to_notes()` decodes the frames into notes, removes the count-in, and snaps each
     note to a sixteenth-note grid. The decoder (`decode_notes()`) is **key-aware**, built for
     fast singing in the way voice-to-MIDI tools like Vochlea's Dubler 2 use scale "stickiness":
     a Viterbi search (an HMM, as in Ryynänen & Klapuri and Tony) chooses the most sensible note
     sequence for each phrase from how close every frame is to each note, whether the note is in
     the key (the user's key, or the 7-note scale that covers most of what was sung), whether it
     is a chord tone of the other parts sounding at that moment, and a cost for changing note.
     Glides between notes, scoops into a note and overshoots are folded in, and the shortest
     note it will write scales with the tempo. On the simulated-singer set it matches the first
     version on slow singing and is far better on fast runs (note F1 89.9% → 93.1%; messy fast
     runs 64.9% → 76.3%; `evaluate_transcription` prints the comparison). `method="classic"`
     keeps the first version (median pitch per segment) for comparison.
   - **Scoops and slides** use the *attack / stable* note model from pYIN and Tony
     (Mauch et al., 2015): `transition_mask()` marks the frames where the pitch is travelling
     between two steady notes (a step larger than the note's own wobble, so vibrato is not
     mistaken for a slide), and the decoder gives those frames less say (weight 0.3), so a scoop
     can no longer become an extra note. The new note's start is then moved back to where the
     voice *left* the old note, which keeps the rhythm right. The window is tempo-aware
     (0.6 of a sixteenth, 50-100 ms, longer for singers whose calibration shows long scoops).
     On the simulated set: scoopy singing 53.0% (first version) → 92.4% note F1, legato 67.4% →
     88.1%; typical and clean singing are unchanged (94.2%, 97.3%).
   - **Your pitch profile**: if the singer has calibrated, `correct_for_singer()` subtracts their
     usual offset (per low / mid / high register) before decoding, so a singer who is always 30¢
     flat gets the notes they meant. A simulated singer about 40¢ flat: 39.5% → 94.3% note F1.
     A dip in loudness splits a re-sung note ("G, G" rather than one long G), short noisy
     bursts are dropped, and a breath gap of up to one beat is held through rather than written
     as a rest (the Studio's **Breaths between notes** setting changes this).
   All its timing rules are in seconds and the frame rate is measured from the frames, so old
     30-frame clients still work; at 60 frames a second a silence of 75 ms (120 ms at 30) splits a
     re-sung note.
   - `estimate_key()` finds the key with the Krumhansl–Schmuckler key profiles.
   - `notes_to_abc()` writes ABC notation: rests in gaps, ties across bar lines, explicit
     accidentals, and the key signature.
3. **Browser** again: [abcjs](https://www.abcjs.net/) draws the ABC as sheet music. The score
   page uses `score_to_abc()`: all parts as voices of one tune, bracketed, four bars a system,
   accidentals written only where the key signature doesn't already give them, plus a note map
   (ABC characters → part and note) linking every engraved note to the note it is.
   The page works like MuseScore's page view (`static/js/editor.js`): abcjs engraves one system
   at a time and the systems are laid onto white A4 pages on a grey desk, with zoom (page width,
   50-200%, Ctrl+wheel), a status bar (pitch, duration, measure, beat, part) and a blue playback
   cursor. The paper stays white with black ink in dark mode. Click a note to select and hear it
   (MuseScore blue); **drag it up or down** to move it step by step on the staff, following the
   key signature, hearing each pitch (Esc cancels; Alt+Shift+↑↓ does the same from the keyboard).
4. **Export** (`notes_to_musicxml()`, `notes_to_midi()`): MusicXML 4.0 for MuseScore, Sibelius,
   Finale and Dorico (key, time, clef per part, ties across bar lines), and a type-1 MIDI file with
   one track per part for GarageBand, Logic, Ableton and FL Studio. Both are plain Python.

### Recording in the Studio (`static/js/recorder.js`)

- **REC records, REC again pauses.** Pressing REC to carry on gives a one-bar count-in and the
  take continues on the beat where it paused (a pause just after a beat goes back to that beat),
  so breaths and resets between phrases are never part of the take. Tempo and meter are locked
  until the take is transcribed or discarded.
- **Song time:** pitch frames and audio are placed on one timeline from beat 1 of bar 1, with
  the device's calibrated delay removed, so the server sees one continuous take
  (`count_in_beats: 0`) and playback lines up with the click.
- **Listen back first, like a DAW:** the take is drawn as regions with waveforms and the pitch
  line under a bar ruler. The transport has back to start, play / pause, a bar.beat.tick and
  time readout, and Click and Other parts switches. **Space** plays, **R** records, **Return**
  goes to the start, and clicking the timeline moves the playhead. Playback is normalised so
  quiet laptop mics are audible. The audio stays in the browser tab; Transcribe sends only the
  pitch frames.

### The Tutor as a coach (`voxscore/singer.py`, `static/js/tutor.js`)

Built from how good voice teachers work (see `claude/voxscore-tutor-blueprint.md` in the project):
one focus at a time, feedback that builds the singer's own ear, and a plan that carries over.

- **Singer model** (`singer.snapshot`): range and voice type, pitch profile by register, notes in
  tune and steadiness (recent sessions vs the six before), vibrato, timing from Studio takes,
  practice time and streak, the latest Studio take, and goals. Only measured data; a fact with
  no data says how to measure it.
- **What I know about your voice** (Tutor sidebar): those facts, **this week's focus** (the
  weakest area, the singer's own goal breaking ties), and goals (aim, what you're working
  towards, a date countdown, style), editable in place.
- **Structured answers**: Answer, Your voice, Why it happens, Try this (a drill moved into your
  range by octaves), Listen for, Next time. The model gets the facts in `<facts>` tags; any number
  in "Your voice" that isn't one of the measured numbers is replaced by a sentence built from the
  data (`singer.numbers_ok`). Without an AI model, common singing questions (high notes, going
  flat or sharp, steadiness, timing, range, how to practise) get built-in coaching and a
  purpose-built drill.
- **Sing it back**: listen, four clicks, sing one note per beat; rate how it felt **before**
  seeing the result; notes within ±25 cents get a check, others say which way to go; three tries
  make a round with a summary (progress and how often your feeling matched the meter). Each round
  is saved as a "Tutor check" session and teaches the pitch profile like a warmup.
- **Today's practice** (Dashboard and Tutor): a warm-up through nearly-closed lips (lip trills),
  a drill for the focus, a one-minute rest, and song work on your latest Studio take with a
  purpose for each run-through. Steps tick off from today's sessions; after about 30 minutes of
  singing in a day it suggests resting.

### Feedback scores

| Score | How it is measured |
|---|---|
| **Pitch** | % of sung frames within 25 cents of the nearest note (or of the warmup's target notes) |
| **Tone** | `tone_report()`: steadiness of each held note (≥ 0.35 s), skipping the scoop in and the release. A regular 4–8 Hz wave is **vibrato**, measured as rate (Hz), extent (± cents) and regularity, and is *not* counted as wobble: steadiness scores only the slow drift plus any irregular part. The browser runs the same method live (`Vox.analyzeTone`). |
| **Timing** | `timing_report()`: each note start against the nearest eighth of the click, reported as three separate things: average early/late (ms), consistency (± ms) and tempo drift (ms per bar), plus % of notes within 50 ms and 100 ms. |

### Calibrate your pitch (singer profile)

The **Calibrate your pitch** chip (Studio and Profile) plays 8 piano notes across the singer's
range. After each, the singer sings it back on "ah"; the dialog skips the first 0.3 s (the scoop),
folds octaves, and measures the median offset in cents, the steadiness (±¢) and how long the scoop
took. The result (`Profile.pitch_profile`) is a small table of low / mid / high offsets, shown as
a chart in the dialog and a card on the Profile page.

It keeps learning: every Studio take (offsets measured against the notes it decided on, weight 0.3)
and every warmup (against the warmup's target notes, weight 0.6) updates the profile with a moving
average, so it follows the singer as their pitch improves. A Studio take with no calibration can
still start a profile. **Practice scores are never corrected**: they still show the offset so the
singer can work on it. In a simulated test one 8-note calibration took a flat singer from 35.9%
to 92.3% note F1; learning from Studio takes alone reached about 87-90% within a few takes.

### Timing calibration

Speakers, headphones and especially Bluetooth delay sound, so without correction every singer
looks late. The **Calibrate timing** chip (Practice, Warmups, Studio) opens a dialog with three
ways to measure, saved per browser (`Vox.latency`) and subtracted from every frame:

- **Measure automatically**: plays 10 short beeps (a 30 ms 0.9–6 kHz sweep) and finds them in the
  microphone signal with a *matched filter* (normalised cross-correlation, after an 800 Hz
  high-pass), the way audio-latency testers do. It looks for the beep's *shape*, so talking,
  singing or clapping during the test can't be mistaken for it, and quiet laptop mics still work.
  Each beat must agree within a few ms, or the result is refused.
- **Clap along**: for headphones, or laptops that filter their own speaker sound out of the mic.
  Any beep the mic does hear is measured and subtracted first (a small echo canceller), so only
  the clap counts.
- **Set it by hand**: a slider, as a last resort.

The maths is in `static/js/calibrate-core.js`; `node tools/calibration_sim.js` tests it on
simulated recordings. Each saved session records the delay it used (`PracticeSession.details`).

Everything in `music.py` is plain Python and covered by `voxscore/tests_music.py`.

---

## AI features

See **[README_AI.md](README_AI.md)** for the full design. In short:

| Feature | Where | Model | Fallback |
|---|---|---|---|
| Theory tutor | Tutor page | Groq (`openai/gpt-oss-20b`), then optional local HF model | The lesson's built-in tip |
| Practice coach | After a tuner or warmup session | Groq | Rule-based tips for the weakest score |
| Harmony suggestions (**optional, off by default**) | Score editor | Groq | A diatonic third below the melody |
| "What song is this?" (song recognition + search for covers) | Score editor, after a take | Melody matcher + Groq, checked against Apple's iTunes Search API | The built-in catalog of public-domain melodies |

To turn the AI on, add a free Groq key from https://console.groq.com/keys to `.env`:

```
GROQ_API_KEY=your-key-here
```

Without a key, every feature still works using its fallback, and the page says so.

---

## Project structure

```
VoxScore/
├── manage.py
├── requirements.txt            # Django, django-environ, requests
├── requirements-ai.txt         # optional: torch + transformers for the local model
├── .env.example                # copy to .env
├── db.sqlite3                  # committed: warmup library + demo account
├── voxsite/                    # the Django project
│   ├── settings/{base,development,production}.py
│   ├── secrets_environment.py  # reads .env
│   └── urls.py, wsgi.py, asgi.py
├── voxscore/                   # the app
│   ├── models.py               # Profile, WarmupExercise, PracticeSession, Score, Part, AIEvent, TutorMessage
│   ├── music.py                # pitch, transcription, key, ABC, scoring, harmony rule
│   ├── lessons.py              # Learn content + Tutor starter questions
│   ├── songs.py                # public-domain melody catalog + "What song is this?" matcher
│   ├── views.py                # screens 2-9 + JSON endpoints
│   ├── auth_views.py           # screen 1
│   ├── ai_views.py             # Tutor page, coach, harmony, song identify/search
│   ├── ai/                     # groq_client, local_llm, guardrails, prompts, tutor, coach, harmony,
│   │                           #   song_search (AI guesses checked in Apple Music), telemetry
│   ├── management/commands/    # seed_demo, evaluate_transcription, evaluate_identify, evaluate_ai
│   ├── migrations/             # 0002 seeds warmups, 0003 Tutor history, 0004 song on Score
│   └── tests.py, tests_music.py, tests_ai.py, tests_songs.py
├── templates/                  # base.html, registration/, voxscore/ (incl. tutor.html, _wordmark.html, _instruments.html)
├── static/
│   ├── css/voxscore.css        # "Chrome & Ink" theme
│   ├── js/                     # audio, pitch-worklet, calibrate, pitchcal, tuner, warmup, recorder, editor, profile, song, transitions, notes-fx
│   ├── audio/piano/            # 88 grand-piano samples (CC BY-SA 3.0, see its README)
│   └── img/voxscore-logo.svg
├── docs/evaluation/            # saved results of the evaluate_* commands
└── .github/workflows/ci.yml
```

## Tests and CI

```bash
python manage.py test                                         # 176 tests, run offline
python manage.py check --settings=voxsite.settings.production
```

GitHub Actions runs both checks, the tests, a missing-migrations check and `collectstatic` on
every push and pull request to `main`. It also fails if `.env` is committed or `db.sqlite3` is missing.

## Deploying to PythonAnywhere

1. Clone the repo, create a virtualenv and `pip install -r requirements.txt` (not `requirements-ai.txt`).
2. Create `.env` with a new `SECRET_KEY`, `ALLOWED_HOSTS=<you>.pythonanywhere.com`, and optionally `GROQ_API_KEY`.
3. In the Web tab, point the WSGI file at `voxsite.wsgi` (it uses production settings), set the
   static files mapping `/static/` → `<repo>/staticfiles`, then run
   `python manage.py collectstatic --settings=voxsite.settings.production`.

## Known limits of this first version

- Transcription handles **one voice at a time** (build arrangements part by part).
- The "tone" score covers steadiness and vibrato from pitch alone; voice-quality measures from the
  audio spectrum (clarity/breathiness, ring, brightness) are the next step.
- Editing is note by note through the note strip; dragging notes on the staff is a future step.
- Export writes accidentals from the key; lyrics and chord symbols are a future step.
- "What song is this?" recognises sung melodies reliably (in any key) only for its 26 built-in
  public-domain songs; other songs rely on an AI guess the singer confirms, or on search.
