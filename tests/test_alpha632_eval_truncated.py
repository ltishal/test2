"""Alpha 6.3.2: вторая попытка извлечения и честный отчёт eval.

`truncated` рвётся при любом лимите — это проверка честного отказа, и она остаётся 0/8.
Но она ничего не говорила о том, что делает настоящий ответ: второй запрос идёт с
удвоенным лимитом (app._fetch_state_delta: 3200 -> 6400), и до сих пор ни один архетип
не мерил, что этот лимит действительно спасает ход (README.txt, заметки alpha 5.9.8, так и писал:
«этот ноль — свойство фикстуры»). `truncated-budget` — та же модель, но объект
дописывается, когда бюджет удвоили.

Заодно проверяется, что повторный запрос в стенде той же формы, что шлёт продакшен,
и что записанный в репозиторий отчёт scripted-прогона не устарел.
"""
import json
import unittest
from pathlib import Path

from eval.corpus import SCENARIOS
from eval.providers import SCRIPTED_ARCHETYPES, TRUNCATION_FITS_AT, make_scripted
from eval.run import EXTRACT_LIMITS, measure_extract, measure_inline, run, summarise
from engine.repair import parse_brief

REPORT = Path(__file__).resolve().parent.parent / "eval" / "report-scripted.json"


def scenario(sid="damage"):
    return next(s for s in SCENARIOS if s.id == sid)


class TruncatedBudgetTest(unittest.TestCase):
    def test_the_second_attempt_with_the_doubled_limit_recovers_the_turn(self):
        sc = scenario()
        rec = measure_extract(sc, make_scripted("truncated-budget", sc), "x")
        self.assertTrue(rec["applied_ok"], rec["error"])
        self.assertTrue(rec["protocol_ok"])
        self.assertEqual(rec["attempts"], 2)
        self.assertEqual(rec["finish_reasons"], ["length", "stop"])

    def test_every_turn_recovers_on_the_second_budget(self):
        for sc in SCENARIOS:
            with self.subTest(scenario=sc.id):
                rec = measure_extract(sc, make_scripted("truncated-budget", sc), "x")
                self.assertTrue(rec["applied_ok"], rec["error"])

    def test_the_fixture_cuts_only_below_the_budget_production_doubles_to(self):
        provider = make_scripted("truncated-budget", scenario())
        small = provider.complete([], EXTRACT_LIMITS[0], "extract")
        big = provider.complete([], TRUNCATION_FITS_AT, "extract")
        self.assertEqual(small.finish_reason, "length")
        self.assertEqual(big.finish_reason, "stop")
        self.assertEqual(EXTRACT_LIMITS[-1], TRUNCATION_FITS_AT,
                         "архетип и вторая попытка продакшена — один порог")

    def test_inline_cut_falls_back_and_the_fallback_fits(self):
        sc = scenario()
        rec = measure_inline(sc, make_scripted("truncated-budget", sc), "x")
        self.assertFalse(rec["protocol_ok"], "обрыв блока — протокол не выполнен")
        self.assertTrue(rec["fallback_to_extract"])
        self.assertTrue(rec["fallback_delta_ok"])
        self.assertTrue(rec["applied_ok"], rec["mismatch"])

    def test_hopeless_truncation_still_fails_loudly(self):
        """`truncated` не чинится — он и не должен: это граница возможностей модели."""
        rec = measure_extract(scenario(), make_scripted("truncated", scenario()), "x")
        self.assertFalse(rec["applied_ok"])
        self.assertEqual(rec["attempts"], 2)


class RetryShapeTest(unittest.TestCase):
    def test_second_request_is_shaped_like_productions(self):
        """[system, user] с брифингом в том же ходе, а не [system, user, user]."""
        sc = scenario()
        base = make_scripted("format-fixable", sc)
        seen = []

        class Capture:
            def complete(self, messages, limit, mode):
                seen.append(messages)
                return base.complete(messages, limit, mode)

        rec = measure_extract(sc, Capture(), "x")
        self.assertTrue(rec["applied_ok"])
        self.assertEqual(len(seen), 2)
        self.assertEqual([m["role"] for m in seen[1]], ["system", "user"])
        self.assertEqual(seen[1][1]["content"],
                         seen[0][1]["content"] + "\n" + parse_brief("обрезано по лимиту"))


class ScriptedReportTest(unittest.TestCase):
    def test_checked_in_report_matches_the_current_harness(self):
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        paths = report["paths"]
        self.assertEqual(set(report["archetypes"]), set(SCRIPTED_ARCHETYPES))
        fresh = {}
        rows_total = 0
        for archetype in SCRIPTED_ARCHETYPES:
            rows = run(SCENARIOS, lambda sc, a=archetype: make_scripted(a, sc), archetype, paths)
            fresh[archetype] = summarise(rows, paths)
            rows_total += len(rows)
        self.assertEqual(report["summary"], fresh,
                         "eval/report-scripted.{json,md} устарел: перегенерируйте "
                         "`python -m eval.run --provider scripted --out eval/report-scripted`")
        self.assertEqual(len(report["rows"]), rows_total)

    def test_report_no_longer_calls_a_trailing_comma_a_failure(self):
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        for path in report["paths"]:
            summary = report["summary"]["trailing-comma"][path]
            self.assertEqual(summary["applied_ok"], summary["turns"])

    def test_report_keeps_the_truncated_budget_archetype(self):
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        summary = report["summary"]["truncated-budget"]
        self.assertEqual(summary["extract"]["applied_ok"], summary["extract"]["turns"])
        self.assertEqual(summary["inline"]["recovered"], summary["inline"]["turns"])
        self.assertEqual(report["summary"]["truncated"]["extract"]["applied_ok"], 0)


if __name__ == "__main__":
    unittest.main()
