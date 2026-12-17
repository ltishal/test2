"""Alpha 5.4.7: что делать после гибели — новая жизнь, откат, конец истории.

Проверяется не только «каждый исход работает», но и обратное: исходы не
пересекаются и не протекают друг в друга. Новая жизнь не должна стирать мир,
откат не должен откатывать настройку режима, конец истории не должен
оставлять открытой возможность ходить.
"""
import copy
import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from campaign import roll_result
from engine.death import (END, NEW_LIFE, REWIND, REWIND_LIMIT, REWIND_SILENCE,
                          begin_choice,
                          capture_checkpoint, choice_catalog, death_choice_pending,
                          death_mode_catalog, end_story, is_finished, new_life,
                          normalize_choice, resolve, restore_checkpoint, rewind_status,
                          rewinds_left)
from engine.state import DEFAULT_STATE, apply_state
from engine.turns import DEAD_CHOICE_ERROR, FINISHED_ERROR, commit_party_turn, refuse_if_closed
from party_store import PartyConflict, PartyStore

HIT = "Стрела пробивает горло, кровь хлещет на снег."


def no_network(*args):
    raise AssertionError("сеть в тестах не нужна")


def hero(mode="hardcore", hp=4):
    state = copy.deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин",
                  "hp": hp, "max_hp": 12, "character_setup_pending": False,
                  "death_mode": mode, "world_minute": 600, "gold": 25, "xp": 150,
                  "level": 2, "pending_check": None,
                  "scene": {"id": "s1", "location": "Дорога в Фандалин",
                            "time": "День 1, 10:00", "goal": "выжить",
                            "participants": ["Пук пук"], "situation": "засада"},
                  "world_entities": [{"id": "npc1", "name": "Сильдар Холлвинтер",
                                      "kind": "npc", "location": "Дорога в Фандалин",
                                      "status": "active", "life_state": "alive"}],
                  "facts": [{"id": "f1", "subject": "Гундрен", "detail": "пропал",
                             "status": "confirmed"}],
                  "quests": [{"id": "q1", "title": "Доставить груз", "status": "active"}],
                  "notes": [{"id": "n1", "type": "letter", "title": "Письмо"}]})
    return state


def die(state, text=HIT):
    """Наносит смертельный удар.

    Текст обязан отличаться между вызовами: одинаковые реплики движок
    считает повтором хода и намеренно не применяет второй раз.
    """
    return apply_state([{"role": "user", "content": "отбиваюсь: " + text},
                        {"role": "assistant", "content": text}],
                       state, None, None,
                       inline_delta={"hp_delta": -8, "hp_event": text},
                       fetch_delta=no_network)


class ChoiceOfferedTest(unittest.TestCase):
    """Гибель предлагает решение — один раз, а не каждый пересчёт."""

    def test_hardcore_death_offers_choice(self):
        state = die(hero())
        pending = death_choice_pending(state)
        self.assertIsNotNone(pending)
        self.assertTrue(pending["pending"])
        self.assertEqual(pending["deaths"], 1)

    def test_choice_is_not_recreated_on_repeat(self):
        state = die(hero())
        for _ in range(4):
            begin_choice(state)
        self.assertEqual(state["deaths"], 1, "счётчик смертей рос на каждом пересчёте")

    def test_death_clears_pending_check(self):
        # Мёртвый герой не может держать незавершённую проверку.
        state = hero("hardcore")
        state["pending_check"] = {"id": "old", "kind": "check", "title": "Прыжок",
                                  "dc": 12, "expr": "1d20"}
        state = die(state)
        self.assertIsNone(state["pending_check"])

    def test_soft_mode_never_offers_choice(self):
        state = apply_state([{"role": "user", "content": "под стрелой"},
                             {"role": "assistant", "content": HIT}],
                            hero("soft"), None, None,
                            inline_delta={"hp_delta": -8, "hp_event": HIT},
                            fetch_delta=no_network)
        self.assertIsNone(death_choice_pending(state))

    def test_living_hero_offers_nothing(self):
        self.assertIsNone(death_choice_pending(hero("standard", hp=9)))


