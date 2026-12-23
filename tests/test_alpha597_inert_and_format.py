"""The fourth outcome, one policy for empty deltas, and a retry that says what went wrong.

1. `inert` - a field that was accepted, merged, and moved nothing. It had no name anywhere in
   the instruments, which is why a dead turn could look healthy.
2. `validate_delta_report` returns `{}` instead of refusing when only unknown keys survived.
   Safe now only because (1) makes "nothing to apply" countable.
3. The retry before the merge names the failure. Repeating the same request verbatim was
   measured at 0 of 8 on both unreadable archetypes.
4. A repair cannot overspend: the budget refuses before the request, and declining is not a
   failure of the turn.
5. The prompt no longer asks for something the parser now guarantees.
"""
import os
import tempfile
import types
import unittest
from unittest.mock import patch

from engine.journal import inert_fields, refused_fields
from engine.repair import HEADER, PARSE_HEADER, parse_brief
from engine.turn_protocol import PROTOCOL_PROMPT, validate_delta, validate_delta_report


class InertTest(unittest.TestCase):
    """Point 1: the outcome that had no name."""

    def test_a_field_that_merges_to_nothing_is_named(self):
        before = {"hp": 12, "scene": {"location": "Мост"}}
        after = {"hp": 12, "scene": {"location": "Мост"}}
        self.assertEqual(inert_fields({"hp_delta": -3}, before, after), ["hp_delta"])

    def test_a_field_that_moved_is_not_inert(self):
        before = {"hp": 12}
        after = {"hp": 9}
        self.assertEqual(inert_fields({"hp_delta": -3}, before, after), [])

    def test_a_refused_field_is_not_counted_twice(self):
        """Refused is one thing, inert is another: counting both inflates the number."""
        before = {"facts": []}
        after = {"facts": []}
        self.assertEqual(inert_fields({"facts": []}, before, after, {"facts"}), [])

    def test_fields_without_a_known_target_are_skipped(self):
        """A field that might touch anything is evidence of nothing."""
        self.assertEqual(inert_fields({"mood": "насторожен"}, {}, {}), [])

    def test_both_transfer_targets_must_be_unchanged(self):
        before = {"inventory": [1], "facts": []}
        after = {"inventory": [0], "facts": []}
        self.assertNotIn("item_transfers", inert_fields({"item_transfers": []}, before, after))

    def test_junk_arguments_are_not_an_error(self):
        self.assertEqual(inert_fields(None, {}, {}), [])
        self.assertEqual(inert_fields({"hp": 1}, None, {}), [])
        self.assertEqual(inert_fields({"hp": 1}, [], "state"), [])

    def test_refused_fields_reads_the_journal_format(self):
        self.assertEqual(refused_fields(["facts[2]: нет id", "quests: обрезано"]),
                         {"facts", "quests"})
        self.assertEqual(refused_fields(None), set())


class JournalInertTest(unittest.TestCase):
    def test_the_entry_carries_the_field(self):
        from engine.journal import TurnJournal, read_entries
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.jsonl")
            TurnJournal(path).record(turn_id="t", mode="extract", action="a", reply="r",
                                     delta={"hp_delta": -3}, changed=[], inert=["hp_delta"])
            self.assertEqual(read_entries(path)[0]["inert"], ["hp_delta"])

    def test_absent_means_none_rather_than_empty(self):
        from engine.journal import TurnJournal, read_entries
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.jsonl")
            TurnJournal(path).record(turn_id="t", mode="extract", action="a", reply="r",
                                     delta={"hp_delta": -3}, changed=[])
            self.assertEqual(read_entries(path)[0]["inert"], [])


