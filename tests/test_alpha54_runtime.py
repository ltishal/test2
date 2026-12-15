"""Alpha 5.4: turn journal, solo delta validation, latency percentiles, smoke test, log corpus."""
import base64
import importlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from engine.journal import TurnJournal, journal_from_env, meaningful_changes, read_entries
from eval.corpus import scenarios_from_journal
from token_usage import TokenUsage, percentile

ROOT = Path(__file__).resolve().parent.parent


def _app():
    """app.py reads the environment at import time; reuse it if a sibling test loaded it."""
    if "app" in sys.modules:
        return sys.modules["app"]
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid",
                                 "SAVES_DIR": tempfile.mkdtemp(prefix="alpha54-")}):
        return importlib.import_module("app")


class FakeUsage:
    prompt_tokens = 10
    completion_tokens = 5
    total_tokens = 15


class FakeResponse:
    class _Choice:
        class _Message:
            def __init__(self, content):
                self.content = content
        def __init__(self, content, finish="stop"):
            self.message = self._Message(content)
            self.finish_reason = finish
    def __init__(self, content, finish="stop"):
        self.choices = [self._Choice(content, finish)]
        self.usage = FakeUsage()
        self.model = "fake"


class FakeClient:
    """Stands in for app.client: records how many times the model was actually called."""
    def __init__(self, *payloads, finish="stop"):
        self.payloads = list(payloads)
        self.finish = finish
        self.calls = 0
        self.chat = self
        self.completions = self

    def create(self, **options):
        self.calls += 1
        index = min(self.calls - 1, len(self.payloads) - 1)
        return FakeResponse(self.payloads[index], self.finish)


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="journal-")
        self.path = Path(self.dir) / "turns.jsonl"

    def test_records_and_reads_back(self):
        journal = TurnJournal(self.path)
        self.assertTrue(journal.record(turn_id="t1", mode="extract", action="Иду.",
                                       reply="Ты идёшь.", delta={"hp_delta": -3},
                                       changed=["hp"], effect=["hp"], silent=False,
                                       model="m", provider="p"))
        entries = read_entries(self.path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["turn_id"], "t1")
        self.assertEqual(entries[0]["delta"], {"hp_delta": -3})
        self.assertEqual(entries[0]["effect"], ["hp"])
        self.assertFalse(entries[0]["silent"])
        self.assertEqual(journal.written, 1)
        self.assertEqual(journal.errors, 0)

    def test_silent_flag_is_stored_not_recomputed(self):
        """`silent` comes from replaying the turn, not from the noisy `changed` list."""
        journal = TurnJournal(self.path)
        journal.record(turn_id="t", mode="extract", action="a", reply="b",
                       delta={"hp_delta": "-3"}, changed=["hp"], silent=True, effect=[])
        self.assertTrue(read_entries(self.path)[0]["silent"])

    def test_rotation_keeps_the_log_bounded(self):
        journal = TurnJournal(self.path, max_bytes=400)
        for index in range(40):
            journal.record(turn_id=f"t{index}", mode="extract", action="a" * 50,
                           reply="b" * 50, delta={}, changed=[])
        rotated = Path(str(self.path) + ".1")
        self.assertTrue(rotated.exists())
        self.assertLess(self.path.stat().st_size, 400 * 3)

    def test_malformed_lines_are_skipped(self):
        self.path.write_text('{"turn_id": "ok"}\n{битый json\n\n{"turn_id": "ok2"}\n',
                             encoding="utf-8")
        self.assertEqual([e["turn_id"] for e in read_entries(self.path)], ["ok", "ok2"])

    def test_unwritable_path_does_not_raise(self):
        """A full disk must cost a log line, never a player's turn."""
        journal = TurnJournal("/proc/definitely/not/writable/turns.jsonl")
        self.assertFalse(journal.record(turn_id="t", mode="extract", action="a",
                                        reply="b", delta={}, changed=[]))
        self.assertEqual(journal.errors, 1)

    def test_odd_values_are_stringified_rather_than_dropped(self):
        """Losing a turn is worse than logging a repr: default=str keeps the record."""
        journal = TurnJournal(self.path)
        self.assertTrue(journal.record(turn_id="t", mode="extract", action="a", reply="b",
                                       delta={"bad": object()}, changed=[]))
        self.assertIn("bad", read_entries(self.path)[0]["delta"])

    def test_truly_unserialisable_delta_does_not_raise(self):
        circular = {}
        circular["self"] = circular
        journal = TurnJournal(self.path)
        self.assertFalse(journal.record(turn_id="t", mode="extract", action="a", reply="b",
                                        delta=circular, changed=[]))
        self.assertEqual(journal.errors, 1)

    def test_env_can_disable_or_redirect(self):
        self.assertIsNone(journal_from_env(self.dir, {"TURN_JOURNAL": "off"}))
        self.assertIsNone(journal_from_env(self.dir, {"TURN_JOURNAL": "0"}))
        default = journal_from_env(self.dir, {})
        self.assertEqual(default.path, Path(self.dir) / "turns.jsonl")
        custom = journal_from_env(self.dir, {"TURN_JOURNAL": str(self.path)})
        self.assertEqual(custom.path, self.path)

    def test_long_fields_are_clipped(self):
        journal = TurnJournal(self.path)
        journal.record(turn_id="t", mode="extract", action="a" * 9000, reply="b",
                       delta={}, changed=[])
        self.assertLess(len(read_entries(self.path)[0]["action"]), 4100)

    def test_read_limit_returns_newest(self):
        journal = TurnJournal(self.path)
        for index in range(5):
            journal.record(turn_id=f"t{index}", mode="extract", action="a",
                           reply="b", delta={}, changed=[])
        self.assertEqual([e["turn_id"] for e in read_entries(self.path, limit=2)], ["t3", "t4"])


