"""
The Tutor as a coach (voxscore/singer.py and the Tutor views): the singer model, this week's
focus, Today's practice, goals, structured answers grounded in measured numbers, and the
sing-it-back checks. No test calls a network: the model is patched or switched off.
"""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import singer
from .ai import groq_client, guardrails, tutor
from .models import PracticeSession, Profile, Score, TutorMessage, WarmupExercise


def groq_reply(text):
    return {"text": text, "model": "test-model"}


def flat_high_profile():
    return {"bands": {"low": {"midi": 50, "cents": -4, "spread": 18, "n": 12},
                      "mid": {"midi": 57, "cents": -6, "spread": 15, "n": 12},
                      "high": {"midi": 64, "cents": -31, "spread": 22, "n": 10}}}


class CoachBase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("coach", password="pw-123456789")
        self.client.force_login(self.user)
        self.profile, _ = Profile.objects.get_or_create(user=self.user)
        for slug, focus in (("lip-trill-sirens", "breath"), ("arpeggio-1358", "range"), ("five-note-scale-ah", "range")):
            WarmupExercise.objects.get_or_create(slug=slug, defaults={
                "name": slug.replace("-", " ").title(), "tradition": "western", "focus": focus,
                "instructions": "Sing.", "pattern": [0, 4, 7, 12, 7, 4, 0]})

    def snap(self):
        self.profile.refresh_from_db()
        return singer.snapshot(self.user, self.profile)


class SingerModelTests(CoachBase):
    def test_a_new_singer_gets_a_starting_focus_and_honest_empty_facts(self):
        snap = self.snap()
        self.assertEqual(singer.focus(snap)["key"], "start")
        rows = {r["key"]: r for r in singer.facts(snap)}
        self.assertEqual(rows["range"]["value"], "Not tested")
        self.assertEqual(rows["tuning"]["state"], "todo")
        self.assertIn("#pitch", rows["tuning"]["link"])
        self.assertNotIn("pitch", rows)                     # no sessions: no made-up accuracy

    def test_flat_high_notes_become_the_focus_with_the_measured_numbers(self):
        self.profile.pitch_profile = flat_high_profile()
        self.profile.set_range(48, 72)
        self.profile.save()
        snap = self.snap()
        f = singer.focus(snap)
        self.assertEqual(f["key"], "tune-high")
        self.assertIn("31¢ flat", f["why"])
        text, allowed = singer.prompt_facts(snap)
        self.assertIn("high 31¢ flat", text)
        self.assertTrue(singer.numbers_ok("Your high notes run 31 cents flat.", allowed))
        self.assertFalse(singer.numbers_ok("Your high notes run 45 cents flat.", allowed))
        self.assertEqual(singer.starters(snap)[0], "Why do my high notes go flat?")

    def test_trends_compare_recent_sessions_with_the_ones_before(self):
        for score in [60] * 6 + [80] * 6:                    # older first; newest are 80
            PracticeSession.objects.create(user=self.user, kind="tuner", pitch_accuracy=score, tone_stability=80)
        rows = {r["key"]: r for r in singer.facts(self.snap())}
        self.assertEqual(rows["pitch"]["value"], "80%")
        self.assertIn("+20 since before", rows["pitch"]["note"])

    def test_the_goal_breaks_ties_between_areas(self):
        PracticeSession.objects.create(user=self.user, kind="tuner", pitch_accuracy=74, tone_stability=74)
        self.profile.goals = {"aim": "steady"}
        self.profile.save()
        self.assertEqual(singer.focus(self.snap())["key"], "steady")

    def test_drills_move_into_the_singers_range_by_octaves(self):
        self.profile.set_range(43, 62)                      # a low voice
        self.profile.save()
        self.assertEqual(singer.fit_to_range([72, 76, 79], self.snap()), [48, 52, 55])
        self.assertEqual(singer.fit_to_range([60, 64], {"range": None}), [60, 64])


