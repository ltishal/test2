"""Предмет из рук НПС и деньги за товар должны доходить до листа героя.

Раньше всё это зависело от одного поля resource_events. Модель его забывала —
и подарок, награда, патроны и оплата молча исчезали, хотя в прозе уже произошли.
"""
import unittest
from copy import deepcopy

from engine.economy import (coin_change_grounded, item_handoff, stated_item_count,
                            trade_evidence)
from engine.state import DEFAULT_STATE, apply_state

SCENE = {'location': 'Двор заставы', 'participants': ['Гаррик'], 'goal': '', 'situation': ''}


def hero(**kw):
    state = deepcopy(DEFAULT_STATE)
    state.update(name='Лис', race='Эльф')
    state['class'] = 'Маг'
    state['background'] = 'Скиталец'
    state['character_setup_pending'] = False
    state['scene'] = dict(SCENE)
    state['inventory'] = [{'id': 'bow', 'name': 'Лук', 'quantity': 1},
                          {'id': 'arrows', 'name': 'Стрелы', 'quantity': 5}]
    state['gold'], state['silver'], state['copper'] = 3, 10, 0
    state['hp'] = state['max_hp'] = 20
    state.update(kw)
    return state


def turn(state, action, reply, delta, result=None):
    return apply_state([{'role': 'user', 'content': action},
                        {'role': 'assistant', 'content': reply}],
                       state, None, result, inline_delta=delta,
                       fetch_delta=lambda *a, **k: {})


def names(state):
    return [item.get('name') if isinstance(item, dict) else item for item in state['inventory']]


def count(state, name):
    return next((item.get('quantity', 1) for item in state['inventory']
                 if isinstance(item, dict) and item.get('name') == name), 0)


class HandoffTest(unittest.TestCase):
    """Вручение читается по реплике, а не по отдельному полю модели."""

    def test_handed_over_by_the_narrator(self):
        for reply in ('Гаррик протягивает тебе кинжал с чёрной рукоятью.',
                      'Кинжал с чёрной рукоятью теперь твой.',
                      'Староста вручает серебряный медальон.'):
            with self.subTest(reply=reply):
                self.assertTrue(item_handoff('кинжал с чёрной рукоятью', reply)
                                or item_handoff('серебряный медальон', reply))

    def test_lying_on_the_table_is_not_a_handoff(self):
        # Иначе любой осмотр подвала наполнял бы инвентарь.
        for reply in ('На столе лежит кинжал с чёрной рукоятью.',
                      'Ты разглядываешь серебряный медальон.',
                      'Гаррик берёт кинжал с чёрной рукоятью и уходит.'):
            with self.subTest(reply=reply):
                self.assertFalse(item_handoff('кинжал с чёрной рукоятью', reply))

    def test_coin_payment_is_grounded_by_the_sum(self):
        self.assertTrue(coin_change_grounded('silver', 10, 5, 'Стражник берёт пять серебряных.'))
        self.assertFalse(coin_change_grounded('silver', 10, 4, 'Стражник берёт пять серебряных.'))

    def test_income_needs_a_receiving_verb(self):
        self.assertTrue(coin_change_grounded('silver', 10, 20,
                                             'Староста отсчитывает тебе десять серебряных.'))
        # «Цена — десять серебряных» это прайс, а не зачисление.
        self.assertFalse(coin_change_grounded('silver', 10, 20, 'Цена — десять серебряных.'))


class ItemReceiptTest(unittest.TestCase):
    def test_gift_without_resource_events_reaches_the_sheet(self):
        reply = 'Гаррик кивает и протягивает тебе кинжал с чёрной рукоятью.'
        state = turn(hero(), 'беру кинжал', reply,
                     {'inventory': [{'name': 'Кинжал с чёрной рукоятью', 'quantity': 1}]})
        self.assertIn('Кинжал с чёрной рукоятью', names(state))

    def test_invented_item_is_rejected(self):
        reply = 'Гаррик кивает и протягивает тебе кинжал с чёрной рукоятью.'
        state = turn(hero(), 'беру кинжал', reply,
                     {'inventory': [{'name': 'Посох пламени', 'quantity': 1}]})
        self.assertNotIn('Посох пламени', names(state))

    def test_item_from_the_codex_is_granted_even_if_the_model_forgot_inventory(self):
        # Энциклопедия уже знает предмет — значит он существует, и вручение по прозе
        # достаточно, чтобы он оказался у героя.
        entity = {'id': 'medal', 'kind': 'item', 'name': 'Серебряный медальон',
                  'location': SCENE['location'], 'description': 'Награда.'}
        state = turn(hero(world_entities=[entity]), 'забираю награду',
                     'Староста вручает тебе серебряный медальон.', {})
        self.assertIn('Серебряный медальон', names(state))

    def test_codex_item_not_mentioned_is_not_granted(self):
        entity = {'id': 'rope', 'kind': 'item', 'name': 'Верёвка',
                  'location': SCENE['location'], 'description': 'Пенька.'}
        state = turn(hero(world_entities=[entity]), 'осматриваюсь',
                     'Староста хмурится и молчит.', {})
        self.assertNotIn('Верёвка', names(state))

    def test_quest_item_reward_arrives(self):
        quest = {'id': 'q1', 'name': 'Пропавшая овца', 'status': 'active', 'current_stage': 1,
                 'stages': [{'id': 's1', 'text': 'Найти овцу', 'done': True,
                             'condition': {'event': 'visit', 'location': 'Луг'},
                             'event': {'type': 'visit', 'evidence': 'Овца нашлась.'}}],
                 'rewards': ['Серебряный медальон']}
        state = turn(hero(quests=[quest]), 'закрываю квест',
                     'Староста кивает и вручает тебе серебряный медальон.',
                     {'quests': [{'id': 'q1', 'name': 'Пропавшая овца', 'status': 'completed'}]})
        self.assertIn('Серебряный медальон', names(state))

    def test_ammo_is_spent_on_a_shot_without_a_roll(self):
        # Движок не списывал патрон (нет готовой проверки), значит правка модели — единственная.
        state = turn(hero(), 'стреляю', 'Ты натягиваешь тетиву и отпускаешь стрелу.',
                     {'inventory_remove': [{'name': 'Стрелы', 'quantity': 1}],
                      'pending_check': {'kind': 'attack', 'title': 'Выстрел',
                                        'target': 'Гоблин', 'ability': 'dex'}})
        self.assertEqual(count(state, 'Стрелы'), 4)


