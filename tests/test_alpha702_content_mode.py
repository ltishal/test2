"""Alpha 7.0.2: режим содержания 18+ — жёсткие и интимные сцены по осознанному согласию.

Проверяем: нормализацию кода и слова, отдельную от story_mode ось, промпт рассказчика
(меняется тон, не правила), согласие и его редакцию (CONSENT_VERSION), серверность полей
(мастер не включает 18+ дельтой), создание партии и /api/parties/<id>/content-mode,
разметку диалога создания персонажа и настроек партии. Без сети и без ключей.
"""
import importlib
import os
import secrets
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from engine.content_mode import (CONSENT_REQUIRED, CONSENT_VERSION, DISCLAIMER_TEXT, MATURE, ORDER,
                                 STANDARD, consent_record, consent_valid, content_mode_catalog,
                                 content_mode_of, content_prompt, is_mature, normalize_content_fields,
                                 normalize_content_mode)
from engine.death import STANDARD as DEATH_STANDARD
from engine.state import DEFAULT_STATE, apply_state
from engine.turn_protocol import SERVER_OWNED, validate_delta_report


def no_network(*args):
    raise AssertionError("сеть в тестах не нужна")


def hero(content_mode="standard", consent=None, hp=4, max_hp=12, minute=600):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин",
                  "hp": hp, "max_hp": max_hp, "character_setup_pending": False,
                  "story_mode": "standard", "death_mode": DEATH_STANDARD, "world_minute": minute,
                  "content_mode": content_mode, "content_consent": consent,
                  "scene": {"id": "s1", "location": "Дорога в Фандалин",
                            "time": "День 1, 10:00", "goal": "Отбиться от засады",
                            "participants": ["Пук пук"], "situation": "бой"},
                  "world_entities": [], "pending_check": None})
    return state


def turn(state, reply, delta=None, action="лежу на земле"):
    return apply_state([{"role": "user", "content": action},
                        {"role": "assistant", "content": reply}],
                       state, None, None, inline_delta=delta or {}, fetch_delta=no_network)


def gun():
    return patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                   "OPENAI_BASE_URL": "http://invalid.invalid",
                                   "SAVES_DIR": tempfile.mkdtemp(prefix="alpha702-")})


class ModeNormalizationTest(unittest.TestCase):
    def test_codes_and_russian_words_map_to_modes(self):
        self.assertEqual(normalize_content_mode("standard"), STANDARD)
        self.assertEqual(normalize_content_mode("mature"), MATURE)
        self.assertEqual(normalize_content_mode("18+"), MATURE)
        self.assertEqual(normalize_content_mode("  Взрослый "), MATURE)
        self.assertEqual(normalize_content_mode("Обычный"), STANDARD)

    def test_unknown_is_standard(self):
        for value in (None, 42, "", "чушь", "21+", "pg13", ["mature"]):
            self.assertEqual(normalize_content_mode(value), STANDARD, value)

    def test_mode_of_reads_a_state_dict(self):
        self.assertEqual(content_mode_of({"content_mode": "18+"}), MATURE)
        self.assertTrue(is_mature({"content_mode": "mature"}))
        self.assertFalse(is_mature({"content_mode": "standard"}))
        self.assertFalse(is_mature(None))

    def test_catalog_is_the_same_order_as_the_server(self):
        catalog = content_mode_catalog()
        self.assertEqual([m["mode"] for m in catalog], list(ORDER))
        for entry in catalog:
            self.assertEqual(set(entry), {"mode", "label", "summary"})
        self.assertEqual(catalog[1]["label"], "18+")

    def test_content_mode_is_a_separate_axis_from_story_mode(self):
        # 18+ и режим истории — разные поля: «свободный + 18+» не конфликтуют.
        state = hero("mature", consent_record())
        state["story_mode"] = "free"
        with gun():
            out = turn(state, "Тишина.")
        self.assertEqual(out["content_mode"], MATURE)
        self.assertEqual(out["story_mode"], "free")


