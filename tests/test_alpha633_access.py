"""Alpha 6.3.3: закрытый контур доступа — коды приглашения, robots/noindex, лимиты аккаунта.

Игра не для поисковиков и не для случайных прохожих: без кода приглашения не
отдаётся ни страница, ни API; индексация запрещена и заголовком, и robots.txt,
и meta; у одного аккаунта (cookie владельца) ограничено число партий и сохранений.
По умолчанию (ACCESS_CODES пуст) контур открыт, как раньше.
"""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent


def _app():
    if "app" in sys.modules:
        return sys.modules["app"]
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid",
                                 "SAVES_DIR": tempfile.mkdtemp(prefix="alpha633-")}):
        return importlib.import_module("app")


ADMITTED = {"admitted": True, "online": 1, "limit": 10, "playing": 1}


class RobotsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = _app()

    def test_robots_txt_disallows_everything(self):
        with self.m.app.test_client() as http:
            response = http.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("User-agent: *", response.get_data(as_text=True))
        self.assertIn("Disallow: /", response.get_data(as_text=True))

    def test_every_response_carries_noindex_header(self):
        with self.m.app.test_client() as http:
            for path in ("/robots.txt", "/api/health"):
                response = http.get(path)
                self.assertIn("noindex", response.headers.get("X-Robots-Tag", ""), path)

    def test_pages_carry_the_robots_meta(self):
        for name in ("index.html", "waiting.html", "token_usage.html", "access.html"):
            text = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive">', text, name)


class InviteCodeGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = _app()

    def test_without_a_code_the_page_is_closed(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset({"k1"})), \
                self.m.app.test_client() as http:
            response = http.get("/")
        self.assertEqual(response.status_code, 403)
        self.assertIn("код приглашения", response.get_data(as_text=True).lower())

    def test_without_a_code_the_api_is_closed(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset({"k1"})), \
                self.m.app.test_client() as http:
            response = http.get("/api/parties")
        self.assertEqual(response.status_code, 403)
        self.assertIn("error", response.get_json())

    def test_robots_and_health_stay_open(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset({"k1"})), \
                self.m.app.test_client() as http:
            self.assertEqual(http.get("/robots.txt").status_code, 200)
            self.assertEqual(http.get("/api/health").status_code, 200)

    def test_code_in_the_link_opens_the_door_and_leaves_the_address(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset({"k1"})), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            opened = http.get("/?code=k1")
            self.assertEqual(opened.status_code, 302)
            self.assertEqual(opened.headers["Location"], "/", "код должен уходить из адреса")
            self.assertIn("rpg_access=", opened.headers.get("Set-Cookie", ""))
            page = http.get("/")
        self.assertEqual(page.status_code, 200)

    def test_wrong_code_does_not_open(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset({"k1"})), \
                self.m.app.test_client() as http:
            response = http.get("/?code=not-the-code")
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("rpg_access=", response.headers.get("Set-Cookie", ""))
            self.assertEqual(http.get("/api/parties").status_code, 403)

    def test_changing_the_code_revokes_old_cookies(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset({"old"})), \
                self.m.app.test_client() as http:
            http.get("/?code=old")
            with patch.object(self.m, "ACCESS_CODES", frozenset({"new"})):
                self.assertEqual(http.get("/api/parties").status_code, 403)

    def test_open_by_default(self):
        with patch.object(self.m, "ACCESS_CODES", frozenset()), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            self.assertEqual(http.get("/api/parties").status_code, 200)


class AccountLimitsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = _app()
        from party_store import PartyStore
        cls.PartyStore = PartyStore

    def parties_request(self, http, party_id):
        return http.post("/api/parties", json={
            "id": party_id, "snapshot": {"state": {"name": "Тест"}, "messages": []}})

    def test_parties_per_owner_are_limited(self):
        store = self.PartyStore(Path(tempfile.mkdtemp(prefix="alpha633-")) / "parties.sqlite3")
        store.initialize()
        token = "B" * 43
        ids = [uuid4().hex for _ in range(3)]
        with patch.object(self.m, "PARTIES", store), \
                patch.object(self.m, "MAX_PARTIES_PER_OWNER", 2), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, token)
            self.assertEqual(self.parties_request(http, ids[0]).status_code, 200)
            self.assertEqual(self.parties_request(http, ids[1]).status_code, 200)
            over = self.parties_request(http, ids[2])
            self.assertEqual(over.status_code, 409)
            self.assertIn("предел", over.get_json()["error"])
            # Пересохранение уже существующей партии при заполненном лимите разрешено.
            self.assertEqual(self.parties_request(http, ids[0]).status_code, 200)
        self.assertEqual(len(store.list(self.m._owner(token))), 2)

    def test_saves_per_owner_are_limited(self):
        token = "C" * 43
        with patch.object(self.m, "SAVES_DIR", Path(tempfile.mkdtemp(prefix="alpha633-"))), \
                patch.object(self.m, "MAX_SAVES_PER_OWNER", 2), \
                patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, token)
            body = {"messages": [], "state": {"name": "Тест"}}
            self.assertEqual(http.post("/api/save", json={**body, "name": "a"}).status_code, 200)
            self.assertEqual(http.post("/api/save", json={**body, "name": "b"}).status_code, 200)
            over = http.post("/api/save", json={**body, "name": "c"})
            self.assertEqual(over.status_code, 409)
            self.assertIn("предел", over.get_json()["error"])
            self.assertEqual(http.post("/api/save", json={**body, "name": "a"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
