"""Alpha 6.3.3: охранные проверки INV-6 («патч без цитаты не применяется») под тестом.

Мутатор (`tools.agent.mutate`) учился ломать только INV-1/INV-2 — нулевое состояние.
Расширили его на INV-6 (`evidence_ok` -> всегда True) и увидели: в engine/world.py
мутант убит тестами, а в engine/constructor.py и engine/state.py — выжил. Значит,
там охранная строка стоит, но ни один тест не отличает её от ``return True``.
Эти два теста и есть недостающая разница.
"""
import unittest
from copy import deepcopy

from engine.constructor import apply_blueprints, recipes
from engine.state import DEFAULT_STATE, apply_state

REPLY = "Стрела впивается в плечо, кровь проступает сквозь кожу."
QUOTE = "Стрела впивается в плечо"


def hero(hp=12, max_hp=12):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин",
                  "hp": hp, "max_hp": max_hp, "character_setup_pending": False,
                  "scene": {"id": "s1", "location": "Дорога", "time": "День 1, 10:01",
                            "goal": "идти", "participants": ["Пук пук"], "situation": "дорога"},
                  "world_entities": [], "pending_check": None})
    return state


def no_network(*args):
    raise AssertionError("сеть в тестах не нужна")


class BlueprintEvidenceGuardTest(unittest.TestCase):
    """engine/constructor.py: apply_blueprints — без цитаты проект не записывается."""

    PROPOSAL = {"kind": "spell", "name": "Искра зари",
                "mechanics": {"dice": "1d4", "element": "fire", "cost": 1}}

    def test_invented_evidence_does_not_enter_the_recipe_book(self):
        state = {"level": 1}
        story = "Ты отдыхаешь у костра и слушаешь ветер."
        apply_blueprints(state, [{**self.PROPOSAL, "evidence": "Искра зари вспыхивает в его руке."}], story)
        self.assertEqual(recipes(state), [], "проект без цитаты из реплики всё-таки записан")

    def test_real_evidence_still_records_the_project(self):
        state = {"level": 1}
        story = "Ты отдыхаешь у костра. Искра зари вспыхивает в его руке."
        reports = apply_blueprints(state, [{**self.PROPOSAL, "evidence": "Искра зари вспыхивает в его руке."}], story)
        self.assertEqual(len(reports), 1, reports)
        self.assertEqual(len(recipes(state)), 1)


class OldReplyDoesNotBlockNewDamageTest(unittest.TestCase):
    """engine/state.py: чужая старая реплика не отменяет новый урон со своей цитатой."""

    def test_previous_reply_without_the_quote_does_not_block(self):
        history = [{"role": "assistant", "content": "Ты идёшь по дороге и слышишь песню."},
                   {"role": "user", "content": "иду дальше"}]
        messages = history + [{"role": "user", "content": "стреляю в ответ"},
                              {"role": "assistant", "content": REPLY}]
        out = apply_state(messages, hero(12), None, None,
                          inline_delta={"hp_delta": -4, "hp_event": QUOTE}, fetch_delta=no_network)
        self.assertEqual(out["hp"], 8, "урон не применён из-за старой реплики без этой цитаты")

    def test_same_quote_in_previous_reply_still_blocks(self):
        history = [{"role": "assistant", "content": REPLY},
                   {"role": "user", "content": "иду дальше"}]
        messages = history + [{"role": "user", "content": "стреляю в ответ"},
                              {"role": "assistant", "content": REPLY}]
        out = apply_state(messages, hero(8), None, None,
                          inline_delta={"hp_delta": -4, "hp_event": QUOTE}, fetch_delta=no_network)
        self.assertEqual(out["hp"], 8, "повторная цитата из прошлой реплики снова сняла хиты")


if __name__ == "__main__":
    unittest.main()
