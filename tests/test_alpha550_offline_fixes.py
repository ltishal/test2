"""Alpha 5.4.10: ошибки, найденные независимой проверкой 5.4.6.

Каждая проверка здесь — это воспроизведение конкретного дефекта, а не
проверка «в целом работает». Дефекты такого рода возвращаются молча:
текст меняется, а условие, которое его отсекало, — нет.

  1. Герой воскресал от слова «воскресенье».
  2. Режимы смерти не работали при уроне из серверных команд и эффектов.
  3. Мастер мог напрямую записать в лист «мёртв» и любое постороннее поле.
  4. Урон лечил, а лечение калечило — подпись числа не сверялась со смыслом.
"""
import copy
import json
import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from engine.death import (DEAD, DYING, UNCONSCIOUS, announced_revival,
                          settle_zero)
from engine.effects import hp_direction_conflict
from engine.state import apply_state
from engine.turn_protocol import KNOWN_FIELDS, SERVER_OWNED
from engine.turns import commit_party_turn
from party_store import PartyStore
from tests.test_alpha547_choices import hero, no_network

HIT = "Стрела пробивает горло, кровь хлещет на снег."


class RevivalWordingTest(unittest.TestCase):
    """Ошибка №1: воскрешение по совпадению букв, а не по смыслу."""

    def test_sunday_is_not_a_miracle(self):
        # Ровно те четыре фразы, на которых герой воскресал.
        for text in ("Сегодня воскресенье.",
                     "На площади оживлённая торговля.",
                     "Жрец воскресил гоблина.",
                     "Жрец обсуждает возможность воскрешения."):
            self.assertFalse(announced_revival(text), text)

    def test_real_miracle_is_still_a_miracle(self):
        for text in ("Герой воскрешён.",
                     "Ты воскрес.",
                     "Жрец воскресил тебя.",
                     "Ты возвращаешься к жизни.",
                     "Свиток вспыхивает, герой воскресает.",
                     "Тебя оживляет древний артефакт."):
            self.assertTrue(announced_revival(text), text)

    def test_witness_is_not_the_subject(self):
        # Герой упомянут, но вернули не его.
        self.assertFalse(announced_revival("Ты видишь, как жрец воскресил гоблина."))

    def test_negation_still_blocks(self):
        self.assertFalse(announced_revival("Он не воскресает."))

    def test_hero_name_is_enough(self):
        self.assertTrue(announced_revival("Пук пук воскрешён.", "Пук пук"))

    def test_metaphor_is_not_a_revival(self):
        # Кровь оживает в жилах — образ, а не возвращение с того света.
        self.assertFalse(announced_revival("Кровь оживает в жилах."))

    def test_dead_hero_stays_dead_from_small_talk(self):
        # Сквозная проверка через состояние, а не только через функцию.
        state, _ = die(hero("hardcore", hp=4))
        self.assertEqual(state["down"]["state"], DEAD)
        after = apply_state([{"role": "user", "content": "оглядываюсь"},
                             {"role": "assistant", "content": "Сегодня воскресенье."}],
                            state, None, None, inline_delta=None,
                            fetch_delta=lambda *a, **k: {})
        self.assertEqual(after["down"]["state"], DEAD, "герой воскрес от календаря")


def die(state, delta=-9, text=HIT):
    return apply_state([{"role": "user", "content": "принимаю удар: " + text},
                        {"role": "assistant", "content": text}],
                       state, None, None,
                       inline_delta={"hp_delta": delta, "hp_event": text},
                       fetch_delta=no_network), None


