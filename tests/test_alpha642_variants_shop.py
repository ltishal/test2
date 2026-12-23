"""Alpha 6.4.2: варианты из базы в конструкторе и на витрине торговцев.

Конструктор: мастер присылает base/rarity/enchantment — движок собирает кость,
стихию, бонус и цену через arsenal.make_variant(); в базу варианты не пишутся.

Торговцы: NPC-продавцы оружия (торговец, кузнец, оружейник) в текущей локации
сами выставляют три варианта из базы: улучшенный обычный, магический редкий и
магический очень редкий. Набор детерминирован (продавец + локация + день),
купленное не восстанавливается, модель не может переписать цену витрины.
"""
import unittest
from copy import deepcopy

from engine import arsenal, equipment, turns
from engine.constructor import apply_blueprints, attach_item_blueprints, recipes
from engine.economy import current_offers, merchant_restock, merge_offers
from engine.state import DEFAULT_STATE, apply_state

SCENE = {'location': 'Рынок', 'participants': ['Орен'], 'goal': '', 'situation': ''}


def hero(**kw):
    state = deepcopy(DEFAULT_STATE)
    state.update(name='Лис', race='Эльф', class_='Маг')
    state['class'] = 'Маг'
    state['background'] = 'Скиталец'
    state['character_setup_pending'] = False
    state['hp'] = state['max_hp'] = 20
    state.update(kw)
    return state


def turn(state, action, reply, delta=None):
    return apply_state([{'role': 'user', 'content': action},
                        {'role': 'assistant', 'content': reply}],
                       state, None, None, inline_delta=delta or {},
                       fetch_delta=lambda *a, **k: {})


def merchant_state(role='торговец', **kw):
    return hero(scene=dict(SCENE),
                world_entities=[{'id': 'oren', 'kind': 'npc', 'name': 'Орен', 'role': role,
                                 'location': 'Рынок'}],
                gold=10000, silver=0, copper=0, **kw)


class BlueprintVariantTest(unittest.TestCase):
    """Конструктор: редкость и зачарование собираются из базы оружия."""

    STORY = ('Мастер выковывает «Топор огня +2» и записывает проект: редкость редкая, '
             'зачарование огня.')

    def proposal(self, **mechanics):
        return {'kind': 'item', 'name': 'Топор огня +2', 'description': 'Пламенный топор.',
                'mechanics': mechanics, 'evidence': self.STORY}

    def record(self, **mechanics):
        state = {'level': 3}
        apply_blueprints(state, [self.proposal(**mechanics)], self.STORY)
        return state

    def test_variant_is_built_from_base(self):
        state = self.record(base='топор', rarity='редкий', enchantment='огня')
        recipe, = recipes(state)
        expected = arsenal.make_variant('топор', rarity='редкий', enchantment='огня')
        self.assertEqual(recipe['mechanics'], expected['mechanics'])
        self.assertEqual((recipe['base'], recipe['rarity'], recipe['enchantment']),
                         ('топор', 'редкий', 'огня'))
        self.assertEqual(recipe['mechanics']['dice'], '1d6+2')
        self.assertEqual(recipe['mechanics']['element'], 'physical')
        self.assertEqual((recipe['mechanics']['enchant_dice'], recipe['mechanics']['enchant_element']),
                         ('1d4', 'fire'))

    def test_base_is_inferred_from_the_name(self):
        state = self.record(rarity='редкий', enchantment='огня')
        recipe, = recipes(state)
        self.assertEqual(recipe['base'], 'топор')
        self.assertEqual(recipe['mechanics']['dice'], '1d6+2')

    def test_longest_base_name_wins(self):
        story = 'Мастер записывает проект «Длинный лук молний +3»: очень редкий, зачарование молний.'
        state = {'level': 3}
        apply_blueprints(state, [{'kind': 'item', 'name': 'Длинный лук молний +3',
                                  'mechanics': {'rarity': 'очень редкий', 'enchantment': 'молний'},
                                  'evidence': story}], story)
        recipe, = recipes(state)
        self.assertEqual((recipe['base'], recipe['mechanics']['dice'], recipe['mechanics']['ammo']),
                         ('длинный лук', '1d8+3', 'arrow'))

    def test_unknown_rarity_is_rejected(self):
        state = self.record(base='топор', rarity='мифический')
        self.assertEqual(recipes(state), [])

    def test_unknown_enchantment_is_rejected(self):
        state = self.record(base='топор', rarity='редкий', enchantment='льда')
        self.assertEqual(recipes(state), [])

    def test_plain_rarity_forbids_enchantment(self):
        state = self.record(base='топор', rarity='обычный', enchantment='огня')
        self.assertEqual(recipes(state), [])

    def test_dice_must_match_the_base(self):
        state = self.record(base='топор', rarity='редкий', enchantment='огня', dice='1d12')
        self.assertEqual(recipes(state), [])

    def test_armor_cannot_have_rarity(self):
        story = 'Мастер записывает проект «Кираса»: редкость редкая.'
        state = {'level': 3}
        apply_blueprints(state, [{'kind': 'item', 'name': 'Кираса',
                                  'mechanics': {'slot': 'armor', 'defense': 14, 'dex_cap': 2, 'rarity': 'редкий'},
                                  'evidence': story}], story)
        self.assertEqual(recipes(state), [])

    def test_plain_base_variant_equals_base(self):
        state = self.record(base='топор', rarity='обычный')
        recipe, = recipes(state)
        self.assertEqual(recipe['mechanics'], arsenal.weapon_spec_of('топор'))
        self.assertIsNone(recipe['enchantment'])

    def test_item_gets_rarity_and_mechanics_from_the_project(self):
        state = self.record(base='топор', rarity='редкий', enchantment='огня')
        state['inventory'] = [{'name': 'Топор огня +2', 'quantity': 1}]
        attach_item_blueprints(state)
        item, = state['inventory']
        self.assertEqual((item['rarity'], item['enchantment'], item['base']),
                         ('редкий', 'огня', 'топор'))
        self.assertEqual(item['mechanics'], arsenal.make_variant(
            'топор', rarity='редкий', enchantment='огня')['mechanics'])
        self.assertEqual(item['recipe_id'], recipes(state)[0]['id'])


