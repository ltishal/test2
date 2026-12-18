"""The eval must be able to measure silence, not just success.

`silent` was the whole point of the metric and it was structurally unmeasurable on real play:
`scenarios_from_journal` required `and effect`, so the turns with an empty effect — the silent
ones — were the one group the corpus never contained. These tests pin the new behaviour down
in both directions: silent turns are kept for diagnosis, and they never score.
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy

from engine.journal import JOURNAL_SCHEMA
from engine.state import apply_state

from eval.corpus import SCENARIOS, scenario_state, scenarios_from_journal
from eval.run import (delta_moved, main, measure_extract, measure_inline,
                      model_calls, render, summarise)


def journal_line(*, action, reply, delta, effect, silent, hp=12):
    """One `saves/turns.jsonl` entry, shaped the way engine.journal.TurnJournal writes it.

    `schema` is part of that shape, and since 5.9.8 it is what makes a line readable at all:
    a delta recorded before 5.9.7 is not what the model sent, so it is dropped rather than
    reinterpreted. Fixtures written without it would silently measure an empty corpus.
    """
    return {
        "schema": JOURNAL_SCHEMA,
        "ts": "2025-12-01T10:00:00Z",
        "turn_id": "t1",
        "party_id": "p1",
        "mode": "inline",
        "setup_turn": False,
        "model": "test-model",
        "provider": "OpenAI-compatible",
        "action": action,
        "reply": reply,
        "delta": delta,
        "state_before": {"name": "Руна", "race": "человек", "class": "маг",
                         "background": "Ученица башни.", "hp": hp, "max_hp": 12,
                         "gold": 0, "silver": 0, "copper": 0,
                         "scene": {"location": "Тракт", "goal": ""},
                         "world_minute": 480, "character_setup_pending": False},
        "changed": effect,
        "effect": effect,
        "silent": silent,
    }


def write_journal(entries):
    handle = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8")
    with handle:
        for entry in entries:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return handle.name


class SilentTurnsStayInTheCorpusTest(unittest.TestCase):
    ACTION = "Стою у повозки и жду."
    REPLY = ("Ты присаживаешься у повозки. Торговец пересчитывает монеты, "
             "возница поправляет упряжь, и ничего не происходит.")

    def setUp(self):
        real = journal_line(
            action="Бью гоблина.", reply="Гоблин разворачивается и полосует тебя по предплечью, "
            "ты теряешь три здоровья.", delta={"hp_delta": -3}, effect=["hp"], silent=False)
        quiet = journal_line(
            action=self.ACTION, reply=self.REPLY,
            delta={"scene": {"location": "Тракт"}}, effect=[], silent=True)
        empty = journal_line(
            action="Слушаю тишину.", reply=self.REPLY, delta={}, effect=[], silent=False)
        self.path = write_journal([real, quiet, empty])
        self.addCleanup(os.unlink, self.path)

    def test_silent_turn_is_kept_and_flagged(self):
        scenarios = scenarios_from_journal(self.path)
        self.assertEqual(len(scenarios), 2, "пустая дельта — не ход для замера, тихая — ход")
        flags = {scenario.action: scenario.diagnostic for scenario in scenarios}
        self.assertFalse(flags["Бью гоблина."])
        self.assertTrue(flags[self.ACTION])
        silent = next(s for s in scenarios if s.action == self.ACTION)
        self.assertIn("диагностический", silent.note)

    def test_silent_turn_carries_no_expectation(self):
        """If it carried one it would score as a pass — the original mistake, inverted."""
        silent = next(s for s in scenarios_from_journal(self.path) if s.diagnostic)
        self.assertEqual(silent.expect_changed, ())
        self.assertEqual(silent.expect, {})

    def test_old_behaviour_is_still_reachable(self):
        scenarios = scenarios_from_journal(self.path, include_silent=False)
        self.assertEqual(len(scenarios), 1)
        self.assertFalse(any(s.diagnostic for s in scenarios))

    def test_empty_delta_is_not_a_silent_delta(self):
        """`{}` means "nothing changed" and is correct. Only a delta that moved nothing is bad."""
        for scenario in scenarios_from_journal(self.path):
            self.assertTrue(scenario.delta, "пустая дельта не должна попадать в корпус")


class SilentTurnsNeverScoreTest(unittest.TestCase):
    def rows(self):
        base = {"path": "inline", "provider": "x", "error": None, "finish_reasons": ["stop"],
                "moved": None, "fallback_calls": 0}
        return [
            {**base, "scenario": "a", "diagnostic": False, "protocol_ok": True,
             "applied_ok": True, "silent": False, "attempts": 1},
            {**base, "scenario": "b", "diagnostic": False, "protocol_ok": True,
             "applied_ok": False, "silent": True, "attempts": 1},
            {**base, "scenario": "c", "diagnostic": True, "protocol_ok": True,
             "applied_ok": True, "silent": False, "attempts": 1, "moved": []},
        ]

    def test_diagnostic_turn_is_outside_the_score(self):
        summary = summarise(self.rows(), ["inline"])["inline"]
        self.assertEqual(summary["turns"], 2, "диагностический ход не входит в знаменатель")
        self.assertEqual(summary["applied_ok"], 1)
        self.assertEqual(summary["silent"], 1)

    def test_base_rate_is_reported_separately(self):
        summary = summarise(self.rows(), ["inline"])["inline"]
        self.assertEqual(summary["diagnostic"]["turns"], 1)
        self.assertEqual(summary["diagnostic"]["share"], round(1 / 3, 3))
        self.assertEqual(summary["diagnostic"]["moved"], 0)
        self.assertEqual(summary["diagnostic"]["protocol_ok"], 1)

    def test_only_diagnostic_turns_do_not_divide_by_zero(self):
        rows = [r for r in self.rows() if r["diagnostic"]]
        text = render(rows, summarise(rows, ["inline"]), "t", "n")
        self.assertIn("| inline | 0 | — | — |", text)

    def test_report_shows_the_diagnostic_block(self):
        text = render(self.rows(), summarise(self.rows(), ["inline"]), "t", "n")
        self.assertIn("Диагностика", text)


class FallbackCostTest(unittest.TestCase):
    def test_fallback_counts_the_extraction_retries(self):
        """A fallback is two more calls, not one. The old summary priced it at zero."""
        self.assertEqual(model_calls({"attempts": 1, "fallback_calls": 0}), 1)
        self.assertEqual(model_calls({"attempts": 1, "fallback_calls": 2}), 3)

    def test_rejected_inline_block_is_priced(self):
        """A block that is not there is still priced as a fallback.

        This test has now been moved twice, and both moves were the point. It started on
        `irrelevant` (5.9.7: unknown keys became a free noop), then on `trailing-comma`
        (5.9.8: the comma became readable). What is left is the genuine case - a narration with
        no block at all - which production must still recover by paying for extraction.
        """
        from eval.providers import make_scripted
        scenario = next(s for s in SCENARIOS if s.id == "damage")
        solo = measure_extract(scenario, make_scripted("strict", scenario), "strict")
        self.assertEqual(solo["fallback_calls"], 0, "соло не платит за фолбэк")
        coop = measure_inline(scenario, make_scripted("no-inline", scenario), "x")
        self.assertFalse(coop["protocol_ok"], "блок не пришёл — протокол не выполнен")
        self.assertTrue(coop["fallback_to_extract"])
        # 5.9.8 runs the fallback instead of assuming it, so the price is what it really is:
        # a model that answers first time costs one extraction, not two.
        self.assertEqual(model_calls(coop), 2, "нарратив плюс одно извлечение")
        self.assertTrue(coop["applied_ok"], "ход не потерян — состояние сошлось")

    def test_a_block_that_cannot_be_read_costs_two_extractions(self):
        """The other half of the same price, and the one production actually pays for real.

        `truncated` does not answer the correction, so the fallback spends both attempts and
        recovers nothing. Before 5.9.8 both cases were charged two calls on paper and neither
        was executed, so the cheap case and the hopeless one looked identical.
        """
        from eval.providers import make_scripted
        scenario = next(s for s in SCENARIOS if s.id == "damage")
        coop = measure_inline(scenario, make_scripted("truncated", scenario), "x")
        self.assertTrue(coop["fallback_to_extract"])
        self.assertEqual(model_calls(coop), 3, "нарратив плюс две попытки извлечения")
        self.assertFalse(coop["fallback_delta_ok"], "модель правку игнорирует")
        self.assertFalse(coop["applied_ok"], "и ход потерян")

    def test_summary_multiplies_fallbacks_by_attempts(self):
        rows = [{"path": "inline", "provider": "x", "error": None, "finish_reasons": ["stop"],
                 "scenario": "a", "diagnostic": False, "protocol_ok": False, "applied_ok": False,
                 "silent": False, "attempts": 1, "fallback_calls": 2, "moved": None,
                 "fallback_to_extract": True}]
        summary = summarise(rows, ["inline"])["inline"]
        self.assertEqual(summary["extract_calls"], 3)


class MovedByTheJournalDefinitionTest(unittest.TestCase):
    """`delta_moved` has to agree with app._delta_effect, or the numbers are not comparable."""

    def messages(self, scenario):
        return [{"role": "user", "content": scenario.action},
                {"role": "assistant", "content": scenario.reply}]

    def test_moving_delta_reports_the_keys(self):
        scenario = next(s for s in SCENARIOS if s.id == "damage")
        start = scenario_state(scenario)
        after = apply_state(self.messages(scenario), deepcopy(start), "t", None,
                            inline_delta=scenario.delta, fetch_delta=lambda *_a: {})
        moved = delta_moved(self.messages(scenario), start, after)
        self.assertIsNotNone(moved)
        self.assertIn("hp", moved)

    def test_empty_delta_is_the_baseline_and_reports_nothing(self):
        scenario = next(s for s in SCENARIOS if s.id == "damage")
        start = scenario_state(scenario)
        after = apply_state(self.messages(scenario), deepcopy(start), "t", None,
                            inline_delta={}, fetch_delta=lambda *_a: {})
        self.assertEqual(delta_moved(self.messages(scenario), start, after), [])


class CommandLineTest(unittest.TestCase):
    def journal(self):
        entries = [
            journal_line(action="Бью гоблина.",
                         reply="Гоблин разворачивается и полосует тебя по предплечью, "
                               "ты теряешь три здоровья.",
                         delta={"hp_delta": -3}, effect=["hp"], silent=False),
            journal_line(action="Стою у повозки и жду.",
                         reply="Ты присаживаешься у повозки. Торговец пересчитывает монеты, "
                               "возница поправляет упряжь, и ничего не происходит.",
                         delta={"scene": {"location": "Тракт"}}, effect=[], silent=True),
        ]
        path = write_journal(entries)
        self.addCleanup(os.unlink, path)
        return path

    def run_main(self, *argv):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            main(list(argv))
        return buffer.getvalue()

    def test_report_states_the_silent_share(self):
        text = self.run_main("--provider", "scripted", "--paths", "extract",
                            "--archetypes", "strict", "--from-log", self.journal())
        self.assertIn("тихих, только для диагностики: 1", text)
        self.assertIn("Диагностика", text)

    def test_exclude_silent_restores_the_old_corpus(self):
        text = self.run_main("--provider", "scripted", "--paths", "extract",
                            "--archetypes", "strict", "--from-log", self.journal(),
                            "--exclude-silent")
        self.assertIn("тихих, только для диагностики: 0", text)
        self.assertNotIn("## Диагностика", text)


if __name__ == "__main__":
    unittest.main()