class WalletTest(unittest.TestCase):
    def test_payment_without_resource_events_is_deducted(self):
        state = turn(hero(), 'плачу пять серебряных',
                     'Стражник берёт пять серебряных и отступает в сторону.', {'silver': 5})
        self.assertEqual(state['silver'], 5)

    def test_payment_with_a_sum_that_is_not_in_the_text_is_ignored(self):
        state = turn(hero(), 'плачу', 'Стражник молча смотрит на тебя.', {'silver': 5})
        self.assertEqual(state['silver'], 10)

    def test_narration_cannot_credit_money(self):
        # Награду объявляет контракт квеста, а не проза: иначе «+500 золотых» в тексте
        # становились бы настоящими деньгами.
        state = turn(hero(), 'забираю награду',
                     'Староста отсчитывает тебе десять серебряных.', {'silver': 20})
        self.assertEqual(state['silver'], 10)


class PurchaseTest(unittest.TestCase):
    def shop(self):
        return hero(shop_offers=[{'offer_id': 'o1', 'location': SCENE['location'],
                                  'item': 'Кинжал', 'seller_id': 'npc1', 'price': 5,
                                  'currency': 'silver', 'stock': 3, 'direction': 'buy'}],
                    world_entities=[{'id': 'npc1', 'kind': 'npc', 'name': 'Гаррик',
                                     'role': 'торговец', 'location': SCENE['location'],
                                     'description': 'Торговец.', 'life_state': 'alive'}])

    def buy(self, delta, reply, action='покупаю кинжал'):
        return turn(self.shop(), action, reply, delta)

    def test_two_items_named_by_word_are_paid_and_delivered(self):
        reply = 'Гаррик берёт десять серебряных и протягивает тебе два кинжала.'
        state = self.buy({'purchase': {'item': 'Кинжал', 'currency': 'silver', 'price': 10,
                                       'quantity': 2, 'seller_id': 'npc1',
                                       'evidence': 'Гаррик берёт десять серебряных и протягивает тебе два кинжала.'}},
                         reply, 'покупаю два кинжала')
        self.assertEqual(state['silver'], 0)
        self.assertEqual(count(state, 'Кинжал'), 2)

    def test_unit_price_is_converted_to_the_seller_price(self):
        reply = 'Гаррик берёт десять серебряных и протягивает тебе два кинжала.'
        state = self.buy({'purchase': {'item': 'Кинжал', 'currency': 'silver', 'price': 5,
                                       'quantity': 2, 'seller_id': 'npc1',
                                       'evidence': 'Гаррик берёт десять серебряных и протягивает тебе два кинжала.'}},
                         reply, 'покупаю два кинжала')
        self.assertEqual(state['silver'], 0)
        self.assertEqual(count(state, 'Кинжал'), 2)

    def test_missing_quantity_means_one(self):
        reply = 'Гаррик берёт пять серебряных и протягивает тебе кинжал.'
        state = self.buy({'purchase': {'item': 'Кинжал', 'currency': 'silver', 'price': 5,
                                       'seller_id': 'npc1',
                                       'evidence': 'Гаррик берёт пять серебряных и протягивает тебе кинжал.'}},
                         reply)
        self.assertEqual(state['silver'], 5)
        self.assertEqual(count(state, 'Кинжал'), 1)

    def test_cancelled_deal_moves_nothing(self):
        reply = 'Покупка не состоялась. Гаррик убирает кинжал под прилавок.'
        state = self.buy({'purchase': {'item': 'Кинжал', 'currency': 'silver', 'price': 5,
                                       'seller_id': 'npc1',
                                       'evidence': 'Покупка не состоялась.'}},
                         reply)
        self.assertEqual(state['silver'], 10)
        self.assertNotIn('Кинжал', names(state))


class StatedCountTest(unittest.TestCase):
    def test_count_through_the_item_name(self):
        for text, item, expected in (('Он протягивает два кинжала.', 'Кинжал', 2),
                                     ('Ты получаешь три пайка.', 'Паёк', 3),
                                     ('Он даёт пять стрел.', 'Стрелы', 5),
                                     ('Кинжал один.', 'Кинжал', None)):
            with self.subTest(text=text):
                self.assertEqual(stated_item_count(text, item), expected)

    def test_unit_price_quote_accepts_the_total_sum(self):
        self.assertTrue(trade_evidence(
            {'item': 'Кинжал', 'currency': 'silver', 'price': 5, 'quantity': 2,
             'evidence': 'Гаррик берёт десять серебряных и протягивает тебе два кинжала.'},
            'Гаррик берёт десять серебряных и протягивает тебе два кинжала. Ты забираешь покупку.',
            quantity=2))


if __name__ == "__main__":
    unittest.main()
