"""Alpha 6.4.3: баланс мелких существ и длинная партия (много ходов подряд).

Баланс. Крыса без threat получала normal — 21 HP, Защита 12, 50 опыта — при 14 HP у героя
1 уровня. Теперь мелкое существо без threat (крыса, мышь, гоблин, паук, змея...) — minor:
8 HP, Защита 10, 25 опыта. Большие звери (волк, тролль) по-прежнему normal, а класс,
названный мастером, важнее любого вывода из имени.

Длинная партия. Сорок ходов подряд через настоящий HTTP-путь приложения (api_chat ->
коммит в SQLite -> /api/parties): состояние остаётся согласованным, сохранение
переживает перечитывание, размер состояния не растёт с каждым ходом.
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from engine.combat import VICTORY_XP, combat_turn
from engine.turn_protocol import END, START
from engine.world import THREAT_HP, combat_ready, default_threat, minor_creature

LOCATION = "Амбар"


def animal(name, **over):
    entity = {"id": "rat1", "name": name, "kind": "creature", "location": LOCATION,
              "status": "рычит", "life_state": "alive"}
    entity.update(over)
    return entity


def hero(entities):
    return {"name": "Лия", "hp": 14, "max_hp": 14, "xp": 0, "gold": 10, "silver": 0, "copper": 0,
            "scene": {"location": LOCATION}, "stats": {"dex": 14, "int": 16},
            "world_entities": entities}


class MinorCreatureThreatTest(unittest.TestCase):
    """Мелкое существо без threat — minor, а не normal."""

    def test_rat_without_threat_is_minor(self):
        self.assertEqual(default_threat(animal("Крыса")), "minor")

    def test_case_and_inflections_are_the_same_creature(self):
        for name in ("крысы", "Крысу", "крысой", "стая крыс", "Гигантская крыса",
                     "Гоблин-разведчик", "гоблины", "мышь", "Паук"):
            with self.subTest(name=name):
                self.assertEqual(default_threat(animal(name)), "minor")
        self.assertTrue(minor_creature(animal("Крыса")))
        self.assertFalse(minor_creature(animal("Волк")))

    def test_big_animals_stay_normal(self):
        for name in ("Волк", "Медведь", "Тролль", "Наёмник", ""):
            with self.subTest(name=name):
                self.assertEqual(default_threat(animal(name)), "normal")

    def test_explicit_threat_beats_the_name(self):
        self.assertEqual(default_threat(animal("Крыса", threat="normal")), "normal")
        self.assertEqual(default_threat(animal("Крыса", threat="dangerous")), "dangerous")

    def test_minor_tariff_numbers(self):
        self.assertEqual(sum(THREAT_HP["minor"]) // 2, 8)
        self.assertEqual(VICTORY_XP["minor"], 25)
        ready = animal("Крыса")
        combat_ready(ready, default_threat(ready))
        self.assertEqual((ready["threat"], ready["hp"], ready["max_hp"]), ("minor", 8, 8))

    def test_attack_on_rat_gives_eight_hp_and_minor_xp(self):
        entity = animal("Крыса", hp=1, max_hp=1)
        out, _ = combat_turn(hero([entity]), "/attack", "Крыса", roller=lambda low, high: high)
        struck = out["world_entities"][0]
        self.assertEqual((struck["threat"], struck["hp"]), ("minor", 0))
        self.assertEqual(out["xp"], VICTORY_XP["minor"])

    def test_rat_without_hp_enters_combat_as_minor(self):
        entity = animal("Крыса")
        out, _ = combat_turn(hero([entity]), "/attack", "Крыса", roller=lambda low, high: high)
        struck = out["world_entities"][0]
        self.assertEqual((struck["threat"], struck["max_hp"]), ("minor", 8))
        self.assertLessEqual(struck["hp"], struck["max_hp"])
        self.assertLess(struck["max_hp"], hero([])["max_hp"])

    def test_prompt_tells_the_master_about_minor_animals(self):
        from engine.world import WORLD_PROMPT
        self.assertIn("крыса, мышь, гоблин", WORLD_PROMPT)
        self.assertIn("minor: 8 HP", WORLD_PROMPT)


class LongPlayTest(unittest.TestCase):
    """Сорок ходов подряд через HTTP-путь приложения и SQLite-сохранение."""

    TURNS = 40
    ROTATION = (
        ("Осматриваю окрестности.", "Ты осматриваешь окрестности: всё спокойно."),
        ("Иду по улице дальше.", "Ты идёшь по улице дальше."),
        ("Прислушиваюсь к разговорам.", "Ты слышишь обычные разговоры горожан."),
    )

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
            "SAVES_DIR": cls.temp.name, "INLINE_STATE_ENABLED": "1",
            "OPENAI_BASE_URL": "http://invalid.invalid",
        }))
        spec = importlib.util.spec_from_file_location(
            "rpg_long_play_app", Path(__file__).resolve().parents[1] / "app.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        cls.m = mod

    @classmethod
    def tearDownClass(cls):
        cls.m._SUMMARY_EXECUTOR.shutdown(wait=True)
        cls.stack.close()
        cls.temp.cleanup()

    def setUp(self):
        self.m = type(self).m
        self.owner = "owner"
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, {
            **self.m.DEFAULT_STATE, "name": "Лия", "race": "человек", "class": "воин",
            "background": "Странница", "character_setup_pending": False,
            "hp": 14, "max_hp": 14, "world_minute": 540,
            "scene": {"location": "Рынок", "time": "День 1, 09:00", "participants": [],
                      "goal": "", "situation": ""},
            "world_entities": [{"id": "oren", "name": "Орен", "role": "торговец", "kind": "npc",
                                "location": "Рынок"}],
        }, [])
        self.data = {"party_id": self.party, "request_id": uuid4().hex, "revision": 0,
                     "action": {"content": self.ROTATION[0][0]}}

    # --- тот же путь, которым играет браузер: stream_narration -> commit -----------------

    def stream(self, wire):
        class FakeStream:
            def __init__(self, text):
                self.text = text

            def __iter__(self):
                yield types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(
                    finish_reason="stop", delta=types.SimpleNamespace(content=self.text))])

            def close(self):
                pass

        streams = iter([FakeStream(wire)])
        req = types.SimpleNamespace(get_json=lambda **kw: self.data, headers={}, cookies={})
        with patch.multiple(self.m, request=req, _owner=lambda: self.owner,
                            _check_presence=lambda *a, **kw: {"admitted": True},
                            _finish_chat_presence=lambda *a: None,
                            _start_stream=lambda *a, **kw: next(streams),
                            Response=lambda value, **kw: value,
                            stream_with_context=lambda value: value):
            answer = self.m.api_chat()
            return answer if isinstance(answer, str) else "".join(answer)

    def commit(self):
        with patch.multiple(self.m, _owner=lambda: self.owner,
                            _snapshot_response=lambda x: x,
                            _schedule_summary=lambda *a, **kw: None):
            return self.m._commit_party_turn(self.data)

    def script(self, index):
        action, story = self.ROTATION[index % len(self.ROTATION)]
        if index % 5 == 4:
            story += " Проходит час."
            return "Жду у прилавка.", story, {"elapsed": {"minutes": 60, "evidence": "Проходит час."}}
        return action, story, {}

    def test_long_party_keeps_state_and_saves_consistent(self):
        sizes, minutes = [], []
        for index in range(self.TURNS):
            action, story, delta = self.script(index)
            self.data.update(action={"content": action}, request_id=uuid4().hex)
            answer = self.stream(story + START + json.dumps(delta, ensure_ascii=False) + END)
            self.assertTrue(answer.endswith(self.m.TURN_COMPLETE), answer[-120:])
            saved = self.commit()
            self.assertEqual(saved, self.commit(), "повтор коммита не меняет ответ")
            self.assertEqual(saved["revision"], index + 1)
            self.data.update(revision=saved["revision"])
            state = saved["state"]
            self.assertTrue(0 <= state["hp"] <= state["max_hp"])
            self.assertGreaterEqual(state["level"], 1)
            self.assertEqual(state["name"], "Лия")
            sizes.append(len(json.dumps(state, ensure_ascii=False)))
            minutes.append(state["world_minute"])
        # Время идёт: восемь часов ожидания за сорок ходов, плюс минуты на дорогу.
        self.assertEqual(minutes[0], 540)
        self.assertGreaterEqual(minutes[-1], 540 + 8 * 60)
        self.assertLessEqual(minutes[-1], 540 + 8 * 60 + self.TURNS)
        self.assertTrue(all(b >= a for a, b in zip(minutes, minutes[1:])))
        # Размер состояния не растёт линейно: последние ходы не толще первых.
        self.assertLess(max(sizes[self.TURNS // 2:]), 40000)
        self.assertLess(max(sizes) - min(sizes), 12000)
        # Сохранение перечитывается как есть, история — по две реплики на ход.
        reloaded = self.m.PARTIES.get(self.owner, self.party)
        self.assertEqual(reloaded["state"], state)
        self.assertEqual(len(reloaded["messages"]), 2 * self.TURNS)
        self.assertEqual(reloaded["revision"], self.TURNS)

    def test_rat_meets_a_first_level_hero_at_eight_hp(self):
        rat = {"kind": "creature", "name": "Крыса", "location": "Рынок", "status": "враждебна"}
        story = "На прилавок выскакивает крыса."
        self.data["action"] = {"content": "Бью крысу."}
        self.stream(story + START + json.dumps(
            {"world_entities": [{**rat, "evidence": "На прилавок выскакивает крыса."}]},
            ensure_ascii=False) + END)
        state = self.commit()["state"]
        self.data.update(revision=1)
        from engine.combat import combat_turn as engine_attack
        out, _ = engine_attack(state, "/attack", "Крыса", roller=lambda low, high: high)
        rat_out = next(e for e in out["world_entities"] if e.get("name") == "Крыса")
        self.assertEqual(rat_out["threat"], "minor")
        self.assertEqual(rat_out["max_hp"], 8)
        self.assertLessEqual(rat_out["max_hp"], state["max_hp"] + 1)


if __name__ == "__main__":
    unittest.main()
