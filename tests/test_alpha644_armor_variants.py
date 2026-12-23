"""Alpha 6.4.4: варианты редкости и зачарования для доспехов и щитов.

До 6.4.4 варианты (engine/arsenal.py) собирались только поверх WEAPON_BASE:
make_variant()/roll_variant() знали одну оружейную базу, parse_variant() не
признавал доспешные и щитовые имена, а конструктор прямо отклонял вариант с
slot armor/shield. Теперь вариант собирается поверх любой из трёх баз:

  * оружие — бонус поднимает кость урона, зачарование меняет стихию (как было);
  * доспех — бонус поднимает КБ, dex_cap остаётся базовым, КБ не выше 20;
  * щит   — бонус поднимает прибавку к КБ, не выше 4.

Зачарование доспеха или щита даёт тот же +1 к бонусу, что и у оружия; стихия
в имени («броня огня») — метка, а не стихийный урон. Витрина торговцев
оружием по-прежнему торгует только оружием.
"""
import random
import unittest
from copy import deepcopy

from engine import arsenal, equipment
from engine.combat import hero_defense
from engine.constructor import apply_blueprints, attach_item_blueprints, recipes
from engine.state import DEFAULT_STATE


class ArmorShieldVariantTest(unittest.TestCase):
    """make_variant/roll_variant/parse_variant работают по всем трём базам."""

    def test_plain_armor_variant_equals_base(self):
        variant = arsenal.make_variant('кожаная броня')
        self.assertEqual(variant['name'], 'Кожаная броня')
        self.assertEqual(variant['rarity'], 'обычный')
        self.assertIsNone(variant['enchantment'])
        self.assertEqual(variant['mechanics'], {'slot': 'armor', 'defense': 11, 'dex_cap': 5})
        self.assertEqual(variant['price'], arsenal.ARMOR_BASE['кожаная броня']['price'])

    def test_rare_fire_armor(self):
        variant = arsenal.make_variant('кожаная броня', rarity='редкий', enchantment='огня')
        self.assertEqual(variant['name'], 'Кожаная броня огня +2')
        self.assertEqual(variant['mechanics'], {'slot': 'armor', 'defense': 13, 'dex_cap': 5})
        self.assertEqual((variant['base'], variant['rarity'], variant['enchantment']),
                         ('кожаная броня', 'редкий', 'огня'))
        self.assertEqual(variant['price'], arsenal.ARMOR_BASE['кожаная броня']['price'] * 12 * 2)
        self.assertIn('КБ 13', variant['description'])

    def test_armor_defense_is_capped(self):
        variant = arsenal.make_variant('латы', rarity='легендарный', enchantment='огня')
        self.assertEqual(variant['mechanics'], {'slot': 'armor', 'defense': arsenal.ARMOR_DEFENSE_MAX, 'dex_cap': 0})
        self.assertEqual(variant['mechanics']['defense'], 20)

    def test_legendary_armor_without_enchantment_is_capped(self):
        variant = arsenal.make_variant('латы', rarity='легендарный')
        self.assertEqual(variant['mechanics']['defense'], 20)

    def test_armor_keeps_base_dex_cap(self):
        light = arsenal.make_variant('клёпаная кожа', rarity='очень редкий', enchantment='мороза')
        heavy = arsenal.make_variant('кольчуга', rarity='очень редкий', enchantment='мороза')
        self.assertEqual(light['mechanics'], {'slot': 'armor', 'defense': 15, 'dex_cap': 5})
        self.assertEqual(heavy['mechanics'], {'slot': 'armor', 'defense': 19, 'dex_cap': 0})

    def test_plain_shield_variant_equals_base(self):
        variant = arsenal.make_variant('щит')
        self.assertEqual(variant['name'], 'Щит')
        self.assertEqual(variant['mechanics'], {'slot': 'shield', 'bonus': 2})
        self.assertEqual(variant['price'], arsenal.SHIELD_BASE['щит']['price'])

    def test_shield_variants(self):
        rare = arsenal.make_variant('щит', rarity='редкий', enchantment='света')
        self.assertEqual(rare['name'], 'Щит света +2')
        self.assertEqual(rare['mechanics'], {'slot': 'shield', 'bonus': 4})
        legendary = arsenal.make_variant('щит', rarity='легендарный', enchantment='молний')
        self.assertEqual(legendary['mechanics']['bonus'], arsenal.SHIELD_BONUS_MAX)
        self.assertEqual(legendary['mechanics']['bonus'], 4)
        self.assertIn('+4 КБ', legendary['description'])

    def test_plain_rarity_forbids_enchantment_for_armor_and_shield(self):
        with self.assertRaises(ValueError):
            arsenal.make_variant('кожаный доспех', rarity='обычный', enchantment='огня')
        with self.assertRaises(ValueError):
            arsenal.make_variant('щит', rarity='необычный', enchantment='огня')
        with self.assertRaises(ValueError):
            arsenal.make_variant('кожаная броня', rarity='необычный', enchantment='огня')

    def test_unknown_base_is_rejected(self):
        with self.assertRaises(KeyError):
            arsenal.make_variant('кираса')
        with self.assertRaises(KeyError):
            arsenal.make_variant('кожаная броня', rarity='мифический')

    def test_base_mechanics_of_armor_and_shield(self):
        self.assertEqual(arsenal.base_mechanics('кожаная броня'), {'slot': 'armor', 'defense': 11, 'dex_cap': 5})
        self.assertEqual(arsenal.base_mechanics('щит'), {'slot': 'shield', 'bonus': 2})
        self.assertEqual(arsenal.base_kind('кожаная броня'), 'armor')
        self.assertEqual(arsenal.base_kind('щит'), 'shield')
        self.assertEqual(arsenal.base_kind('топор'), 'weapon')
        self.assertIsNone(arsenal.base_kind('кираса'))
        self.assertIsNone(arsenal.weapon_spec_of('кожаная броня'))
        self.assertIsNone(arsenal.weapon_spec_of('щит'))

    def test_roll_variant_kinds(self):
        armor = arsenal.roll_variant(random.Random(3), kind='armor')
        self.assertEqual(armor['mechanics']['slot'], 'armor')
        self.assertIn(armor['base'], arsenal.ARMOR_BASE)
        shield = arsenal.roll_variant(random.Random(3), kind='shield')
        self.assertEqual(shield['mechanics']['slot'], 'shield')
        self.assertEqual(shield['base'], 'щит')
        weapon = arsenal.roll_variant(random.Random(3))
        self.assertEqual(weapon['mechanics']['slot'], 'weapon')
        self.assertIn(weapon['base'], arsenal.WEAPON_BASE)

    def test_explicit_base_sets_the_kind(self):
        variant = arsenal.roll_variant(random.Random(3), base_id='кожаная броня',
                                       rarity='редкий', enchantment='огня')
        self.assertEqual(variant['name'], 'Кожаная броня огня +2')
        self.assertEqual(variant['mechanics'], {'slot': 'armor', 'defense': 13, 'dex_cap': 5})
        with self.assertRaises(KeyError):
            arsenal.roll_variant(random.Random(3), kind='ring')

    def test_roll_is_reproducible_for_armor(self):
        first = [arsenal.roll_variant(random.Random(11), kind='armor')['name'] for _ in range(5)]
        second = [arsenal.roll_variant(random.Random(11), kind='armor')['name'] for _ in range(5)]
        self.assertEqual(first, second)

    def test_weapon_roll_sequence_is_unchanged(self):
        # kind по умолчанию — weapon: последовательность та же, что до 6.4.4.
        names = [arsenal.roll_variant(random.Random(7))['name'] for _ in range(5)]
        self.assertEqual(names, [arsenal.roll_variant(random.Random(7))['name'] for _ in range(5)])
        for name in names:
            self.assertIn(arsenal.parse_variant(name)[0], arsenal.WEAPON_BASE)

    def test_parse_variant_understands_armor_and_shield(self):
        self.assertEqual(arsenal.parse_variant('Кожаная броня огня +2'), ('кожаная броня', 'огня', 2))
        self.assertEqual(arsenal.parse_variant('Щит света +2'), ('щит', 'света', 2))
        self.assertEqual(arsenal.parse_variant('Латы мороза +3'), ('латы', 'мороза', 3))
        self.assertIsNone(arsenal.parse_variant('Кожаная броня'))
        self.assertIsNone(arsenal.parse_variant('Щит'))
        self.assertIsNone(arsenal.parse_variant('Кираса огня +1'))
        self.assertEqual(arsenal.parse_variant('Топор огня +2'), ('топор', 'огня', 2))


