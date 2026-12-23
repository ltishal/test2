"""Alpha 6.5.0: режимы истории — сколько кубиков в рассказе и кто решает исход.

Режим — настройка рассказчика, а не правило мира. Проверяем: нормализацию кода и слова,
серверность поля (мастер не может сменить режим своей дельтой), пропуск проверки
в облегчённом режиме (спасбросок от смерти пропуску не подлежит), пассивный спасбросок
в свободном режиме (один на ход, без карточки и без броска) и отказ кубиков в свободном.
Без сети и без ключей: apply_state получает дельту напрямую.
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

from engine.death import DYING, STANDARD, death_save_check, normalize_death_check
from engine.state import DEFAULT_STATE, apply_state
from engine.story_mode import (FREE, LIGHT, SKIP_CHECK_COMMAND, SKIP_CHECK_TEXT, ORDER,
                               extract_prompt, is_free, mode_of, normalize_story_mode,
                               skip_narration, skippable, skippable_check, story_mode_catalog,
                               story_prompt)
from engine.turn_protocol import SERVER_OWNED, validate_delta_report


def no_network(*args):
    raise AssertionError("сеть в тестах не нужна")


def hero(mode="standard", hp=4, max_hp=12, minute=600):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин",
                  "hp": hp, "max_hp": max_hp, "character_setup_pending": False,
                  "story_mode": mode, "death_mode": STANDARD, "world_minute": minute,
                  "scene": {"id": "s1", "location": "Дорога в Фандалин",
                            "time": "День 1, 10:00", "goal": "Отбиться от засады",
                            "participants": ["Пук пук"], "situation": "бой"},
                  "world_entities": [], "pending_check": None})
    return state


def dying(mode="standard", successes=0, failures=0, check=True):
    state = hero(mode=mode, hp=0)
    state["down"] = {"state": DYING, "since": 600, "successes": successes, "failures": failures}
    if check:
        state["pending_check"] = death_save_check(state)
    return state


def turn(state, reply, delta=None, action="лежу на земле"):
    return apply_state([{"role": "user", "content": action},
                        {"role": "assistant", "content": reply}],
                       state, None, None, inline_delta=delta or {}, fetch_delta=no_network)


def gun():
    return patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                   "OPENAI_BASE_URL": "http://invalid.invalid",
                                   "SAVES_DIR": tempfile.mkdtemp(prefix="alpha650-")})


class ModeNormalizationTest(unittest.TestCase):
    def test_codes_and_russian_words_map_to_modes(self):
        self.assertEqual(normalize_story_mode("standard"), "standard")
        self.assertEqual(normalize_story_mode("light"), LIGHT)
        self.assertEqual(normalize_story_mode("Облегчённый"), LIGHT)
        self.assertEqual(normalize_story_mode("  свободный "), FREE)
        self.assertEqual(normalize_story_mode("рассказ"), FREE)

    def test_unknown_or_non_string_falls_back_to_standard(self):
        for value in ("hardcore", "", None, 3, ["free"]):
            self.assertEqual(normalize_story_mode(value), STANDARD, value)

    def test_mode_of_reads_a_state_dict_or_a_bare_value(self):
        self.assertEqual(mode_of({"story_mode": "free"}), FREE)
        self.assertEqual(mode_of({}), STANDARD)
        self.assertEqual(mode_of("light"), LIGHT)
        self.assertTrue(is_free({"story_mode": "свободный"}))

    def test_catalog_order_is_the_same_everywhere(self):
        self.assertEqual([m["mode"] for m in story_mode_catalog()], list(ORDER))
        self.assertEqual(ORDER, ("standard", "light", "free"))


class SkipRulesTest(unittest.TestCase):
    def test_standard_allows_cancelling_only_optional_checks(self):
        # Как раньше: необязательную проверку можно отменить (/cancel-check), спасбросок — нет.
        self.assertTrue(skippable("check", STANDARD))
        self.assertFalse(skippable("save", STANDARD))

    def test_light_skips_checks_and_ordinary_saves(self):
        self.assertTrue(skippable("check", LIGHT))
        self.assertTrue(skippable("save", LIGHT))

    def test_free_skips_nothing(self):
        self.assertFalse(skippable("check", FREE))
        self.assertFalse(skippable("save", FREE))

    def test_death_save_is_never_skippable(self):
        check = {"kind": "save", "death_save": True, "title": "Спасбросок от смерти"}
        for mode in ORDER:
            self.assertFalse(skippable_check(check, mode), mode)

    def test_skip_text_is_plain_russian_not_escaped(self):
        self.assertNotIn("\\u", SKIP_CHECK_TEXT)
        self.assertNotIn("\\u", skip_narration({"title": "Скрытность"}))
        self.assertIn("Скрытность", skip_narration({"title": "Скрытность", "kind": "check"}))
        self.assertEqual(SKIP_CHECK_COMMAND, "/skip-check")


class PromptTest(unittest.TestCase):
    def test_standard_adds_nothing(self):
        self.assertEqual(story_prompt("standard"), "")
        self.assertEqual(extract_prompt("standard"), "")

    def test_light_and_free_add_their_rules(self):
        self.assertIn("ОБЛЕГЧЁННЫЙ", story_prompt(LIGHT))
        self.assertIn("СВОБОДНЫЙ", story_prompt(FREE))
        self.assertIn("СВОБОДНЫЙ", extract_prompt(FREE))
        self.assertEqual(extract_prompt(LIGHT), "")


class ServerOwnedTest(unittest.TestCase):
    def test_story_mode_is_server_owned(self):
        self.assertIn("story_mode", SERVER_OWNED)

    def test_master_cannot_switch_mode_through_a_delta(self):
        with gun():
            state = turn(hero("standard"), "Ты поднимаешься.", delta={"story_mode": "free"})
        self.assertEqual(state["story_mode"], "standard")

    def test_validator_drops_the_field(self):
        clean, rejected = validate_delta_report({"story_mode": "free"})
        self.assertNotIn("story_mode", clean)
        self.assertTrue(rejected)

    def test_garbage_stored_mode_is_normalized_on_apply(self):
        with gun():
            state = turn(hero("standard"), "Тишина.")
        state["story_mode"] = "что-то"
        with gun():
            out = turn(state, "Тишина.")
        self.assertEqual(out["story_mode"], "standard")


class FreeModeDeathTest(unittest.TestCase):
    def test_free_mode_has_no_death_save_card(self):
        state = dying("free", check=False)
        normalize_death_check(state)
        self.assertIsNone(state.get("pending_check"))

    def test_free_mode_one_passive_success_per_apply(self):
        with gun():
            state = turn(dying("free", check=False), "Ты лежишь без сознания.")
        self.assertIsNone(state.get("pending_check"))
        self.assertEqual(state["down"]["state"], DYING)
        self.assertEqual(state["down"]["successes"], 1)
        self.assertEqual(state["down"]["failures"], 0)

    def test_passive_save_is_not_a_roll_and_never_fails(self):
        # 10 против DC 10 — успех. Сервер не даёт кубику решить исход в свободном режиме.
        state = dying("free", check=False)
        normalize_death_check(state)
        self.assertEqual(state["down"]["failures"], 0)

    def test_standard_still_creates_a_real_card(self):
        state = dying("standard", check=False)
        normalize_death_check(state)
        card = state.get("pending_check") or {}
        self.assertEqual(card.get("kind"), "save")
        self.assertTrue(card.get("death_save"))
        self.assertEqual(card.get("dc"), 10)
        self.assertEqual(state["down"]["successes"], 0)

    def test_free_mode_death_still_requires_three_outcomes(self):
        # Пассивный спасбросок не меняет правило смерти: три успеха — стабилизация.
        state = dying("free", successes=2, check=False)
        with gun():
            out = turn(state, "Ты лежишь без сознания.")
        self.assertEqual(out["down"]["state"], "stable")


class FreeModeNoRollTest(unittest.TestCase):
    def test_combat_commands_are_refused_in_free_mode(self):
        from engine.turns import _engine_command
        with self.assertRaises(ValueError) as caught:
            _engine_command(hero("free"), "/attack Гоблин", None)
        self.assertIn("свободном", str(caught.exception))

    def test_combat_commands_still_work_in_standard(self):
        from engine.turns import _engine_command
        # Отказа по режиму нет: команда дойдёт до боя (ошибка может быть иной — нет цели).
        try:
            _engine_command(hero("standard"), "/attack Гоблин", None)
        except ValueError as exc:
            self.assertNotIn("свободном", str(exc))


ROOT = Path(__file__).resolve().parent.parent
ADMITTED = {"admitted": True, "online": 1, "limit": 10, "playing": 1}


def _app():
    if "app" in sys.modules:
        return sys.modules["app"]
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid",
                                 "SAVES_DIR": tempfile.mkdtemp(prefix="alpha650-")}):
        return importlib.import_module("app")


class PartyCreateModeTest(unittest.TestCase):
    """Режим истории — поле сервера и в снимке при создании партии: значение нормализуется."""

    @classmethod
    def setUpClass(cls):
        cls.m = _app()

    @staticmethod
    def _create(http, party_id, state):
        return http.post("/api/parties", json={
            "id": party_id, "snapshot": {"state": state, "messages": []}})

    def test_snapshot_mode_is_normalized_on_create(self):
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            free = self._create(http, uuid4().hex, {"name": "Сая", "story_mode": "свободный"})
            self.assertEqual(free.status_code, 200)
            self.assertEqual(free.get_json()["state"]["story_mode"], "free")
            weird = self._create(http, uuid4().hex, {"name": "Сая", "story_mode": "что-то"})
            self.assertEqual(weird.get_json()["state"]["story_mode"], "standard")
            missing = self._create(http, uuid4().hex, {"name": "Сая"})
            self.assertEqual(missing.get_json()["state"]["story_mode"], "standard")

    def test_story_mode_endpoint_normalizes_and_clears_a_check_in_free(self):
        party_id = uuid4().hex
        check = {"kind": "check", "title": "Скрытность", "dc": 12, "expr": "1d20"}
        with patch.object(self.m, "_check_presence", return_value=ADMITTED), \
                self.m.app.test_client() as http:
            http.set_cookie(self.m.OWNER_COOKIE, secrets.token_urlsafe(32))
            created = self._create(http, party_id, {"name": "Сая", "story_mode": "standard",
                                                    "pending_check": check})
            revision = created.get_json()["revision"]
            light = http.post("/api/parties/" + party_id + "/story-mode",
                              json={"mode": "Облегчённый", "revision": revision})
            self.assertEqual(light.status_code, 200)
            self.assertEqual(light.get_json()["state"]["story_mode"], "light")
            self.assertEqual(light.get_json()["state"]["pending_check"]["title"], "Скрытность")
            free = http.post("/api/parties/" + party_id + "/story-mode",
                             json={"mode": "свободный", "revision": light.get_json()["revision"]})
            self.assertEqual(free.status_code, 200)
            self.assertEqual(free.get_json()["state"]["story_mode"], "free")
            self.assertIsNone(free.get_json()["state"]["pending_check"])
            missing = http.post("/api/parties/" + party_id + "/story-mode",
                                json={"revision": free.get_json()["revision"]})
            self.assertEqual(missing.status_code, 400)


class UiStoryModeTest(unittest.TestCase):
    def test_mode_without_party_is_saved_on_the_server(self):
        text = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        start = text.index("async function setStoryMode(mode) {")
        end = text.index("\n}\n", start)
        body = text[start:end]
        self.assertIn("await ensureParty();", body)
        self.assertIn("/story-mode'", body)
        self.assertNotIn("state.story_mode = mode", body)
        # Партия создаётся до запроса режима: иначе у запроса нет ревизии.
        self.assertLess(body.index("await ensureParty();"), body.index("/story-mode'"))


if __name__ == "__main__":
    unittest.main()
