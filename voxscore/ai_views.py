"""
The AI features as Django views (the logic lives in voxscore/ai/).

    GET  /tutor/                            tutor            feature 1: the Tutor (coach) page + history
    POST /tutor/ask/                        tutor-ask        ask one question (saved to the history)
    POST /tutor/clear/                      tutor-clear      delete the user's tutor history
    POST /tutor/goals/                      tutor-goals      save what the singer is working towards
    POST /tutor/<pk>/check/                 tutor-check      save a sing-it-back round (JSON)
    POST /practice/sessions/<pk>/coach/     session-coach    feature 2: practice coach (JSON)
    POST /studio/<pk>/harmony/              harmony-suggest  feature 3: OPTIONAL harmony part
    POST /studio/<pk>/identify/             song-identify    feature 4: "What song is this?" (JSON)
    GET  /studio/songs/search/?q=           song-search      feature 4: search songs to cover (JSON)
    POST /studio/<pk>/song/                 song-choose      confirm the song (JSON)
    POST /studio/<pk>/song/clear/           song-clear       forget it
    POST /studio/<pk>/song/reference/       song-reference   add the original melody as a part

All login-only, all scoped to the signed-in user's own data, and all counted against
settings.AI_REQUESTS_PER_MINUTE per account, because model calls are the most expensive thing
this site does and the external API is rate-limited per key.
"""

import time

from django.utils import timezone

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import lessons, singer, songs
from .ai import coach, harmony, song_search, telemetry, tutor
from .forms import GoalsForm, TutorForm
from .models import Part, PracticeSession, Score, TutorMessage
from .views import _bad, _json_body, get_profile


def over_limit(user):
    """True if `user` has used up this minute's AI requests. Counts the current one."""
    limit = getattr(settings, "AI_REQUESTS_PER_MINUTE", 10)
    key = f"ai-rate:{user.pk}:{int(time.time() // 60)}"
    cache.add(key, 0, timeout=120)
    try:
        count = cache.incr(key)
    except ValueError:  # the key expired between add and incr
        cache.set(key, 1, timeout=120)
        count = 1
    return count > limit


HISTORY_SIZE = 30


def _tutor_page(request, form, error="", status=200, goals_form=None):
    """The Tutor page: ask box, the latest answer, and the earlier ones underneath."""
    history = list(TutorMessage.objects.filter(user=request.user).select_related("score")[:HISTORY_SIZE])
    topic = form["topic"].value() or ""
    profile = get_profile(request.user)
    snap = singer.snapshot(request.user, profile)
    lesson_starters = lessons.STARTERS.get(topic) or [q[0] for q in lessons.STARTERS.values()][:4]
    goals = profile.goals or {}
    return render(request, "voxscore/tutor.html", {
        "active": "tutor",
        "form": form,
        "error": error,
        "latest": history[0] if history else None,
        "earlier": history[1:],
        "starters": singer.starters(snap, lesson_starters) if snap["sessions"] or snap["bands"] else lesson_starters,
        "topic_title": lessons.BY_SLUG[topic]["title"] if topic in lessons.BY_SLUG else "",
        "snap": snap,
        "facts": singer.facts(snap),
        "plan": singer.plan(snap),
        "goals": goals,
        "goals_items": singer.goals_items(goals),
        "goals_form": goals_form or GoalsForm(initial=goals),
        "singer_data": {"range": [profile.range_low, profile.range_high] if snap["range"] else None},
    }, status=status)


def _user_scores(user):
    return Score.objects.filter(user=user)[:20]


@login_required
def tutor_page(request):
    initial = {"topic": request.GET.get("topic", ""), "score": request.GET.get("score", ""),
               "question": request.GET.get("q", "")[:200]}
    return _tutor_page(request, TutorForm(initial=initial, scores=_user_scores(request.user)))


@login_required
@require_POST
def tutor_ask(request):
    form = TutorForm(request.POST, scores=_user_scores(request.user))
    if not form.is_valid():
        return _tutor_page(request, form, status=400)
    if over_limit(request.user):
        with telemetry.record("tutor", request.user) as ev:
            ev.done("rate_limited")
        return _tutor_page(request, form, "Too many AI requests this minute. Wait a moment and try again.",
                           status=429)
    topic = form.cleaned_data["topic"]
    score = None
    if form.cleaned_data.get("score"):
        score = Score.objects.filter(pk=form.cleaned_data["score"], user=request.user).first()
    snap = singer.snapshot(request.user, get_profile(request.user))
    with telemetry.record("tutor", request.user) as ev:
        result = tutor.answer(form.cleaned_data["question"], topic, score, snap)
        ev.done(result["source"], result.get("model", ""))
    if result["source"] == "refused":
        return _tutor_page(request, form, result["note"], status=400)
    TutorMessage.objects.create(
        user=request.user, topic=topic, score=score, question=form.cleaned_data["question"],
        answer=result["answer"], try_it=result["try"], example=result["example"],
        sections=result.get("sections") or {}, source=result["source"], model_name=result.get("model", ""),
    )
    # Post/redirect/get: refreshing the page never asks the same question twice.
    query = "&".join(f"{k}={v}" for k, v in (("topic", topic), ("score", score.pk if score else "")) if v)
    return redirect(reverse("tutor") + (f"?{query}" if query else "") + "#latest")