class ArmorShieldEquipmentTest(unittest.TestCase):
    """Характеристики варианта по имени в прозе и в инвентаре."""

    def test_armor_variant_named_in_prose_gets_stats_from_base(self):
        variant = arsenal.make_variant('кожаная броня', rarity='редкий', enchantment='огня')
        self.assertEqual(equipment.armor_spec(variant['name']), variant['mechanics'])
        self.assertEqual(equipment.item_spec({}, variant['name']), variant['mechanics'])

    def test_shield_variant_named_in_prose_gets_stats_from_base(self):
        variant = arsenal.make_variant('щит', rarity='редкий', enchantment='света')
        self.assertEqual(equipment.shield_spec(variant['name']), variant['mechanics'])
        self.assertEqual(equipment.item_spec({}, variant['name']), variant['mechanics'])

    def test_prose_armor_variant_defense_is_capped(self):
        self.assertEqual(equipment.armor_spec('Латы мороза +4'),
                         {'slot': 'armor', 'defense': 20, 'dex_cap': 0})
        self.assertEqual(equipment.shield_spec('Щит молний +4'), {'slot': 'shield', 'bonus': 4})

    def test_base_names_still_resolve(self):
        self.assertEqual(equipment.item_spec({}, 'кожаная броня'), {'slot': 'armor', 'defense': 11, 'dex_cap': 5})
        self.assertEqual(equipment.item_spec({}, 'щит'), {'slot': 'shield', 'bonus': 2})
        self.assertEqual(equipment.item_spec({}, 'латы'), {'slot': 'armor', 'defense': 18, 'dex_cap': 0})

    def test_weapon_parser_does_not_take_armor_names(self):
        self.assertIsNone(equipment.weapon_spec('Кожаная броня огня +2'))
        self.assertIsNone(equipment.weapon_spec('Щит света +2'))

    def test_item_dict_mechanics_are_kept(self):
        variant = arsenal.make_variant('клёпаная кожа', rarity='очень редкий', enchantment='мороза')
        state = {'level': 1, 'world_entities': [], 'inventory': [variant]}
        self.assertEqual(equipment.item_spec(state, variant), variant['mechanics'])

    def test_equipped_armor_and_shield_variants_count_in_defense(self):
        armor = arsenal.make_variant('кожаная броня', rarity='редкий', enchantment='огня')
        shield = arsenal.make_variant('щит', rarity='редкий', enchantment='света')
        state = deepcopy(DEFAULT_STATE)
        state.update(stats={'str': 10, 'dex': 14, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
                     inventory=[armor, shield],
                     armor_equipped=armor['name'], armor_equipped_id=armor['id'],
                     shield_equipped=shield['name'], shield_equipped_id=shield['id'])
        self.assertEqual(equipment.equipped(state, 'armor'), {'slot': 'armor', 'defense': 13, 'dex_cap': 5})
        self.assertEqual(equipment.equipped(state, 'shield'), {'slot': 'shield', 'bonus': 4})
        self.assertEqual(equipment.shield_bonus(state), 4)
        # 13 (броня) + 2 (Ловкость 14, cap 5) + 4 (щит) = 19.
        self.assertEqual(hero_defense(state), 19)

    def test_legacy_save_with_name_only_resolves_variant(self):
        # Старое сохранение: в armor_equipped только имя варианта, предмета в сумке нет.
        state = deepcopy(DEFAULT_STATE)
        state.update(stats={'str': 10, 'dex': 12, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
                     inventory=[], armor_equipped='Кожаная броня огня +2', shield_equipped='Щит света +2')
        self.assertEqual(equipment.equipped(state, 'armor'), {'slot': 'armor', 'defense': 13, 'dex_cap': 5})
        self.assertEqual(equipment.equipped(state, 'shield'), {'slot': 'shield', 'bonus': 4})
        # 13 (броня) + 1 (Ловкость 12) + 4 (щит) = 18.
        self.assertEqual(hero_defense(state), 18)


class BlueprintArmorVariantTest(unittest.TestCase):
    """Конструктор принимает вариант доспеха и щита и собирает его из базы."""

    STORY = ('Мастер записывает проект «Кожаная броня огня +2»: редкость редкая, '
             'зачарование огня.')
    SHIELD_STORY = 'Мастер записывает проект «Щит света +2»: редкость редкая, зачарование света.'

    def record(self, name=None, story=None, **mechanics):
        name = name or 'Кожаная броня огня +2'
        story = story or self.STORY
        state = {'level': 3}
        apply_blueprints(state, [{'kind': 'item', 'name': name, 'description': 'Доспех мастера.',
                                  'mechanics': mechanics, 'evidence': story}], story)
        return state

    def test_armor_variant_is_built_from_base(self):
        state = self.record(base='кожаная броня', rarity='редкий', enchantment='огня')
        recipe, = recipes(state)
        expected = arsenal.make_variant('кожаная броня', rarity='редкий', enchantment='огня')
        self.assertEqual(recipe['mechanics'], expected['mechanics'])
        self.assertEqual(recipe['mechanics'], {'slot': 'armor', 'defense': 13, 'dex_cap': 5})
        self.assertEqual((recipe['base'], recipe['rarity'], recipe['enchantment']),
                         ('кожаная броня', 'редкий', 'огня'))

    def test_armor_base_is_inferred_from_the_name(self):
        state = self.record(rarity='редкий', enchantment='огня')
        recipe, = recipes(state)
        self.assertEqual(recipe['base'], 'кожаная броня')
        self.assertEqual(recipe['mechanics']['defense'], 13)

    def test_shield_variant_is_built_from_base(self):
        state = self.record(name='Щит света +2', story=self.SHIELD_STORY,
                            rarity='редкий', enchantment='света')
        recipe, = recipes(state)
        self.assertEqual(recipe['base'], 'щит')
        self.assertEqual(recipe['mechanics'], {'slot': 'shield', 'bonus': 4})
        self.assertEqual((recipe['rarity'], recipe['enchantment']), ('редкий', 'света'))

    def test_armor_slot_must_match_the_base(self):
        state = self.record(base='кожаная броня', slot='weapon', rarity='редкий', enchantment='огня')
        self.assertEqual(recipes(state), [])

    def test_weapon_base_with_armor_slot_is_rejected(self):
        state = self.record(name='Топор огня +2', story='Мастер записывает проект «Топор огня +2»: редкость редкая, зачарование огня.',
                            base='топор', slot='armor', rarity='редкий', enchantment='огня')
        self.assertEqual(recipes(state), [])

    def test_unknown_slot_is_rejected(self):
        state = self.record(base='кожаная броня', slot='ring', rarity='редкий', enchantment='огня')
        self.assertEqual(recipes(state), [])

    def test_defense_must_match_the_base(self):
        state = self.record(base='кожаная броня', rarity='редкий', enchantment='огня', defense=15)
        self.assertEqual(recipes(state), [])

    def test_shield_bonus_must_match_the_base(self):
        state = self.record(name='Щит света +2', story=self.SHIELD_STORY, rarity='редкий',
                            enchantment='света', bonus=2)
        self.assertEqual(recipes(state), [])

    def test_plain_rarity_forbids_enchantment_for_armor(self):
        state = self.record(base='кожаная броня', rarity='обычный', enchantment='огня')
        self.assertEqual(recipes(state), [])

    def test_item_gets_armor_variant_from_the_project(self):
        state = self.record(base='кожаная броня', rarity='редкий', enchantment='огня')
        state['inventory'] = [{'name': 'Кожаная броня огня +2', 'quantity': 1}]
        attach_item_blueprints(state)
        item, = state['inventory']
        self.assertEqual((item['rarity'], item['enchantment'], item['base']),
                         ('редкий', 'огня', 'кожаная броня'))
        self.assertEqual(item['mechanics'], arsenal.make_variant(
            'кожаная броня', rarity='редкий', enchantment='огня')['mechanics'])
        self.assertEqual(item['recipe_id'], recipes(state)[0]['id'])
        self.assertEqual(equipment.item_spec(state, item), item['mechanics'])


if __name__ == '__main__':
    unittest.main()