class ConsentTest(unittest.TestCase):
    def test_record_keeps_the_editorial_version(self):
        record = consent_record(now="2026-12-24T10:00:00+00:00")
        self.assertEqual(record, {"accepted": True, "version": CONSENT_VERSION,
                                  "at": "2026-12-24T10:00:00+00:00"})
        self.assertTrue(consent_valid(record))

    def test_record_without_explicit_time_still_has_time(self):
        record = consent_record()
        self.assertEqual(record["version"], CONSENT_VERSION)
        self.assertIsInstance(record["at"], str)
        self.assertTrue(record["at"])

    def test_old_or_broken_consent_is_not_valid(self):
        self.assertFalse(consent_valid(consent_record() | {"version": CONSENT_VERSION - 1}))
        self.assertFalse(consent_valid({"accepted": False, "version": CONSENT_VERSION}))
        self.assertFalse(consent_valid("да"))
        self.assertFalse(consent_valid(None))

    def test_mature_without_consent_falls_back_to_standard(self):
        self.assertEqual(normalize_content_fields({"content_mode": "mature"}),
                         {"content_mode": STANDARD, "content_consent": None})
        self.assertEqual(normalize_content_fields({"content_mode": "18+", "content_consent": {}}),
                         {"content_mode": STANDARD, "content_consent": None})

    def test_mature_with_old_editorial_consent_falls_back_to_standard(self):
        old = consent_record() | {"version": CONSENT_VERSION - 1}
        self.assertEqual(normalize_content_fields({"content_mode": "mature", "content_consent": old}),
                         {"content_mode": STANDARD, "content_consent": None})

    def test_mature_with_valid_consent_stays(self):
        record = consent_record()
        fields = normalize_content_fields({"content_mode": "mature", "content_consent": record})
        self.assertEqual(fields, {"content_mode": MATURE, "content_consent": record})

    def test_fresh_acceptance_records_consent_and_ignores_the_old_one(self):
        old = consent_record() | {"version": CONSENT_VERSION - 1}
        fields = normalize_content_fields({"content_mode": "mature", "content_consent": old},
                                          accepted=True)
        self.assertEqual(fields["content_mode"], MATURE)
        self.assertTrue(consent_valid(fields["content_consent"]))
        self.assertEqual(fields["content_consent"]["version"], CONSENT_VERSION)

    def test_standard_has_no_consent(self):
        self.assertEqual(normalize_content_fields({"content_mode": "standard",
                                                   "content_consent": consent_record()}),
                         {"content_mode": STANDARD, "content_consent": None})
        self.assertEqual(normalize_content_fields({"content_mode": "mature", "content_consent": True},
                                                   accepted=True)["content_mode"], MATURE)

    def test_consent_required_text_exists(self):
        self.assertIn("18+", CONSENT_REQUIRED)
        self.assertIn("согласи", CONSENT_REQUIRED)


class PromptTest(unittest.TestCase):
    def test_standard_adds_nothing(self):
        self.assertEqual(content_prompt("standard"), "")
        self.assertEqual(content_prompt(None), "")

    def test_mature_adds_grim_and_fade_to_black_rules(self):
        prompt = content_prompt(MATURE)
        self.assertIn("18+", prompt)
        self.assertIn("без смягчений", prompt)
        self.assertIn("многоточии", prompt)
        self.assertIn("Правила и числа мира не меняются", prompt)
        self.assertEqual(content_prompt({"content_mode": "18+"}), prompt)

    def test_mature_prompt_keeps_the_absolute_bans(self):
        prompt = content_prompt("mature")
        self.assertIn("секс с несовершеннолетними", prompt)
        self.assertIn("сексуальное насилие", prompt)
        self.assertIn("НЕ описываются", prompt)

    def test_disclaimer_mentions_violence_and_intimacy(self):
        self.assertIn("жесток", DISCLAIMER_TEXT.casefold())
        self.assertIn("интим", DISCLAIMER_TEXT.casefold())
        self.assertIn("18+", DISCLAIMER_TEXT)

    def test_narrator_gets_content_prompt_next_to_story_prompt(self):
        text = (Path(__file__).resolve().parent.parent / "engine" / "turns.py").read_text(encoding="utf-8")
        self.assertIn('content_prompt(game_state.get("content_mode"))', text)