class DeathModeEverywhereTest(unittest.TestCase):
    """Ошибка №2: 0 HP без статуса, если урон пришёл мимо apply_state."""

    def expected(self, mode):
        return {"soft": UNCONSCIOUS, "standard": DYING, "hardcore": DEAD}[mode]

    def test_settle_zero_uses_the_mode(self):
        for mode in ("soft", "standard", "hardcore"):
            state = hero(mode, hp=0)
            self.assertIsNone(state.get("down"))
            settled = settle_zero(state)
            self.assertEqual(settled["down"]["state"], self.expected(mode), mode)

    def test_settle_zero_leaves_living_hero_alone(self):
        state = hero("hardcore", hp=5)
        self.assertIsNone(settle_zero(state).get("down"))

    def test_settle_zero_does_not_retick_dying(self):
        # Уже начатое умирание не должно получить второй спасбросок за ход.
        state = hero("standard", hp=0)
        state["down"] = {"state": DYING, "since": 600, "successes": 1,
                         "failures": 0, "cause": "раны"}
        settled = settle_zero(state)
        self.assertEqual(settled["down"]["successes"], 1)
        self.assertEqual(settled["down"]["since"], 600)

    def test_effect_damage_produces_the_mode_state(self):
        # Яд обнуляет hp уже ПОСЛЕ решения о режиме — раньше это давало 0 без статуса.
        text = "Зелёный дым ползёт по горлу, яд разъедает жилы."
        for mode in ("soft", "standard", "hardcore"):
            state = hero(mode, hp=3)
            after = apply_state([{"role": "user", "content": "иду"},
                                 {"role": "assistant", "content": text}],
                                state, None, None,
                                inline_delta={"effects": [{"type": "damage", "target": "hero",
                                                           "amount": 9,
                                                           "evidence": "яд разъедает жилы"}],
                                              "hp_event": text},
                                fetch_delta=no_network)
            self.assertEqual(after["hp"], 0)
            self.assertEqual(after["down"]["state"], self.expected(mode), mode)

    def test_engine_command_death_is_recorded(self):
        """/attack отдаёт состояние напрямую, без apply_state.

        Именно поэтому режим смерти раньше не срабатывал: hp обнулён, а
        решения, что значит ноль, никто не принял.
        """
        store = PartyStore(os.path.join(tempfile.mkdtemp(), "p.db"))
        store.initialize()
        store.create("o", "p1", hero("hardcore", hp=9), [])
        dead = hero("hardcore", hp=0)  # бой снял hp, состояния нуля нет
        self.assertIsNone(dead.get("down"))
        store.stage("o", "p1", 0, "t1",
                    {"role": "user", "content": "/attack гоблин"},
                    {"role": "assistant", "content": "Удар.",
                     "_engine_state": dead})
        saved = commit_party_turn(store, "o", "p1", 0, "t1", inline_state_enabled=False,
                                  extract_state=no_network,
                                  schedule_summary=lambda *a, **k: None,
                                  logger=logging.getLogger("test"))
        self.assertEqual(saved["state"]["down"]["state"], DEAD)
        # И снимок для отката снят. Читаем строку напрямую: клиенту снимок
        # не отдаётся, он живёт только в базе.
        with store._connect() as db:
            raw = json.loads(db.execute("SELECT state FROM party WHERE id='p1'").fetchone()[0])
        self.assertIn("checkpoint", raw)


class ProtectedStateTest(unittest.TestCase):
    """Ошибка №3: мастер пишет в лист что угодно."""

    def test_master_cannot_kill_directly(self):
        state = hero("hardcore", hp=4)
        after = apply_state([{"role": "user", "content": "стою"},
                             {"role": "assistant", "content": "На улице тихо."}],
                            state, None, None, inline_delta=None,
                            fetch_delta=lambda *a, **k: {"down": {"state": "dead"}})
        self.assertIsNone(after.get("down"), "мастер убил героя росчерком")
        self.assertEqual(after["hp"], 4)

    def test_stray_field_does_not_land(self):
        state = hero("standard", hp=4)
        after = apply_state([{"role": "user", "content": "стою"},
                             {"role": "assistant", "content": "На улице тихо."}],
                            state, None, None, inline_delta=None,
                            fetch_delta=lambda *a, **k: {"bogus": 42})
        self.assertNotIn("bogus", after)

    def test_protected_and_unknown_are_different_sets(self):
        # Защищённое — это осознанный запрет, а не забытое поле.
        for field in ("down", "finished", "death_mode", "deaths", "rewinds",
                      "death_choice", "checkpoint"):
            self.assertIn(field, SERVER_OWNED, field)
        self.assertIn("hp_delta", KNOWN_FIELDS, "дельта HP больше не доходит")
        self.assertNotIn("hp_delta", SERVER_OWNED, "дельта HP стала серверной")

    def test_legitimate_death_still_works(self):
        # Запрет не должен мешать настоящей смерти через hp_delta.
        state, _ = die(hero("hardcore", hp=4))
        self.assertEqual(state["down"]["state"], DEAD)
        self.assertEqual(state["hp"], 0)

    def test_rejection_is_reported_not_silent(self):
        state = hero("standard", hp=4)
        after = apply_state([{"role": "user", "content": "стою"},
                             {"role": "assistant", "content": "На улице тихо."}],
                            state, None, None, inline_delta=None,
                            fetch_delta=lambda *a, **k: {"down": {"state": "dead"}})
        log = " ".join(after.get("effect_log") or [])
        self.assertIn("Отклонено", log)


