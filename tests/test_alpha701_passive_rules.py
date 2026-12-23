"""Alpha 7.0.1: пассивные способности и навыки сверены с D&D 5e (PHB 2014).

Промпт — единственное место, где заданы числа пассивок, поэтому тест сверяет
эталонные строки CHARACTER_CREATION_RULES и правило бонусов навыков в STATE-промпте
с таблицей D&D. Завышать сверх книги нельзя: Ки = уровень (не ур+Мудр),
Божественный канал и кара — со 2 уровня, у мага 2 ячейки, у колдуна 1 ячейка
и короткий отдых, кара/избранный враг не «пасс. +2», а по правилам.
"""
import unittest

from engine.state import STATE_EXTRACT_PROMPT
from engine.turns import CHARACTER_CREATION_RULES


def _line(text, prefix):
    for line in text.split("\n"):
        if line.startswith(prefix):
            return line
    raise AssertionError(f"нет строки {prefix!r}")


class PassiveClassRules(unittest.TestCase):
    def test_wizard_has_two_slots(self):
        line = _line(CHARACTER_CREATION_RULES, "МАГ:")
        self.assertIn("2 ячейки 1 круга", line)
        self.assertNotIn("3 ячейки", line)

    def test_cleric_channel_from_level_two(self):
        line = _line(CHARACTER_CREATION_RULES, "ЖРЕЦ:")
        self.assertIn("со 2 ур.", line)
        self.assertNotIn("2/короткий", line)

    def test_monk_ki_is_level_only(self):
        line = _line(CHARACTER_CREATION_RULES, "МОНАХ:")
        self.assertIn("пул = уровень", line)
        self.assertNotIn("ур+Мудр", line)
        self.assertIn("вместо обычной кости", line)

    def test_bard_inspiration_long_rest(self):
        line = _line(CHARACTER_CREATION_RULES, "БАРД:")
        self.assertIn("долгий отдых", line)
        self.assertNotIn("2/короткий", line)

    def test_paladin_smite_is_not_passive_plus_two(self):
        line = _line(CHARACTER_CREATION_RULES, "ПАЛАДИН:")
        self.assertNotIn("(пасс., +2)", line)
        self.assertIn("2d8", line)
        self.assertIn("со 2 ур.", line)

    def test_ranger_favored_enemy_advantage_not_plus_two(self):
        line = _line(CHARACTER_CREATION_RULES, "СЛЕДОПЫТ:")
        self.assertNotIn("(пасс., +2)", line)
        self.assertIn("преимущество", line)
        self.assertIn("со 2 ур.", line)

    def test_barbarian_reckless_attack_has_cost_and_level(self):
        line = _line(CHARACTER_CREATION_RULES, "ВАРВАР:")
        self.assertNotIn("Безрассудная атака (пасс.)", line)
        self.assertIn("Безрассудная атака (со 2 ур.", line)

    def test_rogue_sneak_attack_conditions(self):
        line = _line(CHARACTER_CREATION_RULES, "ПЛУТ:")
        self.assertIn("1 раз в ход", line)
        self.assertIn("преимуществе", line)
        self.assertIn("со 2 ур.", line)

    def test_warlock_slot_short_rest(self):
        line = _line(CHARACTER_CREATION_RULES, "КОЛДУН:")
        self.assertIn("1 ячейка 1 круга / короткий отдых", line)
        self.assertNotIn("2 ячейки / долгий", line)
        self.assertNotIn("Воззвание (пасс.)", line)

    def test_sorcerer_metamagic_from_level_three(self):
        line = _line(CHARACTER_CREATION_RULES, "ЧАРОДЕЙ:")
        self.assertNotIn("Метамагия (2/долгий)", line)
        self.assertIn("Метамагия (с 3 ур.", line)

    def test_druid_wild_shape_from_level_two(self):
        line = _line(CHARACTER_CREATION_RULES, "ДРУИД:")
        self.assertIn("Дикий облик (со 2 ур.", line)

    def test_fighter_has_no_invented_battle_cry(self):
        line = _line(CHARACTER_CREATION_RULES, "ВОИН:")
        self.assertNotIn("Боевой клич", line)
        self.assertIn("Второе дыхание", line)

    def test_fighter_has_fighting_style(self):
        line = _line(CHARACTER_CREATION_RULES, "ВОИН:")
        self.assertIn("Боевой стиль (пасс.", line)
        for style in ("Оборона", "Дуэлянт", "Стрельба", "Двуручное оружие", "Защита"):
            self.assertIn(style, line)

    def test_monk_has_unarmored_defense(self):
        line = _line(CHARACTER_CREATION_RULES, "МОНАХ:")
        self.assertIn("Защита без доспехов", line)
        self.assertIn("10 + мод Ловкости + мод Мудрости", line)

    def test_monk_martial_arts_can_use_dexterity(self):
        line = _line(CHARACTER_CREATION_RULES, "МОНАХ:")
        self.assertIn("Ловкость вместо Силы", line)

    def test_creation_prompt_gives_warlock_one_slot(self):
        self.assertIn("Колдун получает 1 ячейку заклинаний", CHARACTER_CREATION_RULES)

    def test_tiefling_hellish_rebuke_from_level_three(self):
        line = _line(CHARACTER_CREATION_RULES, "Тифлинг:")
        self.assertIn("с 3 ур.", line)
        self.assertNotIn("(1/долгий)", line)


class PassiveSkillsRule(unittest.TestCase):
    def test_proficiency_only_for_owned_skills(self):
        line = _line(CHARACTER_CREATION_RULES, "Первая строка —")
        self.assertIn("только к навыкам, которыми герой владеет", line)
        self.assertIn("невладеемого навыка", line)

    def test_state_prompt_same_rule(self):
        self.assertIn("только к навыкам, которыми герой владеет", STATE_EXTRACT_PROMPT)

    def test_passive_examples_are_conditional(self):
        line = _line(CHARACTER_CREATION_RULES, "🌀 Пассивные:")
        self.assertIn("Скрытая атака 1d6 (1 раз в ход", line)
        self.assertIn("тёмное зрение 18 м", line)

    def test_passive_bonus_in_state_prompt_does_not_stack(self):
        self.assertIn("не складывается сам с собой", STATE_EXTRACT_PROMPT)


if __name__ == "__main__":
    unittest.main()