class PracticePlanTests(CoachBase):
    def test_plan_has_warmup_focus_rest_and_song_with_purposes(self):
        Score.objects.create(user=self.user, title="My Song")
        plan = singer.plan(self.snap())
        kinds = [s["kind"] for s in plan["steps"]]
        self.assertEqual(kinds, ["warm", "focus", "rest", "song"])
        self.assertEqual((plan["done"], plan["total"]), (0, 3))
        self.assertIn("My Song", plan["steps"][3]["title"])
        self.assertIn("1. ", plan["steps"][3]["detail"])

    def test_steps_tick_off_from_todays_sessions_and_the_cap_suggests_rest(self):
        warm = WarmupExercise.objects.get(slug="lip-trill-sirens")
        PracticeSession.objects.create(user=self.user, kind="warmup", warmup=warm, seconds=60)
        plan = singer.plan(self.snap())
        self.assertTrue(plan["steps"][0]["done"])
        self.assertFalse(plan["rested"])
        PracticeSession.objects.create(user=self.user, kind="tuner", seconds=31 * 60)
        self.assertTrue(singer.plan(self.snap())["rested"])

    def test_dashboard_and_tutor_show_the_plan(self):
        for name in ("dashboard", "tutor"):
            r = self.client.get(reverse(name))
            self.assertContains(r, "Today's practice")
            self.assertContains(r, "Warm up")
        self.assertContains(self.client.get(reverse("tutor")), "What I know about your voice")


class GoalsTests(CoachBase):
    def test_goals_are_saved_cleaned_and_shown(self):
        r = self.client.post(reverse("tutor-goals"), {"aim": "tuning", "towards": "Alto part in our concert",
                                                      "date": "2030-05-01", "style": "acappella"})
        self.assertRedirects(r, reverse("tutor") + "#voice", fetch_redirect_response=False)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.goals, {"aim": "tuning", "towards": "Alto part in our concert",
                                              "style": "acappella", "date": "2030-05-01"})
        page = self.client.get(reverse("tutor"))
        self.assertContains(page, "Alto part in our concert")
        self.assertContains(page, "days to go")

    def test_bad_goals_are_refused(self):
        r = self.client.post(reverse("tutor-goals"), {"aim": "fly", "date": "soon"})
        self.assertEqual(r.status_code, 400)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.goals, {})


class StructuredAnswerTests(CoachBase):
    def test_validator_reads_the_structured_shape(self):
        r = guardrails.validate_tutor({"answer": "Breathe low.", "your_voice": "Your high notes run 31¢ flat.",
                                       "why": "Pushing air.", "drill": {"say": "Sing lightly.", "notes": [64, 67, 72]},
                                       "check": "No slide.", "next": "Top notes."})
        self.assertEqual((r["try"], r["example"]), ("Sing lightly.", [64, 67, 72]))
        self.assertEqual(r["sections"]["voice"], "Your high notes run 31¢ flat.")

    @override_settings(GROQ_API_KEY="", AI_LOCAL_ENABLED=False)
    def test_without_a_model_the_answer_is_still_coached_from_the_data(self):
        self.profile.pitch_profile = flat_high_profile()
        self.profile.set_range(48, 64)
        self.profile.save()
        r = tutor.answer("What is a third?", "intervals", None, self.snap())
        self.assertEqual(r["source"], "rules")
        self.assertIn("31¢ flat", r["sections"]["voice"])
        self.assertTrue(all(48 <= m <= 64 for m in r["example"]))
        self.assertTrue(r["sections"]["check"] and r["sections"]["next"])

    @override_settings(GROQ_API_KEY="", AI_LOCAL_ENABLED=False)
    def test_common_singing_questions_get_built_in_coaching_without_a_model(self):
        self.profile.pitch_profile = flat_high_profile()
        self.profile.set_range(48, 72)
        self.profile.save()
        r = tutor.answer("Why do my high notes go flat?", "", None, self.snap())
        self.assertIn("lighter", r["answer"])
        self.assertEqual(r["example"], [58, 62, 65, 70])           # an arpeggio up to just below the top
        self.assertIn("31¢ flat", r["sections"]["voice"])
        self.assertTrue(r["sections"]["why"])
        r = tutor.answer("Why do I come in late?", "", None, self.snap())
        self.assertIn("breathe on the beat before", r["answer"])
        r = tutor.answer("What is my voice type?", "", None, self.snap())
        self.assertIn("C3", r["answer"])
        r = tutor.answer("What is a fermata?", "", None, self.snap())  # no rule fits: the lesson tip
        self.assertNotIn("sections", {k: v for k, v in r.items() if k == "why"})

    @override_settings(GROQ_API_KEY="test-key")
    def test_an_invented_number_is_replaced_by_the_measured_one(self):
        self.profile.pitch_profile = flat_high_profile()
        self.profile.save()
        reply = ('{"answer": "Support the breath.", "your_voice": "You are 50 cents flat up high.", '
                 '"why": "Pushing.", "drill": {"say": "Light arpeggio.", "notes": [60, 64, 67]}, '
                 '"check": "Land it.", "next": "Top notes."}')
        with mock.patch.object(groq_client, "chat", return_value=groq_reply(reply)) as chat:
            r = tutor.answer("Why do I go flat?", "", None, self.snap())
        self.assertNotIn("50", r["sections"]["voice"])
        self.assertIn("31¢ flat", r["sections"]["voice"])
        prompt = chat.call_args[0][0][1]["content"]
        self.assertIn("<facts>", prompt)
        self.assertIn("high 31¢ flat", prompt)

    def test_the_view_saves_sections_and_the_page_shows_them(self):
        with override_settings(GROQ_API_KEY="", AI_LOCAL_ENABLED=False):
            self.client.post(reverse("tutor-ask"), {"question": "What is a triad?", "topic": "chords"})
        msg = TutorMessage.objects.get(user=self.user)
        self.assertIn("check", msg.sections)
        page = self.client.get(reverse("tutor"))
        self.assertContains(page, "Sing it back")
        self.assertContains(page, "Listen for")


