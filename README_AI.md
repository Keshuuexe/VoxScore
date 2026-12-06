# VoxScore: AI features

VoxScore's AI layer (`voxscore/ai/`) follows the same pattern as Unopsis: an external API
(Groq) for writing, an optional local Hugging Face model loaded lazily, strict guardrails on
everything that goes in and comes out, and a rule-based fallback so a missing key, a slow
network or a bad model answer never becomes an error page.

| Module | Job |
|---|---|
| `groq_client.py` | One `chat()` call to Groq's OpenAI-compatible API with `requests`; one exception type (`GroqUnavailable`) |
| `local_llm.py` | Optional local model (`AI_LOCAL_ENABLED=True` + `requirements-ai.txt`); imports torch only on first use |
| `guardrails.py` | `clean_text`, `find_injection`, `parse_json_object`, `validate_answer/tutor/coach/harmony` |
| `prompts.py` | All prompts in one file |
| `tutor.py`, `coach.py`, `harmony.py` | The three features |
| `telemetry.py` | One `AIEvent` row per request (feature, source, model, latency), even on failure |

## Feature 1: Tutor (its own Tutor page, `/tutor/`), now a coach

- **Coach mode (Dec 2026):** the system prompt is `TUTOR_COACH_SYSTEM`. Besides the question, the
  model gets the singer's measured facts (`singer.prompt_facts`, in `<facts>` tags, treated as
  data) and replies with `{"answer", "your_voice", "why", "drill": {"say", "notes"}, "check",
  "next"}`. `validate_tutor()` reads both this and the older short shape. After the reply,
  `tutor._coach()` moves the drill into the singer's range and replaces "your_voice" if it
  contains any number that wasn't measured. Without a model, `singer.rules_answer()` gives
  built-in coaching for common singing questions before falling back to the lesson tip.

- **Page:** one question box with a topic and recording picker and starter questions, the
  latest answer as a short card, and the user's earlier questions (`TutorMessage`) on the side.
  Each Learn lesson links to the Tutor with its topic already chosen.
- **Input:** the user's question, an optional topic, and optionally one of their own scores.
  For a score, only a short text summary is sent (`"G4 (1 beat), A4 (0.5 beat), ..."`, the key
  and the tempo), never audio.
- **Order:** clean → screen for prompt injection (refused before any model sees it) → Groq →
  local model if enabled → the lesson's built-in tip.
- The question is wrapped in `<question>` tags and the system prompt says to treat it as data.
- **Output:** JSON `{"answer": "...", "try": "...", "example": [60, 64, 67]}`. `validate_tutor()`
  caps the answer at about 60 words, removes markdown markers, and drops example notes outside
  a singable range (the answer is kept). A plain-text reply is still accepted as the answer.

## Feature 2: Practice coach (after a tuner or warmup session)

- **Input:** numbers only: activity, duration, pitch accuracy, rhythm accuracy, tone stability.
- **Output:** strict JSON `{"summary": "...", "tips": ["...", "..."]}`, validated (1–3 tips,
  each capped in length).
- **Fallback:** rule-based tips aimed at the weakest score.

## Feature 3: Harmony suggestions (optional, off by default)

AI-written harmony is a sensitive topic for musicians, so this feature is opt-in and advisory:

- It only runs when the user turns it on in **Profile → Settings** (`Profile.ai_harmony_enabled`, default `False`).
- It only **suggests**: the result is saved as a *pending* part with **Accept** and **Reject**.
  The user's own parts are never changed.
- `validate_harmony()` checks that the AI returned exactly one note per melody note with the
  same start and length, inside the chosen voice's range, and no more than 18 semitones from the
  melody note. Anything else is discarded.
- **Fallback:** `music.harmony_line()`, a diatonic third below the melody in the score's key.

## Feature 4: "What song is this?" (recognising and searching songs to cover)

After a take, the score editor asks **"Were you singing …?"** and the singer answers Yes or No;
they can also search by title, artist or a description. A confirmed song marks the score as a
cover of it.