class MeaningfulChangesTest(unittest.TestCase):
    def test_bookkeeping_keys_are_ignored(self):
        before = {"hp": 12, "last_state_event_id": "a"}
        after = {"hp": 12, "last_state_event_id": "b"}
        self.assertEqual(meaningful_changes(before, after), [])

    def test_real_changes_are_reported(self):
        before = {"hp": 12, "notes": []}
        after = {"hp": 9, "notes": [1]}
        self.assertEqual(meaningful_changes(before, after), ["hp", "notes"])


class SoloDeltaValidationTest(unittest.TestCase):
    """The bug this alpha fixes: solo parsed a delta and applied nothing, silently."""

    def setUp(self):
        self.app = _app()
        self.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    def fetch(self, client):
        from engine.state import StateUnavailable
        with patch.object(self.app, "client", client):
            return self.app._fetch_state_delta("t", deepcopy(self.messages), False)

    def test_valid_delta_is_returned(self):
        got = self.fetch(FakeClient('{"hp_delta": -3, "hp_event": "удар"}'))
        self.assertEqual(got["hp_delta"], -3)

    def test_wrong_type_is_rejected_after_two_attempts(self):
        from engine.state import StateUnavailable
        client = FakeClient('{"hp_delta": "-3", "hp_event": "удар"}')
        with self.assertRaises(StateUnavailable):
            self.fetch(client)
        self.assertEqual(client.calls, 2, "должен был быть ретрай на 6400 токенов")

    def test_unknown_key_is_tolerated_here(self):
        """apply_state ignores unknown keys per field and always has; do not turn that into
        a failed turn. Co-op is the strict path, via validate_delta."""
        got = self.fetch(FakeClient('{"bogus_key": 1}'))
        self.assertEqual(got, {"bogus_key": 1})

    def test_unknown_stat_key_is_tolerated(self):
        self.assertEqual(self.fetch(FakeClient('{"mana": 999}')), {"mana": 999})

    def test_wrong_type_on_any_known_key_is_rejected(self):
        from engine.state import StateUnavailable
        for payload in ('{"hp": "9"}', '{"scene": "Мост"}', '{"notes": {}}',
                        '{"world_minute": 1.5}', '{"restrained": "yes"}'):
            with self.subTest(payload=payload):
                with self.assertRaises(StateUnavailable):
                    self.fetch(FakeClient(payload))

    def test_retry_rescues_a_bad_first_answer(self):
        client = FakeClient('{"hp_delta": "-3"}', '{"hp_delta": -3}')
        self.assertEqual(self.fetch(client)["hp_delta"], -3)
        self.assertEqual(client.calls, 2)

    def test_truncated_answer_is_retried(self):
        from engine.state import StateUnavailable
        client = FakeClient('{"hp_delta": -3}', finish="length")
        with self.assertRaises(StateUnavailable):
            self.fetch(client)
        self.assertEqual(client.calls, 2)