class StateTest(unittest.TestCase):
    def test_default_state_is_standard_without_consent(self):
        self.assertEqual(DEFAULT_STATE["content_mode"], "standard")
        self.assertIsNone(DEFAULT_STATE["content_consent"])

    def test_content_fields_are_server_owned(self):
        self.assertIn("content_mode", SERVER_OWNED)
        self.assertIn("content_consent", SERVER_OWNED)

    def test_master_cannot_switch_content_mode_through_a_delta(self):
        with gun():
            state = turn(hero(), "Ты поднимаешься.", delta={"content_mode": "mature"})
        self.assertEqual(state["content_mode"], "standard")
        self.assertIsNone(state["content_consent"])

    def test_master_cannot_grant_himself_consent(self):
        with gun():
            state = turn(hero(), "Ты поднимаешься.",
                         delta={"content_consent": consent_record()})
        self.assertEqual(state["content_mode"], "standard")
        self.assertIsNone(state["content_consent"])

    def test_validator_drops_the_fields(self):
        clean, rejected = validate_delta_report({"content_mode": "mature",
                                                 "content_consent": consent_record()})
        self.assertNotIn("content_mode", clean)
        self.assertNotIn("content_consent", clean)
        self.assertTrue(rejected)

    def test_garbage_mode_is_normalized_on_apply(self):
        state = hero()
        state["content_mode"] = "чушь"
        state["content_consent"] = {"accepted": True, "version": CONSENT_VERSION}
        with gun():
            out = turn(state, "Тишина.")
        self.assertEqual(out["content_mode"], "standard")
        self.assertIsNone(out["content_consent"])

    def test_mature_with_consent_survives_an_ordinary_turn(self):
        state = hero("mature", consent_record())
        with gun():
            out = turn(state, "Тишина.")
        self.assertEqual(out["content_mode"], MATURE)
        self.assertTrue(consent_valid(out["content_consent"]))

    def test_mature_without_consent_is_downgraded_on_apply(self):
        state = hero("mature", None)
        with gun():
            out = turn(state, "Тишина.")
        self.assertEqual(out["content_mode"], "standard")
        self.assertIsNone(out["content_consent"])

    def test_old_editorial_consent_is_downgraded_on_apply(self):
        state = hero("mature", consent_record() | {"version": CONSENT_VERSION - 1})
        with gun():
            out = turn(state, "Тишина.")
        self.assertEqual(out["content_mode"], "standard")
        self.assertIsNone(out["content_consent"])


ROOT = Path(__file__).resolve().parent.parent
ADMITTED = {"admitted": True, "online": 1, "limit": 10, "playing": 1}


def _app():
    if "app" in sys.modules:
        return sys.modules["app"]
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid",
                                 "SAVES_DIR": tempfile.mkdtemp(prefix="alpha702-")}):
        return importlib.import_module("app")


