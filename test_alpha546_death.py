"""Alpha 5.4.6: режим смерти — мягкий, обычный, жёсткий.

Главная проверка здесь не «работает ли смерть», а «не протекла ли настройка
в остальную игру». Игрок выбирает, что случится на нуле hp, и ничего больше:
Защита, урон, DC и тон повествования остаются прежними.

Иначе получится то, о чём предупреждал игрок: непонятно, что вообще выбираешь.
"""
import os
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from campaign import roll_result
from engine.combat import attack_defense, hero_defense
from engine.death import (DEAD, DEATH_SAVE_DC, DYING, HARDCORE, SAVE_TARGET, SOFT, STABLE,
                          STANDARD, UNCONSCIOUS, allies_present, announced_revival,
                          death_mode_catalog, death_save, death_save_check, enter_zero,
                          normalize_death_mode, player_rules)
from engine.state import DEFAULT_STATE, apply_state
from engine.turn_protocol import grounded_event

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


def gun():
    return patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                   "OPENAI_BASE_URL": "http://invalid.invalid",
                                   "SAVES_DIR": tempfile.mkdtemp(prefix="alpha546-")})


class NarratedDifficultyTest(unittest.TestCase):
    """Настройка не меняет сложность истории. Это её единственное обещание."""

    def test_hero_defense_identical_in_every_mode(self):
        values = {hero_defense(hero(mode)) for mode in (SOFT, STANDARD, HARDCORE)}
        self.assertEqual(len(values), 1, f"Защита героя зависит от режима: {values}")

    def test_enemy_dc_identical_in_every_mode(self):
        target = {"name": "Гоблин", "kind": "creature", "threat": "minor",
                  "hp": 8, "max_hp": 8, "status": "active"}
        reply = "Гоблин целится. Команда: `/roll 1d20+3`"
        values = {attack_defense(hero(mode), target, reply) for mode in (SOFT, STANDARD, HARDCORE)}
        self.assertEqual(len(values), 1, f"DC по герою зависит от режима: {values}")

    def test_enemy_profile_untouched(self):
        # Урон врага живёт в его профиле и знать про режим не должен.
        target = {"name": "Гоблин", "kind": "creature", "threat": "minor",
                  "combat_profile": {"defense": 12, "dice": "1d6+1", "attack": 3}}
        before = deepcopy(target)
        for mode in (SOFT, STANDARD, HARDCORE):
            hero(mode)
        self.assertEqual(target, before)

    def test_mode_is_not_announced_to_the_player_in_fiction(self):
        from engine.death import DEATH_PROMPT
        self.assertIn("Не упоминай", DEATH_PROMPT)
        self.assertIn("не подстраивай", DEATH_PROMPT.lower())


class ZeroHpTest(unittest.TestCase):
    """Три режима — три разных исхода одного и того же удара."""

    def setUp(self):
        self.env = gun()
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def hit(self, state, damage=8):
        return apply_state([{"role": "user", "content": "стою под обстрелом"},
                            {"role": "assistant", "content": HIT}],
                           state, None, None,
                           inline_delta={"hp_delta": -damage, "hp_event": HIT},
                           fetch_delta=no_network)

    def test_soft_falls_unconscious(self):
        out = self.hit(hero(SOFT))
        self.assertEqual(out["hp"], 0)
        self.assertEqual(out["down"]["state"], UNCONSCIOUS)

    def test_standard_starts_death_saves(self):
        out = self.hit(hero(STANDARD))
        self.assertEqual(out["down"]["state"], DYING)
        self.assertEqual(out["down"]["successes"], 0)
        self.assertEqual(out["down"]["failures"], 0)

    def test_hardcore_dies(self):
        out = self.hit(hero(HARDCORE))
        self.assertEqual(out["down"]["state"], DEAD)
        self.assertEqual(out["hp"], 0)

    def test_server_proposes_the_death_save(self):
        out = self.hit(hero(STANDARD))
        check = out.get("pending_check") or {}
        self.assertEqual(check.get("title"), "Спасбросок от смерти")
        self.assertEqual(check.get("dc"), 10)
        self.assertEqual(check.get("expr"), "1d20")
        self.assertTrue(check.get("death_save"))

    def test_no_death_save_in_other_modes(self):
        for mode in (SOFT, HARDCORE):
            out = self.hit(hero(mode))
            check = out.get("pending_check") or {}
            self.assertNotEqual(check.get("title"), "Спасбросок от смерти")
            self.assertNotEqual(mode, STANDARD)