@login_required
@require_POST
def tutor_goals(request):
    """Save the singer's goals from the "What I know about your voice" card."""
    form = GoalsForm(request.POST)
    if not form.is_valid():
        return _tutor_page(request, TutorForm(scores=_user_scores(request.user)), status=400, goals_form=form)
    profile = get_profile(request.user)
    profile.goals = form.as_goals()
    profile.save(update_fields=["goals"])
    flash.success(request, "Goals saved. Your practice plan follows them from now on.")
    return redirect(reverse("tutor") + "#voice")


CHECK_RATINGS = ("spot", "close", "off", "")


@login_required
@require_POST
def tutor_check(request, pk):
    """
    One sing-it-back round for a Tutor answer's drill, as measured in the browser:
    {"round": "id", "attempts": [{"notes": [{"target": midi, "cents": float|null}], "self": "spot"|"close"|"off"|""}]}
    Saved on the answer (replacing an earlier save of the same round), logged as a "Tutor check"
    practice session (so Today's practice ticks it off), and the newest attempt's notes teach the
    singer's pitch profile like a warmup does. Returns the round's summary.
    """
    msg = get_object_or_404(TutorMessage, pk=pk, user=request.user)
    data = _json_body(request)
    if data is None:
        return _bad("Send JSON.")
    rid = str(data.get("round") or "")[:40]
    raw = data.get("attempts")
    if not rid or not isinstance(raw, list) or not 1 <= len(raw) <= 3:
        return _bad("Send a round id and 1 to 3 attempts.")
    attempts = []
    for a in raw:
        notes = a.get("notes") if isinstance(a, dict) else None
        if not isinstance(notes, list) or not 1 <= len(notes) <= 8 or a.get("self", "") not in CHECK_RATINGS:
            return _bad("Each attempt needs 1 to 8 notes and a rating.")
        clean = []
        for n in notes:
            try:
                target = int(n["target"])
                cents = None if n.get("cents") is None else max(-600.0, min(600.0, float(n["cents"])))
            except (KeyError, TypeError, ValueError):
                return _bad("Each note needs a target and cents.")
            clean.append({"target": target, "cents": None if cents is None else round(cents, 1)})
        attempts.append({"notes": clean, "self": a.get("self", "")})
    summary = singer.summarize_check(attempts)
    rounds = [r for r in (msg.checks or []) if r.get("round") != rid][-9:]
    rounds.append({"round": rid, "attempts": attempts, "summary": summary, "at": timezone.now().isoformat()})
    msg.checks = rounds
    msg.save(update_fields=["checks"])

    notes_sung = sum(len(a["notes"]) for a in attempts)
    in_tune = sum(1 for a in attempts for n in a["notes"] if n["cents"] is not None and abs(n["cents"]) <= 25)
    session = PracticeSession.objects.filter(user=request.user, kind="tutor", details__round=rid).first()
    session = session or PracticeSession(user=request.user, kind="tutor", details={"round": rid, "tutor": msg.pk})
    session.seconds = notes_sung + 4 * len(attempts)          # about a second a note, plus count-ins
    session.pitch_accuracy = round(100 * in_tune / notes_sung, 1)
    session.save()
    latest = [{"midi": n["target"], "cents": n["cents"], "spread": 20}
              for n in attempts[-1]["notes"] if n["cents"] is not None and abs(n["cents"]) <= 90]
    if latest:
        profile = get_profile(request.user)
        profile.learn_pitch(latest, "tutor")
        profile.save(update_fields=["pitch_profile"])
    return JsonResponse({"ok": True, "summary": summary})


@login_required
@require_POST
def tutor_clear(request):
    TutorMessage.objects.filter(user=request.user).delete()
    flash.info(request, "Tutor history cleared.")
    return redirect("tutor")


@login_required
@require_POST
def session_coach(request, pk):
    session = get_object_or_404(PracticeSession, pk=pk, user=request.user)
    if over_limit(request.user):
        with telemetry.record("coach", request.user) as ev:
            ev.done("rate_limited")
        return JsonResponse({"ok": False, "error": "Too many AI requests this minute."}, status=429)
    with telemetry.record("coach", request.user) as ev:
        result = coach.feedback(session)
        ev.done(result["source"], result.get("model", ""))
    session.coach_feedback = result["summary"] + "\n" + "\n".join(f"- {t}" for t in result["tips"])
    session.save(update_fields=["coach_feedback"])
    return JsonResponse({"ok": True, **result})