class MerchantVariantTest(unittest.TestCase):
    """Торговцы оружием выставляют варианты из базы."""

    def test_merchant_stock_is_generated_from_base(self):
        state = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        offers = [offer for offer in state['shop_offers'] if offer.get('source') == 'arsenal']
        self.assertEqual(len(offers), 3)
        self.assertEqual([offer['rarity'] for offer in offers], ['необычный', 'редкий', 'очень редкий'])
        self.assertIsNone(offers[0]['enchantment'])
        for offer in offers[1:]:
            self.assertIn(offer['enchantment'], arsenal.ENCHANTMENTS)
        for offer in offers:
            variant = arsenal.make_variant(offer['base'], rarity=offer['rarity'],
                                           enchantment=offer['enchantment'])
            self.assertEqual(offer['item'], variant['name'])
            self.assertEqual(offer['mechanics'], variant['mechanics'])
            self.assertEqual(offer['seller_id'], 'oren')
            self.assertEqual(offer['location'], 'Рынок')
            self.assertEqual(offer['stock'], 1)

    def test_prices_are_in_whole_coins(self):
        state = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        for offer in state['shop_offers']:
            if offer.get('source') == 'arsenal':
                self.assertIn(offer['currency'], ('gold', 'silver', 'copper'))
                self.assertGreater(offer['price'], 0)

    def test_restock_is_stable_and_not_duplicated(self):
        state = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        again = turn(state, 'Жду.', 'Орен перебирает товар.')
        first = [(o['offer_id'], o['item']) for o in state['shop_offers'] if o.get('source') == 'arsenal']
        second = [(o['offer_id'], o['item']) for o in again['shop_offers'] if o.get('source') == 'arsenal']
        self.assertEqual(first, second)
        self.assertEqual(len(first), 3)

    def test_same_seed_gives_same_stock(self):
        left = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        right = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        self.assertEqual([o['item'] for o in left['shop_offers']],
                         [o['item'] for o in right['shop_offers']])

    def test_shop_lists_variants_and_buy_keeps_them(self):
        state = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        offer = state['shop_offers'][0]
        _, shop = turns._engine_command(state, '/shop', None)
        self.assertIn(offer['item'], shop)
        self.assertIn('Орен', shop)
        bought, reply = turns._engine_command(state, '/buy ' + offer['item'], None)
        self.assertIn('Куплено:', reply)
        item, = bought['inventory']
        self.assertEqual(item['name'], offer['item'])
        self.assertEqual(item['mechanics'], offer['mechanics'])
        self.assertEqual((item['rarity'], item['base']), (offer['rarity'], offer['base']))
        self.assertEqual(equipment.item_spec(bought, item), offer['mechanics'])
        self.assertEqual(next(o['stock'] for o in bought['shop_offers'] if o['offer_id'] == offer['offer_id']), 0)

    def test_bought_variant_stays_sold_out_after_next_turn(self):
        state = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        offer = state['shop_offers'][0]
        bought, _ = turns._engine_command(state, '/buy ' + offer['item'], None)
        later = turn(bought, 'Ухожу.', 'Орен кивает.')
        sold = next(o for o in later['shop_offers'] if o['offer_id'] == offer['offer_id'])
        self.assertEqual(sold['stock'], 0)
        self.assertEqual(len([o for o in later['shop_offers'] if o.get('source') == 'arsenal']), 3)

    def test_weapon_sellers_only(self):
        for role in ('кузнец', 'оружейник'):
            with self.subTest(role=role):
                state = turn(merchant_state(role), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
                self.assertEqual(len([o for o in state['shop_offers'] if o.get('source') == 'arsenal']), 3)
        state = turn(merchant_state('трактирщик'), 'Осматриваю прилавок.', 'Орен вытирает кружку.')
        self.assertEqual([o for o in state['shop_offers'] if o.get('source') == 'arsenal'], [])

    def test_model_cannot_rewrite_the_vendor_price(self):
        state = turn(merchant_state(), 'Осматриваю прилавок.', 'Орен раскладывает товар.')
        offer = state['shop_offers'][0]
        reply = f'Орен продаёт «{offer["item"]}» за 1 серебряный.'
        proposal = {'item': offer['item'], 'currency': 'silver', 'price': 1,
                    'seller_id': 'oren', 'stock': 1, 'evidence': reply}
        merged = merge_offers(state, [proposal], reply)
        kept = next(o for o in merged if o['offer_id'] == offer['offer_id'])
        self.assertEqual((kept['currency'], kept['price']), (offer['currency'], offer['price']))

    def test_without_location_nothing_is_added(self):
        state = {'scene': {}, 'shop_offers': [{'location': 'Рынок', 'item': 'Топор'}]}
        self.assertEqual(merchant_restock(state), [{'location': 'Рынок', 'item': 'Топор'}])
        self.assertEqual(current_offers({'scene': {}, 'shop_offers': []}), [])


if __name__ == '__main__':
    unittest.main()
