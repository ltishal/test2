"""Alpha 6.4.8: чары оружия добавляют к основному кубику свой кубик урона.

«Топор огня +2» — это 1d6+2 физическим плюс отдельный 1d4 огнём. Кубик чара
живёт в mechanics (enchant_dice/enchant_element), а не в прозе игрока:
его видят мастер, обычный бой и выстрел из лука.
"""
import importlib
import os
import sys
import unittest
from copy import deepcopy
from unittest.mock import patch

import campaign
from engine import arsenal, equipment
from engine.combat import narrated_ranged_check, narrated_weapon, strike
from engine.constructor import apply_blueprints, recipes
from engine.state import DEFAULT_STATE
from engine.turns import prepare_narration

STATE_NOTE_PREFIX = "["  # лист состояния начинается с маркера


def app_roll_dice():
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                 "OPENAI_BASE_URL": "http://invalid.invalid"}):
        module = sys.modules.get("app") or importlib.import_module("app")
    return module.roll_dice


class EnchantDiceBaseTest(unittest.TestCase):
    def test_every_enchantment_has_its_own_die(self):
        for name, charm in arsenal.ENCHANTMENTS.items():
            with self.subTest(charm=name):
                self.assertEqual(charm['dice'], '1d4')
                self.assertIn(charm['element'], equipment.ELEMENTS)
                self.assertNotEqual(charm['element'], 'physical')

    def test_fire_axe_adds_fire_die(self):
        variant = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        self.assertEqual(variant['mechanics']['dice'], '1d6+2')
        self.assertEqual(variant['mechanics']['element'], 'physical')
        self.assertEqual(variant['mechanics']['enchant_dice'], '1d4')
        self.assertEqual(variant['mechanics']['enchant_element'], 'fire')
        self.assertIn('1d6+2', variant['description'])
        self.assertIn('1d4', variant['description'])
        self.assertIn('огонь', variant['description'])

    def test_plain_weapon_has_no_enchant_die(self):
        variant = arsenal.make_variant('топор')
        self.assertNotIn('enchant_dice', variant['mechanics'])
        self.assertNotIn('enchant_element', variant['mechanics'])

    def test_variant_name_restores_the_enchant_die(self):
        variant = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        self.assertEqual(equipment.weapon_spec(variant['name']), variant['mechanics'])
        self.assertEqual(equipment.item_spec({}, variant['name']), variant['mechanics'])

    def test_legacy_save_with_element_only_gets_the_enchant_die(self):
        # Старое сохранение: стихия в mechanics, отдельного кубика ещё нет.
        legacy = {'name': 'Топор огня +2', 'quantity': 1,
                  'mechanics': {'slot': 'weapon', 'dice': '1d6+2', 'element': 'fire', 'stat': 'str'}}
        spec = equipment.item_spec({'world_entities': [], 'inventory': [legacy]}, legacy)
        self.assertEqual(spec['element'], 'physical')
        self.assertEqual((spec['enchant_dice'], spec['enchant_element']), ('1d4', 'fire'))

    def test_equipment_spec_validates_enchant_die(self):
        good = {'slot': 'weapon', 'dice': '1d6+2', 'element': 'physical', 'stat': 'str',
                'enchant_dice': '1d4', 'enchant_element': 'fire'}
        self.assertEqual(equipment.equipment_spec(good), good)
        broken = [
            {**good, 'enchant_dice': 'много'},
            {**good, 'enchant_dice': '9d20'},
            {**good, 'enchant_element': 'physical'},
            {**good, 'enchant_element': 'кислота'},
            {k: v for k, v in good.items() if k != 'enchant_element'},
        ]
        for bad in broken:
            with self.subTest(bad=bad):
                self.assertIsNone(equipment.equipment_spec(bad))

    def test_constructor_keeps_the_enchant_die(self):
        story = 'Мастер выковывает «Топор огня +2» и записывает проект: редкость редкая, зачарование огня.'
        state = {'level': 3}
        apply_blueprints(state, [{'kind': 'item', 'name': 'Топор огня +2', 'description': 'Пламенный топор.',
                                  'mechanics': {'base': 'топор', 'rarity': 'редкий', 'enchantment': 'огня'},
                                  'evidence': story}], story)
        recipe, = recipes(state)
        self.assertEqual(recipe['mechanics']['dice'], '1d6+2')
        self.assertEqual((recipe['mechanics']['enchant_dice'], recipe['mechanics']['enchant_element']),
                         ('1d4', 'fire'))

    def test_damage_text_shows_both_parts(self):
        spec = equipment.weapon_spec('Топор огня +2')
        self.assertEqual(equipment.weapon_damage_text(spec), '1d6+2 + 1d4 (огонь)')
        self.assertEqual(equipment.weapon_damage_text(equipment.weapon_spec('топор')), '1d6 (физический)')
        self.assertEqual(equipment.weapon_damage_text({'slot': 'armor', 'defense': 12}), '')