@login_required
@require_POST
def harmony_suggest(request, pk):
    """
    Optional feature: only works when the user has switched AI harmony on in their profile.
    The suggestion is saved as a PENDING part; the editor shows Accept / Reject.
    """
    score = get_object_or_404(Score, pk=pk, user=request.user)
    if not get_profile(request.user).ai_harmony_enabled:
        flash.warning(request, "AI harmony suggestions are off. You can turn them on in your profile.")
        return redirect(score)
    melody = score.sung_part()
    if melody is None:
        flash.warning(request, "Record a melody first.")
        return redirect(score)
    if over_limit(request.user):
        with telemetry.record("harmony", request.user) as ev:
            ev.done("rate_limited")
        flash.warning(request, "Too many AI requests this minute. Wait a moment and try again.")
        return redirect(score)
    voice = request.POST.get("voice", "alto")
    if voice not in harmony.VOICES:
        voice = "alto"
    with telemetry.record("harmony", request.user) as ev:
        result = harmony.suggest(melody, voice)
        ev.done(result["source"], result.get("model", ""))
    if not result["notes"]:
        flash.warning(request, result["note"] or "No harmony could be suggested.")
        return redirect(score)
    Part.objects.create(
        score=score, name=f"{voice.title()} (suggested)", order=score.parts.count(),
        notes=result["notes"], source=Part.Source.AI, pending=True,
    )
    if result["note"]:
        flash.info(request, result["note"])
    return redirect(score)


# ------------------------------------------------------------------ feature 4: song identification

def _limited(request, feature):
    """A 429 JSON response if the user is over this minute's AI budget, else None."""
    if over_limit(request.user):
        with telemetry.record(feature, request.user) as ev:
            ev.done("rate_limited")
        return JsonResponse({"ok": False, "error": "Too many requests this minute. Wait a moment and try again."},
                            status=429)
    return None


@login_required
@require_POST
def song_identify(request, pk):
    """Which song did the user sing? Melody matches from the catalog, then checked AI guesses."""
    score = get_object_or_404(Score, pk=pk, user=request.user)
    part = score.sung_part()
    if part is None or len(part.notes) < songs.MIN_NOTES:
        return JsonResponse({"ok": True, "results": [], "ai": "skipped",
                             "note": "Sing at least a few notes of the song first."})
    limited = _limited(request, "identify")
    if limited:
        return limited
    with telemetry.record("identify", request.user) as ev:
        out = song_search.identify(part.notes)
        ev.done("groq" if out["ai"] == "used" else "rules", out["model"])
    return JsonResponse({"ok": True, **out})


@login_required
def song_search_view(request):
    limited = _limited(request, "search")
    if limited:
        return limited
    with telemetry.record("search", request.user) as ev:
        out = song_search.search(request.GET.get("q", ""))
        ev.done({"used": "groq", "refused": "refused"}.get(out["ai"], "rules"))
    return JsonResponse({"ok": out["ai"] != "refused", **out}, status=400 if out["ai"] == "refused" else 200)


def _resolve_song(source, ref):
    """The song record to save, looked up on the server (never trusted from the browser)."""
    if source == "catalog":
        song = songs.get(str(ref))
        if song:
            return {"source": "catalog", "ref": song["slug"], "title": song["title"], "artist": song["credit"],
                    "album": "", "year": "", "artwork": "", "preview": "", "url": ""}
    elif source == "itunes":
        item = song_search.lookup(ref)
        if item:
            return {k: item[k] for k in ("source", "ref", "title", "artist", "album", "year", "artwork", "preview", "url")}
    return None


@login_required
@require_POST
def song_choose(request, pk):
    """POST JSON {source, ref}: "Yes, that's the song I was singing" (or picked from search)."""
    score = get_object_or_404(Score, pk=pk, user=request.user)
    data = _json_body(request)
    if data is None:
        return _bad("Expected a JSON body.")
    song = _resolve_song(data.get("source"), data.get("ref"))
    if song is None:
        return _bad("That song couldn't be found. Try searching again.", status=404)
    score.song = song
    score.save(update_fields=["song", "updated"])
    return JsonResponse({"ok": True, "song": song})


@login_required
@require_POST
def song_clear(request, pk):
    score = get_object_or_404(Score, pk=pk, user=request.user)
    score.song = {}
    score.save(update_fields=["song", "updated"])
    return redirect(score)


@login_required
@require_POST
def song_reference(request, pk):
    """Add the original (public-domain) melody under the user's part, in their key, to compare."""
    score = get_object_or_404(Score, pk=pk, user=request.user)
    part = score.sung_part()
    if score.song.get("source") != "catalog" or part is None:
        flash.warning(request, "The original melody is only available for VoxScore's built-in songs.")
        return redirect(score)
    notes = songs.reference_part_notes(part.notes, score.song["ref"])
    if not notes:
        flash.warning(request, "Your take didn't line up with the original melody well enough to place it.")
        return redirect(score)
    score.parts.filter(source=Part.Source.REFERENCE).delete()
    Part.objects.create(score=score, name="Original melody", order=score.parts.count(), notes=notes,
                        source=Part.Source.REFERENCE)
    flash.info(request, "Added the original melody under your part, in your key. Play them together to compare.")
    return redirect(score)
