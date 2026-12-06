"""
The singer model: everything VoxScore has measured about one singer, in one place, for the
Tutor (see claude/voxscore-tutor-blueprint.md):

    snapshot()      the measured facts: range, tuning by register, accuracy and steadiness with
                    their trend, timing from Studio takes, practice time, goals
    facts()         those facts as rows for the "What I know about your voice" card
    focus()         the ONE thing to work on now (good teachers give one focus at a time)
    plan()          Today's practice: a SOVT warm-up, a drill for the focus, a rest, and song
                    work with a purpose for each run-through, under a daily singing cap
    prompt_facts()  the same facts as text for the AI model, plus the numbers it may quote
    fit_to_range()  moves a drill into the singer's range by octaves
    starters()      suggested questions, led by the singer's focus

Everything is computed from stored data (range test, pitch profile, practice sessions, Studio
takes, the goals the singer typed). Nothing is guessed: a fact with no data says so.
"""

import math
import re
from datetime import timedelta
from statistics import mean

from django.urls import reverse
from django.utils import timezone

from . import music

AIMS = [
    ("", "Choose a goal"),
    ("tuning", "Sing in tune"),
    ("steady", "Hold notes steadily"),
    ("timing", "Sing in time"),
    ("range", "Extend my range"),
    ("confidence", "Perform with confidence"),
    ("reading", "Read and write music"),
]
STYLES = [
    ("", "Any style"), ("pop", "Pop"), ("acappella", "A cappella"), ("musical", "Musical theatre"),
    ("classical", "Classical"), ("indian", "Indian classical"), ("jazz", "Jazz"), ("other", "Other"),
]
AIM_LABEL = dict(AIMS)
STYLE_LABEL = dict(STYLES)

DAILY_CAP_MIN = 30     # minutes of recorded singing a day before the plan suggests resting
RECENT = 6             # sessions that count as "now"; the six before them are "before"
SOVT_WARMUPS = ("lip-trill-sirens", "ng-hum-resonance")

# One focus at a time. Each has the warm-up drill it uses, two purposes for song run-throughs
# (a run-through without a purpose tends to repeat the mistake), and the question it starts.
FOCI = {
    "tune-high": {
        "title": "Tuning your high notes",
        "drill": "arpeggio-1358", "drill_name": "Arpeggio 1-3-5-8",
        "drill_tip": "Land the top note lightly and in tune, then come back down.",
        "purposes": ["Sing it on 'loo', listening only to the highest notes.",
                     "Sing the words, keeping the top notes as light as the 'loo'."],
        "starter": "Why do my high notes go {dir}?",
    },
    "tuning": {
        "title": "Singing in tune",
        "drill": "sa-pa-sa", "drill_name": "Sa-Pa-Sa with drone",
        "drill_tip": "Turn the drone on and hold each note until it stops 'beating' against it.",
        "purposes": ["Sing it slowly on 'ah', checking each long note against the tuner.",
                     "Sing it at speed with the words, keeping the long notes centred."],
        "starter": "How can I stop going {dir}?",
    },
    "steady": {
        "title": "Holding notes steadily",
        "drill": "breath-ladder", "drill_name": "Breath ladder",
        "drill_tip": "Keep the 'ss' even to the very end of each breath.",
        "purposes": ["Hold every long note for its full length, with an even tone.",
                     "Sing it through, letting each long note finish before you breathe."],
        "starter": "How do I keep long notes steady?",
    },
    "timing": {
        "title": "Singing in time",
        "drill": "", "drill_name": "Tuner with the metronome",
        "drill_tip": "Turn on the metronome and start each note exactly on the click.",
        "purposes": ["Clap or tap the rhythm once with the click before singing.",
                     "Sing it with the click, starting every note on the beat."],
        "starter": "Why do I come in {late}?",
    },
    "range": {
        "title": "Finding your range",
        "drill": "octave-flips", "drill_name": "Octave flips",
        "drill_tip": "Flip lightly between chest and head voice; never push for a note.",
        "purposes": ["Sing it in a comfortable key first.",
                     "Sing it again and notice where it feels easiest."],
        "starter": "What is my voice type?",
    },
    "start": {
        "title": "Getting to know your voice",
        "drill": "five-note-scale-ah", "drill_name": "Five-note scale on 'ah'",
        "drill_tip": "Loose jaw, easy breath, no pushing.",
        "purposes": ["Sing it once just to hear yourself.",
                     "Sing it again, a little slower, listening for the long notes."],
        "starter": "How should I practise singing each day?",
    },
    "confidence": {
        "title": "Performing with confidence",
        "drill": "arpeggio-1358", "drill_name": "Arpeggio 1-3-5-8",
        "drill_tip": "Sing it out at a comfortable volume, as if to a room.",
        "purposes": ["Sing it straight through without stopping, whatever happens.",
                     "Sing it again for an imaginary audience, with the words' meaning in mind."],
        "starter": "How do I stop getting nervous when I sing?",
    },
}


