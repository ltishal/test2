"""Alpha 5.9: HP противников виден и в ответе движка, и в повествовании мастера.

Два разных пути хода:

* ``/attack`` уходит в ``_engine_command`` и возвращается игроку сразу, без мастера —
  цифры здоровья печатает ``engine.combat`` (``enemy_roster_line`` первым делом,
  ``hp_status_line`` в конце раунда, если урона в ответе нет);
* свободное действие в бою («бью гоблина по голове») уходит мастеру — и раньше
  в таком ответе не было ни одной цифры здоровья. Для этого пути
  ``with_combat_header`` ставит первую строку сам.

Пути взаимоисключающие (движок отдаёт ответ до вызова мастера), поэтому HP
не дублируется в одном сообщении.
"""
import unittest
from copy import deepcopy

from engine.combat import combat_hp_header, combat_turn
from engine.state import DEFAULT_STATE
from engine.turns import with_combat_header

LOCATION = "Тропа"


def state(entities=None):
    value = deepcopy(DEFAULT_STATE)
    value.update({
        "name": "Кочка", "hp": 30, "max_hp": 30, "character_setup_pending": False,
        "scene": {"location": LOCATION, "time": "День 1, 10:01",
                  "participants": ["Кочка"], "situation": "бой"},
        "world_entities": entities if entities is not None else [goblin("cart", "Гоблин у повозки")],
    })
    return value


def goblin(ident, name, hp=8):
    return {"id": ident, "name": name, "kind": "creature", "location": LOCATION,
            "status": "враждебен", "threat": "minor", "life_state": "alive",
            "hp": hp, "max_hp": 8}


def two_goblins():
    return [goblin("cart", "Гоблин у повозки"), goblin("branch", "Гоблин за ветвями")]


def roller(value):
    return lambda low, high: value


class OutsideCombatTest(unittest.TestCase):
    def test_no_header_when_nobody_fights(self):
        self.assertEqual(combat_hp_header(state()), "")

    def test_stream_untouched_when_nobody_fights(self):
        self.assertEqual(list(with_combat_header(iter(["текст"]), state())), ["текст"])


class EnginePathTest(unittest.TestCase):
    """``/attack``: HP печатает движок, мастер не вызывается."""

    def test_attack_reply_opens_with_enemy_hp(self):
        _, reply = combat_turn(state(), "/attack", "cart", roller=roller(6))
        self.assertEqual(reply.splitlines()[0],
                         "Противник: «Гоблин у повозки» — 8/8 HP · цель.")

    def test_hp_line_goes_before_initiative(self):
        _, reply = combat_turn(state(), "/attack", "cart", roller=roller(6))
        self.assertLess(reply.index("8/8 HP"), reply.index("Инициатива:"))

    def test_missed_round_still_reports_hp(self):
        # Ни один удар не попал — раньше ответ не содержал ни одной цифры здоровья.
        _, reply = combat_turn(state(two_goblins()), "/attack", "cart", roller=roller(4))
        self.assertIn("Противник", reply)
        self.assertIn("Остаток HP:", reply)
        self.assertIn("8/8 HP", reply.split("Остаток HP:")[1])


class NarrationPathTest(unittest.TestCase):
    """Свободный ход в бою: HP ставит движок перед повествованием мастера."""

    def test_header_opens_the_stream(self):
        updated, _ = combat_turn(state(), "/attack", "cart", roller=roller(6))
        out = list(with_combat_header(iter(["Текст мастера"]), updated))
        self.assertTrue(out[0].startswith("⚔ Бой · раунд 1"), out[0])
        self.assertIn("8/8 HP", out[0])
        self.assertTrue(out[0].endswith("\n\n"))
        self.assertEqual(out[-1], "Текст мастера")

    def test_header_marks_the_target(self):
        updated, _ = combat_turn(state(two_goblins()), "/attack", "branch", roller=roller(6))
        header = combat_hp_header(updated)
        self.assertIn("Гоблин за ветвями 8/8 HP · цель", header)
        self.assertNotIn("Гоблин у повозки 8/8 HP · цель", header)

    def test_header_reflects_a_defeat(self):
        updated, _ = combat_turn(state(two_goblins()), "/attack", "cart", roller=roller(20))
        header = combat_hp_header(updated)
        self.assertIn("Гоблин у повозки — повержен", header)
        self.assertIn("Гоблин за ветвями 8/8 HP", header)

    def test_header_numbers_come_from_state(self):
        entities = two_goblins()
        entities[1]["hp"] = 3
        updated, _ = combat_turn(state(entities), "/attack", "cart", roller=roller(6))
        self.assertIn("Гоблин за ветвями 3/8 HP", combat_hp_header(updated))


if __name__ == "__main__":
    unittest.main()