class PartyContentModeTest(unittest.TestCase):
    """Снимок при создании партии и /api/parties/<id>/content-mode."""

    @classmethod
    def setUpClass(cls):
        cls.m = _app()

    @staticmethod
    def _create(http, party_id, state):
        return http.post("/api/parties", json={
            "id": party_id, "snapshot": {"state": state, "messages": []}})

    def _client(self):
        return patch.object(self.m, "_check_presence", return_value=ADMITTED), \
            self.m.app.test_client()

    def test_create_with_checkbox_consent_becomes_mature_and_records_consent(self):
        presence, http = self._client()
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            res = self._create(http, uuid4().hex, {"name": "Сая", "content_mode": "mature",
                                                   "content_consent": True})
            self.assertEqual(res.status_code, 200)
            state = res.get_json()["state"]
            self.assertEqual(state["content_mode"], MATURE)
            self.assertTrue(consent_valid(state["content_consent"]))
            self.assertEqual(state["content_consent"]["version"], CONSENT_VERSION)

    def test_create_mature_without_consent_falls_back_to_standard(self):
        presence, http = self._client()
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            res = self._create(http, uuid4().hex, {"name": "Сая", "content_mode": "mature"})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["state"]["content_mode"], "standard")
            self.assertIsNone(res.get_json()["state"]["content_consent"])

    def test_create_mature_with_old_editorial_consent_falls_back_to_standard(self):
        presence, http = self._client()
        old = consent_record() | {"version": CONSENT_VERSION - 1}
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            res = self._create(http, uuid4().hex, {"name": "Сая", "content_mode": "mature",
                                                   "content_consent": old})
            self.assertEqual(res.get_json()["state"]["content_mode"], "standard")
            self.assertIsNone(res.get_json()["state"]["content_consent"])

    def test_create_mature_with_saved_consent_record_stays_mature(self):
        presence, http = self._client()
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            res = self._create(http, uuid4().hex, {"name": "Сая", "content_mode": "mature",
                                                   "content_consent": consent_record()})
            self.assertEqual(res.get_json()["state"]["content_mode"], MATURE)

    def test_endpoint_requires_consent_for_mature(self):
        party_id = uuid4().hex
        presence, http = self._client()
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            created = self._create(http, party_id, {"name": "Сая", "content_mode": "standard"})
            revision = created.get_json()["revision"]
            refused = http.post("/api/parties/" + party_id + "/content-mode",
                                json={"mode": "18+", "revision": revision})
            self.assertEqual(refused.status_code, 400)
            self.assertEqual(refused.get_json()["code"], "consent_required")
            self.assertIn("согласи", refused.get_json()["error"])
            after = http.get("/api/parties/" + party_id).get_json()
            self.assertEqual(after["state"]["content_mode"], "standard")
            self.assertIsNone(after["state"]["content_consent"])

    def test_endpoint_with_consent_enables_mature_and_switches_back(self):
        party_id = uuid4().hex
        presence, http = self._client()
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            created = self._create(http, party_id, {"name": "Сая", "content_mode": "standard"})
            revision = created.get_json()["revision"]
            enabled = http.post("/api/parties/" + party_id + "/content-mode",
                                json={"mode": "18+", "revision": revision, "consent": True})
            self.assertEqual(enabled.status_code, 200)
            self.assertEqual(enabled.get_json()["state"]["content_mode"], MATURE)
            self.assertTrue(consent_valid(enabled.get_json()["state"]["content_consent"]))
            disabled = http.post("/api/parties/" + party_id + "/content-mode",
                                 json={"mode": "standard", "revision": enabled.get_json()["revision"]})
            self.assertEqual(disabled.status_code, 200)
            self.assertEqual(disabled.get_json()["state"]["content_mode"], "standard")
            self.assertIsNone(disabled.get_json()["state"]["content_consent"])

    def test_endpoint_missing_mode_is_400(self):
        party_id = uuid4().hex
        presence, http = self._client()
        with presence, http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            created = self._create(http, party_id, {"name": "Сая"})
            res = http.post("/api/parties/" + party_id + "/content-mode",
                            json={"revision": created.get_json()["revision"]})
            self.assertEqual(res.status_code, 400)

    def test_content_modes_endpoint_returns_disclaimer_and_version(self):
        presence, http = self._client()
        with presence, http:
            res = http.get("/api/content-modes")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual([m["mode"] for m in data["modes"]], list(ORDER))
            self.assertEqual(data["disclaimer"], DISCLAIMER_TEXT)
            self.assertEqual(data["consent_version"], CONSENT_VERSION)


class UiContentModeTest(unittest.TestCase):
    HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")

    def test_disclaimer_text_is_the_module_text(self):
        self.assertIn("const CONTENT_DISCLAIMER = '" + DISCLAIMER_TEXT + "';", self.HTML)

    def test_character_builder_has_content_tiles_and_consent_checkbox(self):
        self.assertIn('data-content-mode="${m.mode}"', self.HTML)
        self.assertIn('id="character-content-consent"', self.HTML)
        self.assertIn("character-content-disclaimer", self.HTML)
        self.assertIn("Мне 18+", self.HTML)

    def test_start_is_blocked_without_consent(self):
        start = self.HTML.index("form.onsubmit = event => {")
        end = self.HTML.index("renderStep();", start)
        body = self.HTML[start:end]
        gate = body.index("contentMode === 'mature' && !contentConsent")
        submit = body.index("startCharacterGame(")
        self.assertLess(gate, submit)
        self.assertIn("content_mode: contentMode, content_consent: contentMode === 'mature' && contentConsent",
                      body)

    def test_settings_enable_asks_consent_and_goes_through_the_server(self):
        start = self.HTML.index("async function setContentMode(mode) {")
        end = self.HTML.index("\n}\n", start)
        body = self.HTML[start:end]
        self.assertIn("confirm(CONTENT_DISCLAIMER", body)
        self.assertIn("'/content-mode'", body)
        self.assertIn("consent: wanted === 'mature'", body)
        self.assertLess(body.index("await ensureParty();"), body.index("/content-mode'"))

    def test_empty_state_carries_the_new_fields(self):
        self.assertIn('content_mode:"standard", content_consent:null', self.HTML)


if __name__ == "__main__":
    unittest.main()