# ------------------------------------------------------------------------------ the facts

def _avg(values):
    values = [v for v in values if v is not None]
    return round(mean(values), 1) if values else None


def _today_bounds(now):
    start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def snapshot(user, profile, now=None):
    """The measured facts about one singer (a plain dict, safe to cache or show)."""
    from .models import PracticeSession, Score
    from .views import practice_streak
    now = now or timezone.now()
    sessions = list(PracticeSession.objects.filter(user=user).select_related("warmup").order_by("-created")[:60])
    recent, before = sessions[:RECENT], sessions[RECENT:2 * RECENT]
    studio = [s for s in sessions if s.kind == "studio"][:RECENT]

    tones = [(s.details or {}).get("tone") or {} for s in recent]
    vib = [t.get("vibrato") for t in tones if isinstance(t.get("vibrato"), dict)]
    timings = [(s.details or {}).get("timing") for s in studio]
    timings = [t for t in timings if isinstance(t, dict) and t.get("bias_ms") is not None]

    bands = {}
    for name, b in ((profile.pitch_profile or {}).get("bands") or {}).items():
        if b.get("n", 0) >= music.PROFILE_MIN_EVIDENCE:
            bands[name] = {"cents": round(b.get("cents", 0)), "spread": round(b.get("spread", 0) or 0)}

    day0, day1 = _today_bounds(now)
    today = [s for s in sessions if day0 <= s.created < day1]
    week = [s for s in sessions if s.created >= now - timedelta(days=7)]
    latest = Score.objects.filter(user=user).order_by("-updated").first()
    goals = dict(profile.goals or {})
    days_left = None
    if goals.get("date"):
        try:
            from datetime import date
            days_left = (date.fromisoformat(goals["date"]) - timezone.localdate(now)).days
        except ValueError:
            days_left = None

    return {
        "range": ({"low": profile.range_low, "high": profile.range_high, "label": profile.range_label,
                   "voice": profile.get_voice_type_display() if profile.voice_type else ""}
                  if profile.range_low is not None and profile.range_high is not None else None),
        "bands": bands,
        "pitch": {"now": _avg(s.pitch_accuracy for s in recent), "before": _avg(s.pitch_accuracy for s in before)},
        "tone": {"now": _avg(s.tone_stability for s in recent), "before": _avg(s.tone_stability for s in before)},
        "vibrato": ({"rate": round(mean(v["rate_hz"] for v in vib), 1),
                     "extent": round(mean(v["extent_cents"] for v in vib))} if vib else None),
        "timing": ({"bias": round(mean(t["bias_ms"] for t in timings)),
                    "spread": round(mean(t.get("spread_ms") or 0 for t in timings)), "takes": len(timings)}
                   if timings else None),
        "sessions": len(sessions),
        "streak": practice_streak(user),
        "week_min": round(sum(s.seconds for s in week) / 60),
        "today_min": round(sum(s.seconds for s in today) / 60),
        "today": [{"kind": s.kind, "warmup": s.warmup.slug if s.warmup else "",
                   "tutor": (s.details or {}).get("tutor")} for s in today],
        "latest": ({"id": latest.pk, "title": latest.title, "url": latest.get_absolute_url(),
                    "key": latest.key_name} if latest else None),
        "goals": goals,
        "days_left": days_left,
    }


