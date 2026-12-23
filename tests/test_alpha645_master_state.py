"""Alpha 6.4.5: мастеру — актуальное состояние перед ответом.

До 6.4.5 лист состояния стоял вторым сообщением контекста, сразу после системного
промпта: дальше шёл собственный прошлый рассказ мастера, и модель продолжала числа
из него, даже если движок их не принял. Теперь лист — последнее сообщение перед
действием игрока (engine.turns.prepare_narration, app._messages_with_memory), а
_messages_with_memory не растворяет его в системном блоке.

Здесь проверяется само место листа в контексте, его содержимое (числа из состояния,
а не из прозы), и то, что лист остаётся один и тот же после применения хода.
"""
import importlib.util
import json
import logging
import os
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from engine.state import DEFAULT_STATE, STATE_NOTE, STATE_NOTE_SETUP
from engine.turns import prepare_narration

ROOT = Path(__file__).resolve().parents[1]


def _state(**changes):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Лис", "race": "Эльф", "class": "Маг", "background": "Скиталец",
                  "hp": 9, "max_hp": 14, "gold": 3, "silver": 2, "copper": 0})
    state.update(changes)
    return state


def _sheet(messages):
    """Лист состояния: системное сообщение, которое стоит перед действием игрока."""
    sheets = [m for m in messages
              if m.get("role") == "system"
              and isinstance(m.get("content"), str)
              and m["content"].startswith((STATE_NOTE, STATE_NOTE_SETUP))]
    return sheets


def _sheet_json(messages):
    sheet, = _sheet(messages)
    body = sheet["content"]
    body = body[body.index("{"):]
    end = body.rindex("}") + 1
    return json.loads(body[:end])


class SheetPositionTest(unittest.TestCase):
    """Лист состояния — последним перед действием игрока."""

    def build(self, state=None, action="Осматриваю лес.", **kwargs):
        state = state or _state()
        messages = kwargs.pop("messages", None) or [
            {"role": "system", "content": "Ты мастер."},
            {"role": "user", "content": "Вхожу в лес."},
            {"role": "assistant", "content": "Лес встречает тишиной."},
            {"role": "user", "content": action},
        ]
        return prepare_narration(
            messages, state, {"content": action}, kwargs.pop("check", None), kwargs.pop("result", None),
            setup_turn=kwargs.pop("setup_turn", False), party=kwargs.pop("party", {"id": "p", "revision": 1}),
            inline_state_enabled=kwargs.pop("inline_state_enabled", True),
        )[0]

    def test_sheet_is_second_to_last_and_action_is_last(self):
        messages = self.build()
        self.assertEqual(messages[-1]["role"], "user")
        self.assertEqual(messages[-1]["content"], "Осматриваю лес.")
        self.assertEqual(messages[-2]["role"], "system")
        self.assertTrue(messages[-2]["content"].startswith(STATE_NOTE))

    def test_sheet_is_not_the_second_message_anymore(self):
        messages = self.build()
        self.assertFalse(messages[1]["content"].startswith(STATE_NOTE))
        self.assertEqual(messages[0]["role"], "system")

    def test_sheet_is_the_only_state_message(self):
        self.assertEqual(len(_sheet(self.build())), 1)

    def test_sheet_comes_after_the_dialogue_not_before_it(self):
        messages = self.build()
        roles = [m["role"] for m in messages]
        self.assertEqual(roles, ["system", "user", "assistant", "system", "user"])

    def test_sheet_is_placed_even_without_a_system_prompt(self):
        messages = self.build(messages=[{"role": "user", "content": "Осматриваю лес."}])
        self.assertEqual([m["role"] for m in messages], ["system", "system", "user"])
        self.assertTrue(messages[1]["content"].startswith(STATE_NOTE))

    def test_solo_path_without_party_keeps_the_same_order(self):
        messages = self.build(party=None, inline_state_enabled=False)
        self.assertTrue(messages[-2]["content"].startswith(STATE_NOTE))
        self.assertEqual(messages[-1]["content"], "Осматриваю лес.")

    def test_setup_turn_uses_setup_note_and_still_comes_last(self):
        state = _state()
        state.pop("race")
        state.pop("class")
        messages = self.build(state=state, setup_turn=True)
        self.assertTrue(messages[-2]["content"].startswith(STATE_NOTE_SETUP))
        self.assertEqual(messages[-1]["content"], "Осматриваю лес.")

    def test_inline_protocol_prompt_does_not_contain_the_sheet(self):
        messages = self.build()
        self.assertNotIn("ЛИСТ ПЕРЕД ХОДОМ ИГРОКА", messages[0]["content"])
        self.assertIn("[[STATE_DELTA]]", messages[0]["content"])


