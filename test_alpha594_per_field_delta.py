"""One bad field used to throw away the whole delta.

`validate_delta` refused the entire envelope for a single unknown key or a single wrong type.
A real model does both routinely — `world_second` is written by engine.clock but was never
added to INTS, and `stats` is occasionally sent as a string — so the damage the model *did*
describe was dropped, and production then paid for an extraction call to recover a turn it
could have finished.

Now a field is refused on its own, and the delta keeps whatever else was usable. The two
exceptions are deliberate and tested here as such: a wrongly typed number, and a delta with
nothing usable left.
"""
import json
import re
import os
import tempfile
import unittest
from copy import deepcopy

from engine.journal import TurnJournal, read_entries
from engine.state import StateUnavailable, apply_state
from engine.turn_protocol import (END, START, DeltaStream, check_delta_types, validate_delta,
                                  validate_delta_report)
from eval.corpus import SCENARIOS, scenario_state

HURT = "ты теряешь три здоровья"


def damage_messages():
    scenario = next(s for s in SCENARIOS if s.id == "damage")
    return [{"role": "user", "content": scenario.action},
            {"role": "assistant", "content": scenario.reply}], scenario


class PerFieldRefusalTest(unittest.TestCase):
    def test_unknown_key_no_longer_costs_the_damage(self):
        delta, rejected = validate_delta_report(
            {"hp_delta": -3, "hp_event": HURT, "bogus_key": 1})
        self.assertEqual(delta, {"hp_delta": -3, "hp_event": HURT})
        self.assertEqual(rejected, ["bogus_key: неизвестное поле"])

    def test_the_field_clock_writes_is_named_in_the_report(self):
        """engine.clock sets world_second every turn; INTS never learned it.

        This is not a hypothetical key — `advance_action` writes it on every action, so a
        model that echoes the clock back used to lose the whole turn. Dropping it changes
        nothing, because apply_state recomputes the clock anyway.
        """
        delta, rejected = validate_delta_report({"hp_delta": -3, "world_second": 30})
        self.assertEqual(delta, {"hp_delta": -3})
        self.assertIn("world_second", rejected[0])

    def test_wrong_type_on_a_structural_field_is_dropped(self):
        delta, rejected = validate_delta_report({"hp_delta": -3, "stats": "ерунда"})
        self.assertEqual(delta, {"hp_delta": -3})
        self.assertIn("stats: ожидался объект", rejected[0])

    def test_wrong_type_on_a_number_refuses_the_delta(self):
        """{"hp_delta": "-3"} is the alpha 5.3.3 §5.1 failure: parses, applies nothing.

        Dropping it would leave a successful-looking turn with no damage, which is exactly
        what the `silent` column exists to catch. Refusing lets the extraction call recover.
        """
        delta, rejected = validate_delta_report({"hp_delta": "-3", "hp_event": HURT})
        self.assertIsNone(delta)
        self.assertTrue(any("hp_delta" in item for item in rejected))
        self.assertTrue(any("ненадёжна" in item for item in rejected))

    def test_nothing_usable_left_is_reported_not_refused(self):
        """`{}` means "nothing changed", and so does a delta of unknown keys - measured, not assumed.

        Until 5.9.7 this refused the whole delta, so a turn with nothing to apply could not
        masquerade as a turn that applied nothing. That was right while the two were
        indistinguishable. The eval now counts them separately (`noop`), and co-op was paying a
        fallback extraction call on every such turn to preserve a distinction it no longer needs.
        """
        for value in ({"mana": 999, "mood": "насторожен"}, {"effects": {}}, {"active_effects": []}):
            with self.subTest(value=repr(value)):
                delta, rejected = validate_delta_report(value)
                self.assertEqual(delta, {})
                self.assertTrue(rejected, "причина отказа не теряется")

    def test_a_genuinely_empty_delta_stays_empty(self):
        self.assertEqual(validate_delta({}), {})

    def test_server_owned_field_is_refused_by_name(self):
        """A stray `down` must not kill a live hero — nor the damage he just took."""
        delta, rejected = validate_delta_report({"hp_delta": -3, "down": {"state": "dead"}})
        self.assertEqual(delta, {"hp_delta": -3})
        self.assertIn("поле сервера", rejected[0])

    def test_ignored_fields_are_not_rejections(self):
        """xp and level are the server's to award; seeing them is not a model error."""
        self.assertEqual(validate_delta({"xp": 1000, "level": 99, "hp_delta": -3}),
                         {"hp_delta": -3})
        self.assertEqual(validate_delta_report({"xp": 1000}), ({}, []))

    def test_envelope_failures_still_refuse_everything(self):
        for value in (None, [], "{}", {"facts": [{"bad": float("nan")}]}, {"gold": 10**20}):
            with self.subTest(value=repr(value)[:40]):
                self.assertIsNone(validate_delta(value))

    def test_plain_form_matches_the_report(self):
        for value in ({"hp_delta": -3, "bogus": 1}, {"mana": 1}, {}, {"scene": {"a": 1}}):
            with self.subTest(value=repr(value)):
                self.assertEqual(validate_delta(value), validate_delta_report(value)[0])

    def test_solo_type_check_is_untouched(self):
        """The extraction path retries instead of dropping, so it still wants the whole list."""
        self.assertEqual(len(check_delta_types({"hp_delta": "-3", "stats": "ерунда"})), 2)
        self.assertEqual(check_delta_types({"hp_delta": -3, "bogus": 1}), [])


