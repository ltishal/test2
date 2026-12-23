"""Alpha 6.4.0: один спасбросок от смерти — серверный.

Карточка спасброска узнаётся по флагу death_save, а не по заголовку: флаг ставит только
death_save_check(). Мастер не может назначить свой спасбросок от смерти — ни полем
pending_check (дельту отклонит validate_delta_report), ни заголовком в прозе, — а пока
герой при смерти, pending_check всегда серверная карточка: флаг, 1d20, DC 10.

Раньше карточка мастера проходила в том же ходу, где герой падал: она вставала с DC 12
(серверная сложность check/save) и без флага, а серверный спасбросок не появлялся, потому
что место уже было занято.
"""
import os
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from campaign import roll_result
from engine.death import (DEAD, DEATH_SAVE_DC, DYING, STABLE, STANDARD,
                          death_save_check, death_save_like, normalize_death_check,
                          server_death_save)
from engine.state import DEFAULT_STATE, apply_state
from engine.turn_protocol import validate_delta_report

HIT = "Стрела впивается в плечо, кровь проступает."


def no_network(*args):
    raise AssertionError("сеть в тестах не нужна")


def hero(mode=STANDARD, hp=4, max_hp=12, minute=600):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин",
                  "hp": hp, "max_hp": max_hp, "character_setup_pending": False,
                  "death_mode": mode, "world_minute": minute,
                  "scene": {"id": "s1", "location": "Дорога в Фандалин",
                            "time": "День 1, 10:00", "goal": "Отбиться от засады",
                            "participants": ["Пук пук"], "situation": "бой"},
                  "world_entities": [], "pending_check": None})
    return state


def dying(successes=0, failures=0, check=True):
    state = hero(hp=0)
    state["down"] = {"state": DYING, "since": 600,
                     "successes": successes, "failures": failures}
    if check:
        state["pending_check"] = death_save_check(state)
    return state


def gun():
    return patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                   "OPENAI_BASE_URL": "http://invalid.invalid",
                                   "SAVES_DIR": tempfile.mkdtemp(prefix="alpha640-")})


def turn(state, reply, delta=None, result=None, action="лежу на земле"):
    return apply_state([{"role": "user", "content": action},
                        {"role": "assistant", "content": reply}],
                       state, None, result, inline_delta=delta or {},
                       fetch_delta=no_network)


def card(check):
    """Что видит игрок в карточке: только значимые поля."""
    check = check if isinstance(check, dict) else {}
    return {key: check.get(key) for key in
            ("kind", "title", "dc", "expr", "death_save", "successes", "failures")}


class ProtocolRefusalTest(unittest.TestCase):
    """Мастер не назначает спасбросок от смерти ни флагом, ни заголовком."""

    def test_death_save_by_title_is_refused(self):
        clean, rejected = validate_delta_report({"pending_check": {
            "kind": "save", "title": "Спасбросок от смерти", "expr": "1d20", "dc": 15}})
        self.assertNotIn("pending_check", clean)
        self.assertTrue(any(reason.startswith("pending_check:") for reason in rejected), rejected)

    def test_death_save_by_flag_is_refused_even_under_another_title(self):
        clean, rejected = validate_delta_report({"pending_check": {
            "kind": "save", "title": "Ловкость", "expr": "1d20", "dc": 10, "death_save": True}})
        self.assertNotIn("pending_check", clean)
        self.assertTrue(any("спасбросок от смерти" in reason for reason in rejected), rejected)

    def test_refusal_is_field_level_not_whole_delta(self):
        clean, rejected = validate_delta_report({
            "hp_delta": -2, "pending_check": {"kind": "save", "title": "Спасбросок от смерти"}})
        self.assertEqual(clean, {"hp_delta": -2})
        self.assertEqual(len(rejected), 1)

    def test_ordinary_check_is_not_refused(self):
        clean, rejected = validate_delta_report({"pending_check": {
            "kind": "check", "title": "Ловкость", "expr": "1d20+2", "dc": 12}})
        self.assertIn("pending_check", clean)
        self.assertEqual(rejected, [])

    def test_death_save_helper_needs_flag_or_title(self):
        self.assertTrue(death_save_like({"death_save": True}))
        self.assertTrue(death_save_like({"title": "Спасбросок от смерти"}))
        self.assertFalse(death_save_like({"title": "Ловкость", "kind": "save"}))
        self.assertFalse(death_save_like(None))