class SingBackTests(CoachBase):
    def setUp(self):
        super().setUp()
        self.msg = TutorMessage.objects.create(user=self.user, question="Q?", answer="A.", example=[60, 64, 67],
                                               source="rules")
        self.url = reverse("tutor-check", args=[self.msg.pk])

    def post(self, body, url=None):
        return self.client.post(url or self.url, body, content_type="application/json")

    def attempt(self, cents, rating="close"):
        return {"notes": [{"target": t, "cents": c} for t, c in zip([60, 64, 67], cents)], "self": rating}

    def test_a_round_is_saved_logged_and_teaches_the_pitch_profile(self):
        r = self.post({"round": "r1", "attempts": [self.attempt([-40, 5, None], "spot")]})
        self.assertEqual(r.json()["summary"]["pcts"], [33])
        r = self.post({"round": "r1", "attempts": [self.attempt([-40, 5, None], "spot"), self.attempt([-10, 4, 8], "spot")]})
        s = r.json()["summary"]
        self.assertEqual(s["pcts"], [33, 100])
        self.assertEqual((s["matched"], s["rated"]), (1, 2))
        self.msg.refresh_from_db()
        self.assertEqual(len(self.msg.checks), 1)                       # same round replaced, not added
        session = PracticeSession.objects.get(user=self.user, kind="tutor")
        self.assertAlmostEqual(session.pitch_accuracy, 66.7)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.pitch_profile.get("bands"))
        self.assertIn("tutor", [t["kind"] for t in self.snap()["today"]])

    def test_bad_input_and_other_peoples_answers_are_refused(self):
        self.assertEqual(self.post({"round": "r", "attempts": []}).status_code, 400)
        self.assertEqual(self.post({"round": "r", "attempts": [{"notes": [{"target": "x"}], "self": ""}]}).status_code, 400)
        self.assertEqual(self.post({"round": "r", "attempts": [self.attempt([0, 0, 0], "great")]}).status_code, 400)
        other = get_user_model().objects.create_user("other", password="pw-123456789")
        theirs = TutorMessage.objects.create(user=other, question="Q", answer="A", source="rules")
        self.assertEqual(self.post({"round": "r", "attempts": [self.attempt([0, 0, 0])]},
                                   reverse("tutor-check", args=[theirs.pk])).status_code, 404)


class SummaryTests(SimpleTestCase):
    def test_self_rating_matches_when_within_30_points(self):
        s = singer.summarize_check([{"notes": [{"target": 60, "cents": 0}, {"target": 62, "cents": 0}], "self": "spot"},
                                    {"notes": [{"target": 60, "cents": 80}, {"target": 62, "cents": None}], "self": "spot"}])
        self.assertEqual((s["pcts"], s["matched"], s["rated"], s["best"]), ([100, 0], 1, 2, 100))