class NewLifeTest(unittest.TestCase):
    """Мир переживает героя. Лист — нет."""

    def setUp(self):
        self.state = new_life(die(hero()))

    def test_hero_is_reset(self):
        for key, value in (("name", ""), ("level", 1), ("xp", 0), ("hp", 10),
                           ("gold", 0), ("class", "")):
            self.assertEqual(self.state[key], value, key)

    def test_world_is_kept(self):
        self.assertEqual(self.state["scene"]["location"], "Дорога в Фандалин")
        self.assertEqual(len(self.state["world_entities"]), 1)
        self.assertEqual(len(self.state["facts"]), 1)
        self.assertEqual(len(self.state["quests"]), 1)
        self.assertEqual(len(self.state["notes"]), 1)
        self.assertEqual(self.state["world_minute"], 600)

    def test_death_is_remembered(self):
        self.assertEqual([entry["name"] for entry in self.state["fallen"]], ["Пук пук"])
        self.assertEqual(self.state["deaths"], 1)

    def test_no_death_state_left(self):
        self.assertIsNone(self.state.get("down"))
        self.assertIsNone(self.state.get("death_choice"))
        self.assertIsNone(self.state.get("pending_check"))

    def test_creation_turn_is_requested(self):
        # Иначе мастер продолжит от лица погибшего.
        self.assertTrue(self.state["character_setup_pending"])

    def test_old_mana_does_not_carry_over(self):
        state = die(hero())
        state["mana"] = 7
        state["max_mana"] = 10
        fresh = new_life(state)
        self.assertNotIn("mana", fresh)

    def test_repeated_deaths_accumulate(self):
        first = new_life(die(hero()))
        # Новый герой уже создан: иначе ход считается созданием персонажа
        # и смерть на нём не считается.
        first.update({"name": "Второй", "race": "эльф", "class": "плут",
                      "hp": 3, "character_setup_pending": False})
        second = new_life(die(first, "Второй раз стрела находит горло."))
        self.assertEqual([entry["name"] for entry in second["fallen"]],
                         ["Пук пук", "Второй"])
        self.assertEqual(second["deaths"], 2)


class EndStoryTest(unittest.TestCase):
    """Конец истории закрывает вход, но лист сохраняет."""

    def setUp(self):
        self.state = end_story(die(hero()))

    def test_finished_is_set(self):
        self.assertTrue(is_finished(self.state))
        story = self.state["finished"]
        self.assertEqual(story["hero"], "Пук пук")
        self.assertEqual(story["location"], "Дорога в Фандалин")
        self.assertEqual(story["deaths"], 1)

    def test_hero_stays_dead_on_the_sheet(self):
        self.assertEqual(self.state["down"]["state"], "dead")

    def test_choice_is_closed(self):
        self.assertIsNone(self.state.get("death_choice"))
        self.assertIsNone(self.state.get("checkpoint"))

    def test_turns_are_refused(self):
        with self.assertRaises(PartyConflict) as caught:
            refuse_if_closed(self.state)
        self.assertEqual(str(caught.exception), FINISHED_ERROR)


class RefuseTurnsTest(unittest.TestCase):
    """Пока исход не выбран, ходить нельзя."""

    def test_dead_hero_cannot_act(self):
        with self.assertRaises(PartyConflict) as caught:
            refuse_if_closed(die(hero()))
        self.assertEqual(str(caught.exception), DEAD_CHOICE_ERROR)

    def test_living_hero_can_act(self):
        refuse_if_closed(hero("standard", hp=9))  # не должно бросить


class RewindTest(unittest.TestCase):
    """Откат: состояние и ревизия до смертельного удара."""

    def setUp(self):
        self.before = hero("hardcore", hp=9)
        self.before["rewinds"] = 0
        self.after = copy.deepcopy(self.before)
        self.after.update({"hp": 0, "down": {"state": "dead", "since": 600,
                                             "cause": "смерть"}})
        self.after = capture_checkpoint(self.after, self.before, revision=7)

    def test_checkpoint_records_pre_death_state(self):
        checkpoint = self.after["checkpoint"]
        self.assertEqual(checkpoint["revision"], 7)
        self.assertEqual(checkpoint["state"]["hp"], 9)
        self.assertNotIn("checkpoint", checkpoint["state"], "снимок вложился сам в себя")

    def test_restore_brings_hero_back(self):
        restored, target = restore_checkpoint(self.after)
        self.assertEqual(target, 7)
        self.assertEqual(restored["hp"], 9)
        self.assertIsNone(restored.get("down"))

    def test_rewind_keeps_death_mode(self):
        # Режим — выбор игрока о правилах, а не событие мира.
        self.after["death_mode"] = "soft"
        restored, _ = restore_checkpoint(self.after)
        self.assertEqual(restored["death_mode"], "soft")

    def test_rewind_counts_itself(self):
        restored, _ = restore_checkpoint(self.after)
        self.assertEqual(restored["rewinds"], 1)

    def test_checkpoint_is_consumed(self):
        restored, _ = restore_checkpoint(self.after)
        self.assertIsNone(restored.get("checkpoint"))

    def test_no_checkpoint_means_no_rewind(self):
        state = die(hero())
        state.pop("checkpoint", None)
        self.assertIsNone(restore_checkpoint(state))

    def test_checkpoint_only_captured_on_death(self):
        alive = hero("standard", hp=9)
        result = capture_checkpoint(copy.deepcopy(alive), alive, revision=3)
        self.assertNotIn("checkpoint", result)

    def test_checkpoint_not_recaptured_while_dead(self):
        again = capture_checkpoint(copy.deepcopy(self.after), self.after, revision=9)
        self.assertEqual(again["checkpoint"]["revision"], 7)