class AliveHeroTest(unittest.TestCase):
    """У героя не при смерти карточки спасброска нет вовсе."""

    def setUp(self):
        self.env = gun()
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_flag_proposal_does_not_create_a_card(self):
        out = turn(hero(), "Идёшь дальше.",
                   {"pending_check": {"kind": "save", "title": "Спасбросок от смерти",
                                      "expr": "1d20", "dc": 10, "death_save": True}})
        self.assertIsNone(out.get("pending_check"))

    def test_prose_does_not_create_a_card(self):
        out = turn(hero(), "Спасбросок от смерти: /roll 1d20, DC 15.")
        self.assertIsNone(out.get("pending_check"))

    def test_ordinary_check_stays_for_a_living_hero(self):
        # Обычная проверка живого героя остаётся как была.
        out = turn(hero(), "Проверь Ловкость, DC 12. /roll 1d20+2.",
                   {"pending_check": {"kind": "check", "title": "Ловкость",
                                      "expr": "1d20+2", "dc": 12}})
        self.assertEqual(out["pending_check"].get("title"), "Ловкость")


class DyingCardTest(unittest.TestCase):
    """Пока герой при смерти, бросают только серверный спасбросок: флаг, 1d20, DC 10."""

    def setUp(self):
        self.env = gun()
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def assertServerCard(self, check, successes=0, failures=0):
        self.assertIsInstance(check, dict)
        self.assertIs(check.get("death_save"), True)
        self.assertEqual(check.get("dc"), DEATH_SAVE_DC)
        self.assertEqual(check.get("expr"), "1d20")
        self.assertEqual(check.get("kind"), "save")
        self.assertEqual(check.get("title"), "Спасбросок от смерти")
        self.assertEqual(check.get("successes"), successes)
        self.assertEqual(check.get("failures"), failures)
        self.assertTrue(check.get("id"))

    def test_master_card_on_the_falling_turn_is_replaced(self):
        # Герой падает в этот ход, и мастер тут же подсовывает свой спасбросок с DC 15.
        out = turn(hero(), "Стрела впивается в плечо, кровь проступает. "
                           "Спасбросок от смерти. /roll 1d20, DC 15.",
                   {"hp_delta": -8, "hp_event": HIT,
                    "pending_check": {"kind": "save", "title": "Спасбросок от смерти",
                                      "expr": "1d20", "dc": 15}})
        self.assertEqual(out["down"]["state"], DYING)
        self.assertServerCard(out["pending_check"])

    def test_master_prose_on_the_falling_turn_is_replaced(self):
        out = turn(hero(), "Стрела впивается в плечо, кровь проступает. "
                           "Спасбросок от смерти, /roll 1d20, DC 15.",
                   {"hp_delta": -8, "hp_event": HIT})
        self.assertEqual(out["down"]["state"], DYING)
        self.assertServerCard(out["pending_check"])

    def test_master_other_check_on_the_falling_turn_yields_to_death_save(self):
        out = turn(hero(), "Стрела впивается в плечо, кровь проступает. "
                           "Проверь Ловкость, DC 12. /roll 1d20+2.",
                   {"hp_delta": -8, "hp_event": HIT,
                    "pending_check": {"kind": "check", "title": "Ловкость",
                                      "expr": "1d20+2", "dc": 12}})
        self.assertEqual(out["down"]["state"], DYING)
        self.assertServerCard(out["pending_check"])

    def test_dying_hero_without_a_card_gets_the_server_one_not_the_masters(self):
        state = dying(successes=1, failures=1, check=False)
        out = turn(state, "Проверь Ловкость, DC 12. /roll 1d20+2.",
                   {"pending_check": {"kind": "check", "title": "Ловкость",
                                      "expr": "1d20+2", "dc": 12}})
        self.assertServerCard(out["pending_check"], successes=1, failures=1)

    def test_dying_hero_gets_the_server_card_from_prose_alone(self):
        state = dying(successes=1, failures=1, check=False)
        out = turn(state, "Проверь Ловкость, DC 12. /roll 1d20+2.")
        self.assertServerCard(out["pending_check"], successes=1, failures=1)

    def test_valid_server_card_keeps_its_id_on_a_quiet_turn(self):
        state = dying(successes=1, failures=1)
        known = state["pending_check"]["id"]
        out = turn(state, "Ты лежишь на земле, кровь уходит.")
        self.assertEqual(out["pending_check"]["id"], known)
        self.assertServerCard(out["pending_check"], successes=1, failures=1)

    def test_legacy_card_without_flag_is_replaced_by_the_server_card(self):
        state = dying(successes=1, failures=1, check=False)
        state["pending_check"] = {"id": "old", "kind": "save", "title": "Спасбросок от смерти",
                                  "dc": 12, "expr": "1d20", "successes": 1, "failures": 1}
        out = turn(state, "Ты лежишь.")
        self.assertServerCard(out["pending_check"], successes=1, failures=1)
        self.assertNotEqual(out["pending_check"]["id"], "old")

    def test_roll_result_counts_a_legacy_card_against_dc_10(self):
        legacy = {"id": "old", "kind": "save", "title": "Спасбросок от смерти",
                  "dc": 15, "expr": "1d20"}
        result = roll_result(legacy, {"expr": "1d20", "rolls": [11], "check_id": "old"})
        self.assertTrue(result["success"])
        self.assertEqual(result["check"]["dc"], DEATH_SAVE_DC)
        self.assertIs(result["check"]["death_save"], True)

    def test_answer_counts_against_dc_10_through_apply_state(self):
        state = dying(successes=0, failures=0)
        legacy = state["pending_check"]
        legacy = {**legacy, "dc": 15}
        legacy.pop("death_save", None)
        state["pending_check"] = legacy
        result = roll_result(legacy, {"expr": "1d20", "rolls": [11], "check_id": legacy["id"]})
        out = turn(state, "Выпало 11.",
                   result=result)
        self.assertEqual(out["down"]["successes"], 1)
        self.assertEqual(out["down"]["state"], DYING)

    def test_resolved_save_reissues_the_card_with_new_counters(self):
        state = dying(successes=0, failures=0)
        check = state["pending_check"]
        result = roll_result(check, {"expr": "1d20", "rolls": [15], "check_id": check["id"]})
        out = turn(state, "Выпало 15.", result=result)
        self.assertServerCard(out["pending_check"], successes=1, failures=0)
        self.assertNotEqual(out["pending_check"]["id"], check["id"])

    def test_failed_save_reissues_the_card_with_new_failures(self):
        state = dying(successes=0, failures=0)
        check = state["pending_check"]
        result = roll_result(check, {"expr": "1d20", "rolls": [4], "check_id": check["id"]})
        out = turn(state, "Выпало 4.", result=result)
        self.assertServerCard(out["pending_check"], successes=0, failures=1)

    def test_stable_hero_has_no_death_save_card(self):
        state = dying(successes=2, failures=0)
        check = state["pending_check"]
        result = roll_result(check, {"expr": "1d20", "rolls": [17], "check_id": check["id"]})
        out = turn(state, "Выпало 17.", result=result)
        self.assertEqual(out["down"]["state"], STABLE)
        self.assertIsNone(out.get("pending_check"))

    def test_third_failure_ends_the_saves(self):
        state = dying(successes=0, failures=2)
        check = state["pending_check"]
        result = roll_result(check, {"expr": "1d20", "rolls": [3], "check_id": check["id"]})
        out = turn(state, "Выпало 3.", result=result)
        self.assertEqual(out["down"]["state"], DEAD)
        self.assertIsNone(out.get("pending_check"))