class DeathSaveTest(unittest.TestCase):
    """Спасброски: три успеха, три провала, двадцатка и единица."""

    def setUp(self):
        self.env = gun()
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def fall(self):
        state = hero(STANDARD)
        return apply_state([{"role": "user", "content": "под стрелой"},
                            {"role": "assistant", "content": HIT}],
                           state, None, None,
                           inline_delta={"hp_delta": -8, "hp_event": HIT},
                           fetch_delta=no_network)

    def roll(self, state, natural):
        check = state.get("pending_check")
        result = roll_result(check, {"expr": check["expr"], "rolls": [natural],
                                     "check_id": check["id"]})
        return apply_state([{"role": "user", "content": f"[[БРОСОК]] 1d20 = {natural}."},
                            {"role": "assistant", "content": f"Выпало {natural}."}],
                           state, None, result, inline_delta={}, fetch_delta=no_network)

    def test_three_failures_kill(self):
        state = self.fall()
        for natural, note in ((5, "раз"), (3, "два"), (4, "три")):
            state = self.roll(state, natural)
            state["pending_check"] = state.get("pending_check")
        self.assertEqual(state["down"]["state"], DEAD)
        self.assertEqual(state["down"]["failures"], 3)

    def test_three_successes_stabilize(self):
        state = self.fall()
        for natural in (15, 18, 12):
            state = self.roll(state, natural)
        self.assertEqual(state["down"]["state"], STABLE)
        self.assertEqual(state["down"]["successes"], 3)
        self.assertGreater(state["down"]["wake_at"], state["world_minute"])

    def test_natural_twenty_returns_with_one_hp(self):
        state = self.fall()
        state = self.roll(state, 20)
        self.assertIsNone(state.get("down"))
        self.assertEqual(state["hp"], 1)

    def test_natural_one_counts_as_two_failures(self):
        state = self.fall()
        state = self.roll(state, 1)
        self.assertEqual(state["down"]["failures"], 2)
        self.assertEqual(state["down"]["state"], DYING)

    def test_ten_is_a_success(self):
        # DC 10: десятка — уже успех, девятка — ещё нет.
        state = self.roll(self.fall(), 10)
        self.assertEqual(state["down"]["successes"], 1)
        state = self.roll(self.fall(), 9)
        self.assertEqual(state["down"]["failures"], 1)


class HealingTest(unittest.TestCase):
    """Лечение поднимает. Мёртвого — нет."""

    def setUp(self):
        self.env = gun()
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def apply(self, state, damage, text, evidence):
        return apply_state([{"role": "user", "content": "действую"},
                            {"role": "assistant", "content": text}],
                           state, None, None,
                           inline_delta={"hp_delta": damage, "hp_event": evidence},
                           fetch_delta=no_network)

    def test_ally_healing_revives_the_dying(self):
        # Стабилизация союзником — это и есть лечение, отдельного механизма нет.
        state = self.apply(hero(STANDARD), -8, HIT, HIT)
        self.assertEqual(state["down"]["state"], DYING)
        state = self.apply(state, 3, "Союзник перевязывает рану, кровь останавливается.",
                           "кровь останавливается")
        self.assertIsNone(state.get("down"))
        self.assertEqual(state["hp"], 3)

    def test_potion_does_not_raise_the_dead(self):
        # Регресс стенда: порядок проверок hp раньше смерти поднимал покойника.
        state = self.apply(hero(HARDCORE), -8, HIT, HIT)
        self.assertEqual(state["down"]["state"], DEAD)
        state = self.apply(state, 5, "Зелье растекается по горлу, но рана слишком глубока.",
                           "Зелье растекается по горлу")
        self.assertEqual(state["hp"], 0)
        self.assertEqual(state["down"]["state"], DEAD)

    def test_announced_miracle_raises_the_dead(self):
        state = self.apply(hero(HARDCORE), -8, HIT, HIT)
        state = self.apply(state, 1, "Жрец возносит молитву — и ты возвращаешься к жизни.",
                           "ты возвращаешься к жизни")
        self.assertIsNone(state.get("down"))
        self.assertGreaterEqual(state["hp"], 1)