class LatencyTest(unittest.TestCase):
    def test_percentile_nearest_rank(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 50), 3)
        self.assertEqual(percentile(list(range(1, 101)), 95), 95)
        self.assertEqual(percentile([5], 95), 5)
        self.assertIsNone(percentile([], 50))

    def test_percentile_bounds(self):
        values = [10, 20, 30]
        self.assertEqual(percentile(values, 0), 10)
        self.assertEqual(percentile(values, 100), 30)

    def test_summary_groups_by_stage(self):
        path = Path(tempfile.mkdtemp(prefix="usage-")) / "usage.sqlite3"
        usage = TokenUsage(path)
        for stage, ms in (("chat", 100), ("chat", 200), ("chat", 900), ("state", 50)):
            usage.record("t", stage, "m", FakeUsage(), latency_ms=ms)
        rows = usage.latency_summary()
        chat = next(r for r in rows if r["stage"] == "chat")
        self.assertEqual(chat["calls"], 3)
        self.assertEqual(chat["p50"], 200)
        self.assertEqual(chat["p95"], 900)

    def test_old_database_gains_the_latency_column(self):
        import sqlite3
        path = Path(tempfile.mkdtemp(prefix="usage-")) / "old.sqlite3"
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE model_usage (
            id INTEGER PRIMARY KEY, turn_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
            stage TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER,
            output_tokens INTEGER, total_tokens INTEGER)""")
        db.commit()
        db.close()
        usage = TokenUsage(path)
        with usage._connect() as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(model_usage)")}
        self.assertIn("latency_ms", columns)


class JournalCorpusTest(unittest.TestCase):
    def write(self, entries):
        """Fixture lines get the current schema, because without it they are unreadable.

        Since 5.9.8 `scenarios_from_journal` drops lines written before the delta was recorded
        faithfully. A fixture that omits the marker would test an empty corpus and pass.
        """
        from engine.journal import JOURNAL_SCHEMA
        path = Path(tempfile.mkdtemp(prefix="corpus-")) / "turns.jsonl"
        path.write_text("".join(json.dumps({"schema": JOURNAL_SCHEMA, **e}, ensure_ascii=False)
                                + "\n" for e in entries), encoding="utf-8")
        return path

    def test_real_turns_become_scenarios(self):
        path = self.write([
            {"action": "Атакую гоблина.", "reply": "Клинок рассекает воздух и задевает плечо.",
             "delta": {"hp_delta": -3, "hp_event": "удар"}, "effect": ["hp"], "model": "m",
             "mode": "extract"},
        ])
        scenarios = scenarios_from_journal(path)
        self.assertEqual(len(scenarios), 1)
        self.assertEqual(scenarios[0].expect_changed, ("hp",))
        self.assertEqual(scenarios[0].expect, {})

    def test_turns_without_effect_are_skipped(self):
        """A turn that moved nothing teaches the eval nothing."""
        path = self.write([
            {"action": "Стою.", "reply": "Ветер шуршит камышом и больше ничего.",
             "delta": {}, "effect": [], "model": "m", "mode": "extract"},
        ])
        self.assertEqual(scenarios_from_journal(path), [])

    def test_short_replies_and_missing_text_are_skipped(self):
        path = self.write([
            {"action": "Иду.", "reply": "Да.", "delta": {"hp_delta": -1}, "effect": ["hp"]},
            {"action": "", "reply": "Длинный ответ мастера тут.", "delta": {},
             "effect": ["hp"]},
        ])
        self.assertEqual(scenarios_from_journal(path), [])


class _FakeEndpoint(BaseHTTPRequestHandler):
    status = 200
    reply = ('Ты приседаешь у повозки.\n[[STATE_DELTA]]\n'
             '{"hp_delta": -3, "hp_event": "Клинок задевает плечо"}\n[[/STATE_DELTA]]')

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.status != 200:
            self.send_response(self.status)
            self.end_headers()
            return
        body = json.dumps({
            "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": self.reply}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class SmokeTest(unittest.TestCase):
    """The smoke script is the only thing here that talks HTTP; prove it works."""

    def serve(self, handler_class):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        server = ThreadingHTTPServer(("127.0.0.1", port), handler_class)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return port

    def run_smoke(self, port):
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENAI_")}
        env.pop("YANDEX_API_KEY", None)
        return subprocess.run(
            [sys.executable, "smoke.py", "--base-url", f"http://127.0.0.1:{port}/v1",
             "--api-key", "fake", "--model", "fake-model"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
        )

    def test_smoke_passes_against_a_working_endpoint(self):
        port = self.serve(_FakeEndpoint)
        result = self.run_smoke(port)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("оба вызова прошли", result.stdout)
        self.assertIn("hp: 12 -> 9", result.stdout.replace("  ", " "))

    def test_smoke_exits_non_zero_when_the_endpoint_fails(self):
        failing = type("Failing", (_FakeEndpoint,), {"status": 500})
        port = self.serve(failing)
        result = self.run_smoke(port)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ОШИБКА", result.stdout)


if __name__ == "__main__":
    unittest.main()


class JournalAdminTest(unittest.TestCase):
    """The journal had no way off the server; this is the way out."""

    def setUp(self):
        from flask import Flask
        from journal_admin import journal_view
        self.dir = Path(tempfile.mkdtemp(prefix="jadmin-"))
        self.path = self.dir / "turns.jsonl"
        self.app = Flask(__name__)
        self.app.add_url_rule("/admin/journal", view_func=journal_view(TurnJournal(self.path)))
        self.client = self.app.test_client()
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}

    def write(self, entries):
        self.path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries),
                             encoding="utf-8")

    def test_no_password_configured_returns_404(self):
        """An unset password must hide the route, not offer a login prompt."""
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": ""}):
            self.assertEqual(self.client.get("/admin/journal").status_code, 404)

    def test_wrong_password_returns_401(self):
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = self.client.get("/admin/journal",
                                       headers={"Authorization": "Basic " +
                                                base64.b64encode(b"admin:wrong").decode()})
        self.assertEqual(response.status_code, 401)
        self.assertIn("WWW-Authenticate", response.headers)

    def test_downloads_ndjson(self):
        self.write([{"ts": "2026-12-13T10:00:00Z", "turn_id": "t1", "action": "Иду",
                     "model": "m", "mode": "extract", "effect": ["hp"], "silent": False}])
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = self.client.get("/admin/journal", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertIn("ndjson", response.headers["Content-Type"])
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn(b'"turn_id": "t1"', response.data)

    def test_summary_counts_without_downloading(self):
        self.write([
            {"ts": "2026-12-13T10:00:00Z", "turn_id": "t1", "model": "m", "mode": "extract",
             "effect": ["hp"], "silent": False},
            {"ts": "2026-12-13T10:01:00Z", "turn_id": "t2", "model": "m", "mode": "extract",
             "effect": [], "silent": True},
        ])
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = self.client.get("/admin/journal?summary=1", headers=self.auth)
        payload = json.loads(response.get_data(as_text=True))
        self.assertEqual(payload["turns"], 2)
        self.assertEqual(payload["silent"], 1)
        self.assertEqual(payload["with_effect"], 1)
        self.assertEqual(payload["models"], {"m": 2})

    def test_empty_journal_explains_itself(self):
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = self.client.get("/admin/journal", headers=self.auth)
        self.assertEqual(response.status_code, 404)
        self.assertIn("5.4", response.get_data(as_text=True))

    def test_rotated_part_is_reachable(self):
        rotated = Path(str(self.path) + ".1")
        rotated.write_text(json.dumps({"turn_id": "old", "model": "m"}, ensure_ascii=False) + "\n",
                           encoding="utf-8")
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = self.client.get("/admin/journal?part=1", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'"old"', response.data)

    def test_disabled_journal_returns_404_with_reason(self):
        from flask import Flask
        from journal_admin import journal_view
        app = Flask(__name__)
        app.add_url_rule("/admin/journal", view_func=journal_view(None))
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = app.test_client().get("/admin/journal", headers=self.auth)
        self.assertEqual(response.status_code, 404)
        self.assertIn("выключен", response.get_data(as_text=True))

    def test_broken_lines_do_not_break_the_summary(self):
        self.path.write_text('{"turn_id": "ok"}\n{битый\n', encoding="utf-8")
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "pw"}):
            response = self.client.get("/admin/journal?summary=1", headers=self.auth)
        self.assertEqual(json.loads(response.get_data(as_text=True))["turns"], 1)


class DefenceWordingTest(unittest.TestCase):
    """A real turn said "против Защиты 13"; the engine dropped the attack check silently."""

    def test_inflected_defence_is_read_as_a_target_number(self):
        import campaign
        for text in ("Защита 13", "Защиты 13", "Защиту 13", "против Защиты 13", "DC 13"):
            with self.subTest(text=text):
                found = list(campaign.DIFFICULTY.finditer(text))
                self.assertTrue(found, text)
                self.assertEqual(found[0].group(1), "13")

    def test_real_attack_turn_now_gets_its_check(self):
        import campaign
        reply = ("Пук пук выхватывает длинный меч и рубит ближайшего гоблина. Тот пытается "
                 "отвести клинок луком.\n\nАтака длинным мечом по ближайшему гоблину засады: "
                 "+5 против Защиты 13. Команда: `/roll 1d20+5`\n\n")
        proposed = {"kind": "attack", "title": "Атака длинным мечом", "target": "гоблин"}
        got = campaign.pending_check(reply, proposed, {"location": "Дорога"})
        self.assertIsNotNone(got, "атака должна регистрироваться")
        self.assertEqual(got["dc"], 13)
        self.assertEqual(got["expr"], "1d20+5")

    def test_text_without_any_number_still_yields_nothing(self):
        import campaign
        reply = "Ты бьёшь мечом. Команда: `/roll 1d20+5`"
        self.assertIsNone(campaign.pending_check(reply, {"kind": "attack"}, {"location": "Дорога"}))