def _trend(now, before):
    if now is None or before is None:
        return ""
    d = round(now - before)
    return "no change" if d == 0 else (f"+{d} since before" if d > 0 else f"{d} since before")


def _signed(c):
    return "on pitch" if abs(c) < 10 else f"{abs(c)}¢ {'sharp' if c > 0 else 'flat'}"


def facts(snap):
    """Rows for the "What I know about your voice" card: label, value, a short note, a state."""
    rows = []
    r = snap["range"]
    rows.append({"key": "range", "label": "Range",
                 "value": f"{r['label']}" + (f" · {r['voice']}" if r["voice"] else "") if r else "Not tested",
                 "note": "" if r else "A one-minute test on your Profile.",
                 "link": "" if r else reverse("profile") + "#range-test", "cta": "" if r else "Test my range",
                 "state": "ok" if r else "todo"})
    if snap["bands"]:
        parts = [f"{n} {_signed(b['cents'])}" for n, b in snap["bands"].items()]
        worst = max(abs(b["cents"]) for b in snap["bands"].values())
        rows.append({"key": "tuning", "label": "Tuning", "value": " · ".join(parts),
                     "note": "From your pitch calibration and recent singing.", "bands": snap["bands"],
                     "state": "work" if worst >= 15 else "ok"})
    else:
        rows.append({"key": "tuning", "label": "Tuning", "value": "Not calibrated",
                     "note": "Sing 8 notes back so I know whether you run sharp or flat.",
                     "link": reverse("profile") + "#pitch", "cta": "Calibrate", "state": "todo"})
    p = snap["pitch"]
    if p["now"] is not None:
        rows.append({"key": "pitch", "label": "Notes in tune", "value": f"{round(p['now'])}%",
                     "note": "within 25¢, recent sessions. " + _trend(p["now"], p["before"]),
                     "state": "work" if p["now"] < 70 else "ok"})
    t = snap["tone"]
    if t["now"] is not None:
        v = snap["vibrato"]
        rows.append({"key": "tone", "label": "Steadiness", "value": f"{round(t['now'])}%",
                     "note": (f"vibrato about {v['rate']} Hz, ±{v['extent']}¢. " if v else "") + _trend(t["now"], t["before"]),
                     "state": "work" if t["now"] < 65 else "ok"})
    tm = snap["timing"]
    if tm:
        word = "on the beat" if abs(tm["bias"]) < 20 else f"{abs(tm['bias'])} ms {'late' if tm['bias'] > 0 else 'early'}"
        rows.append({"key": "timing", "label": "Timing", "value": f"{word} · ±{tm['spread']} ms",
                     "note": f"average of your last {tm['takes']} Studio take{'s' if tm['takes'] != 1 else ''}.",
                     "state": "work" if abs(tm["bias"]) > 50 or tm["spread"] > 70 else "ok"})
    rows.append({"key": "practice", "label": "Practice",
                 "value": f"{snap['streak']}-day streak · {snap['week_min']} min this week",
                 "note": "", "state": "ok" if snap["sessions"] else "todo"})
    return rows


