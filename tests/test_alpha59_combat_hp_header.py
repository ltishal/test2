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

from engine.combat import (
    advance_combat_round, combat_action_resolved, combat_hp_header, combat_round_number,
    combat_turn,
)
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
        self.assertTrue(out[0].startswith("⚔ Бой · раунд 2"), out[0])
        self.assertIn("8/8 HP", out[0])
        self.assertTrue(out[0].endswith("\n\n"))
        self.assertEqual(out[-1], "Текст мастера")

    def test_header_names_the_round_being_played(self):
        # Подпись показывает раунд, который играется, а не последний законченный:
        # движок пишет «Раунд 1» в логе, значит следующий ход — уже второй.
        updated, _ = combat_turn(state(), "/attack", "cart", roller=roller(6))
        self.assertEqual(updated["combat"]["round"], 1)
        self.assertEqual(combat_hp_header(updated).splitlines()[0], "⚔ Бой · раунд 2")

    def test_header_advances_with_the_counter(self):
        first, _ = combat_turn(state(), "/attack", "cart", roller=roller(6))
        second, _ = combat_turn(first, "/attack", "cart", roller=roller(6))
        self.assertEqual(combat_hp_header(first).splitlines()[0], "⚔ Бой · раунд 2")
        self.assertEqual(combat_hp_header(second).splitlines()[0], "⚔ Бой · раунд 3")

    def test_round_counter_still_advances_in_state(self):
        # Подпись убрали, но счётчик жив: на нём перезарядки способностей и манёвры врага.
        first, _ = combat_turn(state(), "/attack", "cart", roller=roller(6))
        second, _ = combat_turn(first, "/attack", "cart", roller=roller(6))
        self.assertEqual(first["combat"]["round"], 1)
        self.assertEqual(second["combat"]["round"], 2)
        self.assertEqual(second["combat_rounds"], 2)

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


class MasterRoundTest(unittest.TestCase):
    """Свободный боевой ход мастера тоже раунд — счётчик обязан идти вперёд."""

    def fighting(self):
        updated, _ = combat_turn(state(two_goblins()), "/attack", "cart", roller=roller(6))
        return updated

    def test_master_round_advances_both_counters(self):
        before = self.fighting()
        after = advance_combat_round(deepcopy(before))
        self.assertEqual((before["combat"]["round"], before["combat_rounds"]), (1, 1))
        self.assertEqual((after["combat"]["round"], after["combat_rounds"]), (2, 2))
        self.assertEqual(combat_hp_header(after).splitlines()[0], "⚔ Бой · раунд 3")

    def test_talk_does_not_count_as_a_round(self):
        before = self.fighting()
        after = deepcopy(before)
        after["scene"]["situation"] = "перевожу дыхание и смотрю на второго"
        self.assertFalse(combat_action_resolved(before, after))

    def test_signed_roll_counts_as_a_round(self):
        before = self.fighting()
        self.assertTrue(combat_action_resolved(before, deepcopy(before), {"total": 12}))

    def test_damage_counts_as_a_round(self):
        before = self.fighting()
        after = deepcopy(before)
        next(entity for entity in after["world_entities"] if entity["id"] == "branch")["hp"] = 5
        self.assertTrue(combat_action_resolved(before, after))

    def test_outside_combat_nothing_moves(self):
        quiet = state()
        self.assertIsNone(combat_round_number(quiet))
        self.assertFalse(combat_action_resolved(quiet, deepcopy(quiet), {"total": 10}))
        self.assertNotIn("раунд", combat_hp_header(advance_combat_round(deepcopy(quiet))))

    def test_hero_cooldowns_tick_with_the_round(self):
        # Формула подписи из state_context: осталось = until - rounds - 1.
        before = self.fighting()
        before["ability_cooldowns"] = {"искры": before["combat_rounds"] + 2}
        after = advance_combat_round(deepcopy(before))
        remaining = lambda value: value["ability_cooldowns"]["искры"] - value["combat_rounds"] - 1
        self.assertEqual(remaining(after), remaining(before) - 1)


if __name__ == "__main__":
    unittest.main()