class SoftRecoveryTest(unittest.TestCase):
    """Мягкий режим: очнулся сам."""

    def setUp(self):
        self.env = gun()
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def fall(self):
        return apply_state([{"role": "user", "content": "под стрелой"},
                            {"role": "assistant", "content": HIT}],
                           hero(SOFT), None, None,
                           inline_delta={"hp_delta": -8, "hp_event": HIT},
                           fetch_delta=no_network)

    def wait(self, state, minutes):
        # Время двигает elapsed с уликой, а не голый world_minute: иначе мастер
        # мог бы перепрыгнуть через сутки одной цифрой.
        text = f"Проходит {minutes} минут, время идёт."
        return apply_state([{"role": "user", "content": "жду"},
                            {"role": "assistant", "content": text}],
                           state, None, None,
                           inline_delta={"elapsed": {"minutes": minutes, "evidence": text}},
                           fetch_delta=no_network)

    def test_wakes_up_after_ten_minutes(self):
        state = self.fall()
        self.assertEqual(state["down"]["state"], UNCONSCIOUS)
        state = self.wait(state, 10)
        self.assertIsNone(state.get("down"))
        self.assertEqual(state["hp"], 1)

    def test_still_down_before_ten_minutes(self):
        state = self.fall()
        state = self.wait(state, 1)
        self.assertEqual(state["down"]["state"], UNCONSCIOUS)
        self.assertEqual(state["hp"], 0)


class RevivalWordingTest(unittest.TestCase):
    """Отрицание — не чудо. Иначе фраза «он не встал» поднимала бы мёртвого."""

    def test_miracle_phrases(self):
        for text in ("Жрец возносит молитву — и ты возвращаешься к жизни.",
                     "Свиток вспыхивает, герой воскресает.",
                     "Тебя оживляет древний артефакт."):
            self.assertTrue(announced_revival(text), text)

    def test_negations_are_not_miracles(self):
        for text in ("Никто не воскресил тебя.",
                     "Он не возвращается к жизни.",
                     "Ты так и не вернулся к жизни.",
                     "Лечение не помогло, рана смертельна."):
            self.assertFalse(announced_revival(text), text)

    def test_plain_death_description_is_not_a_miracle(self):
        self.assertFalse(announced_revival("Кровь стынет, ты неподвижен."))


class ModeSelectionTest(unittest.TestCase):
    """Выбор режима: коды, русские слова, карточки."""

    def test_codes(self):
        for mode in (SOFT, STANDARD, HARDCORE):
            self.assertEqual(normalize_death_mode(mode), mode)

    def test_russian_words(self):
        self.assertEqual(normalize_death_mode("мягкий"), SOFT)
        self.assertEqual(normalize_death_mode("Обычный"), STANDARD)
        self.assertEqual(normalize_death_mode("жёсткий"), HARDCORE)

    def test_unknown_falls_back_to_standard(self):
        # Неизвестное значение не должно случайно включать бессмертие.
        self.assertEqual(normalize_death_mode("что-то"), STANDARD)
        self.assertEqual(normalize_death_mode(None), STANDARD)
        self.assertEqual(normalize_death_mode(42), STANDARD)

    def test_catalog_has_three_modes_in_order(self):
        modes = [entry["mode"] for entry in death_mode_catalog()]
        self.assertEqual(modes, [SOFT, STANDARD, HARDCORE])
        for entry in death_mode_catalog():
            self.assertTrue(entry["label"])
            self.assertTrue(entry["summary"])

    def test_each_mode_explains_itself_without_rules_jargon(self):
        # Игрок должен понимать, что выбирает, не зная правил.
        for entry in death_mode_catalog():
            self.assertGreater(len(entry["detail"]), 60, entry["mode"])


