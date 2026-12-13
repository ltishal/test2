"""Alpha 5.8: HP противника виден с первого хода боя.

Было: игрок видел HP существа только после первого попадания — а на промахе
в ответе не было ни одной цифры здоровья. Приходилось спрашивать у мастера,
сколько HP у моба, и верить ответу на слово.

Стало: движок выдаёт HP первой строкой ответа в момент завязки боя и добивает
остаток в конце раунда, если за раунд никто не попал. Цифры — из состояния,
не из прозы.
"""
import unittest
from copy import deepcopy

from engine.combat import COMBAT_PROMPT, combat_turn, enemy_roster_line, hp_label, hp_status_line
from engine.state import DEFAULT_STATE

LOCATION = "Дорога в Фандалин"


def creature(**over):
    entity = {"id": "g1", "name": "Гоблин засады", "kind": "creature", "location": LOCATION,
              "status": "active", "threat": "minor", "life_state": "alive", "hp": 8, "max_hp": 8}
    entity.update(over)
    return entity


def battle_state(entities=None):
    state = deepcopy(DEFAULT_STATE)
    state.update({
        "name": "Пук пук", "race": "человек", "class": "воин", "hp": 12, "max_hp": 12,
        "character_setup_pending": False,
        "scene": {"location": LOCATION, "time": "День 1, 10:01",
                  "participants": ["Пук пук"], "situation": "бой"},
        "world_entities": entities if entities is not None else [creature()],
    })
    return state


def roller(value):
    return lambda low, high: value


class EncounterOpeningTest(unittest.TestCase):
    """HP — первая строка ответа, до инициативы и до бросков."""

    def test_first_line_reports_enemy_hp(self):
        _, reply = combat_turn(battle_state(), "/attack", "Гоблин засады", roller=roller(4))
        self.assertEqual(reply.splitlines()[0], "Противник: «Гоблин засады» — 8/8 HP · цель.")

    def test_hp_line_goes_before_initiative(self):
        _, reply = combat_turn(battle_state(), "/attack", "Гоблин засады", roller=roller(4))
        self.assertLess(reply.index("8/8 HP"), reply.index("Инициатива:"))

    def test_hp_line_survives_a_missed_round(self):
        # Ни один удар не попал: раньше ответ не содержал ни одной цифры HP.
        _, reply = combat_turn(battle_state(), "/attack", "Гоблин засады", roller=roller(4))
        self.assertIn("Промах", reply)
        self.assertIn("Остаток HP: «Гоблин засады» — 8/8 HP.", reply)

    def test_wounded_enemy_shows_current_and_max(self):
        _, reply = combat_turn(battle_state([creature(hp=5, max_hp=10)]), "/attack",
                               "Гоблин засады", roller=roller(4))
        self.assertEqual(reply.splitlines()[0], "Противник: «Гоблин засады» — 5/10 HP · цель.")

    def test_damage_round_reports_remaining_hp_once(self):
        _, reply = combat_turn(battle_state([creature(hp=40, max_hp=40)]), "/attack",
                               "Гоблин засады", roller=roller(20))
        self.assertIn("остаётся с 20/40 HP", reply)
        self.assertNotIn("Остаток HP", reply)

    def test_broken_record_does_not_break_the_line(self):
        self.assertEqual(hp_label({"hp": 5, "max_hp": 3}), "5/5 HP")


class RosterTest(unittest.TestCase):
    """Несколько противников — у каждого своя цифра, цель помечена."""

    def test_two_enemies_are_listed_with_their_hp(self):
        enemies = [creature(id="g1", name="Гоблин", hp=12, max_hp=12),
                   creature(id="w1", name="Волк", hp=5, max_hp=10)]
        self.assertEqual(enemy_roster_line(enemies, "w1"),
                         "Противники (2): «Гоблин» — 12/12 HP; «Волк» — 5/10 HP · цель.")

    def test_remaining_line_lists_everyone(self):
        enemies = [creature(id="g1", name="Гоблин", hp=3, max_hp=12),
                   creature(id="w1", name="Волк", hp=0, max_hp=10)]
        self.assertEqual(hp_status_line(enemies), "Остаток HP: «Гоблин» — 3/12 HP; «Волк» — 0/10 HP.")

    def test_no_hp_means_no_invented_numbers(self):
        self.assertIsNone(hp_label({"name": "Тень"}))
        self.assertEqual(enemy_roster_line([{"name": "Тень"}]), "")

    def test_reply_with_extra_targets_lists_them(self):
        enemies = [creature(id="g1", name="Гоблин", hp=8, max_hp=8),
                   creature(id="w1", name="Волк", hp=9, max_hp=9)]
        _, reply = combat_turn(battle_state(enemies), "/attack", "Гоблин|Волк", roller=roller(4))
        self.assertIn("Противники (2): «Гоблин» — 8/8 HP · цель; «Волк» — 9/9 HP.", reply)


class PromptTest(unittest.TestCase):
    """Мастеру запрещено придумывать HP — только состояние."""

    def test_prompt_requires_hp_from_state(self):
        self.assertIn("combat.enemies (hp, max_hp)", COMBAT_PROMPT)
        self.assertIn("X/Y HP", COMBAT_PROMPT)

    def test_prompt_forbids_asking_the_player(self):
        self.assertIn("не заставляй игрока выяснять его самому", COMBAT_PROMPT)


if __name__ == "__main__":
    unittest.main()