class CatalogTest(unittest.TestCase):
    """Три карточки, и откат честно помечается недоступным без снимка."""

    def test_three_choices(self):
        self.assertEqual([item["choice"] for item in choice_catalog()],
                         [NEW_LIFE, REWIND, END])

    def test_every_choice_explains_the_cost(self):
        for item in choice_catalog():
            self.assertTrue(item["label"])
            self.assertTrue(item["summary"])
            self.assertGreater(len(item["detail"]), 60, item["choice"])
            self.assertTrue(item["cost"])

    def test_rewind_unavailable_without_checkpoint(self):
        items = {item["choice"]: item for item in choice_catalog(hero())}
        self.assertFalse(items[REWIND]["available"])
        self.assertTrue(items[NEW_LIFE]["available"])

    def test_choices_are_readable_without_rules(self):
        # Игрок должен понимать, что выбирает, не зная механики.
        for item in choice_catalog():
            self.assertNotRegex(item["detail"], r"\bhp\b|\bDC\b|\bd20\b|ревизи")


class NormalizeTest(unittest.TestCase):
    """Коды и русские слова. Неизвестное — отказ, а не догадка."""

    def test_codes(self):
        for choice in (NEW_LIFE, REWIND, END):
            self.assertEqual(normalize_choice(choice), choice)

    def test_russian(self):
        self.assertEqual(normalize_choice("новая жизнь"), NEW_LIFE)
        self.assertEqual(normalize_choice("Откат"), REWIND)
        self.assertEqual(normalize_choice("конец истории"), END)

    def test_unknown_is_rejected(self):
        # Догадка здесь означала бы «новая жизнь» по опечатке — то есть
        # молчаливое стирание героя. Лучше отказ.
        for value in ("", "что-нибудь", None, 7):
            self.assertIsNone(normalize_choice(value))

    def test_resolve_rejects_unknown(self):
        self.assertIsNone(resolve(hero(), "нечто"))