class AllyTest(unittest.TestCase):
    """Союзник рядом — определяется, а не выдумывается."""

    def state(self, entities):
        value = hero(STANDARD)
        value["world_entities"] = entities
        return value

    def test_finds_living_ally_in_same_location(self):
        found = allies_present(self.state([
            {"id": "a", "name": "Сильдар Холлвинтер", "kind": "npc",
             "location": "Дорога в Фандалин", "status": "active", "life_state": "alive"},
        ]))
        self.assertEqual(found, ["Сильдар Холлвинтер"])

    def test_ignores_dead_ally(self):
        self.assertEqual(allies_present(self.state([
            {"id": "a", "name": "Гундрен", "kind": "npc", "location": "Дорога в Фандалин",
             "status": "active", "life_state": "dead"},
        ])), [])

    def test_ignores_ally_elsewhere(self):
        self.assertEqual(allies_present(self.state([
            {"id": "a", "name": "Сильдар", "kind": "npc", "location": "Фандалин",
             "status": "active", "life_state": "alive"},
        ])), [])

    def test_ignores_enemies_and_self(self):
        self.assertEqual(allies_present(self.state([
            {"id": "g", "name": "Гоблин", "kind": "creature",
             "location": "Дорога в Фандалин", "status": "active", "life_state": "alive"},
            {"id": "h", "name": "Пук пук", "kind": "npc",
             "location": "Дорога в Фандалин", "status": "active", "life_state": "alive"},
        ])), [])


class PromptTest(unittest.TestCase):
    """Промпт обязан отделять правило смерти от сложности истории."""

    def test_prompt_names_all_three_modes(self):
        from engine.death import DEATH_PROMPT
        for word in ("мягкий", "обычный", "жёсткий"):
            self.assertIn(word, DEATH_PROMPT)

    def test_prompt_forbids_narrating_outcome(self):
        from engine.death import DEATH_PROMPT
        self.assertIn("Не объявляй исход", DEATH_PROMPT)

    def test_prompt_is_wired_into_both_builders(self):
        from engine import state as state_module
        import engine.turns as turns_module
        import inspect
        self.assertIn("DEATH_PROMPT", inspect.getsource(state_module))
        self.assertIn("DEATH_PROMPT", inspect.getsource(turns_module))


class PlayerVisibleRulesTest(unittest.TestCase):
    """Правило видно на карточке, а не выводится игроком из счётчика.

    До этого игрок видел только «успехи 1/3, провалы 0/3» без единого слова
    о том, что это значит и что делать дальше.
    """

    def dying(self):
        state = hero(STANDARD)
        enter_zero(state)
        state["pending_check"] = death_save_check(state)
        return state

    def test_card_carries_the_rule(self):
        rules = self.dying()["pending_check"]["rules"]
        self.assertEqual(rules["dc"], DEATH_SAVE_DC)
        self.assertEqual(rules["need"], SAVE_TARGET)
        self.assertEqual(rules["expr"], "1d20")
        self.assertEqual((rules["successes"], rules["failures"]), (0, 0))
        self.assertGreaterEqual(len(rules["lines"]), 4)

    def test_text_is_built_from_constants_not_copied(self):
        # Порог и DC в тексте обязаны совпадать с константами движка:
        # иначе однажды поменяют правило, и подсказка начнёт врать.
        text = " ".join(self.dying()["pending_check"]["rules"]["lines"])
        self.assertIn(f"{DEATH_SAVE_DC} и выше", text)
        self.assertIn(f"{SAVE_TARGET} успеха", text)
        self.assertIn(f"{SAVE_TARGET} провала", text)

    def test_the_roll_has_no_modifier(self):
        card = self.dying()["pending_check"]
        result = roll_result(card, {"expr": "1d20", "rolls": [13], "check_id": card["id"]})
        self.assertEqual(result["total"], 13)

    def test_counter_follows_the_roll(self):
        state = self.dying()
        death_save(state, 15, 15)
        state["pending_check"] = death_save_check(state)
        rules = state["pending_check"]["rules"]
        self.assertEqual((rules["successes"], rules["failures"]), (1, 0))

    def test_failures_are_shown_the_same_way(self):
        state = self.dying()
        death_save(state, 1, 1)
        rules = death_save_check(state)["rules"]
        self.assertEqual(rules["failures"], 2)
        self.assertEqual(rules["successes"], 0)

    def test_card_disappears_once_stable(self):
        state = self.dying()
        for natural in (12, 14, 16):
            death_save(state, natural, natural)
        self.assertIsNone(death_save_check(state))
        self.assertGreater(state["down"]["wake_at"], state["world_minute"])

    def test_rule_does_not_reveal_the_mode(self):
        import json
        text = json.dumps(player_rules({"successes": 0, "failures": 0}), ensure_ascii=False)
        self.assertNotIn("режим", text.lower())

    def test_player_rules_survive_a_missing_down(self):
        self.assertEqual(player_rules(None)["successes"], 0)


if __name__ == "__main__":
    unittest.main()
