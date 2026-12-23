"""Alpha 7.0.0 — сводка хода: движок сам читает рассказ.

Рассказчик больше не обязан приносить дельту. Что видно из его же прозы —
сколько прошло времени, сколько урона получил герой, сколько монет нашёл —
движок считает сам (engine/brief.py) и применяет тем же apply_state, что и
раньше. Правило одно: только сказанное прямо.
"""
import importlib.util
import logging
import os
import sys
import tempfile
import types
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from engine.brief import narration_coins, narration_elapsed, turn_brief
from engine.state import DEFAULT_STATE
from engine.turn_protocol import validate_delta

ROOT = Path(__file__).resolve().parents[1]


def hero_state(**overrides):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Руна", "race": "человек", "class": "маг",
                  "hp": 12, "max_hp": 12, "world_minute": 480})
    state.update(overrides)
    return state


class ElapsedTest(unittest.TestCase):
    def test_hour_is_sixty_minutes(self):
        self.assertEqual(narration_elapsed("Ты идёшь по тракту. Проходит час.")["minutes"], 60)

    def test_numeral_word(self):
        self.assertEqual(narration_elapsed("Прошло десять минут.")["minutes"], 10)

    def test_half_hour(self):
        self.assertEqual(narration_elapsed("Спустя полчаса ты у двери.")["minutes"], 30)

    def test_two_hours(self):
        self.assertEqual(narration_elapsed("Проходит два часа.")["minutes"], 120)

    def test_evidence_is_a_verbatim_quote(self):
        reply = "Ты ждёшь у ворот. Проходит час. Никто не выходит."
        elapsed = narration_elapsed(reply)
        self.assertIn(elapsed["evidence"], reply)

    def test_small_talk_is_not_time(self):
        self.assertIsNone(narration_elapsed("В прошлый раз ты был здесь."))
        self.assertIsNone(narration_elapsed("Тракт пуст."))
        self.assertIsNone(narration_elapsed(""))

    def test_a_plan_is_not_time_spent(self):
        # «Через час» — это обещание, а не прошедшее время.
        self.assertIsNone(narration_elapsed("Через час стражник вернётся."))


class CoinsTest(unittest.TestCase):
    def test_two_denominations_in_one_sentence(self):
        self.assertEqual(narration_coins("Ты находишь 3 золотых и 5 медяков в кошеле."),
                         {"gold": 3, "copper": 5})

    def test_wallet_state_is_not_income(self):
        self.assertEqual(narration_coins("В кошельке у тебя десять золотых."), {})

    def test_silver(self):
        self.assertEqual(narration_coins("Ты забираешь 2 серебряных."), {"silver": 2})


class TurnBriefTest(unittest.TestCase):
    def test_damage_becomes_a_negative_hp_delta(self):
        brief = turn_brief(hero_state(), "бью гоблина",
                           "Гоблин бьёт тебя: ты теряешь 3 урона.")
        self.assertEqual(brief["hp_delta"], -3)
        self.assertIn(brief["hp_event"], "Гоблин бьёт тебя: ты теряешь 3 урона.")

    def test_time_and_damage_together(self):
        brief = turn_brief(hero_state(), "бью гоблина",
                           "Гоблин бьёт тебя: ты теряешь 3 урона. Проходит час.")
        self.assertEqual(brief["elapsed"]["minutes"], 60)
        self.assertEqual(brief["hp_delta"], -3)

    def test_quiet_narration_gives_an_empty_brief(self):
        self.assertEqual(turn_brief(hero_state(), "иду", "Тракт пуст."), {})

    def test_brief_survives_the_protocol_check(self):
        # Сводка — обычная дельта: её принимает validate_delta, как дельту модели.
        brief = turn_brief(hero_state(), "бью гоблина",
                           "Гоблин бьёт тебя: ты теряешь 3 урона. Проходит час.")
        self.assertIsNotNone(validate_delta(deepcopy(brief)))

    def test_coins_are_absolute(self):
        state = hero_state(gold=10)
        brief = turn_brief(state, "обыскиваю", "Ты находишь 3 золотых.")
        self.assertEqual(brief["gold"], 13)

    def test_no_state_no_crash(self):
        self.assertEqual(turn_brief(None, None, None), {})


class AppWiringTest(unittest.TestCase):
    """Флаг ENGINE_BRIEF: рассказчик не приносит дельту, второго вызова нет."""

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
            spec = importlib.util.spec_from_file_location("rpg_test_app_brief", ROOT / "app.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
        cls.m = mod

    @classmethod
    def tearDownClass(cls):
        cls.stack.__exit__(None, None, None)
        cls.temp.cleanup()

    def test_flag_is_off_by_default(self):
        self.assertFalse(self.m.ENGINE_BRIEF, "сводка включается осознанно, одной переменной")

    def test_brief_replaces_the_model_call(self):
        messages = [{"role": "user", "content": "бью гоблина"},
                    {"role": "assistant", "content": "Гоблин бьёт тебя: ты теряешь 3 урона. Проходит час."}]
        with patch.object(self.m, "ENGINE_BRIEF", True), \
                patch.object(self.m, "_fetch_state_delta", side_effect=AssertionError("модель позвали")):
            updated = self.m.extract_state(messages, hero_state(), "turn-brief-1")
        self.assertEqual(updated["hp"], 9)
        self.assertEqual(updated["world_minute"], 540)

    def test_quiet_turn_does_not_call_the_model_either(self):
        messages = [{"role": "user", "content": "иду"},
                    {"role": "assistant", "content": "Тракт пуст."}]
        with patch.object(self.m, "ENGINE_BRIEF", True), \
                patch.object(self.m, "_fetch_state_delta", side_effect=AssertionError("модель позвали")):
            updated = self.m.extract_state(messages, hero_state(), "turn-brief-2")
        self.assertEqual(updated["hp"], 12)
        self.assertEqual(updated["world_minute"], 480)

    def test_flag_switches_the_delta_protocol_off_in_the_prompt(self):
        from engine.turns import prepare_narration
        state = hero_state()
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "осматриваюсь"},
                    {"role": "assistant", "content": "Ты видишь тракт."}]
        plain, inline = prepare_narration(list(messages), state, {"content": "осматриваюсь"}, None, None,
                                          setup_turn=False, party={"id": "p"}, inline_state_enabled=False)
        self.assertFalse(inline)
        self.assertNotIn("[[STATE_DELTA]]", plain[0]["content"])
        with_protocol, inline = prepare_narration(list(messages), state, {"content": "осматриваюсь"}, None,
                                                   None, setup_turn=False, party={"id": "p"},
                                                   inline_state_enabled=True)
        self.assertTrue(inline)
        self.assertIn("[[STATE_DELTA]]", with_protocol[0]["content"])


if __name__ == "__main__":
    unittest.main()
