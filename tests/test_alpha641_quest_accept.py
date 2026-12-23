"""Alpha 6.4.1: квесты — принятие по факту подтверждения, этапы из offered, списание предмета.

Три пункта, по которым движок расходился с тем, что обещает проза:

1. Принятие по факту подтверждения, а не по списку фраз.
   Раньше quest становился active, только если в действии игрока нашлась форма из
   ACCEPT_FORMS (принимаю / согласна / берусь ...). «Хорошо, по рукам» список не знал,
   и мастер мог сто раз написать «поручение принято» — статус оставался offered.
   Теперь решает подтверждённый факт в реплике мастера (ACCEPT_CONFIRMATION в
   подтверждённой реплике), а не формулировка игрока. Явный отказ по-прежнему
   останавливает принятие: «Не согласна…» — offered.

2. Переход этапов из offered.
   Подтверждённое событие текущего этапа у предложенного поручения раньше просто
   пропускалось (проверка требовала status == "active"). Теперь этап засчитывается,
   а поручение само становится active; полностью выполненное — completed.

3. Списание квестового предмета после передачи.
   Передача предмета на этапе deliver_item снимает его из инвентаря (и уменьшает
   количество, если экземпляров несколько) — в том числе когда этап прошёл прямо
   из offered, без отдельного шага «принять».
"""
import unittest
from copy import deepcopy

from engine import quests

def _state(status="offered", stages=None):
    if stages is None:
        stages = [{"id": "s1", "text": "Получить медальон", "done": False,
                   "condition": {"event": "receive_item", "item": "Серебряный медальон", "npc": "Староста"}}]
    quest = {"id": "q1", "name": "Линза маяка", "event_driven": True, "status": status,
             "rewards": {"xp": 10}, "stages": stages}
    state = {"quests": [quest], "inventory": [], "scene": {"location": "Маяк"},
             "world_entities": [{"id": "star", "kind": "npc", "name": "Староста", "location": "Маяк"}]}
    return state, quest


def _run(state, quest, action, reply, events=None):
    quests.apply_quest_events(state, state.get("inventory") or [], events or [], action, reply,
                              None, None, previous_quests=[deepcopy(quest)])


class AcceptByConfirmationTest(unittest.TestCase):
    def test_accept_without_phrase_from_the_list(self):
        state, quest = _state()
        _run(state, quest, "Хорошо, по рукам.",
             "Староста подтверждает твоё согласие. Поручение «Линза маяка» принято.")
        self.assertEqual(quest["status"], "active")

    def test_refusal_stays_offered(self):
        state, quest = _state()
        _run(state, quest, "Не согласна на поручение «Линза маяка».",
             "Староста подтверждает твоё согласие. Поручение «Линза маяка» принято.")
        self.assertEqual(quest["status"], "offered")

    def test_accept_phrase_alone_does_not_accept(self):
        state, quest = _state()
        _run(state, quest, "Принимаю поручение «Линза маяка».",
             "Староста молчит и смотрит в сторону.")
        self.assertEqual(quest["status"], "offered")

    def test_accept_needs_confirmed_evidence(self):
        state, quest = _state()
        _run(state, quest, "Ну ладно.", "Староста молчит и смотрит в сторону.",
             events=[{"quest_id": "q1", "event": "accept",
                      "evidence": "Поручение «Линза маяка» принято в другой комнате."}])
        self.assertEqual(quest["status"], "offered")

    def test_accept_event_with_grounded_evidence(self):
        state, quest = _state()
        reply = "— Поручение «Линза маяка» принято, — кивает Староста."
        _run(state, quest, "Ну давай.",
             reply, events=[{"quest_id": "q1", "event": "accept", "evidence": reply}])
        self.assertEqual(quest["status"], "active")


class StageFromOfferedTest(unittest.TestCase):
    def test_stage_moves_from_offered(self):
        state, quest = _state(stages=[
            {"id": "s1", "text": "Получить медальон", "done": False,
             "condition": {"event": "receive_item", "item": "Серебряный медальон", "npc": "Староста"}},
            {"id": "s2", "text": "Отдать медальон", "done": False,
             "condition": {"event": "deliver_item", "item": "Серебряный медальон", "npc": "Староста"}},
        ])
        _run(state, quest, "Беру медальон.", "Староста дала тебе серебряный медальон.")
        self.assertTrue(quest["stages"][0]["done"])
        self.assertEqual(quest["status"], "active")

    def test_confirmed_stage_event_from_offered(self):
        state, quest = _state()
        reply = "Староста дала тебе серебряный медальон."
        _run(state, quest, "Беру медальон.", reply, events=[
            {"quest_id": "q1", "stage_id": "s1", "event": "receive_item",
             "item": "Серебряный медальон", "npc_id": "star", "evidence": reply}])
        self.assertTrue(quest["stages"][0]["done"])
        self.assertEqual(quest["status"], "completed")


class QuestItemWriteOffTest(unittest.TestCase):
    def test_delivery_removes_the_quest_item_from_offered(self):
        state, quest = _state(stages=[
            {"id": "s1", "text": "Отдать медальон", "done": False,
             "condition": {"event": "deliver_item", "item": "Серебряный медальон", "npc": "Староста"}},
            {"id": "s2", "text": "Получить расписку", "done": False,
             "condition": {"event": "present_item", "item": "Расписка", "npc": "Староста"}},
        ])
        state["inventory"] = [{"name": "Серебряный медальон", "quantity": 1}]
        _run(state, quest, "Отдаю серебряный медальон.", "Староста забрала серебряный медальон.")
        self.assertTrue(quest["stages"][0]["done"])
        self.assertEqual(state["inventory"], [])
        self.assertEqual(quest["status"], "active")

    def test_delivery_removes_one_copy(self):
        state, quest = _state(status="active", stages=[
            {"id": "s1", "text": "Отдать медальон", "done": False,
             "condition": {"event": "deliver_item", "item": "Серебряный медальон", "npc": "Староста"}},
        ])
        state["inventory"] = [{"name": "Серебряный медальон", "quantity": 2}]
        _run(state, quest, "Отдаю серебряный медальон.", "Староста забрала серебряный медальон.")
        self.assertEqual(state["inventory"], [{"name": "Серебряный медальон", "quantity": 1}])
        self.assertEqual(quest["status"], "completed")

    def test_delivery_event_write_off(self):
        state, quest = _state(status="active", stages=[
            {"id": "s1", "text": "Отдать медальон", "done": False,
             "condition": {"event": "deliver_item", "item": "Серебряный медальон", "npc": "Староста"}},
        ])
        state["inventory"] = [{"name": "Серебряный медальон", "quantity": 1}]
        reply = "Староста забрала серебряный медальон."
        _run(state, quest, "Отдаю серебряный медальон.", reply, events=[
            {"quest_id": "q1", "stage_id": "s1", "event": "deliver_item",
             "item": "Серебряный медальон", "npc_id": "star", "evidence": reply}])
        self.assertEqual(state["inventory"], [])
        self.assertEqual(quest["status"], "completed")


if __name__ == "__main__":
    unittest.main()
