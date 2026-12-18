"""Alpha 5.4.5: улика для урона по герою сравнивается по словам.

Подтверждено на игре: гоблин-лучник попал из лука, нанеслось 4 урона, hp 12 -> 8.
Механизм работает — но работал он на честном слове пунктуации.

hp_delta применяется только с уликой hp_event, а та проверялась как точная подстрока.
В реплике «Стрела впивается в плечо, кровь проступает», в улике «Стрела впивается
в плечо.» — один знак, и 4 урона не наносились. Ход при этом выглядел успешным.

Это тот же дефект, что чинился для правок существ в 5.4.4. Здесь он опаснее:
потерянный урон по герою не виден ни игроку, ни в журнале — просто hp не изменился.
"""
import os
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from engine.state import DEFAULT_STATE, apply_state
from engine.turn_protocol import evidence_ok, grounded_event

REPLY = "Стрела впивается в плечо, кровь проступает сквозь кожу."
QUOTE = "Стрела впивается в плечо"
QUOTE_WITH_PERIOD = "Стрела впивается в плечо."


def hero(hp=12, max_hp=12):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин",
                  "hp": hp, "max_hp": max_hp, "character_setup_pending": False,
                  "scene": {"id": "s1", "location": "Дорога в Фандалин",
                            "time": "День 1, 10:01", "goal": "Отбиться от засады",
                            "participants": ["Пук пук"], "situation": "бой"},
                  "world_entities": [], "pending_check": None})
    return state


def no_network(*args):
    raise AssertionError("сеть в тестах не нужна")


class QuoteTest(unittest.TestCase):
    """Улика — цитата по словам."""

    def test_period_at_the_end_does_not_break_the_quote(self):
        # Журнальный случай: в реплике запятая, в улике точка.
        self.assertTrue(grounded_event(QUOTE_WITH_PERIOD, REPLY))
        self.assertNotIn(QUOTE_WITH_PERIOD, REPLY)

    def test_exact_quote_still_works(self):
        self.assertTrue(grounded_event(QUOTE, REPLY))

    def test_short_numeric_quote_is_kept(self):
        # Раньше хватало пяти символов, и «4 урона» проходило. Не сужаю.
        self.assertTrue(grounded_event("4 урона", "Стрела наносит 4 урона герою."))

    def test_foreign_phrase_is_rejected(self):
        self.assertFalse(grounded_event("Гоблин падает замертво", REPLY))

    def test_reordered_words_are_rejected(self):
        self.assertFalse(grounded_event("плечо впивается стрела", REPLY))

    def test_single_word_passes_only_when_verbatim(self):
        # Правило расширяющее: дословное совпадение принимается как раньше.
        self.assertTrue(evidence_ok("плечо", REPLY))
        # Но неточное сопоставление одного слова — уже не цитата.
        self.assertFalse(evidence_ok("плечом", REPLY))

    def test_short_legitimate_quote_is_not_lost(self):
        # «Показан метеор.» — два слова, и это законная улика. Регресс ловил
        # test_alpha4::test_rejected_formula_never_enters_recipe_book.
        self.assertTrue(evidence_ok("Показан метеор.", "Показан метеор. Ты видишь росчерк."))


class HeroDamageTest(unittest.TestCase):
    """Урон по герою доходит до hp."""

    def setUp(self):
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                           "OPENAI_BASE_URL": "http://invalid.invalid",
                                           "SAVES_DIR": tempfile.mkdtemp(prefix="alpha545-")})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _hit(self, delta, history=None, before=12):
        messages = list(history or []) + [
            {"role": "user", "content": "стреляю в ответ"},
            {"role": "assistant", "content": REPLY},
        ]
        return apply_state(messages, hero(before), None, None,
                           inline_delta=delta, fetch_delta=no_network)

    def test_arrow_for_four_lands(self):
        # Ровно то, что случилось в игре: 12 -> 8.
        out = self._hit({"hp_delta": -4, "hp_event": QUOTE})
        self.assertEqual(out["hp"], 8)

    def test_arrow_lands_when_quote_punctuation_differs(self):
        out = self._hit({"hp_delta": -4, "hp_event": QUOTE_WITH_PERIOD})
        self.assertEqual(out["hp"], 8, "одна точка не должна отменять урон")

    def test_delta_without_evidence_is_refused(self):
        # Без улики урон не применяется — это не регресс, а защита от выдумки.
        out = self._hit({"hp_delta": -4})
        self.assertEqual(out["hp"], 12)

    def test_delta_with_invented_evidence_is_refused(self):
        out = self._hit({"hp_delta": -4, "hp_event": "Гоблин попадает в грудь"})
        self.assertEqual(out["hp"], 12)

    def test_same_evidence_from_previous_turn_is_not_counted_twice(self):
        # Реплика два хода назад уже описывала этот урон. Повторно не применяем.
        history = [{"role": "assistant", "content": REPLY},
                   {"role": "user", "content": "иду дальше"}]
        out = self._hit({"hp_delta": -4, "hp_event": QUOTE}, history=history, before=8)
        self.assertEqual(out["hp"], 8, "старый урон не должен примениться снова")

    def test_hp_never_goes_below_zero(self):
        out = self._hit({"hp_delta": -40, "hp_event": QUOTE}, before=8)
        self.assertEqual(out["hp"], 0)

    def test_healing_lands_too(self):
        out = self._hit({"hp_delta": 5, "hp_event": QUOTE}, before=4)
        self.assertEqual(out["hp"], 9)

    def test_healing_does_not_exceed_max(self):
        out = self._hit({"hp_delta": 40, "hp_event": QUOTE}, before=4)
        self.assertEqual(out["hp"], 12)


class ZeroHitPointsTest(unittest.TestCase):
    """Герой на нуле. Фиксирую поведение, чтобы оно не менялось молча."""

    def test_hero_at_zero_is_clamped_and_carries_no_state_marker(self):
        state = hero(hp=0)
        self.assertEqual(state["hp"], 0)
        # В движке нет понятия «герой выведен из строя»: hp упирается в ноль,
        # и приключение продолжается. Это не проверка правильности, а фиксация
        # известного пробела — см. отчёт 5.4.5.
        self.assertNotIn("life_state", state)
        self.assertNotIn("dead", state)


if __name__ == "__main__":
    unittest.main()
