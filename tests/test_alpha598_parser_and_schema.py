"""One parser, a schema marker, a witness for `inert`, and a fallback that is run, not guessed.

Four fixes, and three of them exist because the previous round produced a number that could not
be trusted: two parsers that disagreed about the same input, a corpus that would have been built
from deltas the model never sent, and a recovery rate measured on a prompt production does not
send.
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from inspect import getsource

from engine.journal import (JOURNAL_SCHEMA, TurnJournal, read_entries, schema_trusted,
                            usable_entries)
from engine.turn_protocol import DeltaStream, payload_json
from engine.state import apply_state

from eval.corpus import SCENARIOS, scenario_state, scenarios_from_journal
from eval.providers import make_scripted
from eval.run import model_calls, measure_extract, measure_inline, parse_json_payload


def by_id(name):
    return next(s for s in SCENARIOS if s.id == name)


class OneParserTest(unittest.TestCase):
    """Point 1. Three copies disagreed; there is now one."""

    def test_a_trailing_comma_is_read(self):
        self.assertEqual(payload_json('{"hp_delta": -3,}')[0], {"hp_delta": -3})
        self.assertTrue(payload_json('{"hp_delta": -3,}')[1], "правка видна вызывающему")

    def test_nested_and_repeated_commas_collapse(self):
        self.assertEqual(payload_json('{"a": 1, "b": [1,2,],}')[0], {"a": 1, "b": [1, 2]})
        self.assertEqual(payload_json('{"a": 1,,}')[0], {"a": 1})

    def test_a_comma_inside_a_string_is_not_touched(self):
        """The reason this is a scanner and not a regex."""
        value = payload_json('{"detail": "он сказал, }", "hp": 1,}')[0]
        self.assertEqual(value["detail"], "он сказал, }")

    def test_what_is_actually_unreadable_still_fails(self):
        for text in ('{"hp": 1', "{'hp': 1}", '{"hp": 1}}}}}', "просто текст"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    payload_json(text)

    def test_production_and_the_harness_share_the_implementation(self):
        """The test that would have caught the drift.

        `app.clean_json` used to be its own regex-and-slice, and so did the harness's copy. The
        two accepted different inputs, which is the quietest way for a measurement to be wrong:
        it measures tolerance production does not have.
        """
        import app
        self.assertNotIn("re.sub", getsource(app.clean_json), "копия парсера вернулась")
        for text in ('{"hp": 1,}', '```json\n{"hp": 1}\n```', 'Вот: {"hp": 1}', '{"a": [1,],}'):
            with self.subTest(text=text[:24]):
                self.assertEqual(app.clean_json(text), parse_json_payload(text))
                self.assertEqual(parse_json_payload(text), payload_json(text)[0])

    def test_the_stream_records_that_it_cleaned(self):
        stream = DeltaStream()
        stream.feed('Герой ждёт.\n[[STATE_DELTA]]\n{"hp": 7,}\n[[/STATE_DELTA]]')
        self.assertEqual(stream.finish(), {"hp": 7})
        self.assertTrue(stream.cleaned)


class SchemaMarkerTest(unittest.TestCase):
    """Point 2. A corpus built on deltas the model never sent would be a lie with a plot."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "turns.jsonl")

    def write(self, entries):
        with open(self.path, "w", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def test_the_journal_stamps_its_own_lines(self):
        TurnJournal(self.path).record(turn_id="t", mode="extract", action="a", reply="r",
                                      delta={"hp_delta": -3}, changed=["hp"])
        self.assertEqual(read_entries(self.path)[0]["schema"], JOURNAL_SCHEMA)

    def test_a_line_without_the_marker_is_not_trusted(self):
        self.assertFalse(schema_trusted({"delta": {"hp_delta": -3}}))
        self.assertFalse(schema_trusted({"schema": JOURNAL_SCHEMA - 1}))
        self.assertTrue(schema_trusted({"schema": JOURNAL_SCHEMA}))
        self.assertFalse(schema_trusted("не запись"))

    def test_stale_lines_are_dropped_and_counted(self):
        self.write([
            {"delta": {"hp_delta": -3}, "effect": ["hp"], "action": "старая запись",
             "reply": "так писала версия до 5.9.7, где дельта не была той, что прислала модель"},
            {"schema": JOURNAL_SCHEMA, "delta": {"hp_delta": -3}, "effect": ["hp"],
             "action": "новая запись", "reply": "здесь дельта записана как пришла"},
        ])
        entries, skipped = usable_entries(self.path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(skipped, 1)
        self.assertEqual(entries[0]["action"], "новая запись")

    def test_the_corpus_ignores_stale_lines(self):
        self.write([{"delta": {"hp_delta": -3}, "effect": ["hp"],
                     "action": "Атакую гоблина.", "reply": "Клинок рассекает воздух и задевает плечо."}])
        self.assertEqual(scenarios_from_journal(self.path), [],
                         "старая запись не должна становиться сценарием")

    def test_a_fixture_without_the_marker_measures_nothing(self):
        """Why every fixture helper had to change: silence would look like a clean corpus."""
        self.write([])
        self.assertEqual(len(read_entries(self.path)), 0)


class InertWitnessTest(unittest.TestCase):
    """Point 3. Without a witness, `inert: 0` cannot be told from `inert: broken`."""

    def test_the_witness_turn_applies_and_reports_one_inert_field(self):
        for path, measure in (("extract", measure_extract), ("inline", measure_inline)):
            with self.subTest(path=path):
                rec = measure(by_id("damage"), make_scripted("inert-facts", by_id("damage")), "x")
                self.assertTrue(rec["applied_ok"], rec.get("error"))
                self.assertEqual(rec["inert"], ["facts"])

    def test_a_clean_turn_reports_nothing_inert(self):
        """The witness has to be distinguishable from the strict case, or it proves nothing."""
        rec = measure_extract(by_id("damage"), make_scripted("strict", by_id("damage")), "x")
        self.assertEqual(rec["inert"], [])


class FallbackIsExecutedTest(unittest.TestCase):
    """Point 4. The fallback used to be estimated on a prompt production never sends."""

    def test_a_missing_block_is_recovered_on_the_first_attempt(self):
        scenario = by_id("damage")
        rec = measure_inline(scenario, make_scripted("no-inline", scenario), "x")
        self.assertFalse(rec["protocol_ok"], "блока не было")
        self.assertTrue(rec["fallback_delta_ok"])
        self.assertTrue(rec["applied_ok"], "состояние всё равно сошлось")
        self.assertEqual(model_calls(rec), 2, "нарратив плюс одно извлечение")

    def test_a_model_that_ignores_the_correction_costs_two_and_recovers_nothing(self):
        scenario = by_id("damage")
        rec = measure_inline(scenario, make_scripted("truncated", scenario), "x")
        self.assertFalse(rec["fallback_delta_ok"])
        self.assertFalse(rec["applied_ok"])
        self.assertEqual(model_calls(rec), 3)

    def test_the_recovered_state_is_the_one_the_player_gets(self):
        """Not a proxy: apply_state really runs with inline_delta=None, as the route does."""
        scenario = by_id("damage")
        rec = measure_inline(scenario, make_scripted("format-fixable", scenario), "x")
        self.assertTrue(rec["applied_ok"], rec.get("error"))
        self.assertEqual(rec["mismatch"], {})
        self.assertIsInstance(rec.get("recovered_delta"), dict)
        self.assertEqual(rec["recovered_delta"].get("hp_delta"), -3)


class StaleJournalMessageTest(unittest.TestCase):
    """The count is only useful if a person sees it."""

    def test_the_report_says_how_many_lines_were_dropped(self):
        from eval.run import main
        handle = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8")
        with handle:
            handle.write(json.dumps({"delta": {"hp_delta": -3}, "effect": ["hp"],
                                     "action": "Атакую гоблина.",
                                     "reply": "Клинок рассекает воздух и задевает плечо."},
                                    ensure_ascii=False) + "\n")
        self.addCleanup(os.unlink, handle.name)
        err = io.StringIO()
        # arg_error speaks on stderr: the message is printed there before SystemExit.
        with redirect_stderr(err), self.assertRaises(SystemExit):
            main(["--from-log", handle.name, "--provider", "scripted"])
        self.assertIn("Отброшено записей без метки текущей схемы: 1", err.getvalue())


if __name__ == "__main__":
    unittest.main()
