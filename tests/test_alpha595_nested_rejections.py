"""The engine already refused nested elements; now it says so.

The claim this step started from — "facts, quests, transfers are only checked as 'is a list'"
— turned out to be wrong. merge_facts needs a subject and a detail, merge_quests needs a name,
_transfer_items needs grounded evidence and a real quantity. They all skip what they cannot use.

What was missing is the record. These tests pin down both halves: the element is still refused,
exactly as before, and the refusal now names its path.
"""
import unittest
from copy import deepcopy

from campaign import merge_facts, record_npc_actions
from engine.quests import merge_quests
from engine.rejections import IGNORE, Rejections, collect
from engine.state import _remove_inventory_items, _transfer_items, apply_state
from eval.corpus import SCENARIOS, scenario_state


def damage_messages():
    scenario = next(s for s in SCENARIOS if s.id == "damage")
    return [{"role": "user", "content": scenario.action},
            {"role": "assistant", "content": scenario.reply}], scenario


def apply(delta, rejected=None):
    messages, scenario = damage_messages()
    start = scenario_state(scenario)
    return apply_state(messages, deepcopy(start), "t", None, inline_delta=delta,
                       fetch_delta=lambda *_a: {}, rejected=rejected)


class CollectorTest(unittest.TestCase):
    def test_path_and_reason_are_kept_apart(self):
        box = Rejections()
        box.add("facts[2]", "нет subject")
        self.assertEqual(box.entries(), ["facts[2]: нет subject"])

    def test_the_list_is_bounded_and_says_so(self):
        box = Rejections()
        for index in range(40):
            box.add(f"facts[{index}]", "нет id")
        entries = box.entries()
        self.assertEqual(len(entries), 25, "24 записи плюс строка об остатке")
        self.assertIn("ещё 16", entries[-1])

    def test_extend_accepts_lines_from_the_protocol_layer(self):
        """Both halves of a turn land in one list: field refusals and element refusals."""
        box = Rejections()
        box.extend(["world_second: неизвестное поле"])
        box.extend(["facts[0]: нет id"])
        self.assertEqual(box.entries(), ["world_second: неизвестное поле", "facts[0]: нет id"])

    def test_a_long_reason_is_clipped_not_dropped(self):
        box = Rejections()
        box.add("facts[0]", "о" * 400)
        self.assertTrue(box.entries()[0].startswith("facts[0]: о"))
        self.assertLessEqual(len(box.entries()[0]), 170)

    def test_absent_collector_costs_nothing(self):
        self.assertFalse(IGNORE)
        self.assertIs(collect(None), IGNORE)
        self.assertIs(collect(object()), IGNORE)
        self.assertEqual(IGNORE.entries(), [])
        IGNORE.add("facts[0]", "нет id")          # must not raise


class FactsTest(unittest.TestCase):
    def test_good_patch_survives_and_bad_ones_are_named(self):
        box = Rejections()
        facts = merge_facts([], [
            {"id": "стражник", "subject": "Стражник", "detail": "Осматривает мост."},
            {"id": "без-темы", "detail": "Улика без субъекта."},
            {"subject": "Безымянный", "detail": "Запись без id."},
            "вовсе не объект",
        ], rejected=box)
        self.assertEqual([fact["id"] for fact in facts], ["стражник"])
        self.assertEqual(box.entries(), ["facts[1]: нет subject",
                                        "facts[2]: нет id",
                                        "facts[3]: не объект"])

    def test_a_refused_patch_really_is_absent(self):
        """The report describes what happened — otherwise it is worse than no report."""
        box = Rejections()
        facts = merge_facts([], [{"id": "x", "detail": "без субъекта"}], rejected=box)
        self.assertEqual(facts, [])
        self.assertTrue(box)

    def test_npc_action_ids_are_routed_not_refused(self):
        box = Rejections()
        merge_facts([], [{"id": "npc-action:шаг", "subject": "A", "detail": "B"}], rejected=box)
        self.assertEqual(box.entries(), [], "это не отказ: запись уходит в record_npc_actions")

    def test_truncation_is_reported_once(self):
        box = Rejections()
        merge_facts([], [{"id": str(n), "subject": "A", "detail": "B"} for n in range(20)],
                    rejected=box)
        self.assertEqual(box.entries(), ["facts: обрезано до 12 из 20"])