class EnchantDiceCombatTest(unittest.TestCase):
    def hero(self, weapon):
        state = deepcopy(DEFAULT_STATE)
        state.update(name='Мира', race='Человек', class_='Воин', hp=30, max_hp=30,
                     stats={'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
                     scene={'location': 'Амбар'}, weapon_in_hand=weapon['name'],
                     weapon_equipped_id=weapon['id'], inventory=[{**weapon, 'quantity': 1}],
                     world_entities=[{'id': 'g', 'name': 'Гоблин', 'kind': 'creature', 'location': 'Амбар',
                                      'hp': 30, 'max_hp': 30, 'threat': 'normal',
                                      'status': 'враждебен'}])
        state.pop('class_', None)
        state['class'] = 'Воин'
        return state

    def test_strike_adds_enchant_die_to_weapon_die(self):
        ability = {'name': 'Атака: топор огня', 'dice': '1d6+2', 'element': 'physical',
                   'enchant_dice': '1d4', 'enchant_element': 'fire'}
        defender = {'name': 'Гоблин', 'hp': 20, 'max_hp': 20}
        # d20=15 (попадание), 1d6=4, 1d4=3 → 4+2 + 3 = 9.
        rolls = iter([15, 4, 3])
        log = strike({'name': 'Мира'}, defender, ability, 5, 12, {}, lambda *_: next(rolls))
        self.assertIn('Урон: 6 + 3 (огонь)', log)
        self.assertEqual(defender['hp'], 11)

    def test_resistance_applies_to_enchant_die_separately(self):
        ability = {'name': 'Атака: топор огня', 'dice': '1d6+2', 'element': 'physical',
                   'enchant_dice': '1d4', 'enchant_element': 'fire'}
        defender = {'name': 'Гоблин', 'hp': 20, 'max_hp': 20}
        rolls = iter([15, 4, 3])
        log = strike({'name': 'Мира'}, defender, ability, 5, 12, {'fire': 'resistant'},
                     lambda *_: next(rolls))
        # 6 физическим + 3 огнём / 2 = 1 → 7.
        self.assertIn('Урон: 6 + 1 (огонь)', log)
        self.assertEqual(defender['hp'], 13)

    def test_combat_turn_uses_enchant_die(self):
        weapon = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        state = self.hero(weapon)
        state['combat'] = {'target_id': 'g', 'location': 'Амбар', 'round': 1,
                           'enemy_ids': ['g'], 'initiative': [None, 'g'], 'enemy_cooldowns': {}}
        # Атака героя: d20=20, 1d6=3, 1d4=4. Гоблин: d20=1, промах.
        rolls = iter([20, 3, 4, 1])
        from engine.combat import combat_turn
        updated, log = combat_turn(state, '/attack', 'g', lambda *_: next(rolls))
        self.assertIn('Урон: 5 + 4 (огонь)', log)
        self.assertEqual(updated['world_entities'][0]['hp'], 21)

    def test_ranged_check_carries_enchant_die(self):
        state = {'scene': {'location': 'Двор'}, 'stats': {'dex': 16},
                 'inventory': ['Длинный лук молний +3'],
                 'world_entities': [{'id': 'g', 'kind': 'creature', 'name': 'Гоблин',
                                     'location': 'Двор', 'threat': 'minor', 'hp': 8, 'max_hp': 8}]}
        action = 'Стреляю в гоблина из длинного лука молний.'
        weapon = narrated_weapon(state, action)
        check = narrated_ranged_check(state, weapon, action,
                                      'Гоблин на виду. Проверка: **/roll 1d20+5**.', {'target': 'Гоблин'})
        self.assertEqual((check['ranged_dice'], check['ranged_element']), ('1d8+3', 'physical'))
        self.assertEqual((check['ranged_enchant_dice'], check['ranged_enchant_element']),
                         ('1d4', 'lightning'))


class SumDiceTest(unittest.TestCase):
    def test_formula_key_accepts_a_sum(self):
        self.assertIsNotNone(campaign.formula_key('1d6+2+1d4'))
        self.assertIsNotNone(campaign.formula_key('1d6+1d4'))
        self.assertIsNone(campaign.formula_key('1d6+'))
        self.assertEqual(campaign.formula_key('1d20+5'), (1, 20, '', 1, 5))

    def test_roll_dice_sums_weapon_and_enchant(self):
        roll = app_roll_dice()('1d6+2+1d4')
        self.assertEqual(len(roll['rolls']), 2)
        self.assertEqual(roll['total'], roll['rolls'][0] + roll['rolls'][1] + 2)
        result = campaign.roll_result(None, roll)
        self.assertEqual(result['total'], roll['total'])

    def test_roll_result_rejects_wrong_sum_dice(self):
        with self.assertRaises(ValueError):
            campaign.roll_result(None, {'expr': '1d6+2+1d4', 'rolls': [3]})
        with self.assertRaises(ValueError):
            campaign.roll_result(None, {'expr': '1d6+2+1d4', 'rolls': [3, 9]})

    def test_pending_check_accepts_sum_formula(self):
        check = campaign.pending_check('Урон топора: /roll 1d6+2+1d4.', {'kind': 'damage'})
        self.assertEqual(check['expr'], '1d6+2+1d4')

    def test_master_sees_combined_damage(self):
        weapon = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        state = deepcopy(DEFAULT_STATE)
        state.update(name='Мира', race='Человек', class_='Воин', background='Солдат',
                     hp=20, max_hp=20, scene={'location': 'Амбар'},
                     weapon_in_hand=weapon['name'], weapon_equipped_id=weapon['id'],
                     inventory=[{**weapon, 'quantity': 1}])
        messages = prepare_narration(
            [{'role': 'system', 'content': 'Ты мастер.'}, {'role': 'user', 'content': 'Смотрю топор.'}],
            state, {'content': 'Смотрю топор.'}, None, None,
            setup_turn=False, party={'id': 'p', 'revision': 1}, inline_state_enabled=True)[0]
        sheet = [m for m in messages if m.get('role') == 'system'
                 and isinstance(m.get('content'), str) and STATE_NOTE_PREFIX in m['content']][-1]
        self.assertIn('1d6+2 + 1d4 (огонь)', sheet['content'])
        self.assertIn('/roll 1d6+2+1d4', sheet['content'])


class EnchantDiceUiTest(unittest.TestCase):
    """Подсказка предмета в листе показывает урон обеих частей."""

    def test_sheet_hint_shows_both_dice_parts(self):
        from pathlib import Path
        text = (Path(__file__).resolve().parent.parent / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function weaponDamageText(spec)", text)
        self.assertIn("enchant_dice", text)
        self.assertIn("weaponDamageText(item.mechanics)", text)


if __name__ == '__main__':
    unittest.main()
