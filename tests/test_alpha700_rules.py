"""Alpha 7.0.0 — свод правил мира в одном месте.

Числа мира лежали в двух модулях: сложность против существа — в campaign,
боевой профиль и опыт — в engine.combat. Пока числа приносила модель, копии
могли расходиться незаметно. Сводка хода считает часть хода сама, поэтому ей
нужен один список, по которому можно сверить и DC, и кость урона.
"""
import unittest

from engine import rules


class RulesTablesTest(unittest.TestCase):
    def test_campaign_reads_dc_from_rules(self):
        import campaign
        self.assertIs(campaign.CREATURE_DC, rules.CHECK_DC)
        self.assertEqual(campaign.CHECK_DC_BASE, rules.CHECK_DC_BASE)
        self.assertEqual(campaign.CHECK_DC_LIMIT, rules.CHECK_DC_LIMIT)
        self.assertEqual(campaign.DC_MODIFIER_LIMIT, rules.DC_MODIFIER_LIMIT)

    def test_combat_reads_profiles_and_xp_from_rules(self):
        from engine import combat
        self.assertIs(combat.PROFILES, rules.THREAT_PROFILE)
        self.assertIs(combat.VICTORY_XP, rules.VICTORY_XP)

    def test_values_did_not_move(self):
        # Ни одно число не изменилось: 7.0.0 только собрала их в один модуль.
        self.assertEqual(rules.CHECK_DC["minor"], 8)
        self.assertEqual(rules.CHECK_DC["legendary"], 18)
        self.assertEqual(rules.THREAT_PROFILE["normal"], (12, 3, "1d6+1", 8))
        self.assertEqual(rules.VICTORY_XP["civilian"], 5)
        self.assertEqual(rules.VICTORY_XP["legendary"], 400)

    def test_every_threat_has_all_three_rows(self):
        for threat in rules.THREATS:
            self.assertIn(threat, rules.CHECK_DC)
            self.assertIn(threat, rules.THREAT_PROFILE)
            self.assertIn(threat, rules.VICTORY_XP)
            self.assertIn(threat, rules.LOOT)


class CheckDcTest(unittest.TestCase):
    def test_dc_by_threat(self):
        self.assertEqual(rules.check_dc("minor"), 8)
        self.assertEqual(rules.check_dc("elite"), 16)

    def test_unknown_threat_falls_back_to_obstacle_dc(self):
        self.assertEqual(rules.check_dc(None), rules.CHECK_DC_BASE)
        self.assertEqual(rules.check_dc("нечто"), rules.CHECK_DC_BASE)
        self.assertEqual(rules.check_dc(7), rules.CHECK_DC_BASE)

    def test_scene_modifier_is_bounded(self):
        self.assertEqual(rules.check_dc("normal", 3), 13)
        self.assertEqual(rules.check_dc("normal", 99), 10 + rules.DC_MODIFIER_LIMIT)
        # поправка ограничена, а сам DC всё равно не выходит из пределов карточки
        self.assertEqual(rules.check_dc("normal", -99), rules.CHECK_DC_LIMIT[0])
        self.assertEqual(rules.check_dc("normal", "три"), 10)

    def test_dc_stays_inside_card_limits(self):
        low, high = rules.CHECK_DC_LIMIT
        self.assertEqual(rules.clamp_dc(-5), low)
        self.assertEqual(rules.clamp_dc(500), high)


class ThreatHelpersTest(unittest.TestCase):
    def test_damage_dice_by_threat(self):
        self.assertEqual(rules.damage_dice("minor"), "1d4")
        self.assertEqual(rules.damage_dice("elite"), "2d6+3")
        self.assertEqual(rules.damage_dice(None), "1d6+1")

    def test_defense_by_threat(self):
        self.assertEqual(rules.threat_defense("dangerous"), 14)
        self.assertEqual(rules.threat_defense("нет такого"), 12)

    def test_duration_known_and_unknown(self):
        self.assertEqual(rules.duration_minutes("look"), 5)
        self.assertEqual(rules.duration_minutes("travel"), 60)
        self.assertEqual(rules.duration_minutes("попрыгать"), 0)
        self.assertEqual(rules.duration_minutes(None), 0)

    def test_loot_coins(self):
        self.assertEqual(rules.loot_coins("civilian"), (0, 0, 0))
        self.assertEqual(rules.loot_coins("normal"), (0, 1, 5))
        self.assertEqual(rules.loot_coins(None), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