class StoreIntegrationTest(unittest.TestCase):
    """Полный круг через хранилище: гибель, откат, новая жизнь."""

    def setUp(self):
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only"})
        self.env.start()
        self.store = PartyStore(os.path.join(tempfile.mkdtemp(), "p.db"))
        self.store.initialize()
        self.owner = "player-1"

    def tearDown(self):
        self.env.stop()

    def play(self, revision, turn_id, hp_after, dead):
        """Один ход: stage + commit с подставленным состоянием."""
        party = self.store.get(self.owner, "p1")
        action = {"role": "user", "content": f"действие {turn_id}"}
        reply = {"role": "assistant", "content": f"ответ {turn_id}"}
        self.store.stage(self.owner, "p1", revision, turn_id, action, reply)

        def extract(history, state, turn_id_, roll, inline_delta=None, **kwargs):
            fresh = copy.deepcopy(state)
            fresh["hp"] = hp_after
            if dead:
                fresh["down"] = {"state": "dead", "since": 600, "cause": "стрела"}
            return fresh

        return commit_party_turn(self.store, self.owner, "p1", revision, turn_id,
                                 inline_state_enabled=False, extract_state=extract,
                                 schedule_summary=lambda *a, **k: None,
                                 logger=logging.getLogger("test"))

    def test_hardcore_death_then_rewind(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        self.assertEqual(snapshot["state"]["down"]["state"], "dead")
        self.assertIsNotNone(death_choice_pending(snapshot["state"]))
        self.assertEqual(len(snapshot["messages"]), 2)

        # Ход заблокирован, пока исход не выбран.
        with self.assertRaises(PartyConflict):
            refuse_if_closed(snapshot["state"])

        after = self.store.death_choice(self.owner, "p1", snapshot["revision"], REWIND)
        self.assertEqual(after["revision"], 0, "ревизия не откатилась")
        self.assertEqual(after["messages"], [], "смертный ход остался в переписке")
        self.assertEqual(after["state"]["hp"], 9)
        self.assertIsNone(after["state"].get("down"))
        self.assertIsNone(death_choice_pending(after["state"]))
        self.assertEqual(after["state"]["rewinds"], 1)

        # После отката история снова играется.
        refuse_if_closed(after["state"])

    def test_new_life_keeps_world(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        after = self.store.death_choice(self.owner, "p1", snapshot["revision"], NEW_LIFE)
        self.assertEqual(after["state"]["name"], "")
        self.assertEqual(after["state"]["scene"]["location"], "Дорога в Фандалин")
        self.assertEqual(len(after["messages"]), 2)
        self.assertIsNone(death_choice_pending(after["state"]))
        self.assertTrue(after["state"]["character_setup_pending"])

    def test_end_blocks_further_turns(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        after = self.store.death_choice(self.owner, "p1", snapshot["revision"], END)
        self.assertTrue(is_finished(after["state"]))
        with self.assertRaises(PartyConflict) as caught:
            self.play(after["revision"], "t2", hp_after=0, dead=True)
        self.assertEqual(str(caught.exception), FINISHED_ERROR)

    def test_rewind_stops_after_four(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        revision = 0
        for attempt in range(REWIND_LIMIT):
            snapshot = self.play(revision, f"t{attempt}", hp_after=0, dead=True)
            pending = snapshot["state"]["death_choice"]
            self.assertTrue(pending["rewind_available"], f"откат {attempt + 1} отвергнут рано")
            self.assertEqual(pending["rewinds_left"], REWIND_LIMIT - attempt)
            after = self.store.death_choice(self.owner, "p1", snapshot["revision"], REWIND)
            self.assertEqual(after["state"]["rewinds"], attempt + 1)
            revision = after["revision"]

        # Пятая смерть: откат исчерпан, но игра не сломана.
        snapshot = self.play(revision, "t-last", hp_after=0, dead=True)
        pending = snapshot["state"]["death_choice"]
        self.assertFalse(pending["rewind_available"])
        self.assertEqual(pending["rewind_reason"], REWIND_SILENCE)
        with self.assertRaises(PartyConflict) as caught:
            self.store.death_choice(self.owner, "p1", snapshot["revision"], REWIND)
        self.assertIn(REWIND_SILENCE, str(caught.exception))

        # Остальные исходы по-прежнему доступны.
        after = self.store.death_choice(self.owner, "p1", snapshot["revision"], NEW_LIFE)
        self.assertEqual(after["state"]["name"], "")

    def test_failed_rewind_does_not_spend_budget(self):
        state = die(hero("hardcore", hp=4))
        self.assertIsNone(state.get("checkpoint"))
        self.store.create(self.owner, "p1", state, [])
        with self.assertRaises(PartyConflict):
            self.store.death_choice(self.owner, "p1", 0, REWIND)
        self.assertEqual(self.store.get(self.owner, "p1")["state"].get("rewinds", 0), 0,
                         "неудачный откат списал попытку")

    def test_choice_refused_when_hero_alive(self):
        self.store.create(self.owner, "p1", hero("standard", hp=9), [])
        with self.assertRaises(PartyConflict):
            self.store.death_choice(self.owner, "p1", 0, NEW_LIFE)

    def test_choice_refused_twice(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        after = self.store.death_choice(self.owner, "p1", snapshot["revision"], NEW_LIFE)
        with self.assertRaises(PartyConflict):
            self.store.death_choice(self.owner, "p1", after["revision"], NEW_LIFE)

    def test_rewind_refused_without_checkpoint(self):
        # Партия из 5.4.6: гибель была, снимка нет — откатывать не к чему.
        state = die(hero("hardcore", hp=4))
        self.assertIsNotNone(death_choice_pending(state))
        self.assertIsNone(state.get("checkpoint"))
        self.store.create(self.owner, "p1", state, [])
        with self.assertRaises(PartyConflict):
            self.store.death_choice(self.owner, "p1", 0, REWIND)

    def test_checkpoint_stays_on_server(self):
        # Копия состояния в каждом ответе — удвоенный вес на каждом ходе.
        # Клиенту нужен только флаг доступности.
        import json
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        self.assertNotIn("checkpoint", snapshot["state"])
        self.assertTrue(snapshot["state"]["death_choice"]["rewind_available"])
        with self.store._connect() as db:
            raw = json.loads(db.execute("SELECT state FROM party WHERE id='p1'").fetchone()[0])
        self.assertIn("checkpoint", raw, "снимок не сохранился в базе")
        # И откат всё равно работает: он читает строку, а не ответ клиенту.
        after = self.store.death_choice(self.owner, "p1", snapshot["revision"], REWIND)
        self.assertEqual(after["state"]["hp"], 9)

    def test_foreign_owner_cannot_choose(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        with self.assertRaises(Exception):
            self.store.death_choice("чужой", "p1", snapshot["revision"], NEW_LIFE)

    def test_stale_revision_cannot_choose(self):
        self.store.create(self.owner, "p1", hero("hardcore", hp=9), [])
        snapshot = self.play(0, "t1", hp_after=0, dead=True)
        with self.assertRaises(PartyConflict):
            self.store.death_choice(self.owner, "p1", 0, NEW_LIFE)


class RewindLimitTest(unittest.TestCase):
    """Откатов не больше четырёх за кампанию.

    За кампанию, а не за героя: иначе лимит обходится смертью — умер,
    взял новую жизнь, и снова четыре отката.
    """

    def test_fresh_campaign_has_full_budget(self):
        self.assertEqual(rewinds_left(hero()), REWIND_LIMIT)

    def test_budget_counts_down(self):
        state = hero()
        for used in range(1, REWIND_LIMIT + 1):
            state["rewinds"] = used
            self.assertEqual(rewinds_left(state), REWIND_LIMIT - used)

    def test_budget_never_goes_negative(self):
        state = hero()
        state["rewinds"] = 99
        self.assertEqual(rewinds_left(state), 0)

    def test_garbage_counter_does_not_break_the_rule(self):
        # Испорченный счётчик не должен открывать бесконечные откаты.
        for value in (None, "много", 3.7, [1]):
            state = hero()
            state["rewinds"] = value
            self.assertEqual(rewinds_left(state), REWIND_LIMIT, repr(value))

    def test_exhausted_stops_resolve(self):
        state = die(hero())
        state["rewinds"] = REWIND_LIMIT
        state["checkpoint"] = {"state": hero(), "revision": 0}
        self.assertIsNone(resolve(state, REWIND), "исчерпанный лимит не остановил откат")

    def test_status_explains_exhaustion(self):
        state = die(hero())
        state["rewinds"] = REWIND_LIMIT
        status = rewind_status(state)
        self.assertFalse(status["available"])
        self.assertEqual(status["reason"], REWIND_SILENCE)
        # Причина отказа — именно лимит, а не отсутствие снимка.
        self.assertNotIn("точка возврата", status["reason"].lower())

    def test_status_prefers_limit_over_missing_checkpoint(self):
        # Обе причины сразу: игроку важнее узнать про лимит, он необратим.
        state = die(hero("hardcore", hp=4))
        state["rewinds"] = REWIND_LIMIT
        self.assertIsNone(state.get("checkpoint"))
        self.assertEqual(rewind_status(state)["reason"], REWIND_SILENCE)

    def test_living_hero_status_shows_point_of_death_motive(self):
        status = rewind_status(hero())
        self.assertFalse(status["available"])

    def test_catalog_carries_remaining(self):
        state = hero()
        state["rewinds"] = 3
        rewind = next(item for item in choice_catalog(state) if item["choice"] == REWIND)
        self.assertEqual(rewind["left"], 1)
        self.assertEqual(rewind["limit"], REWIND_LIMIT)

    def test_pending_carries_remaining(self):
        state = die(hero())
        pending = death_choice_pending(state)
        self.assertEqual(pending["rewinds_left"], REWIND_LIMIT)
        self.assertEqual(pending["rewind_limit"], REWIND_LIMIT)

    def test_new_life_does_not_refill_budget(self):
        # Иначе «умри и возьми новую жизнь» обнуляет лимит.
        state = die(hero())
        state["rewinds"] = 3
        fresh = new_life(state)
        self.assertEqual(fresh.get("rewinds"), 3, "новая жизнь восполнила откаты")
        self.assertEqual(rewinds_left(fresh), 1)

    def test_end_does_not_spend_budget(self):
        state = die(hero())
        state["rewinds"] = 2
        after = end_story(state)
        self.assertEqual(after["rewinds"], 2)

    def test_rewind_counter_cannot_exceed_limit(self):
        before = hero("hardcore", hp=9)
        before["rewinds"] = REWIND_LIMIT - 1
        after = copy.deepcopy(before)
        after.update({"hp": 0, "down": {"state": "dead", "since": 600, "cause": "смерть"}})
        after = capture_checkpoint(after, before, revision=5)
        restored, _ = restore_checkpoint(after)
        self.assertEqual(restored["rewinds"], REWIND_LIMIT)
        self.assertEqual(rewinds_left(restored), 0)

    def test_card_text_states_the_rule(self):
        # Правило должно быть видно до выбора, а не после отказа.
        rewind = next(item for item in choice_catalog() if item["choice"] == REWIND)
        self.assertIn(str(REWIND_LIMIT), rewind["cost"])


class RewindNameTest(unittest.TestCase):
    """У лимита есть имя и голос, а не только счётчик."""

    def test_exhaustion_speaks(self):
        state = die(hero())
        state["rewinds"] = REWIND_LIMIT
        self.assertEqual(rewind_status(state)["reason"], REWIND_SILENCE)

    def test_no_broken_agreement(self):
        # «4 мольб» — так не говорят. Фраза не должна ломаться при смене лимита.
        state = die(hero())
        state["rewinds"] = REWIND_LIMIT
        hint = rewind_status(state)["hint"]
        self.assertNotRegex(hint, r"\d+ мольб\b")
        self.assertIn("мольбы", hint.lower())

    def test_silence_is_one_sentence(self):
        # Голос, а не сообщение об ошибке: без кодов, чисел и «исчерпано».
        self.assertTrue(REWIND_SILENCE.endswith("."))
        self.assertEqual(REWIND_SILENCE.count("."), 1)
        self.assertNotRegex(REWIND_SILENCE, r"\d|исчерпан|недоступ", )
        self.assertIn("мольбы", REWIND_SILENCE)

    def test_available_does_not_speak_too_early(self):
        state = die(hero())
        state["checkpoint"] = {"state": hero(), "revision": 0}
        status = rewind_status(state)
        self.assertTrue(status["available"])
        self.assertNotEqual(status["reason"], REWIND_SILENCE)
        self.assertIn("Мольб осталось", status["reason"])

    def test_number_kept_beside_the_voice(self):
        # Игрок должен и услышать, и посчитать: одно без другого плохо.
        state = die(hero())
        state["rewinds"] = REWIND_LIMIT
        status = rewind_status(state)
        self.assertEqual(status["left"], 0)
        self.assertEqual(status["used"], REWIND_LIMIT)
        self.assertIn(str(REWIND_LIMIT), status["hint"])

    def test_catalog_carries_the_voice(self):
        rewind = next(item for item in choice_catalog(die(hero())) if item["choice"] == REWIND)
        self.assertEqual(rewind["silence"], REWIND_SILENCE)
        self.assertEqual(rewind["name"], "Мольба")

    def test_card_is_named(self):
        rewind = next(item for item in choice_catalog() if item["choice"] == REWIND)
        self.assertEqual(rewind["label"], "Мольба")
        # Механику не прячем: имя — вывеска, объяснение рядом.
        self.assertIn("Откат", rewind["summary"])

    def test_pending_carries_the_voice(self):
        # Бюджет истрачивается ДО гибели: решение собирается один раз,
        # в момент смерти, и позже не пересчитывается.
        state = hero()
        state["rewinds"] = REWIND_LIMIT
        pending = death_choice_pending(die(state))
        self.assertEqual(pending["rewind_reason"], REWIND_SILENCE)
        self.assertIn(str(REWIND_LIMIT), pending["rewind_hint"])

    def test_pending_does_not_lose_the_explanation(self):
        # Ловушка: поле статуса и объяснение выбора звались одинаково,
        # и карточка теряла описание того, что выбор делает.
        rewind = next(item for item in choice_catalog(die(hero())) if item["choice"] == REWIND)
        self.assertIn("История отматывается", rewind["detail"])


class ModesAreIndependentTest(unittest.TestCase):
    """Исходы не меняют настройку режима и не трогают бой."""

    def test_choices_do_not_touch_death_mode(self):
        for choice in (NEW_LIFE, END):
            state = die(hero("hardcore"))
            self.assertEqual(state["death_mode"], "hardcore")
            result = resolve(copy.deepcopy(state), choice)
            self.assertEqual(result["death_mode"], "hardcore", choice)

    def test_catalog_does_not_depend_on_mode(self):
        self.assertEqual([item["mode"] for item in death_mode_catalog()],
                         ["soft", "standard", "hardcore"])


if __name__ == "__main__":
    unittest.main()
