"""Alpha 6.4.2: инвентарь, энциклопедия, NPC и каталог.

Пять мест, где движок расходился с прозой:

1. Использованный одноразовый предмет оставался в инвентаре: «выпиваю зелье» —
   а зелье на месте, если модель не прислала inventory_remove.
2. Новый NPC без location не попадал ни в одну локацию: его не видели /shop,
   бой и энциклопедия.
3. У записи мира не было владельца (owner) — кому принадлежит NPC или вещь.
4. После продажи торговец не выставлял проданное обратно: выкупить было нельзя.
5. В каталоге не было топора и щита.

Плюс база обычного оружия (engine/arsenal.py): в ней только обычные предметы
без магии, а варианты — редкость, зачарование, бонус — собираются из базы
функцией make_variant() и в саму базу не пишутся.
"""
import random
import unittest
from copy import deepcopy

from engine import arsenal, equipment, turns
from engine.combat import hero_defense
from engine.state import DEFAULT_STATE, apply_state
from engine.world import merge_entities

SCENE = {'location': 'Двор заставы', 'participants': ['Гаррик'], 'goal': '', 'situation': ''}


def hero(**kw):
    state = deepcopy(DEFAULT_STATE)
    state.update(name='Лис', race='Эльф', class_='Маг')
    state['class'] = 'Маг'
    state['background'] = 'Скиталец'
    state['character_setup_pending'] = False
    state['scene'] = dict(SCENE)
    state['hp'] = state['max_hp'] = 20
    state.update(kw)
    return state


def turn(state, action, reply, delta=None):
    return apply_state([{'role': 'user', 'content': action},
                        {'role': 'assistant', 'content': reply}],
                       state, None, None, inline_delta=delta or {},
                       fetch_delta=lambda *a, **k: {})


def names(state):
    return [item.get('name') if isinstance(item, dict) else item for item in state['inventory']]


def count(state, name):
    return next((item.get('quantity', 1) for item in state['inventory']
                 if isinstance(item, dict) and item.get('name') == name), 0)


class ConsumedItemTest(unittest.TestCase):
    """Использованное списывается по подтверждённой прозе, без inventory_remove."""

    def test_used_potion_is_written_off(self):
        state = hero(inventory=[{'id': 'p1', 'name': 'Зелье лечения', 'quantity': 2}])
        state = turn(state, 'Выпиваю зелье лечения.', 'Ты выпиваешь зелье лечения, и раны затягиваются.')
        self.assertEqual(count(state, 'Зелье лечения'), 1)

    def test_last_copy_disappears(self):
        state = hero(inventory=[{'id': 'p1', 'name': 'Зелье лечения', 'quantity': 1}])
        state = turn(state, 'Выпиваю зелье лечения.', 'Ты выпиваешь зелье лечения.')
        self.assertEqual(names(state), [])

    def test_refusal_does_not_write_off(self):
        state = hero(inventory=[{'id': 'p1', 'name': 'Зелье лечения', 'quantity': 1}])
        state = turn(state, 'Не буду пить зелье лечения.', 'Ты выпиваешь зелье лечения.')
        self.assertEqual(count(state, 'Зелье лечения'), 1)

    def test_reply_without_use_does_not_write_off(self):
        state = hero(inventory=[{'id': 'p1', 'name': 'Зелье лечения', 'quantity': 1}])
        state = turn(state, 'Выпиваю зелье лечения.', 'Ты осматриваешь зелье лечения.')
        self.assertEqual(count(state, 'Зелье лечения'), 1)

    def test_conditional_reply_does_not_write_off(self):
        state = hero(inventory=[{'id': 'p1', 'name': 'Зелье лечения', 'quantity': 1}])
        state = turn(state, 'Выпиваю зелье лечения.', 'Если выпьешь зелье лечения, станет легче.')
        self.assertEqual(count(state, 'Зелье лечения'), 1)

    def test_weapon_is_not_consumed(self):
        state = hero(inventory=[{'id': 'w1', 'name': 'Топор', 'quantity': 1}])
        state = turn(state, 'Бросаю топор.', 'Ты бросаешь топор в стену.')
        self.assertEqual(count(state, 'Топор'), 1)

    def test_model_removal_is_not_doubled(self):
        state = hero(inventory=[{'id': 'p1', 'name': 'Зелье лечения', 'quantity': 2}])
        state = turn(state, 'Выпиваю зелье лечения.', 'Ты выпиваешь зелье лечения.',
                     {'inventory_remove': [{'name': 'Зелье лечения', 'quantity': 1}]})
        self.assertEqual(count(state, 'Зелье лечения'), 1)

    def test_consumable_flag_marks_any_item(self):
        state = hero(inventory=[{'id': 's1', 'name': 'Свиток с печатью', 'quantity': 1, 'consumable': True}])
        state = turn(state, 'Использую свиток с печатью.', 'Ты используешь свиток с печатью.')
        self.assertEqual(names(state), [])