class DamageDirectionTest(unittest.TestCase):
    """Ошибка №4: урон не лечит, лечение не калечит."""

    def test_conflict_detects_both_directions(self):
        self.assertTrue(hp_direction_conflict(HIT, +4))
        self.assertTrue(hp_direction_conflict("Ты залечиваешь раны.", -5))

    def test_no_conflict_when_direction_matches(self):
        self.assertFalse(hp_direction_conflict(HIT, -4))
        self.assertFalse(hp_direction_conflict("Ты залечиваешь раны.", +5))

    def test_zero_and_garbage_are_not_conflicts(self):
        for delta in (0, None, "4", 4.0):
            self.assertFalse(hp_direction_conflict(HIT, delta), repr(delta))

    def test_wound_care_is_healing(self):
        # Союзник перевязывает — это лечение, хоть там и слово «кровь».
        self.assertFalse(hp_direction_conflict(
            "Союзник перевязывает рану, кровь останавливается.", +3))

    def test_other_creature_is_not_the_hero(self):
        # «Гоблин теряет 4 HP» — теряет не герой.
        self.assertTrue(hp_direction_conflict("Ты бьёшь гоблина. Гоблин теряет 4 HP.",
                                              -4, others=["Гоблин"]))

    def test_hero_words_win_over_other_creature(self):
        self.assertFalse(hp_direction_conflict("Гоблин бьёт тебя. Ты теряешь 4 HP.",
                                               -4, others=["Гоблин"]))

    def test_arrow_cannot_heal_through_apply_state(self):
        state = hero("standard", hp=10)
        state["max_hp"] = 12
        after = apply_state([{"role": "user", "content": "стою"},
                             {"role": "assistant", "content": HIT}],
                            state, None, None,
                            inline_delta={"hp_delta": +4, "hp_event": HIT},
                            fetch_delta=no_network)
        self.assertEqual(after["hp"], 10, "стрела в горло вылечила героя")

    def test_healing_cannot_wound_through_apply_state(self):
        state = hero("standard", hp=10)
        state["max_hp"] = 12
        text = "Ты залечиваешь раны, восстанавливая 5 HP."
        after = apply_state([{"role": "user", "content": "перевязываю"},
                             {"role": "assistant", "content": text}],
                            state, None, None,
                            inline_delta={"hp_delta": -5, "hp_event": text},
                            fetch_delta=no_network)
        self.assertEqual(after["hp"], 10, "лечение ранило героя")


class RegressionSurfaceTest(unittest.TestCase):
    """Правки не должны сузить законные пути."""

    def test_plain_damage_still_lands(self):
        state = hero("standard", hp=10)
        after = apply_state([{"role": "user", "content": "стою"},
                             {"role": "assistant", "content": HIT}],
                            state, None, None,
                            inline_delta={"hp_delta": -4, "hp_event": HIT},
                            fetch_delta=no_network)
        self.assertEqual(after["hp"], 6)

    def test_plain_healing_still_lands(self):
        state = hero("standard", hp=6)
        text = "Ты залечиваешь раны, восстанавливая 5 HP."
        after = apply_state([{"role": "user", "content": "перевязываю"},
                             {"role": "assistant", "content": text}],
                            state, None, None,
                            inline_delta={"hp_delta": +5, "hp_event": text},
                            fetch_delta=no_network)
        self.assertEqual(after["hp"], 11)

    def test_scene_and_world_still_persist(self):
        # Отсечение мусора не должно задеть настоящие поля листа.
        state = hero("standard", hp=10)
        after = apply_state([{"role": "user", "content": "иду в лес"},
                             {"role": "assistant", "content": "Ты выходишь на опушку."}],
                            state, None, None, inline_delta=None,
                            fetch_delta=lambda *a, **k: {
                                "scene": {"location": "Опушка", "time": "День 2",
                                          "participants": [], "goal": "дойти",
                                          "situation": "лес"},
                                "world_minute": 700,
                                "facts": [{"id": "f2", "subject": "Лес",
                                           "detail": "тихий", "status": "confirmed"}],
                            })
        self.assertEqual(after["scene"]["location"], "Опушка")
        # Часы считает сервер из плана хода, а не рассказ: world_minute
        # из дельты не применяется. Проверяем то, что действительно пишется.
        # Один факт уже был в листе, второй добавлен этим ходом.
        self.assertEqual(len(after["facts"]), 2)
        self.assertIn("Лес", [fact.get("subject") for fact in after["facts"]])


if __name__ == "__main__":
    unittest.main()