class DamageLandsTest(unittest.TestCase):
    """The claim, checked against the engine rather than against validate_delta's return."""

    def apply(self, delta):
        messages, scenario = damage_messages()
        start = scenario_state(scenario)
        return apply_state(messages, deepcopy(start), "t", None,
                           inline_delta=delta, fetch_delta=lambda *_a: {})

    def test_damage_lands_alongside_a_dropped_field(self):
        state = self.apply({"hp_delta": -3, "hp_event": HURT, "world_second": 30})
        self.assertEqual(state["hp"], 9, "урон дошёл, хотя лишнее поле выброшено")
        self.assertNotEqual(state.get("world_second"), 30, "часы считает движок, не модель")

    def test_dropped_field_would_have_cost_the_turn_before(self):
        """Same delta without the offending key: identical result. The key is pure noise."""
        bare = self.apply({"hp_delta": -3, "hp_event": HURT})
        mixed = self.apply({"hp_delta": -3, "hp_event": HURT, "world_second": 30})
        self.assertEqual(bare["hp"], mixed["hp"])

    def test_wrong_typed_number_still_stops_the_turn_loudly(self):
        with self.assertRaises(StateUnavailable):
            self.apply({"hp_delta": "-3", "hp_event": HURT})


class StreamReportingTest(unittest.TestCase):
    def stream(self, text):
        parser = DeltaStream()
        parser.feed(text)
        return parser

    def test_missing_block_says_so(self):
        parser = self.stream("Обычный текст без блока.")
        self.assertIsNone(parser.finish())
        self.assertEqual(parser.reason, "блока нет")

    def test_broken_json_says_so(self):
        """Renamed case: `{"hp":1,}` is no longer broken. See _strip_trailing_commas."""
        stream = DeltaStream(); stream.feed('[[STATE_DELTA]]\n{"hp": 1\n[[/STATE_DELTA]]')
        self.assertIsNone(stream.finish())
        self.assertEqual(stream.reason, 'JSON не разбирается')

    def test_a_trailing_comma_is_read_not_refused(self):
        """5.9.8: the comma has one reading, so the block is no longer thrown away.

        This is the sibling of `test_broken_json_says_so`, not its replacement: an object that
        never closes still fails there, while this one only had a typographical comma.
        """
        parser = self.stream("Текст" + START + '{"hp_delta": 1,}' + END)
        self.assertEqual(parser.finish(), {"hp_delta": 1})
        self.assertTrue(parser.cleaned, "правка записана, а не сделана молча")
        self.assertEqual(parser.reason, "")

    def test_partial_refusal_keeps_the_delta_and_records_it(self):
        parser = self.stream("Текст" + START + json.dumps({"hp_delta": -3, "bogus": 1}) + END)
        self.assertEqual(parser.finish(), {"hp_delta": -3})
        self.assertEqual(parser.rejected, ["bogus: неизвестное поле"])
        self.assertEqual(parser.reason, "", "принятая дельта не имеет причины отказа")

    def test_refusal_reason_names_the_fields(self):
        parser = self.stream("Текст" + START + json.dumps({"hp_delta": "-3"}) + END)
        self.assertIsNone(parser.finish())
        self.assertIn("hp_delta", parser.reason)

    def test_clean_block_has_nothing_to_report(self):
        parser = self.stream("Текст" + START + json.dumps({"hp_delta": -3}) + END)
        parser.finish()
        self.assertEqual((parser.rejected, parser.reason), ([], ""))