class NpcLocationAndOwnerTest(unittest.TestCase):
    """Новый NPC получает локацию сцены; владелец — только с цитатой."""

    def test_new_npc_gets_scene_location(self):
        state = {'scene': {'location': 'Трактир «Кабан»'}, 'world_entities': []}
        reply = 'За стойкой стоит трактирщик Орен и вытирает кружку.'
        out = merge_entities(state, [{'kind': 'npc', 'name': 'Орен', 'role': 'трактирщик',
                                      'evidence': 'За стойкой стоит трактирщик Орен'}], reply)
        self.assertEqual(out[0]['location'], 'Трактир «Кабан»')

    def test_explicit_location_wins(self):
        state = {'scene': {'location': 'Трактир «Кабан»'}, 'world_entities': []}
        reply = 'На маяке дежурит стражник Орен.'
        out = merge_entities(state, [{'kind': 'npc', 'name': 'Орен', 'role': 'стражник',
                                      'location': 'Маяк', 'evidence': 'На маяке дежурит стражник Орен'}], reply)
        self.assertEqual(out[0]['location'], 'Маяк')

    def test_owner_is_recorded_with_evidence(self):
        state = {'scene': {'location': 'Трактир «Кабан»'}, 'world_entities': []}
        reply = 'За стойкой стоит трактирщик Орен. Он хозяин этого заведения.'
        out = merge_entities(state, [{'kind': 'npc', 'name': 'Орен', 'role': 'трактирщик',
                                      'owner': 'хозяин заведения',
                                      'evidence': 'За стойкой стоит трактирщик Орен. Он хозяин этого заведения.'}], reply)
        self.assertEqual(out[0]['owner'], 'хозяин заведения')

    def test_owner_without_grounded_evidence_is_ignored(self):
        state = {'scene': {'location': 'Трактир «Кабан»'}, 'world_entities': []}
        reply = 'За стойкой стоит трактирщик Орен и вытирает кружку.'
        out = merge_entities(state, [{'kind': 'npc', 'name': 'Орен', 'role': 'трактирщик',
                                      'owner': 'хозяин заведения',
                                      'evidence': 'Орен — хозяин всего города и тайный лорд.'}], reply)
        self.assertEqual(out, [])


class BuybackTest(unittest.TestCase):
    """Проданное торговцу возвращается в его витрину — и его можно выкупить."""

    def _state(self):
        return hero(scene={'location': 'Рынок', 'participants': ['Орен'], 'goal': '', 'situation': ''},
                    world_entities=[{'id': 'oren', 'kind': 'npc', 'name': 'Орен', 'role': 'торговец',
                                     'location': 'Рынок'}],
                    inventory=[{'id': 'd1', 'name': 'Кинжал', 'quantity': 2}],
                    silver=0, gold=0, copper=0,
                    shop_offers=[{'offer_id': 'sell-1', 'location': 'Рынок', 'item': 'Кинжал',
                                  'currency': 'silver', 'price': 2, 'stock': 2, 'direction': 'sell',
                                  'seller_id': 'oren'}])

    def test_sold_item_appears_in_shop_and_can_be_bought_back(self):
        state = self._state()
        sold, reply = turns._engine_command(state, '/sell Кинжал', None)
        self.assertIn('Продано:', reply)
        self.assertEqual(sold['silver'], 2)
        self.assertEqual(count(sold, 'Кинжал'), 1)
        back = next((offer for offer in sold['shop_offers'] if offer.get('buyback')), None)
        self.assertIsNotNone(back)
        self.assertEqual((back['item'], back['price'], back['stock'], back['direction']),
                         ('Кинжал', 2, 1, 'buy'))
        self.assertIn('обратный выкуп', turns._engine_command(sold, '/shop', None)[1])

        bought, reply = turns._engine_command(sold, '/buy Кинжал', None)
        self.assertIn('Куплено:', reply)
        self.assertEqual(count(bought, 'Кинжал'), 2)
        self.assertEqual(bought['silver'], 0)
        self.assertEqual(next(offer['stock'] for offer in bought['shop_offers'] if offer.get('buyback')), 0)

    def test_sell_offer_stock_still_decreases(self):
        state = self._state()
        sold, _ = turns._engine_command(state, '/sell Кинжал', None)
        sell = next(offer for offer in sold['shop_offers'] if offer.get('direction') == 'sell')
        self.assertEqual(sell['stock'], 1)

    def test_two_sales_raise_buyback_stock(self):
        state = self._state()
        sold, _ = turns._engine_command(state, '/sell Кинжал', None)
        sold, _ = turns._engine_command(sold, '/sell Кинжал', None)
        back = next(offer for offer in sold['shop_offers'] if offer.get('buyback'))
        self.assertEqual(back['stock'], 2)