def focus(snap):
    """The one thing to work on now: {key, title, why} from whichever measure is weakest."""
    sev = {}
    b = snap["bands"]
    if b.get("high") and abs(b["high"]["cents"]) >= 15 and abs(b["high"]["cents"]) - abs((b.get("mid") or {"cents": 0})["cents"]) >= 8:
        sev["tune-high"] = abs(b["high"]["cents"]) / 30
    tune = []
    if snap["pitch"]["now"] is not None:
        tune.append((75 - snap["pitch"]["now"]) / 25)
    if b:
        tune.append(max(abs(x["cents"]) for x in b.values()) / 35)
    if tune and max(tune) > 0:
        sev["tuning"] = max(tune)
    if snap["tone"]["now"] is not None and snap["tone"]["now"] < 75:
        sev["steady"] = (75 - snap["tone"]["now"]) / 25
    tm = snap["timing"]
    if tm and (abs(tm["bias"]) > 30 or tm["spread"] > 50):
        sev["timing"] = max(abs(tm["bias"]) - 30, tm["spread"] - 50) / 60
    aim = (snap["goals"] or {}).get("aim", "")
    aim_key = {"tuning": "tuning", "steady": "steady", "timing": "timing", "range": "range",
               "confidence": "confidence"}.get(aim)
    if aim_key == "tuning" and "tune-high" in sev:
        aim_key = "tune-high"
    if aim_key:
        sev[aim_key] = sev.get(aim_key, 0) + 0.25          # the singer's own goal breaks ties
    if not snap["sessions"] and not b and not snap["range"]:
        key = "start"
    elif sev and max(sev.values()) > 0.05:
        key = max(sev, key=sev.get)
    elif not snap["range"]:
        key = "range"
    else:
        key = aim_key or "confidence"
    return {"key": key, "title": FOCI[key]["title"], "why": _focus_why(key, snap)}


def _focus_why(key, snap):
    b = snap["bands"]
    if key == "tune-high":
        return f"Your high notes run {_signed(b['high']['cents'])}, more than the rest of your range."
    if key == "tuning":
        if b:
            name, worst = max(b.items(), key=lambda kv: abs(kv[1]["cents"]))
            return f"Your {name} notes run {_signed(worst['cents'])}."
        return f"{round(snap['pitch']['now'])}% of your notes land within 25¢ of the target."
    if key == "steady":
        return f"Your held notes score {round(snap['tone']['now'])}% for steadiness."
    if key == "timing":
        tm = snap["timing"]
        return f"In your Studio takes you start notes about {abs(tm['bias'])} ms {'late' if tm['bias'] > 0 else 'early'}."
    if key == "range":
        return "Knowing your range lets every exercise sit where your voice is comfortable."
    if key == "start":
        return "A few sessions will show me how you sing, then I'll pick a focus for you."
    return "Your numbers are in good shape; now make it feel like a performance."


def voice_line(snap, key=None):
    """One sentence about this singer, built only from measured numbers ('' if none)."""
    key = key or focus(snap)["key"]
    has = {"tune-high": bool(snap["bands"].get("high")),
           "tuning": bool(snap["bands"]) or snap["pitch"]["now"] is not None,
           "steady": snap["tone"]["now"] is not None,
           "timing": snap["timing"] is not None}
    if has.get(key):
        return _focus_why(key, snap)
    if key in has:                                   # asked about something not measured yet
        key = focus(snap)["key"]
        if has.get(key):
            return _focus_why(key, snap)
    if snap["pitch"]["now"] is not None:
        return f"{round(snap['pitch']['now'])}% of your recent notes were within 25¢."
    return ""


# ------------------------------------------------------------------------------ the plan

