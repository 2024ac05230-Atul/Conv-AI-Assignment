"""Negative tests for the public dialogue, persistence, budget and model boundaries."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from servicemate.agent import ServiceMate
from servicemate.budget import INPUT, RESERVE, build_context
from servicemate.logging import EventLogger
from servicemate.models import Action, Intent, TurnPlan
from servicemate.planner import OpenAICompatiblePlanner, RuleBasedPlanner
from servicemate.store import Store, StoreError
from servicemate.tools import ServiceTools

DAY = "2026-12-22"
PROMPT = Path("servicemate/prompts/system_v2.txt")


class CornerCases(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.store = Store(self.root / "test.sqlite")
        self.addCleanup(self.store.close)
        self.log = EventLogger(self.root / "trace.jsonl")
        self.store.open_session("resident", "one", DAY)
        self.store.open_session("other", "two", DAY)
        self.rng = Mock()
        self.tools = ServiceTools(self.store, self.log, rng=self.rng)
        self.agent = ServiceMate(self.store, self.tools, RuleBasedPlanner(), self.log)

    def turn(self, text, session="one", resident="resident"):
        return self.agent.handle_turn(resident, session, text)

    def events(self):
        return [json.loads(line) for line in self.log.path.read_text().splitlines()]

    def test_empty_scope_and_help(self):
        self.assertIn("tell me what", self.turn("  "))
        self.assertIn("cannot help", self.turn("Translate a poem"))
        self.assertIn("What would you like", self.turn("help"))

    def test_unrelated_text_cannot_confirm_or_clear_pending(self):
        self.turn(f"Book Clubhouse on {DAY} at 10:00")
        for text in ("yes please book another slot", "don't forget", "maybe", "yes?"):
            with self.subTest(text=text):
                self.assertIn("waiting for confirmation", self.turn(text))
        self.assertEqual(self.store.counts("resident")["bookings"], 0)
        self.assertIn("cancelled", self.turn("no!"))
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_missing_slots_and_repeated_followup(self):
        self.assertIn("facility", self.turn("Book"))
        self.assertIn("time", self.turn(f"Hall on {DAY}"))
        self.assertIn("available", self.turn("14:00"))
        self.assertIn("confirmed", self.turn("YES."))

    def test_bad_date_time_and_facility_formats(self):
        for facility, day, time in [
            ("Clubhouse", "2026-02-30", "10:00"),
            ("Clubhouse", "20261222", "10:00"),
            ("Clubhouse", DAY, "10:00+00:00"),
            ("Clubhouse", DAY, "10:00:01"),
            ("Clubhouse", DAY, "24:00"),
            ("Clubhouse", DAY, "07:30"),
            ("Clubhouse", DAY, "17:30"),
            ("Clubhouse", DAY, "08:15"),
            ("Unknown", DAY, "10:00"),
            ("Lift", DAY, "10:00"),
        ]:
            with self.subTest(facility=facility, day=day, time=time):
                with self.assertRaises(StoreError):
                    self.store.check_availability(facility, day, time)

    def test_slot_boundaries_and_half_hour_overlap(self):
        self.assertTrue(self.store.check_availability("Clubhouse", DAY, "08:00")[0])
        self.assertTrue(self.store.check_availability("Clubhouse", DAY, "17:00")[0])
        self.store.book("resident", "Clubhouse", DAY, "10:00", "key")
        for hour in ("09:30", "10:00", "10:30"):
            self.assertFalse(self.store.check_availability("Clubhouse", DAY, hour)[0])
        self.assertTrue(self.store.check_availability("Clubhouse", DAY, "11:00")[0])

    def test_no_alternative_past_closing_time(self):
        self.store.book("resident", "Clubhouse", DAY, "17:00", "key")
        reply = self.turn(f"Book Clubhouse on {DAY} at 17:00")
        self.assertIn("not available", reply)
        self.assertNotIn("later slot", reply)
        self.assertEqual(sum(e["event"] == "tool_call" for e in self.events()), 1)

    def test_alternative_lookup_can_fail_without_claiming_success(self):
        self.store.book("resident", "Hall", DAY, "10:00", "key")
        self.tools.failure_rate = .5
        self.rng.random.side_effect = [.9, .1, .1, .1]
        with patch("servicemate.tools.time.sleep"):
            reply = self.turn(f"Book Hall on {DAY} at 10:00")
        self.assertIn("not available", reply)
        self.assertNotIn("later slot", reply)
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_slot_taken_between_plan_and_confirmation(self):
        self.turn(f"Book Clubhouse on {DAY} at 10:00")
        self.store.book("other", "Clubhouse", DAY, "10:00", "other-key")
        self.assertIn("No success was recorded", self.turn("yes"))
        self.assertEqual(self.store.counts("resident")["bookings"], 0)
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_backend_failure_at_write_does_not_write(self):
        self.turn(f"Book Clubhouse on {DAY} at 10:00")
        self.tools.failure_rate = 1
        self.rng.random.return_value = .1
        with patch("servicemate.tools.time.sleep"):
            self.assertIn("did not complete", self.turn("yes"))
        self.assertEqual(self.store.counts("resident")["bookings"], 0)
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_transient_retry_can_succeed(self):
        self.tools.failure_rate = .5
        self.rng.random.side_effect = [.1, .9]
        self.store.seed_demo_dues("resident")
        with patch("servicemate.tools.time.sleep") as pause:
            self.assertIn("2500.00", self.turn("Check my dues"))
        pause.assert_called_once_with(.05)
        self.assertEqual([e["status"] for e in self.events() if e["event"]=="tool_call"], ["retry", "ok"])

    def test_dues_failure_and_no_dues(self):
        self.assertIn("No dues record", self.turn("Check my dues"))
        self.tools.failure_rate = 1
        self.rng.random.return_value = .1
        with patch("servicemate.tools.time.sleep"):
            self.assertIn("will not guess", self.turn("Check my dues"))

    def test_cancel_missing_unknown_foreign_and_declined(self):
        foreign = self.store.book("other", "Hall", DAY, "12:00", "other")
        own = self.store.book("resident", "Hall", DAY, "11:00", "own")
        self.assertIn("provide the booking ID", self.turn("Cancel booking"))
        self.assertIn("could not find", self.turn(foreign))
        self.assertIn("could not find", self.turn("Cancel BKG-UNKNOWN"))
        self.assertIn("Please confirm", self.turn(f"Cancel {own}"))
        self.assertIn("Nothing was changed", self.turn("no"))
        self.assertTrue(self.store.owns_booking("resident", own))

    def test_cancel_validation_failure_and_disappearing_record(self):
        own = self.store.book("resident", "Hall", DAY, "11:00", "own")
        self.tools.failure_rate = 1
        self.rng.random.return_value = .1
        with patch("servicemate.tools.time.sleep"):
            self.assertIn("could not verify", self.turn(f"Cancel {own}"))
        self.tools.failure_rate = 0
        self.turn(f"Cancel {own}")
        with patch.object(self.store, "cancel", return_value=False):
            self.assertIn("no longer active", self.turn("yes"))
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_complaint_missing_fields_invalid_facility_and_retry_key(self):
        self.assertIn("facility and what needs repair", self.turn("Create a complaint"))
        self.assertIn("not in this society", self.turn("Water leak in Unknown facility"))
        self.assertIn("Please confirm", self.turn("Create a complaint for water leak in Lift facility"))
        self.assertIn("created", self.turn("yes"))
        a = self.store.create_complaint("resident", "Lift", "Door stuck", "a")
        b = self.store.create_complaint("resident", "Lift", " door stuck ", "b")
        self.assertEqual(a, b)
        for issue in ("  ", "x" * 161):
            with self.assertRaises(StoreError):
                self.store.create_complaint("resident", "Lift", issue, "bad")

    def test_booking_idempotency_cannot_expose_other_account(self):
        first = self.store.book("resident", "Hall", DAY, "11:00", "same")
        self.assertEqual(self.store.book("resident", "Hall", DAY, "11:00", "same"), first)
        with self.assertRaises(StoreError):
            self.store.book("other", "Hall", DAY, "12:00", "same")
        self.assertEqual(self.store.counts("other")["bookings"], 0)

    def test_ownership_checked_before_pending_can_move(self):
        self.turn(f"Book Hall on {DAY} at 11:00")
        with self.assertRaises(StoreError):
            self.store.pending_for_session("resident", "two")
        with self.assertRaises(StoreError):
            self.store.create_pending("resident", "two", "cancel", {})
        self.assertIsNotNone(self.store.pending_for_session("resident", "one"))

    def test_confirmation_resumes_following_queued_action(self):
        self.store.seed_demo_dues("resident")
        self.assertIn("Would you like", self.turn(f"Book Hall on {DAY} at 11:00 then check my dues"))
        self.store.open_session("resident", "restarted", "2026-12-23")
        reply = self.turn("yes", session="restarted")
        self.assertIn("Booking confirmed", reply)
        self.assertIn("2500.00", reply)
        self.assertEqual(self.store.get_state("resident", "one").get("queued_actions", []), [])

    def test_unknown_pending_kind_clears_safely(self):
        self.store.create_pending("resident", "one", "legacy_kind", {})
        self.assertIn("could not identify", self.turn("yes"))
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_preference_consent_decline_and_ambiguous_reply(self):
        self.assertIn("do not have", self.turn("What do you remember about me?"))
        self.assertIn("May I save", self.turn("Remember that I prefer morning"))
        self.assertIn("with your permission", self.turn("maybe"))
        self.assertIn("did not save", self.turn("no"))
        self.assertEqual(self.store.read_memory("resident"), [])
        self.assertIn("did not find", self.turn("Forget my preference"))

    def test_forget_during_pending_does_not_commit(self):
        self.store.save_memory("resident", "preference", "morning")
        self.turn(f"Book Hall on {DAY} at 11:00")
        self.assertIn("removed", self.turn("Forget my preference"))
        self.assertEqual(self.store.counts("resident"), {"bookings": 0, "complaints": 0, "memories": 0})
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_queued_matching_preference_is_removed_on_forget(self):
        self.store.save_memory("resident", "preference", "morning")
        self.store.save_memory("other", "preference", "private")
        reply = self.turn("Forget my preference and remember that I prefer afternoon")
        self.assertIn("removed", reply)
        self.assertNotIn("May I save", reply)
        self.assertEqual(self.store.read_memory("resident"), [])
        self.assertEqual(self.store.read_memory("other"), [("preference", "private")])

    def test_budget_mandatory_exact_bound_and_multibyte(self):
        _, meta = build_context("", "", {}, [], [])
        filler = "x" * (INPUT - meta["input_bound"])
        context, meta = build_context("", filler, {}, [], ["a"], "history_first")
        self.assertIsNotNone(context)
        self.assertEqual(meta["input_bound"], INPUT)
        self.assertEqual(meta["reply_reserve"], RESERVE)
        self.assertEqual(meta["cut"], ["history:0"])
        context, meta = build_context("", filler + "é", {}, [], [])
        self.assertIsNone(context)
        self.assertEqual(meta["budget_status"], "rejected")
        self.assertIn("exceeds the context budget", self.turn("é" * INPUT))

    def test_structured_action_rejects_wrong_shapes(self):
        bad = [None, [], {"intent": "book"}, {"intent": "unknown", "slots": {}},
               {"intent": "book", "slots": []}, {"intent": "book", "slots": {"bad": "key"}},
               {"intent": "book", "slots": {"date": 12}},
               {"intent": "book", "slots": {"facility": "x"*161}}]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Action.from_dict(value)
        for size in (0, 4):
            with self.assertRaises(ValueError):
                TurnPlan((Action(Intent.BOOK),)*size)

    def test_invalid_provider_payloads_fall_back(self):
        planner = OpenAICompatiblePlanner("fake", "https://api.groq.com/openai/v1",
                                          "openai/gpt-oss-20b", PROMPT, self.log)
        for content, finish, usage in [
            ("[]", "stop", {"prompt_tokens": 100, "completion_tokens": 20}),
            ('{"actions":[]}', "stop", {"prompt_tokens": 100, "completion_tokens": 20}),
            ('{"actions":[{"intent":"book"}]}', "stop", {"prompt_tokens": 100, "completion_tokens": 20}),
            ("{}", "length", {"prompt_tokens": 100, "completion_tokens": 20}),
            ("{}", "stop", {"prompt_tokens": 100, "completion_tokens": 401}),
            ("{}", "stop", {"prompt_tokens": 100}),
        ]:
            with self.subTest(content=content, finish=finish, usage=usage):
                payload = {"usage": usage, "choices": [{"finish_reason": finish, "message": {"content": content}}]}
                with patch("servicemate.planner._groq_completion", return_value=payload):
                    plan = planner.plan("Check my maintenance dues")
                self.assertTrue(plan.model_id.endswith(":fallback"))
                self.assertEqual(plan.actions[0].intent, Intent.CHECK_DUES)
                self.assertEqual(self.events()[-1]["status"], "fallback")

    def test_router_keeps_combined_requests_in_model_path(self):
        planner = OpenAICompatiblePlanner("fake", "https://api.groq.com/openai/v1",
                                          "openai/gpt-oss-20b", PROMPT, self.log, route_dues=True)
        with patch("servicemate.planner._groq_completion", side_effect=OSError) as provider:
            self.assertEqual(planner.plan("Check my maintenance dues").model_id, "direct-dues-router")
            provider.assert_not_called()
            plan = planner.plan("Check my dues and check Hall facility")
            provider.assert_called_once()
            self.assertEqual(len(plan.actions), 2)
    def test_corrupt_pending_payload_is_discarded(self):
        self.store.create_pending("resident", "one", "book", {"facility": "Hall"})
        self.assertIn("No success was recorded", self.turn("yes"))
        self.assertEqual(self.store.counts("resident")["bookings"], 0)
        self.assertIsNone(self.store.pending_for_session("resident", "one"))

    def test_memory_validation_before_permission(self):
        self.agent.planner = Mock(spec=RuleBasedPlanner)
        for slots, expected in (({}, "Tell me the preference"),
                                ({"fact_key": "preference", "fact_value": "x"*121}, "too long")):
            with self.subTest(slots=slots):
                self.agent.planner.plan.return_value = TurnPlan((Action(Intent.MEMORY_SAVE, slots),))
                self.assertIn(expected, self.turn("Remember something"))
                self.assertIsNone(self.store.get_state("resident", "one").get("consent_pending"))