class NpcActionsTest(unittest.TestCase):
    def test_each_refusal_has_its_own_reason(self):
        box = Rejections()
        scene = {"location": "Мост"}
        rows = [
            {"id": "шаг-1", "actor": "Волк", "evidence": "Волк отступает."},
            {"id": "шаг-2", "actor": "Волк"},                      # не подтверждено
            {"id": "шаг-3", "evidence": "Кто-то идёт."},           # нет actor
            {"actor": "Тень", "evidence": "Тень исчезает."},       # нет id
        ]
        facts = record_npc_actions([], rows, scene, 0,
                                   lambda text: text in {"Волк отступает.", "Кто-то идёт.",
                                                         "Тень исчезает."},
                                   rejected=box)
        self.assertEqual(len(facts), 1)
        # Grounding is checked first, so row 1 reports that. Rows 2 and 3 are grounded and
        # reach the field checks — the first blocking reason is the one recorded.
        self.assertEqual(box.entries(), [
            "npc_actions[1]: действие не подтверждено последней репликой",
            "npc_actions[2]: нет actor",
            "npc_actions[3]: нет id",
        ])

    def test_a_repeat_is_recorded_as_such(self):
        box = Rejections()
        row = {"id": "шаг", "actor": "Волк", "evidence": "Волк отступает."}
        record_npc_actions([], [row, row], {"location": "Мост"}, 0, lambda _t: True, rejected=box)
        self.assertEqual(box.entries(), ["npc_actions[1]: действие уже записано"])


class QuestsTest(unittest.TestCase):
    def test_quest_without_a_name_is_refused(self):
        box = Rejections()
        self.assertEqual(merge_quests([], [{"id": "q1", "status": "active"}], rejected=box), [])
        self.assertEqual(box.entries(), ["quests[0]: нет name"])

    def test_stages_as_conditions_are_refused_with_a_reason(self):
        """The case that used to vanish: a whole quest dropped by a shape the model guessed."""
        box = Rejections()
        merged = merge_quests([], [{
            "name": "Найти кузнеца", "status": "active",
            "stages": [{"condition": "кузнец найден"}],
        }], rejected=box)
        self.assertEqual(merged, [])
        self.assertEqual(box.entries(), ["quests[0]: стадии заданы условиями, а не текстом"])

    def test_usable_quest_still_applies(self):
        box = Rejections()
        merged = merge_quests([], [{"name": "Найти кузнеца", "status": "active",
                                    "stages": ["Спросить на рынке", "Войти в кузницу"]}],
                              rejected=box)
        self.assertEqual(len(merged), 1)
        self.assertEqual(box.entries(), [], "годный квест не должен давать отказов")


class TransfersTest(unittest.TestCase):
    def inventory(self):
        return [{"id": "item-1", "name": "Верёвка", "quantity": 2}]

    def test_missing_item_names_the_path(self):
        box = Rejections()
        items, owners = _transfer_items(self.inventory(), [
            {"id": "item-1", "quantity": 1, "holder": "Стражник", "evidence": "Отдаёшь верёвку."}
        ], "Отдаёшь верёвку стражнику.", rejected=box)
        self.assertEqual(owners and len(owners), 1)
        self.assertEqual([item["quantity"] for item in items], [1])
        self.assertEqual(box.entries(), [])

    def test_a_transfer_of_something_absent_is_refused(self):
        box = Rejections()
        _transfer_items(self.inventory(), [
            {"id": "item-9", "quantity": 1, "holder": "Стражник", "evidence": "Отдаёшь верёвку."}
        ], "Отдаёшь верёвку стражнику.", rejected=box)
        self.assertEqual(box.entries(), ["item_transfers[0]: предмета с таким id нет в инвентаре"])

    def test_bad_quantity_and_ungrounded_evidence(self):
        box = Rejections()
        _transfer_items(self.inventory(), [
            {"id": "item-1", "quantity": 0, "holder": "Стражник", "evidence": "Отдаёшь верёвку."},
            {"id": "item-1", "quantity": 1, "holder": "Стражник", "evidence": "Ничего не сказано."},
        ], "Отдаёшь верёвку стражнику.", rejected=box)
        self.assertEqual(box.entries(), [
            "item_transfers[0]: количество не целое положительное",
            "item_transfers[1]: передача не подтверждена последней репликой",
        ])