- **Melody matching first** (`voxscore/songs.py`, no AI, no network): the sung notes are
  compared with a built-in catalog of 26 public-domain melodies by two matchers, both blind to
  the key and tempo, and the better score is used:
  - **intervals** (semitone steps) and duration ratios, by local alignment;
  - **notes after transposition**: the notes themselves, trying all 12 keys and ignoring octave
    slips, so one misremembered note costs one note instead of two intervals (the trade-off
    query-by-humming research describes; Dannenberg & Hu, ISMIR 2004).

  So any part of the tune, in **any key** and tempo, with a wrong note or two, still matches.
  "Likely" needs both matchers to agree (more closely for phrases under 8 notes). Repeated
  notes are merged on both sides because they are easily merged or split when singing. For
  these songs VoxScore can also place the **original melody under the singer's part, in their
  key**, and show how many notes matched.
- **AI guesses second** (`voxscore/ai/song_search.py`): only when no catalog song is a likely
  match, Groq gets the melody **moved into C major / A minor** (so the singer's key doesn't
  matter), its semitone steps and its up/down shape (Parsons code), never audio, and names up
  to 3 songs.
  **Each guess is looked up in Apple's catalog (iTunes Search API) and dropped if it doesn't
  exist**, so the AI can't invent a song. Results are labelled "AI guess".
- **Search:** short queries go straight to Apple's catalog; descriptions ("the song from
  Frozen about letting go") go through Groq first to become real titles, then the same check.
- **Choosing a song is verified on the server:** the browser sends only `{source, ref}`; the
  server looks the song up again (catalog slug, or Apple track id), so a page can't save made-up
  titles or links. Only `https` links on Apple's domains are ever shown.
- **Honest limits:** the AI's recognition of a melody from notes alone is unreliable for
  anything but very well-known tunes, which is why the answer is always a question the singer
  confirms. True "Shazam for humming" services exist (e.g. ACRCloud) but are paid and need the
  audio itself, which VoxScore never uploads.
- **Evaluation:** `python manage.py evaluate_identify` sings every catalog song through the
  whole pipeline (simulated singer, pitch frames, transcription, matching), each fragment in a
  random key up to **11 semitones** from the catalog's (`--max-shift`):

  | Singer | 6 notes: top-1 / top-3 | 10 notes: top-1 / top-3 | "Likely" is right |
  |---|---|---|---|
  | clean | 85.3% / 89.7% | 99.4% / 100.0% | 95.0-99.4% |
  | typical | 82.1% / 91.7% | 93.6% / 97.4% | 90.3-99.3% |
  | messy (some notes misremembered) | 52.6% / 64.7% | 73.7% / 82.1% | 72.2-98.0% |

  The interval matcher alone (the first version, keys within 5 semitones) scored 47.4% / 57.1%
  and 55.8% / 59.0% for messy singers. 150 random melodies outside the catalog: 0.0% were
  called a "Likely" match. Median time 13.22 ms. `--ai` also tests the live AI's guesses
  (needs the Groq key and internet).

## Guardrails summary

| Risk | Guardrail |
|---|---|
| Prompt injection in a question | `find_injection()` refuses it; the view returns 400 and records `source="refused"` |
| Personal data leaving the machine | `clean_text()` replaces emails and links; audio is never uploaded |
| Malformed model output | Lenient `parse_json_object()`, then strict `validate_*()`; invalid → fallback |
| Cost / abuse | `AI_REQUESTS_PER_MINUTE` per account (default 10), returns 429 |
| Reading another user's data | Every query is filtered by `request.user`; tested in `OwnershipTests` |
| No key / no network / no torch | Every feature has a deterministic fallback, and the page says which source answered |

## Configuration (`.env`)

```
GROQ_API_KEY=                     # free key from https://console.groq.com/keys
GROQ_MODEL=openai/gpt-oss-20b
AI_LOCAL_ENABLED=False            # True needs: pip install -r requirements-ai.txt
AI_LOCAL_MODEL=ibm-granite/granite-3.3-2b-instruct
AI_REQUESTS_PER_MINUTE=10
```

## Tests

`voxscore/tests_ai.py` patches `groq_client.chat`, so no test calls the network. It covers the
guardrails, every fallback path, the off-by-default harmony switch, accept/reject, telemetry,
rate limiting and ownership.

## Next steps

- An evaluation set of theory questions with expected answers, to compare Groq with the local model.
- A harmony quality check (parallel fifths and octaves, voice crossing) before showing a suggestion.
- An `/analytics/` page built on `AIEvent`, as in Unopsis.
