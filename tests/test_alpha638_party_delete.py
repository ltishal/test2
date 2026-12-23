"""Alpha 6.3.8: удаление партии — кнопкой 🗑 в окне «Сохранения» и командой DELETE /api/parties/<id>.

Лимит MAX_PARTIES_PER_OWNER не давал выхода: сообщение «Удалите ненужную и повторите» было,
а удалять было нечем — ни кнопки, ни маршрута. Теперь удаление есть на трёх уровнях:
PartyStore.delete (строки party и party_turn), DELETE /api/parties/<id> (только своя партия)
и кнопка в списке партий. Удаление снимает ту же единицу лимита, что и создание.
"""
import importlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from party_store import PartyMissing, PartyStore

ROOT = Path(__file__).resolve().parent.parent


def _app():
    if "app" in sys.modules:
        return sys.modules["app"]
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid",
                                 "SAVES_DIR": tempfile.mkdtemp(prefix="alpha638-")}):
        return importlib.import_module("app")


ADMITTED = {"admitted": True, "online": 1, "limit": 10, "playing": 1}


class PartyStoreDeleteTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = PartyStore(Path(folder.name) / "parties.sqlite3")
        self.store.initialize()
        self.state = {"name": "Сая", "hp": 9, "scene": {"location": "Дымный Брод"}}
        self.action = {"role": "user", "content": "Беру флягу"}
        self.reply = {"role": "assistant", "content": "Фляга у тебя."}
        self.store.create("owner-a", "saya", self.state, [])

    def _turns(self, party_id):
        db = sqlite3.connect(self.store.path)
        try:
            return db.execute("SELECT COUNT(*) FROM party_turn WHERE party_id=?",
                              (party_id,)).fetchone()[0]
        finally:
            db.close()

    def test_delete_removes_party_and_all_its_turns(self):
        self.store.stage("owner-a", "saya", 0, "turn-1", self.action, self.reply)
        self.store.commit("owner-a", "saya", 0, "turn-1", {**self.state, "hp": 5}, self.reply)
        self.assertEqual(len(self.store.list("owner-a")), 1)
        self.assertEqual(self.store.delete("owner-a", "saya"), {"ok": True, "id": "saya"})
        self.assertEqual(self.store.list("owner-a"), [])
        with self.assertRaises(PartyMissing):
            self.store.get("owner-a", "saya")
        self.assertEqual(self._turns("saya"), 0)

    def test_delete_drops_the_unfinished_draft_too(self):
        self.store.stage("owner-a", "saya", 0, "turn-1", self.action, self.reply)
        self.assertEqual(self._turns("saya"), 1)
        self.store.delete("owner-a", "saya")
        self.assertEqual(self._turns("saya"), 0)

    def test_foreign_owner_cannot_delete_and_learns_nothing(self):
        self.store.create("owner-b", "ragar", {"name": "Рагар"}, [])
        with self.assertRaises(PartyMissing):
            self.store.delete("owner-b", "saya")
        with self.assertRaises(PartyMissing):
            self.store.delete("owner-a", "ragar")
        self.assertEqual([p["id"] for p in self.store.list("owner-a")], ["saya"])
        self.assertEqual([p["id"] for p in self.store.list("owner-b")], ["ragar"])

    def test_double_delete_is_the_same_404_as_missing_party(self):
        self.store.delete("owner-a", "saya")
        with self.assertRaises(PartyMissing):
            self.store.delete("owner-a", "saya")

    def test_neighbours_survive_and_the_slot_is_free_again(self):
        self.store.create("owner-a", "li", {"name": "Ли"}, [])
        self.store.delete("owner-a", "saya")
        self.assertEqual([p["id"] for p in self.store.list("owner-a")], ["li"])
        self.store.create("owner-a", "saya", self.state, [])
        self.assertEqual({p["id"] for p in self.store.list("owner-a")}, {"saya", "li"})


class PartyDeleteApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = _app()

    def _store(self):
        store = PartyStore(Path(tempfile.mkdtemp(prefix="alpha638-")) / "parties.sqlite3")
        store.initialize()
        return store

    @staticmethod
    def _create(http, party_id):
        return http.post("/api/parties", json={
            "id": party_id, "snapshot": {"state": {"name": "Тест"}, "messages": []}})

    def test_command_deletes_only_the_callers_party(self):
        store = self._store()
        token = "D" * 43
        ids = [uuid4().hex for _ in range(2)]
        foreign = uuid4().hex
        store.create("owner-stranger", foreign, {"name": "Чужой"}, [])
        with patch.object(self.m, "PARTIES", store), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, token)
            self.assertEqual(self._create(http, ids[0]).status_code, 200)
            self.assertEqual(self._create(http, ids[1]).status_code, 200)
            owner = self.m._owner(token)

            # Без cookie владельца удалять нечего: тот же 404, что и у несуществующей партии.
            with self.m.app.test_client() as anonymous:
                self.assertEqual(anonymous.delete("/api/parties/" + ids[0]).status_code, 404)
            # Чужой аккаунт получает 404, а партия остаётся у хозяина.
            with self.m.app.test_client() as other:
                other.set_cookie(self.m.OWNER_COOKIE, "E" * 43)
                stolen = other.delete("/api/parties/" + ids[0])
            self.assertEqual(stolen.status_code, 404)
            self.assertEqual(stolen.get_json()["code"], "party_missing")
            self.assertEqual({p["id"] for p in store.list(owner)}, set(ids))

            response = http.delete("/api/parties/" + ids[0])
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"ok": True, "id": ids[0]})
            self.assertEqual(http.get("/api/parties/" + ids[0]).status_code, 404)
            self.assertEqual([p["id"] for p in store.list(owner)], [ids[1]])
            # Повторная команда — честный 404, а не 200.
            self.assertEqual(http.delete("/api/parties/" + ids[0]).status_code, 404)
        self.assertEqual([p["id"] for p in store.list("owner-stranger")], [foreign])

    def test_delete_frees_a_slot_under_the_account_limit(self):
        store = self._store()
        token = "F" * 43
        ids = [uuid4().hex for _ in range(2)]
        with patch.object(self.m, "PARTIES", store), \
                patch.object(self.m, "MAX_PARTIES_PER_OWNER", 1), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, token)
            self.assertEqual(self._create(http, ids[0]).status_code, 200)
            over = self._create(http, ids[1])
            self.assertEqual(over.status_code, 409)
            self.assertIn("предел", over.get_json()["error"])
            self.assertEqual(http.delete("/api/parties/" + ids[0]).status_code, 200)
            self.assertEqual(self._create(http, ids[1]).status_code, 200)
        self.assertEqual([p["id"] for p in store.list(self.m._owner(token))], [ids[1]])

    def test_delete_is_closed_when_the_game_has_no_free_presence(self):
        store = self._store()
        party_id = uuid4().hex
        store.create(self.m._owner("G" * 43), party_id, {"name": "Сая"}, [])
        with patch.object(self.m, "PARTIES", store), \
                patch.object(self.m, "_check_presence", return_value={**ADMITTED, "admitted": False}), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, "G" * 43)
            self.assertEqual(http.delete("/api/parties/" + party_id).status_code, 503)
        self.assertEqual(len(store.list(self.m._owner("G" * 43))), 1)


class PartyDeleteUiTest(unittest.TestCase):
    def test_saves_modal_has_a_delete_button_per_party(self):
        text = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-party-delete="', text)
        self.assertIn("Удалить партию", text)
        self.assertIn("/api/parties/' + encodeURIComponent(id), {method: 'DELETE'}", text)

    def test_the_button_asks_before_deleting_and_detaches_the_open_party(self):
        text = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Ходы и состояние будут потеряны безвозвратно.", text)
        self.assertIn("partyRef = null; draftTurn = null; persist();", text)


if __name__ == "__main__":
    unittest.main()