class NormalizeDirectTest(unittest.TestCase):
    """normalize_death_check — одна точка, куда смотрит apply_state."""

    def test_server_check_predicate(self):
        state = dying()
        self.assertTrue(server_death_save(state["pending_check"], state))
        self.assertFalse(server_death_save({**state["pending_check"], "dc": 12}, state))
        self.assertFalse(server_death_save({**state["pending_check"], "death_save": 1}, state))
        self.assertFalse(server_death_save({**state["pending_check"], "title": "Ловкость"}, state))
        self.assertFalse(server_death_save(state["pending_check"], dying(successes=1)))

    def test_normalize_leaves_a_valid_card(self):
        state = dying()
        known = state["pending_check"]["id"]
        normalize_death_check(state)
        self.assertEqual(state["pending_check"]["id"], known)

    def test_normalize_puts_the_server_card_in_place_of_the_masters(self):
        state = dying(check=False)
        state["pending_check"] = {"kind": "save", "title": "Спасбросок от смерти", "dc": 3}
        normalize_death_check(state)
        self.assertIs(state["pending_check"]["death_save"], True)
        self.assertEqual(state["pending_check"]["dc"], DEATH_SAVE_DC)

    def test_normalize_clears_a_death_card_outside_dying(self):
        state = hero()
        state["pending_check"] = {"kind": "save", "title": "Спасбросок от смерти", "dc": 10}
        normalize_death_check(state)
        self.assertIsNone(state["pending_check"])

    def test_normalize_does_not_touch_an_ordinary_check(self):
        state = hero()
        state["pending_check"] = {"kind": "check", "title": "Ловкость", "dc": 12}
        normalize_death_check(state)
        self.assertEqual(state["pending_check"]["title"], "Ловкость")