class RemovalsTest(unittest.TestCase):
    def test_removal_without_a_name_or_id(self):
        box = Rejections()
        remaining = _remove_inventory_items([{"id": "item-1", "name": "Верёвка", "quantity": 2}],
                                            [{}, {"id": "item-1", "quantity": 0}], rejected=box)
        self.assertEqual(len(remaining), 1, "ничего не списано")
        self.assertEqual(box.entries(), [
            "inventory_remove[0]: нет ни id, ни названия",
            "inventory_remove[1]: количество не целое положительное",
        ])


class EndToEndTest(unittest.TestCase):
    DELTA = {
        "facts": [
            {"id": "стражник-мост", "subject": "Стражник", "detail": "Осматривает мост."},
            {"id": "улика", "detail": "без субъекта"},
        ]
    }

    def test_good_element_lands_and_bad_one_is_reported(self):
        box = Rejections()
        state = apply(self.DELTA, rejected=box)
        ids = {fact.get("id") for fact in state["facts"]}
        self.assertIn("стражник-мост", ids)
        self.assertNotIn("улика", ids)
        self.assertEqual(box.entries(), ["facts[1]: нет subject"])

    def test_the_state_is_identical_when_nobody_is_listening(self):
        """The collector observes; it must not change a single value."""
        with_box = apply(self.DELTA, rejected=Rejections())
        without_box = apply(self.DELTA)
        self.assertEqual(with_box, without_box)

    def test_a_turn_that_only_had_refused_elements_says_why(self):
        box = Rejections()
        state = apply({"facts": [{"detail": "без id и субъекта"}]}, rejected=box)
        self.assertFalse(state.get("facts") and any(
            fact.get("detail") == "без id и субъекта" for fact in state["facts"]))
        self.assertTrue(box, "молчаливая дельта объясняет себя через отказы")


class JournalBridgeTest(unittest.TestCase):
    """The two halves of a turn meet in one journal field, at the real entry point."""

    def setUp(self):
        import os
        import tempfile
        from unittest.mock import patch
        # SAVES_DIR must point at a temp dir *before* app is imported: the module opens its
        # budget and token sqlite files at import time and would drop them in the repo.
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patch = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only",
                                             "YANDEX_API_KEY": "",
                                             "SAVES_DIR": self.temp.name})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        import app
        from engine.journal import TurnJournal
        self.app, self.TurnJournal = app, TurnJournal
        self.path = os.path.join(self.temp.name, "turns.jsonl")
        self.saved = app.JOURNAL
        app.JOURNAL = TurnJournal(self.path)
        self.addCleanup(setattr, app, "JOURNAL", self.saved)

    def test_field_refusal_and_element_refusal_share_the_record(self):
        from engine.journal import read_entries
        scenario = next(s for s in SCENARIOS if s.id == "damage")
        messages = [{"role": "user", "content": scenario.action},
                    {"role": "assistant", "content": scenario.reply}]
        saved_fetch, self.app._fetch_state_delta = self.app._fetch_state_delta, (lambda *_a: {})
        self.addCleanup(setattr, self.app, "_fetch_state_delta", saved_fetch)
        state = self.app.extract_state(
            messages, scenario_state(scenario), "t1", None,
            inline_delta={
                "hp_delta": -3, "hp_event": "три здоровья",
                "facts": [{"id": "стражник", "subject": "Стражник", "detail": "Осматривает мост."},
                          {"detail": "без id"}],
            },
            rejected=["world_second: неизвестное поле"])
        self.assertEqual(state["hp"], 9, "урон доехал")
        self.assertEqual(len(state["facts"]), 1, "годная запись доехала")
        entry = read_entries(self.path)[0]
        self.assertEqual(entry["rejected"],
                         ["world_second: неизвестное поле", "facts[1]: нет id"])


if __name__ == "__main__":
    unittest.main()
