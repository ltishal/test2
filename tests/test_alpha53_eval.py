"""Guards for the eval harness itself.

The dangerous failure of an eval is not a wrong number — it is a harness that reports
success while measuring nothing. So: parsing must match production, corpus expectations
must actually apply, and each scripted archetype must behave as its label claims.
"""
import json
import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from engine.state import StateUnavailable, apply_state
from engine.turn_protocol import DeltaStream

from eval.corpus import SCENARIOS, get_path, scenario_state
from eval.providers import make_scripted
from eval.run import _compare, measure_extract, measure_inline, parse_json_payload


def production_clean_json():
    """app.clean_json, imported the same way the route tests import app."""
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid"}):
        import importlib
        import sys
        if "app" in sys.modules:
            return sys.modules["app"].clean_json
        return importlib.import_module("app").clean_json


class ParsingEquivalenceTest(unittest.TestCase):
    INPUTS = [
        '{"hp": 1}',
        '```json\n{"hp": 1}\n```',
        'Вот результат: {"hp": 1}',
        '  {"a": {"b": 2}}  ',
        '{"hp": 1,}',
        'не json',
        '',
        '{"hp": 1}\nхвост после объекта',
    ]

    def test_matches_production_clean_json(self):
        clean = production_clean_json()
        for text in self.INPUTS:
            with self.subTest(text=text[:20]):
                try:
                    expected = clean(text)
                except Exception as exc:            # noqa: BLE001
                    with self.assertRaises(Exception):
                        parse_json_payload(text)
                    continue
                self.assertEqual(parse_json_payload(text), expected)


class CorpusExpectationsTest(unittest.TestCase):
    def apply(self, scenario, delta):
        return apply_state(
            [{"role": "user", "content": scenario.action},
             {"role": "assistant", "content": scenario.reply}],
            scenario_state(scenario), "eval", None,
            fetch_delta=lambda *a: deepcopy(delta),
        )

    def test_correct_delta_satisfies_every_expectation(self):
        """If this fails, the corpus is measuring something the engine never applies."""
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario.id):
                before = scenario_state(scenario)
                state = self.apply(scenario, scenario.delta)
                self.assertEqual(_compare(before, state, scenario), {}, scenario.id)

    def test_wrong_delta_fails_at_least_one_expectation(self):
        """A scenario whose expectations pass even with a wrong delta measures nothing."""
        for scenario in SCENARIOS:
            if not scenario.expect or scenario.id == "noop":
                continue
            with self.subTest(scenario=scenario.id):
                before = scenario_state(scenario)
                state = self.apply(scenario, {})
                self.assertNotEqual(_compare(before, state, scenario), {}, scenario.id)

    def test_effect_expectation_fails_when_nothing_moves(self):
        """Journal scenarios judge effect: a delta that moves nothing must not pass."""
        from eval.corpus import Scenario
        scenario = Scenario(id="e", label="e", action="Иду.",
                            reply="Удар приходится в плечо, и ты отступаешь.",
                            delta={"hp_delta": -3, "hp_event": "Удар приходится в плечо"},
                            expect_changed=("hp",))
        before = scenario_state(scenario)
        self.assertEqual(_compare(before, before, scenario).get("effect"),
                         {"want": ["hp"], "got": []})
        moved = self.apply(scenario, {"hp_delta": -3, "hp_event": "Удар приходится в плечо"})
        self.assertEqual(_compare(before, moved, scenario), {})


class ScriptedArchetypeTest(unittest.TestCase):
    def by_id(self, ident):
        return next(s for s in SCENARIOS if s.id == ident)

    def test_strict_passes_both_paths(self):
        for path, measure in (("extract", measure_extract), ("inline", measure_inline)):
            for scenario in SCENARIOS:
                with self.subTest(path=path, scenario=scenario.id):
                    rec = measure(scenario, make_scripted("strict", scenario), "strict")
                    self.assertTrue(rec["protocol_ok"], rec["error"])
                    self.assertTrue(rec["applied_ok"], rec["mismatch"])

    def test_stringified_numbers_are_now_a_loud_failure_in_solo(self):
        """Before alpha 5.4 this parsed and changed nothing. Now the retry prompt gets a go."""
        scenario = self.by_id("damage")
        rec = measure_extract(scenario, make_scripted("string-numbers", scenario), "x")
        self.assertFalse(rec["applied_ok"])
        self.assertFalse(rec["silent"], "тип проверяется, значит молчания быть не должно")
        self.assertEqual(rec["attempts"], 2)

    def test_irrelevant_keys_are_the_remaining_silent_case(self):
        """Types are correct, keys mean nothing to the engine: parses, applies nothing.

        This is why the report keeps a separate `silent` column — protocol success alone
        would score this model 8/8.
        """
        scenario = self.by_id("damage")
        rec = measure_extract(scenario, make_scripted("irrelevant", scenario), "x")
        self.assertTrue(rec["protocol_ok"])
        self.assertFalse(rec["applied_ok"])
        self.assertTrue(rec["silent"])

    def test_unknown_keys_apply_in_solo_but_are_rejected_in_coop(self):
        """The asymmetry: validate_delta guards the inline path only."""
        scenario = self.by_id("damage")
        solo = measure_extract(scenario, make_scripted("unknown-keys", scenario), "x")
        coop = measure_inline(scenario, make_scripted("unknown-keys", scenario), "x")
        self.assertTrue(solo["applied_ok"])
        self.assertFalse(coop["protocol_ok"])
        self.assertTrue(coop["block_found"])
        self.assertTrue(coop["fallback_to_extract"])

    def test_trailing_comma_and_truncation_retry_then_fail(self):
        scenario = self.by_id("damage")
        for archetype in ("trailing-comma", "truncated"):
            with self.subTest(archetype=archetype):
                rec = measure_extract(scenario, make_scripted(archetype, scenario), "x")
                self.assertFalse(rec["applied_ok"])
                self.assertEqual(rec["attempts"], 2)

    def test_fenced_and_chatty_survive_solo(self):
        for archetype in ("fenced", "chatty"):
            for scenario in SCENARIOS:
                with self.subTest(archetype=archetype, scenario=scenario.id):
                    rec = measure_extract(scenario, make_scripted(archetype, scenario), "x")
                    self.assertTrue(rec["applied_ok"], rec["error"])


class StreamChunkingTest(unittest.TestCase):
    def test_delta_survives_awkward_chunk_boundaries(self):
        text = 'Повествование.\n[[STATE_DELTA]]\n{"hp_delta": -3}\n[[/STATE_DELTA]]'
        for size in (1, 2, 3, 5, 7, 37):
            with self.subTest(size=size):
                stream = DeltaStream()
                visible = ""
                for index in range(0, len(text), size):
                    visible += stream.feed(text[index:index + size])
                self.assertEqual(visible, "Повествование.\n")
                self.assertEqual(stream.finish(), {"hp_delta": -3})

    def test_unclosed_block_yields_nothing(self):
        stream = DeltaStream()
        stream.feed('Текст\n[[STATE_DELTA]]\n{"hp": 1}')
        self.assertIsNone(stream.finish())


class PathResolutionTest(unittest.TestCase):
    def test_dotted_and_length_paths(self):
        state = {"scene": {"location": "Мост"}, "notes": [1, 2], "hp": 9}
        self.assertEqual(get_path(state, "scene.location"), "Мост")
        self.assertEqual(get_path(state, "notes.#"), 2)
        self.assertEqual(get_path(state, "hp"), 9)
        self.assertIsNone(get_path(state, "missing.path"))


if __name__ == "__main__":
    unittest.main()