class JournalRecordsRejectionsTest(unittest.TestCase):
    def journal(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_rejected_fields_reach_the_log(self):
        path = self.journal()
        TurnJournal(path).record(
            turn_id="t1", mode="inline", action="Бью гоблина.", reply="...", delta={"hp_delta": -3},
            changed=["hp"], effect=["hp"], silent=False,
            rejected=["world_second: неизвестное поле"], reject_reason="")
        entry = read_entries(path)[0]
        self.assertEqual(entry["rejected"], ["world_second: неизвестное поле"])

    def test_a_clean_turn_logs_an_empty_list(self):
        path = self.journal()
        TurnJournal(path).record(turn_id="t1", mode="inline", action="a", reply="b",
                                 delta={"hp_delta": -3}, changed=["hp"], effect=["hp"])
        self.assertEqual(read_entries(path)[0]["rejected"], [])

    def test_the_field_is_bounded(self):
        path = self.journal()
        TurnJournal(path).record(turn_id="t1", mode="inline", action="a", reply="b",
                                 delta={}, changed=[], rejected=["x" * 400] * 40)
        entry = read_entries(path)[0]
        self.assertEqual(len(entry["rejected"]), 12)
        self.assertLessEqual(len(entry["rejected"][0]), 160)


class ServiceFieldTest(unittest.TestCase):
    """`_state_delta_rejected` rides on the staged reply, like `_state_delta` does.

    Those fields must never reach the saved transcript or the client. That invariant is easy
    to break by adding a field in one place and forgetting the other two, so it is checked as
    a property of the source rather than per use case.
    """

    def setUp(self):
        self.root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, name):
        with open(os.path.join(self.root, name), encoding="utf-8") as handle:
            return handle.read()

    def test_every_staged_field_is_stripped_before_saving(self):
        source = self.read("engine/turns.py")
        staged = set(re.findall(r'staged_reply\["(_[a-z_]+)"\]', source))
        popped = set(re.findall(r'reply\.pop\("(_[a-z_]+)"', source))
        self.assertTrue(staged, "проверка нашла бы пустое множество и прошла бы зря")
        self.assertLessEqual(staged, popped, f"не снимаются перед сохранением: {staged - popped}")

    def test_every_staged_field_is_filtered_from_the_client(self):
        source = self.read("app.py")
        match = re.search(r'if k not in \{([^}]*)\}', source)
        self.assertIsNotNone(match, "фильтр служебных полей в _snapshot_response не найден")
        filtered = set(re.findall(r'"(_[a-z_]+)"', match.group(1)))
        staged = set(re.findall(r'staged_reply\["(_[a-z_]+)"\]', self.read("engine/turns.py")))
        self.assertLessEqual(staged, filtered, f"утекут клиенту: {staged - filtered}")


if __name__ == "__main__":
    unittest.main()
