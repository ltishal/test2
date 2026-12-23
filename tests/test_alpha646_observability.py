"""Alpha 6.4.6: покрытие — журнал токенов и служебные маршруты без модели.

Замер coverage показал самые слабые места: token_usage.py (56%) и app.py (61%).
Здесь то, что проверяется без сети и без ключей: запись и чтение журнала
расхода токенов, панель /admin/tokens (пароль, 401, 404, 503), каталоги
режимов смерти и исходов, бросок без проверки, партии (создать/список/
удалить/заметка/режим смерти) и сохранения (запись, список, переименование,
удаление, загрузка).
"""
import base64
import importlib
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from token_usage import TokenUsage, state_turn_id

ROOT = Path(__file__).resolve().parent.parent


def _app():
    if "app" in sys.modules:
        return sys.modules["app"]
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid",
                                 "SAVES_DIR": tempfile.mkdtemp(prefix="alpha646-")}):
        return importlib.import_module("app")


ADMITTED = {"admitted": True, "online": 1, "limit": 10, "playing": 1}


class FakeUsage:
    prompt_tokens = 10
    completion_tokens = 5
    total_tokens = 15


def _usage_path(tmp):
    return Path(tmp) / "usage.sqlite3"


class TokenJournalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = _usage_path(folder.name)

    def test_turn_id_accepts_a_uuid_and_mints_a_fresh_one_otherwise(self):
        given = uuid4()
        self.assertEqual(state_turn_id(str(given)), given.hex)
        self.assertEqual(len(state_turn_id("")), 32)
        self.assertEqual(len(state_turn_id("не-uuid")), 32)
        self.assertNotEqual(state_turn_id(""), state_turn_id(""))

    def test_record_without_numeric_usage_stores_nulls(self):
        usage = TokenUsage(self.path)
        usage.record("t1", "chat", "m", object(), latency_ms=120)
        turns, more = usage.recent_turns(1)
        self.assertFalse(more)
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["missing"], 1)
        self.assertEqual(turns[0]["total"], 0)
        self.assertEqual(turns[0]["calls"][0]["latency_ms"], 120)

    def test_record_logs_and_does_not_raise_on_a_broken_database(self):
        from flask import Flask
        flask_app = Flask(__name__)
        broken = TokenUsage(Path(tempfile.mkdtemp()) / "no-such-dir" / "usage.sqlite3")
        with flask_app.app_context():
            broken.record("t1", "chat", "m", FakeUsage(), latency_ms=10)   # не должно упасть

    def test_latency_summary_is_empty_without_rows(self):
        usage = TokenUsage(self.path)
        usage.record("t1", "chat", "m", FakeUsage())                       # без latency_ms
        self.assertEqual(usage.latency_summary(), [])

    def test_recent_turns_sums_tokens_and_groups_by_turn(self):
        usage = TokenUsage(self.path)
        usage.record("t1", "chat", "m", FakeUsage(), latency_ms=100)
        usage.record("t1", "state", "m", FakeUsage(), latency_ms=50)
        usage.record("t2", "chat", "m", FakeUsage(), latency_ms=10)
        turns, more = usage.recent_turns(1)
        self.assertFalse(more)
        # Свежие ходы сверху: t2 записан последним, у него один вызов; у t1 — два.
        self.assertEqual([t["total"] for t in turns], [15, 30])
        self.assertEqual([len(t["calls"]) for t in turns], [1, 2])

    def test_recent_turns_pages_fifty_at_a_time(self):
        usage = TokenUsage(self.path)
        usage._connect().close()
        db = sqlite3.connect(self.path)
        db.executemany(
            "INSERT INTO model_usage (turn_id, recorded_at, stage, model, input_tokens,"
            " output_tokens, total_tokens, latency_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(f"turn-{i:03d}", "2026-12-20 00:00:00", "chat", "m", 1, 1, 2, 5) for i in range(55)],
        )
        db.commit()
        db.close()
        first, more_first = usage.recent_turns(1)
        second, more_second = usage.recent_turns(2)
        self.assertEqual((len(first), more_first), (50, True))
        self.assertEqual((len(second), more_second), (5, False))
        self.assertEqual(first[0]["calls"][0]["turn_id"], "turn-054")


class TokenDashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from flask import Flask
        cls.flask_app = Flask(__name__, template_folder=str(ROOT / "templates"))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.usage = TokenUsage(_usage_path(folder.name))

    def _call(self, password=None, *, usage=None, path="/admin/tokens"):
        headers = {}
        if password is not None:
            token = base64.b64encode(f"admin:{password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        with self.flask_app.test_request_context(path, headers=headers):
            return (usage or self.usage).dashboard()

    def test_dashboard_is_hidden_without_a_password(self):
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": ""}):
            response = self._call()
        self.assertEqual(response.status_code, 404)

    def test_wrong_password_gets_401_with_a_challenge(self):
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "секрет"}):
            anonymous = self._call()
            wrong = self._call("не-тот")
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(wrong.status_code, 401)
        self.assertIn("Basic realm=", wrong.headers.get("WWW-Authenticate", ""))

    def test_right_password_renders_the_page(self):
        self.usage.record("t1", "chat", "m", FakeUsage(), latency_ms=120)
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "секрет"}):
            response = self._call("секрет")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        self.assertIn("noindex", response.headers.get("X-Robots-Tag", ""))
        self.assertIn("Расход токенов", response.get_data(as_text=True))

    def test_broken_database_is_503(self):
        broken = TokenUsage(Path(tempfile.mkdtemp()) / "no-such-dir" / "usage.sqlite3")
        with patch.dict(os.environ, {"TOKEN_ADMIN_PASSWORD": "секрет"}):
            response = self._call("секрет", usage=broken)
        self.assertEqual(response.status_code, 503)


class ServiceRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = _app()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def test_death_catalogues(self):
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            modes = http.get("/api/death-modes")
            choices = http.get("/api/death-choices")
        self.assertEqual(modes.status_code, 200)
        self.assertEqual(modes.get_json()["current"], "standard")
        self.assertEqual(len(modes.get_json()["modes"]), 3)
        self.assertEqual(choices.status_code, 200)
        self.assertTrue(choices.get_json()["choices"])

    def test_roll_without_a_check_and_bad_body(self):
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            ok = http.post("/api/roll", json={"expr": "1d20"})
            bad = http.post("/api/roll", json="не-объект")
            broken = http.post("/api/roll", json={"expr": "не-формула"})
        self.assertEqual(ok.status_code, 200)
        body = ok.get_json()
        self.assertEqual(len(body["rolls"]), 1)
        self.assertTrue(1 <= body["rolls"][0] <= 20)
        self.assertIn("receipt", body)
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(broken.status_code, 400)

    def test_party_create_list_get_delete(self):
        party_id = uuid4().hex
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            created = http.post("/api/parties", json={
                "id": party_id,
                "snapshot": {"state": {"name": "Сая", "notes": [{"id": "n1", "type": "note",
                                                                 "title": "Заметка", "text": "текст"}]},
                             "messages": []}})
            self.assertEqual(created.status_code, 200)
            listed = http.get("/api/parties")
            self.assertEqual(listed.status_code, 200)
            self.assertIn(party_id, [p["id"] for p in listed.get_json()])
            fetched = http.get("/api/parties/" + party_id)
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(fetched.get_json()["id"], party_id)
            # Заметка: прочитать, затем удалить — ревизия растёт с каждым шагом.
            revision = fetched.get_json()["revision"]
            note = http.post("/api/parties/" + party_id + "/notes",
                             json={"id": "n1", "action": "read", "revision": revision})
            self.assertEqual(note.status_code, 200)
            self.assertEqual(note.get_json()["state"]["notes"][0]["unread"], False)
            bad_note = http.post("/api/parties/" + party_id + "/notes",
                                 json={"id": "n1", "action": "стереть", "revision": revision})
            self.assertEqual(bad_note.status_code, 400)
            removed = http.post("/api/parties/" + party_id + "/notes",
                                json={"id": "n1", "action": "delete",
                                      "revision": note.get_json()["revision"]})
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(removed.get_json()["state"]["notes"], [])
            # Режим смерти: строка обязательна, значение нормализуется.
            mode = http.post("/api/parties/" + party_id + "/death-mode",
                             json={"mode": "soft", "revision": removed.get_json()["revision"]})
            self.assertEqual(mode.status_code, 200)
            self.assertEqual(mode.get_json()["state"]["death_mode"], "soft")
            missing = http.post("/api/parties/" + party_id + "/death-mode", json={"revision": 0})
            self.assertEqual(missing.status_code, 400)
            # Исход без выбора — 400, неизвестный — 400.
            no_choice = http.post("/api/parties/" + party_id + "/death-choice", json={"revision": 0})
            self.assertEqual(no_choice.status_code, 400)
            deleted = http.delete("/api/parties/" + party_id)
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(http.get("/api/parties/" + party_id).status_code, 404)

    def test_party_create_rejects_broken_snapshots(self):
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            not_object = http.post("/api/parties", json=[1, 2])
            no_snapshot = http.post("/api/parties", json={"id": uuid4().hex})
            bad_history = http.post("/api/parties", json={
                "id": uuid4().hex,
                "snapshot": {"state": {}, "messages": [{"role": "не-роль", "content": "x"}]}})
        self.assertEqual(not_object.status_code, 400)
        self.assertEqual(no_snapshot.status_code, 400)
        self.assertEqual(bad_history.status_code, 400)

    def test_party_discard_without_a_draft_is_harmless(self):
        party_id = uuid4().hex
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            created = http.post("/api/parties", json={
                "id": party_id, "snapshot": {"state": {"name": "Сая"}, "messages": []}})
            revision = created.get_json()["revision"]
            discard = http.post("/api/parties/" + party_id + "/discard",
                                json={"revision": revision, "request_id": uuid4().hex})
            self.assertEqual(discard.status_code, 200)
            stale = http.post("/api/parties/" + party_id + "/discard",
                              json={"revision": revision - 1, "request_id": uuid4().hex})
            self.assertEqual(stale.status_code, 400)

    def test_save_roundtrip(self):
        client = "k" * 32
        with patch.object(self.m, "SAVES_DIR", self.tmp), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            headers = {"X-Client-Id": client}
            saved = http.post("/api/save", headers=headers, json={
                "name": "слот 1", "state": {"name": "Сая"}, "messages": []})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.get_json()["name"], "слот 1")
            listed = http.get("/api/saves", headers=headers)
            self.assertEqual(listed.status_code, 200)
            self.assertIn("слот 1", [item["name"] for item in listed.get_json()])
            loaded = http.get("/api/load/слот 1", headers=headers)
            self.assertEqual(loaded.status_code, 200)
            self.assertEqual(loaded.get_json()["state"]["name"], "Сая")
            renamed = http.post("/api/save/rename", headers=headers,
                                json={"name": "слот 1", "new_name": "слот 2"})
            self.assertEqual(renamed.status_code, 200)
            self.assertEqual(renamed.get_json()["name"], "слот 2")
            same = http.post("/api/save/rename", headers=headers,
                             json={"name": "слот 2", "new_name": "слот 2"})
            self.assertEqual(same.status_code, 200)
            nameless = http.post("/api/save/rename", headers=headers, json={"name": "слот 2"})
            self.assertEqual(nameless.status_code, 400)
            missing = http.post("/api/save/rename", headers=headers,
                                json={"name": "нет такого", "new_name": "слот 3"})
            self.assertEqual(missing.status_code, 404)
            deleted = http.post("/api/save/delete", headers=headers, json={"name": "слот 2"})
            self.assertEqual(deleted.status_code, 200)
            self.assertIn(f"{client}~слот 2.json", deleted.get_json()["removed"])
            gone = http.post("/api/save/delete", headers=headers, json={"name": "слот 2"})
            self.assertEqual(gone.status_code, 404)
            no_name = http.post("/api/save/delete", headers=headers, json={})
            self.assertEqual(no_name.status_code, 400)
            absent = http.get("/api/load/нет такого", headers=headers)
            self.assertEqual(absent.status_code, 404)

    def test_corrupted_save_is_500(self):
        client = "l" * 32
        (self.tmp / f"{client}~битый.json").write_text("{не json", encoding="utf-8")
        with patch.object(self.m, "SAVES_DIR", self.tmp), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            response = http.get("/api/load/битый", headers={"X-Client-Id": client})
        self.assertEqual(response.status_code, 500)


class CiGuardsTest(unittest.TestCase):
    """То, что 6.4.6 добавил в CI, действительно лежит в файлах, а не только в отчёте."""

    def test_coverage_threshold_is_eighty(self):
        text = (ROOT / ".coveragerc").read_text(encoding="utf-8")
        self.assertIn("branch = True", text)
        self.assertRegex(text, r"fail_under\s*=\s*80")

    def test_workflow_runs_linter_and_eval(self):
        text = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("ruff check .", text)
        self.assertIn("eval.run --provider scripted", text)
        self.assertIn("coverage report", text)

    def test_ruff_config_selects_only_errors(self):
        text = (ROOT / "ruff.toml").read_text(encoding="utf-8")
        self.assertIn('select = ["F", "E9"]', text)

    @unittest.skipIf(shutil.which("ruff") is None, "ruff не установлен")
    def test_ruff_is_clean(self):
        result = subprocess.run(["ruff", "check", "."], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