def plan(snap):
    """Today's practice: a short, ordered set of steps with what's already done today."""
    from .models import WarmupExercise
    f = focus(snap)
    spec = FOCI[f["key"]]
    done_warmups = {t["warmup"] for t in snap["today"] if t["kind"] == "warmup"}
    kinds = {t["kind"] for t in snap["today"]}
    by_slug = {w.slug: w for w in WarmupExercise.objects.filter(slug__in=list(SOVT_WARMUPS) + [spec["drill"]])}

    steps = []
    warm = next((by_slug[s] for s in SOVT_WARMUPS if s in by_slug), None)
    steps.append({"kind": "warm", "glyph": "\U0001D110", "minutes": 3,
                  "title": "Warm up: " + (warm.name if warm else "lip trills"),
                  "detail": "Easy sounds through nearly-closed lips (or a straw) warm the voice up "
                            "without strain.",
                  "url": warm.get_absolute_url() if warm else reverse("warmup-list"), "cta": "Start",
                  "done": bool(done_warmups & set(SOVT_WARMUPS))})
    drill = by_slug.get(spec["drill"])
    if f["key"] == "timing":
        url, done = reverse("tuner"), "tuner" in kinds
    elif f["key"] == "range" and not snap["range"]:
        url, done = reverse("profile") + "#range-test", snap["range"] is not None
    else:
        url = drill.get_absolute_url() if drill else reverse("warmup-list")
        done = spec["drill"] in done_warmups or "tutor" in kinds
    steps.append({"kind": "focus", "glyph": "♪", "minutes": 4,
                  "title": "Focus: " + spec["drill_name"], "detail": spec["drill_tip"],
                  "url": url, "cta": "Start", "done": done})
    steps.append({"kind": "rest", "glyph": "\U0001D13D", "minutes": 1, "title": "Rest",
                  "detail": "One quiet minute: sip some water and let your voice settle.",
                  "url": "", "cta": "", "done": False})
    latest = snap["latest"]
    if latest:
        steps.append({"kind": "song", "glyph": "\U0001D11E", "minutes": 5,
                      "title": f"Song: {latest['title']}",
                      "detail": "Two run-throughs, each with one purpose: 1. " + spec["purposes"][0]
                                + " 2. " + spec["purposes"][1],
                      "url": latest["url"], "cta": "Open", "done": "studio" in kinds})
    else:
        steps.append({"kind": "song", "glyph": "\U0001D11E", "minutes": 5,
                      "title": "Song: record a melody you like",
                      "detail": "Sing a few lines in the Studio; we'll use it for song work from tomorrow.",
                      "url": reverse("studio-record"), "cta": "Open Studio", "done": "studio" in kinds})
    trackable = [s for s in steps if s["kind"] != "rest"]
    return {
        "focus": f,
        "steps": steps,
        "minutes": sum(s["minutes"] for s in steps),
        "done": sum(1 for s in trackable if s["done"]),
        "total": len(trackable),
        "today_min": snap["today_min"],
        "cap": DAILY_CAP_MIN,
        "cap_pct": min(100, round(100 * snap["today_min"] / DAILY_CAP_MIN)),
        "rested": snap["today_min"] >= DAILY_CAP_MIN,
    }


# ------------------------------------------------------------------------------ for the AI

def goals_text(goals):
    goals = goals or {}
    parts = []
    if goals.get("aim"):
        parts.append(f"wants to {AIM_LABEL.get(goals['aim'], goals['aim']).lower()}")
    if goals.get("towards"):
        parts.append(f"working towards: {goals['towards']}")
    if goals.get("style"):
        parts.append(f"style: {STYLE_LABEL.get(goals['style'], goals['style'])}")
    return "; ".join(parts)


def goals_items(goals):
    """The goals as short labels for the card: aim, what they're working towards, style."""
    goals = goals or {}
    return [x for x in (AIM_LABEL.get(goals.get("aim", ""), "") if goals.get("aim") else "",
                        goals.get("towards", ""),
                        STYLE_LABEL.get(goals.get("style", ""), "") if goals.get("style") else "") if x]


def prompt_facts(snap):
    """(text, allowed numbers): the facts for the model, and every number it may quote."""
    lines = []
    for row in facts(snap):
        if row["state"] != "todo":
            lines.append(f"- {row['label']}: {row['value']}" + (f" ({row['note'].strip()})" if row["note"] else ""))
    f = focus(snap)
    lines.append(f"- Current focus: {f['title']}. {f['why']}")
    g = goals_text(snap["goals"])
    if g:
        lines.append(f"- Goals: {g}" + (f" (in {snap['days_left']} days)" if snap["days_left"] is not None and snap["days_left"] >= 0 else ""))
    text = "\n".join(lines)
    return text, set(re.findall(r"\d+(?:\.\d+)?", text))