class SheetContentTest(unittest.TestCase):
    """Лист несёт актуальные числа движка, а не прошлую прозу мастера."""

    def build(self, state=None, **kwargs):
        state = state or _state()
        return prepare_narration(
            [{"role": "system", "content": "Ты мастер."},
             {"role": "user", "content": "Беру у торговца фонарь."}],
            state, {"content": "Беру у торговца фонарь."}, None, None,
            setup_turn=False, party={"id": "p", "revision": 1}, inline_state_enabled=True,
        )[0]

    def test_sheet_has_the_numbers_from_the_state(self):
        sheet = _sheet_json(self.build())
        self.assertEqual(sheet["hp"], 9)
        self.assertEqual(sheet["max_hp"], 14)
        self.assertEqual(sheet["gold"], 3)
        self.assertEqual(sheet["silver"], 2)
        self.assertEqual(sheet["name"], "Лис")

    def test_sheet_shows_the_committed_change_not_the_old_number(self):
        state = _state(hp=4, gold=11)
        sheet = _sheet_json(self.build(state))
        self.assertEqual(sheet["hp"], 4)
        self.assertEqual(sheet["gold"], 11)

    def test_sheet_carries_inventory_and_equipment(self):
        state = _state(inventory=[{"id": "i1", "name": "Фонарь", "quantity": 1}],
                       weapon_in_hand="Топор", armor_equipped="Кожаная броня",
                       shield_equipped="Щит")
        sheet = _sheet_json(self.build(state))
        self.assertEqual([item["name"] for item in sheet["inventory"]], ["Фонарь"])
        self.assertEqual(sheet["weapon_in_hand"], "Топор")
        self.assertEqual(sheet["armor_equipped"], "Кожаная броня")
        self.assertEqual(sheet["shield_equipped"], "Щит")

    def test_sheet_carries_turn_results(self):
        result = {"expr": "1d20", "total": 14, "success": True,
                  "check": {"kind": "check", "title": "Заметить следы"}}
        messages = prepare_narration(
            [{"role": "system", "content": "Ты мастер."},
             {"role": "user", "content": "Иду по следам."}],
            _state(), {"content": "Иду по следам."}, result["check"], result,
            setup_turn=False, party={"id": "p", "revision": 1}, inline_state_enabled=True,
        )[0]
        sheet = _sheet_json(messages)
        self.assertEqual(sheet["roll_result"]["total"], 14)
        self.assertIn("rule_effect", sheet)

    def test_state_note_wording_says_the_sheet_is_the_only_truth(self):
        self.assertIn("ЛИСТ ПЕРЕД ХОДОМ ИГРОКА", STATE_NOTE)
        self.assertIn("единственные верные", STATE_NOTE)
        self.assertIn("свой прошлый рассказ сверяй с листом", STATE_NOTE)

    def test_sheet_does_not_take_numbers_from_the_masters_prose(self):
        state = _state(hp=9, gold=3)
        messages = prepare_narration(
            [{"role": "system", "content": "Ты мастер."},
             {"role": "user", "content": "Пью зелье."},
             {"role": "assistant", "content": "Ты восстанавливаешь 50 HP и получаешь 999 золота."},
             {"role": "user", "content": "Иду дальше."}],
            state, {"content": "Иду дальше."}, None, None,
            setup_turn=False, party={"id": "p", "revision": 1}, inline_state_enabled=True,
        )[0]
        sheet = _sheet_json(messages)
        self.assertEqual(sheet["hp"], 9)
        self.assertEqual(sheet["gold"], 3)
        self.assertNotIn("999", messages[-2]["content"])


class MemoryOrderTest(unittest.TestCase):
    """_messages_with_memory не растворяет лист в системном блоке."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "", "SAVES_DIR": cls.temp.name,
            "INLINE_STATE_ENABLED": "1", "OPENAI_BASE_URL": "http://invalid.invalid"}))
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
            spec = importlib.util.spec_from_file_location("rpg_test_app_state", ROOT / "app.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
        cls.m = mod

    @classmethod
    def tearDownClass(cls):
        cls.m._SUMMARY_EXECUTOR.shutdown(wait=True)
        cls.stack.close()
        cls.temp.cleanup()

    def messages(self):
        state = _state()
        narration = prepare_narration(
            [{"role": "system", "content": "Ты мастер."},
             {"role": "user", "content": "Вхожу в лес."},
             {"role": "assistant", "content": "Лес встречает тишиной."},
             {"role": "user", "content": "Осматриваю лес."}],
            state, {"content": "Осматриваю лес."}, None, None,
            setup_turn=False, party={"id": "p", "revision": 1}, inline_state_enabled=True,
        )[0]
        return narration

    def test_sheet_stays_before_the_action(self):
        built = self.m._messages_with_memory(self.messages(), "sid-645")
        self.assertEqual(built[-1]["role"], "user")
        self.assertEqual(built[-1]["content"], "Осматриваю лес.")
        self.assertTrue(built[-2]["content"].startswith(STATE_NOTE))

    def test_sheet_is_not_in_the_system_block(self):
        built = self.m._messages_with_memory(self.messages(), "sid-645")
        self.assertEqual(built[0]["role"], "system")
        self.assertNotIn("ЛИСТ ПЕРЕД ХОДОМ ИГРОКА", built[0]["content"])

    def test_sheet_survives_when_memory_is_folded(self):
        built = self.m._messages_with_memory(self.messages(), "sid-645")
        self.assertEqual(len(_sheet(built)), 1)
        self.assertEqual([m["role"] for m in built], ["system", "user", "assistant", "system", "user"])

    def test_setup_turn_keeps_the_sheet_before_the_action(self):
        state = _state()
        state.pop("race")
        state.pop("class")
        narration = prepare_narration(
            [{"role": "system", "content": "Ты мастер."},
             {"role": "user", "content": "Создаю героя."}],
            state, {"content": "Создаю героя."}, None, None,
            setup_turn=True, party={"id": "p", "revision": 1}, inline_state_enabled=True,
        )[0]
        built = self.m._messages_with_memory(narration, "sid-645", character_setup=True)
        self.assertEqual(built[-1]["role"], "user")
        self.assertTrue(built[-2]["content"].startswith(STATE_NOTE_SETUP))


if __name__ == "__main__":
    unittest.main()