class JournalWiringTest(unittest.TestCase):
    """The field has to reach the journal through the real turn recorder, not just record()."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                      "SAVES_DIR": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        import app
        from engine.journal import TurnJournal, read_entries
        self.app, self.read_entries = app, read_entries
        self.path = os.path.join(self.temp.name, "turns.jsonl")
        saved = app.JOURNAL
        app.JOURNAL = TurnJournal(self.path)
        self.addCleanup(setattr, app, "JOURNAL", saved)

    def test_a_scene_the_model_resends_unchanged_is_recorded_as_inert(self):
        messages = [{"role": "user", "content": "Иду по мосту."},
                    {"role": "assistant", "content": "Мост скрипит, но держит."}]
        before = {"hp": 12, "scene": {"location": "Мост"}, "facts": [], "world_minute": 480}
        after = {**before, "hp": 9}
        self.app._journal_turn(messages, before, after, "t",
                               {"hp_delta": -3, "scene": {"location": "Мост"}})
        self.assertEqual(self.read_entries(self.path)[0]["inert"], ["scene"])


class EmptyDeltaPolicyTest(unittest.TestCase):
    """Point 2: one policy, and it is only safe because point 1 exists."""

    def test_unknown_keys_alone_are_reported_but_not_refused(self):
        delta, rejected = validate_delta_report({"mana": 999, "mood": "насторожен"})
        self.assertEqual(delta, {})
        self.assertTrue(rejected, "причина не теряется")

    def test_a_wrongly_typed_number_still_refuses_everything(self):
        """Dropping damage silently is worse than refusing: that one stays."""
        delta, rejected = validate_delta_report({"hp_delta": "-3"})
        self.assertIsNone(delta)
        self.assertTrue(any("ненадёжна" in item for item in rejected))

    def test_an_unsafe_value_still_refuses_everything(self):
        self.assertIsNone(validate_delta({"gold": 10 ** 20}))

    def test_a_good_field_survives_beside_a_dead_one(self):
        self.assertEqual(validate_delta({"hp_delta": -3, "mana": 1}), {"hp_delta": -3})


class ParseBriefTest(unittest.TestCase):
    """Point 3: a second attempt is only different if it names the first one's failure."""

    def test_the_reason_is_quoted(self):
        text = parse_brief("обрезано по лимиту")
        self.assertIn("обрезано по лимиту", text)
        self.assertTrue(text.startswith(PARSE_HEADER))

    def test_the_two_headers_cannot_be_confused(self):
        """One being a prefix of the other would make both archetype branches fire at once."""
        self.assertFalse(PARSE_HEADER.startswith(HEADER))
        self.assertNotEqual(PARSE_HEADER, HEADER)

    def test_a_missing_reason_still_produces_a_usable_correction(self):
        self.assertIn("форма ответа не принята", parse_brief(""))

    def test_it_asks_for_less_than_the_prompt_did(self):
        """The old corrective text asked for a 'complete' object; that is what got truncated."""
        text = parse_brief("обрезано по лимиту")
        self.assertIn("компактный", text)
        self.assertNotIn("полный", text)


class PromptTest(unittest.TestCase):
    """Point 5: delete an instruction the code now enforces."""

    def test_the_markdown_instruction_is_gone(self):
        self.assertNotIn("Markdown", PROTOCOL_PROMPT,
                         "payload_json снимает обёртку, значит просить об этом больше не нужно")

    def test_the_null_escape_hatch_is_kept(self):
        """Deliberately not removed with it: see the 5.9.7 report.

        A fence is decoration the parser can strip. `null` is the only thing that tells the
        engine "I have nothing", and while `truncated` is still unreadable, removing it would
        leave a model with no honest way out except a half-written object.
        """
        self.assertIn("null", PROTOCOL_PROMPT)


class CorrectiveRetryTest(unittest.TestCase):
    """Point 3, against the real extraction loop rather than the harness copy of it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                      "SAVES_DIR": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        import app
        self.app = app

    @staticmethod
    def reply(content, finish="stop"):
        return types.SimpleNamespace(choices=[types.SimpleNamespace(
            finish_reason=finish, message=types.SimpleNamespace(content=content))])

    def call(self, answers):
        seen = []

        def fake(*_args, **kwargs):
            seen.append(kwargs["messages"])
            return answers(len(seen))

        with patch.object(self.app, "_measured_completion", side_effect=fake):
            delta = self.app._fetch_state_delta(
                "t", [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], False)
        return delta, seen

    def test_a_cut_off_answer_is_retried_with_the_reason(self):
        delta, seen = self.call(lambda n: self.reply('{"scene": {"location": "Мос', "length")
                                 if n == 1 else self.reply('{"hp_delta": -3}'))
        self.assertEqual(delta, {"hp_delta": -3})
        self.assertEqual(len(seen), 2)
        self.assertIn(PARSE_HEADER, seen[1][-1]["content"])
        self.assertIn("обрезано по лимиту", seen[1][-1]["content"])

    def test_a_stringified_number_is_retried_with_the_field_named(self):
        delta, seen = self.call(lambda n: self.reply('{"hp_delta": "-3"}')
                                 if n == 1 else self.reply('{"hp_delta": -3}'))
        self.assertEqual(delta, {"hp_delta": -3})
        self.assertIn("hp_delta", seen[1][-1]["content"])

    def test_a_model_that_ignores_the_correction_still_fails_loudly(self):
        """The retry is one attempt, and a turn it cannot save must not look saved."""
        from engine.state import StateUnavailable
        with self.assertRaises(StateUnavailable):
            self.call(lambda _n: self.reply('{"scene": {"location": "Мос', "length"))


class RepairBudgetTest(unittest.TestCase):
    """Point 4: a repair may decline, never overspend."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                      "SAVES_DIR": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        import app
        from engine.rejections import Rejections
        self.app, self.Rejections = app, Rejections

    def test_budget_exceeded_during_the_repair_leaves_the_turn_standing(self):
        from engine.api_budget import BudgetExceeded
        refusals = self.Rejections()
        refusals.add("facts[0]", "нет id")
        state = {"facts": []}
        with patch.object(self.app, "_fetch_state_delta",
                          side_effect=BudgetExceeded("дневной лимит")):
            repaired = self.app._repair_refused(
                state, [{"role": "assistant", "content": "текст"}], refusals, "t")
        self.assertEqual(repaired, [])
        self.assertEqual(state["facts"], [], "ничего не применилось и ничего не потеряно")


if __name__ == "__main__":
    unittest.main()