def numbers_ok(text, allowed):
    """True if every number in text is one of the measured ones (or a small count like 1-4)."""
    for n in re.findall(r"\d+(?:\.\d+)?", text or ""):
        if n not in allowed and not (n.isdigit() and int(n) <= 4):
            return False
    return True


def fit_to_range(notes, snap):
    """The notes moved by whole octaves to sit inside the singer's range (unchanged if unknown)."""
    r = snap and snap.get("range")
    if not notes or not r:
        return list(notes or [])
    lo, hi = r["low"] + 1, r["high"] - 1
    centre = (lo + hi) / 2
    best, key = list(notes), None
    for k in range(-3, 4):
        moved = [n + 12 * k for n in notes]
        outside = sum(1 for n in moved if n < lo or n > hi)
        mid = (min(moved) + max(moved)) / 2
        score = (outside, abs(mid - centre))
        if 36 <= min(moved) and max(moved) <= 96 and (key is None or score < key):
            best, key = moved, score
    return best


def starters(snap, lesson_starters=()):
    """Suggested questions: the focus first, then the singer's recording, then the lesson's."""
    f = focus(snap)
    b = snap["bands"]
    tm = snap["timing"]
    worst = max(b.values(), key=lambda x: abs(x["cents"]))["cents"] if b else -1
    q = FOCI[f["key"]]["starter"].format(dir="sharp" if worst > 0 else "flat",
                                         late="early" if tm and tm["bias"] < 0 else "late")
    out = [q, "What should I practise this week?"]
    if snap["latest"]:
        out.append(f"What should I work on in “{snap['latest']['title']}”?")
    for s in lesson_starters:
        if s not in out:
            out.append(s)
    return out[:5]


# ------------------------------------------------------------------------------ no-AI answers
# Built-in coaching for the questions singers ask most, used when no AI model is available and
# no lesson topic is chosen. Each has a drill pattern (semitones) and where to place it.
RULES = [
    ("tune-high", r"\b(high|top)\b.*\b(flat|sharp|tune|pitch|crack|strain)|\b(flat|sharp|crack|strain)\b.*\b(high|top)\b", {
        "answer": "High notes usually go flat when we push more air or let the vowel spread as we climb. "
                  "Think lighter, not louder: keep the vowel tall and narrow, and aim for the top of each "
                  "note instead of reaching up to it from below.",
        "why": "Extra breath pressure and a spreading vowel pull high notes flat.",
        "say": "Sing this arpeggio on 'loo', lightly, landing the top note right in the middle.",
        "check": "The top note should feel easy and land without sliding up into it.",
        "pattern": [0, 4, 7, 12], "place": "top"}),
    ("timing", r"\b(late|early|rhythm|timing|in time|on time|beat|rush|drag|tempo|click)", {
        "answer": "Most timing slips come from the breath. If you breathe on the beat, the note starts late; "
                  "breathe on the beat before, so the sound starts exactly on the click. Speak the rhythm on "
                  "'ta' first, then sing it.",
        "why": "A breath taken on the beat delays the start of the note.",
        "say": "Sing one note per click, breathing on the click before you start.",
        "check": "Each note should start with the click, not just after it.",
        "pattern": [0, 2, 4, 5, 7], "place": "mid"}),
    ("steady", r"\b(steady|wobbl|shak|shaky|long note|hold|sustain|vibrato|waver|run out of breath|breath)", {
        "answer": "Long notes waver when the airflow changes. Breathe low, then let the air out at an even "
                  "rate, as if blowing on a candle without putting it out. A regular vibrato is good "
                  "singing; it's uneven wobble you want to smooth out.",
        "why": "Uneven airflow makes the pitch and tone waver.",
        "say": "Hold the same note for four beats on 'ah', keeping the sound even.",
        "check": "The note should stay level from the first beat to the last.",
        "pattern": [0, 0, 0, 0], "place": "mid"}),
    ("tuning", r"\b(flat|sharp|in tune|out of tune|pitch|tuning|off key)", {
        "answer": "Singing in tune is mostly listening and breath. Hear the note in your head before you "
                  "sing it, start it cleanly instead of sliding in, and keep the air flowing to the end of "
                  "each note so it doesn't sag.",
        "why": "Notes drift when the breath fades or the pitch isn't heard before singing.",
        "say": "Listen, hear each note in your head, then sing it back on 'ah'.",
        "check": "Start each note in the middle of the pitch, without scooping.",
        "pattern": [0, 7, 12, 7, 0], "place": "mid"}),
    ("range", r"\b(range|voice type|soprano|alto|tenor|baritone|bass|mezzo|low notes|how high|how low)", {
        "answer": "Your range is the span from your lowest to your highest comfortable note, and voice "
                  "types (soprano, alto, tenor, baritone, bass) are rough labels for where it sits. Range "
                  "grows slowly with easy, unforced practice such as lip trills and light octave slides.",
        "why": "Pushing for notes tightens the voice; easy repetition is what extends it.",
        "say": "Sing up and down this arpeggio, lightly, never pushing for the top.",
        "check": "Stop before anything feels strained; comfort is the goal.",
        "pattern": [0, 4, 7, 12, 7, 4, 0], "place": "mid"}),
    ("practise", r"\b(practi[cs]e|routine|daily|every day|this week|warm ?up|improve|get better)", {
        "answer": "Keep it short and focused: warm up gently, work on one thing, rest, then sing a song "
                  "with a clear purpose for each run-through. Ten to fifteen minutes most days beats one "
                  "long session a week.",
        "why": "",
        "say": "Start with this easy scale on 'ah' as your warm-up.",
        "check": "Keep it easy: no pushing, no strain.",
        "pattern": [0, 2, 4, 5, 7, 5, 4, 2], "place": "mid"}),
]