class CatalogTest(unittest.TestCase):
    """Топор и щит — в каталоге; щит добавляет КБ и экипируется."""

    def test_axe_is_in_catalog(self):
        self.assertEqual(equipment.WEAPONS['топор'], '1d6')
        self.assertEqual(equipment.WEAPONS['боевой топор'], '1d8')
        self.assertEqual(equipment.WEAPONS['двуручный топор'], '1d12')
        self.assertEqual(equipment.weapon_spec('Топор'),
                         {'slot': 'weapon', 'dice': '1d6', 'element': 'physical', 'stat': 'str'})

    def test_shield_is_in_catalog(self):
        self.assertEqual(equipment.item_spec({}, 'щит'), {'slot': 'shield', 'bonus': 2})

    def test_shield_adds_defense(self):
        state = hero(stats={'str': 10, 'dex': 12, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10})
        self.assertEqual(hero_defense(state), 11)
        state['inventory'] = [{'id': 'sh1', 'name': 'Щит', 'quantity': 1}]
        state['shield_equipped'] = 'Щит'
        state['shield_equipped_id'] = 'sh1'
        self.assertEqual(hero_defense(state), 13)

    def test_shield_equips_and_stacks_with_armor(self):
        state = hero(stats={'str': 10, 'dex': 12, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
                     inventory=[{'id': 'ar1', 'name': 'Кожаная броня', 'quantity': 1},
                                {'id': 'sh1', 'name': 'Щит', 'quantity': 1}])
        state, _ = turns._engine_command(state, '/equip Кожаная броня', None)
        self.assertEqual(hero_defense(state), 12)
        state, reply = turns._engine_command(state, '/equip Щит', None)
        self.assertIn('Экипировано: Щит', reply)
        self.assertEqual(state['shield_equipped'], 'Щит')
        self.assertEqual(hero_defense(state), 14)

    def test_equipped_shield_cannot_be_sold(self):
        state = hero(inventory=[{'id': 'sh1', 'name': 'Щит', 'quantity': 1}],
                     shield_equipped='Щит', shield_equipped_id='sh1',
                     scene={'location': 'Рынок', 'participants': [], 'goal': '', 'situation': ''},
                     shop_offers=[{'offer_id': 'sell-sh', 'location': 'Рынок', 'item': 'Щит',
                                   'currency': 'silver', 'price': 5, 'stock': 1, 'direction': 'sell'}])
        with self.assertRaises(ValueError) as ctx:
            turns._engine_command(state, '/sell Щит', None)
        self.assertIn('экипируйте другой', str(ctx.exception))


class WeaponBaseTest(unittest.TestCase):
    """База обычного оружия и варианты поверх неё."""

    def test_base_is_plain_weapons_only(self):
        for base_id, row in arsenal.WEAPON_BASE.items():
            with self.subTest(base=base_id):
                self.assertNotIn('rarity', row)
                self.assertNotIn('enchantment', row)
                spec = arsenal.weapon_spec_of(base_id)
                self.assertEqual(spec['element'], 'physical')
                self.assertIn('dice', spec)

    def test_catalog_is_the_base(self):
        self.assertEqual(set(equipment.WEAPONS), set(arsenal.WEAPON_BASE))
        self.assertEqual(set(equipment.ARMOR), set(arsenal.ARMOR_BASE))
        self.assertEqual(set(equipment.SHIELDS), set(arsenal.SHIELD_BASE))

    def test_plain_variant_equals_base(self):
        variant = arsenal.make_variant('топор')
        self.assertEqual(variant['name'], 'Топор')
        self.assertEqual(variant['rarity'], 'обычный')
        self.assertIsNone(variant['enchantment'])
        self.assertEqual(variant['mechanics'], arsenal.weapon_spec_of('топор'))
        self.assertEqual(variant['price'], arsenal.WEAPON_BASE['топор']['price'])

    def test_rare_fire_variant(self):
        variant = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        self.assertEqual(variant['name'], 'Топор огня +2')
        self.assertEqual(variant['mechanics'], {'slot': 'weapon', 'dice': '1d6+2',
                                                'element': 'physical', 'stat': 'str',
                                                'enchant_dice': '1d4', 'enchant_element': 'fire'})
        self.assertGreater(variant['price'], arsenal.WEAPON_BASE['топор']['price'])

    def test_bow_variant_keeps_ammo(self):
        variant = arsenal.make_variant('длинный лук', rarity='очень редкий', enchantment='молний')
        self.assertEqual(variant['mechanics']['ammo'], 'arrow')
        self.assertEqual(variant['mechanics']['stat'], 'dex')
        self.assertEqual(variant['mechanics']['element'], 'physical')
        self.assertEqual(variant['mechanics']['enchant_dice'], '1d4')
        self.assertEqual(variant['mechanics']['enchant_element'], 'lightning')
        self.assertEqual(variant['mechanics']['dice'], '1d8+3')

    def test_plain_rarity_forbids_enchantment(self):
        with self.assertRaises(ValueError):
            arsenal.make_variant('топор', rarity='обычный', enchantment='огня')

    def test_unknown_base_or_rarity(self):
        with self.assertRaises(KeyError):
            arsenal.make_variant('базука')
        with self.assertRaises(KeyError):
            arsenal.make_variant('топор', rarity='мифический')

    def test_roll_is_reproducible(self):
        first = [arsenal.roll_variant(random.Random(7))['name'] for _ in range(5)]
        second = [arsenal.roll_variant(random.Random(7))['name'] for _ in range(5)]
        self.assertEqual(first, second)

    def test_variant_named_in_prose_gets_stats_from_base(self):
        # Мастер назвал «Топор огня +2» в прозе — вариант не записан в каталог,
        # но характеристики собираются из базы и совпадают с make_variant().
        variant = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        self.assertEqual(equipment.weapon_spec(variant['name']), variant['mechanics'])
        self.assertEqual(equipment.item_spec({}, variant['name']), variant['mechanics'])

    def test_prose_variant_keeps_ammo_and_stat(self):
        self.assertEqual(equipment.weapon_spec('Длинный лук молний +3'),
                         {'slot': 'weapon', 'dice': '1d8+3', 'element': 'physical',
                          'stat': 'dex', 'ammo': 'arrow',
                          'enchant_dice': '1d4', 'enchant_element': 'lightning'})

    def test_unknown_variant_name_is_not_a_weapon(self):
        self.assertIsNone(equipment.weapon_spec('Топор-разрушитель'))
        self.assertIsNone(arsenal.parse_variant('Топор-разрушитель'))
        self.assertIsNone(arsenal.parse_variant('Топор'))

    def test_variant_equips_and_carries_element(self):
        variant = arsenal.make_variant('боевой топор', rarity='редкий', enchantment='мороза')
        state = hero(inventory=[{**variant, 'quantity': 1}])
        state, reply = turns._engine_command(state, f"/equip {variant['name']}", None)
        self.assertIn('Экипировано', reply)
        spec = equipment.equipped(state, 'weapon')
        self.assertEqual((spec['dice'], spec['element']), ('1d8+2', 'physical'))
        self.assertEqual((spec['enchant_dice'], spec['enchant_element']), ('1d4', 'cold'))
        self.assertEqual(equipment.item_spec(state, state['inventory'][0])['dice'], '1d8+2')


if __name__ == '__main__':
    unittest.main()
