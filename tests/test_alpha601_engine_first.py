"""Alpha 6.1 — движок делает больше, модель зовут реже.

* engine/memory.py — резюме прошлого собирается детерминированно, без вызова модели;
* app._refresh_summary — режимы SUMMARY_MODE: local по умолчанию, llm (как раньше), off;
* tools/call_report.py — отчёт: сколько вызовов модели стоит ход и на какие стадии они ушли;
* tools/agent/invariants.py --paths — сплошной аудит всего кода, а не только новых строк;
* engine/world.py — литералы ('dead','destroyed') заменены на TERMINAL_LIFE (аудит его и нашёл).
"""
import importlib.util
import logging
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from engine import memory

ROOT = Path(__file__).resolve().parents[1]


def _dialogue(turns):
    out = []
    for i in range(turns):
        out.append({"role": "user", "content": f"Ход {i}: иду по коридору и слушаю."})
        out.append({"role": "assistant", "content": f"Ход {i}: коридор тянется на север. Ты слышишь скрип."})
    return out


class MemoryDigestTest(unittest.TestCase):
    def test_pairs_action_with_reply_first_sentence(self):
        text = memory.digest([
            {"role": "user", "content": "Осматриваю ворота."},
            {"role": "assistant", "content": "Ворота старые, петли ржавые. За ними тишина."},
        ])
        self.assertEqual(text, "Игрок: Осматриваю ворота. → Мастер: Ворота старые, петли ржавые.")

    def test_long_lines_are_cut_with_ellipsis(self):
        text = memory.digest([
            {"role": "user", "content": "слово " * 80},
            {"role": "assistant", "content": "ответ " * 90},
        ])
        self.assertIn("…", text)
        self.assertLessEqual(len(text), 400)

    def test_newest_lines_win_when_limit_is_tight(self):
        msgs = []
        for i in range(10):
            msgs.append({"role": "user", "content": f"Ход {i}: действие номер {i}."})
            msgs.append({"role": "assistant", "content": f"Ход {i}: ответ номер {i}."})
        text = memory.digest(msgs, max_chars=120)
        self.assertIn("Ход 9", text)
        self.assertNotIn("Ход 0", text)

    def test_fold_keeps_previous_and_drops_oldest_when_over_limit(self):
        msgs = _dialogue(2)
        kept = memory.fold("Старое резюме.", msgs, max_chars=600)
        self.assertTrue(kept.startswith("Старое резюме."))
        tight = memory.fold("Старое резюме. " * 30, msgs, max_chars=200)
        self.assertNotIn("Старое резюме. Старое", tight)
        self.assertLessEqual(len(tight), 200)

    def test_whitespace_is_normalized(self):
        text = memory.digest([
            {"role": "user", "content": "  Осматриваю\n\nворота.  "},
            {"role": "assistant", "content": "Ворота старые.\tТишина."},
        ])
        self.assertNotIn("\n", text)
        self.assertIn("Игрок: Осматриваю ворота.", text)


class SummaryModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.stack = patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
            "SAVES_DIR": cls.temp.name, "INLINE_STATE_ENABLED": "1",
            "OPENAI_BASE_URL": "http://invalid.invalid",
        })
        cls.stack.__enter__()
        modules = {}
        if importlib.util.find_spec("flask") is None:
            fake = types.ModuleType("flask")
            class Flask:
                logger = logging.getLogger("rpg-test")
                def __init__(self, *a): pass
                def add_url_rule(self, *a, **kw): pass
                def route(self, *a, **kw): return lambda f: f
                def errorhandler(self, *a, **kw): return lambda f: f
                def before_request(self, f): return f
            fake.Flask = Flask
            for name in ("request", "jsonify", "Response", "render_template",
                         "stream_with_context", "current_app"):
                setattr(fake, name, object())
            modules["flask"] = fake
        if importlib.util.find_spec("openai") is None:
            fake = types.ModuleType("openai")
            fake.OpenAI = lambda **kwargs: object()
            modules["openai"] = fake
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("rpg_test_app_memory", ROOT / "app.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
        cls.m = mod

    @classmethod
    def tearDownClass(cls):
        cls.m._SUMMARY_EXECUTOR.shutdown(wait=True)
        cls.stack.__exit__(None, None, None)
        cls.temp.cleanup()

    def test_default_summary_mode_is_local(self):
        self.assertEqual(self.m.SUMMARY_MODE, "local")

    def test_local_summary_makes_no_model_call(self):
        sid = "local-" + uuid4().hex
        with patch.object(self.m, "_measured_completion",
                          side_effect=AssertionError("модель звать нельзя")):
            self.m._refresh_summary(_dialogue(8), sid, "turn-local")
        saved = self.m._summary_get(sid)
        self.assertEqual(saved["folded"], min(len(_dialogue(8)) - self.m.KEEP_RECENT,
                                              self.m.SUMMARY_MAX_BATCH_MESSAGES))
        self.assertIn("Игрок:", saved["text"])
        self.assertIn("Мастер:", saved["text"])
        self.assertLessEqual(len(saved["text"]), self.m.SUMMARY_MAX_CHARS)

    def test_local_summary_keeps_folding(self):
        sid = "local2-" + uuid4().hex
        with patch.object(self.m, "_measured_completion",
                          side_effect=AssertionError("модель звать нельзя")):
            self.m._refresh_summary(_dialogue(10), sid, "turn-a")
            first = self.m._summary_get(sid)["folded"]
            self.m._refresh_summary(_dialogue(13), sid, "turn-b")
        second = self.m._summary_get(sid)["folded"]
        self.assertGreater(second, first)

    def test_off_mode_just_folds_without_summary(self):
        sid = "off-" + uuid4().hex
        with patch.object(self.m, "SUMMARY_MODE", "off"), \
                patch.object(self.m, "_measured_completion",
                             side_effect=AssertionError("модель звать нельзя")):
            self.m._refresh_summary(_dialogue(8), sid, "turn-off")
        saved = self.m._summary_get(sid)
        self.assertEqual(saved["text"], "")
        self.assertEqual(saved["folded"], min(len(_dialogue(8)) - self.m.KEEP_RECENT,
                                              self.m.SUMMARY_MAX_BATCH_MESSAGES))

    def test_llm_mode_still_asks_model_once(self):
        sid = "llm-" + uuid4().hex
        calls = []

        def fake(turn_id, stage, **options):
            calls.append(stage)
            message = types.SimpleNamespace(content="Краткое резюме.")
            choice = types.SimpleNamespace(message=message, finish_reason="stop")
            return types.SimpleNamespace(choices=[choice])

        with patch.object(self.m, "SUMMARY_MODE", "llm"), \
                patch.object(self.m, "_measured_completion", side_effect=fake):
            self.m._refresh_summary(_dialogue(8), sid, "turn-llm")
        self.assertEqual(calls, ["summary"])
        self.assertEqual(self.m._summary_get(sid)["text"], "Краткое резюме.")


class CallReportTest(unittest.TestCase):
    def _db(self, path, rows):
        from contextlib import closing
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE model_usage (id INTEGER PRIMARY KEY, turn_id TEXT, recorded_at TEXT, "
                "stage TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, "
                "total_tokens INTEGER, latency_ms INTEGER)")
            for turn_id, stage, tokens in rows:
                db.execute(
                    "INSERT INTO model_usage (turn_id, recorded_at, stage, model, total_tokens) "
                    "VALUES (?, '2026-12-16 10:00:00', ?, 'm', ?)", (turn_id, stage, tokens))

    def test_counts_calls_per_turn_and_stage(self):
        from tools import call_report
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token_usage.sqlite3"
            self._db(path, [("t1", "chat", 100), ("t1", "state", 50), ("t2", "chat", 120)])
            summary = call_report.summarise(call_report.load_rows(path))
        self.assertEqual(summary["turns"], 2)
        self.assertEqual(summary["calls"], 3)
        self.assertEqual(summary["calls_per_turn"], 1.5)
        self.assertEqual(summary["stages"]["chat"]["calls"], 2)
        self.assertEqual(summary["stages"]["state"]["calls"], 1)
        self.assertEqual(summary["distribution"], {"1": 1, "2": 1, "3+": 0})
        self.assertEqual(summary["one_call_share"], 0.5)
        self.assertIn("в среднем на ход: 1.5", call_report.render(summary))

    def test_missing_db_gives_nothing(self):
        from tools import call_report
        self.assertEqual(call_report.load_rows("/nonexistent/token_usage.sqlite3"), [])


class FullAuditTest(unittest.TestCase):
    def test_paths_audit_reads_whole_files(self):
        from tools.agent.invariants import audit_diff, scan
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "engine").mkdir()
            (root / "engine" / "bad.py").write_text(
                "def kill(e):\n    e['life_state'] = 'dead'\n", encoding="utf-8")
            findings = scan(audit_diff(root, ["engine"]), root)
        self.assertTrue(any(f.invariant == "INV-1" for f in findings))

    def test_project_code_has_no_open_findings(self):
        from tools.agent.invariants import audit_diff, scan
        findings = scan(audit_diff(ROOT, ["engine", "app.py", "campaign.py"]), ROOT)
        self.assertEqual([f"{f.invariant} {f.file}:{f.line} {f.message}" for f in findings], [])


if __name__ == "__main__":
    unittest.main()