def _place(pattern, where, snap):
    r = snap.get("range") if snap else None
    lo, hi = (r["low"], r["high"]) if r else (55, 72)
    if where == "top":
        start = hi - 2 - max(pattern)
    else:
        start = round((lo + hi) / 2 - (max(pattern) + min(pattern)) / 2)
    return [max(36, min(96, start + p)) for p in pattern]


def rules_answer(question, snap):
    """A built-in coaching answer for a common singing question, or None if none fits."""
    q = (question or "").lower()
    for key, pattern, spec in RULES:
        if re.search(pattern, q):
            answer = spec["answer"]
            if key == "range" and snap and snap.get("range"):
                r = snap["range"]
                answer += f" Yours is {r['label']}" + (f", which sits in the {r['voice'].lower()} range." if r["voice"] else ".")
            if key == "practise" and snap:
                answer += f" Your plan this week works on {focus(snap)['title'].lower()}."
            out = {"answer": answer, "try": spec["say"], "example": _place(spec["pattern"], spec["place"], snap),
                   "sections": {"check": spec["check"]}}
            if spec["why"]:
                out["sections"]["why"] = spec["why"]
            line = voice_line(snap, key if key in FOCI else None) if snap else ""
            if line:
                out["sections"]["voice"] = line
            return out
    return None


def summarize_check(attempts):
    """Summary of one sing-it-back round: % in tune per attempt and how self-ratings matched."""
    pcts, matched, rated = [], 0, 0
    for a in attempts:
        notes = [n for n in a.get("notes", []) if n.get("cents") is not None]
        total = len(a.get("notes", [])) or 1
        good = sum(1 for n in notes if abs(n["cents"]) <= 25)
        pct = round(100 * good / total)
        pcts.append(pct)
        self_r = a.get("self", "")
        if self_r:
            rated += 1
            felt = {"spot": 100, "close": 60, "off": 20}[self_r]
            matched += abs(felt - pct) <= 30
    return {"pcts": pcts, "best": max(pcts) if pcts else 0, "matched": matched, "rated": rated}
