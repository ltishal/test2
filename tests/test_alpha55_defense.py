"""Alpha 5.4.3: одна Защита на класс существа, поправка — только на ситуацию.

Болезнь, которую это лечит. Мастер писал сложность прозой, и она плыла: тот же
гоблин получал «Защита 13» на одном ходу и «DC 15» на следующем. Игрок видел 15,
движок бросал по 15, а в стат-блоке существа стояло 10. Три разных числа для
одного гоблина.

Теперь Защита — свойство особи: считается один раз и не меняется. Разница между
ходами возможна только из поправки на ситуацию, и та ограничена.
"""
import os
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from engine.combat import (
    PROFILES, SITUATION_LIMIT, attack_defense, attack_target, creature_defense, hero_cover,
    profile, situation_modifier,
)
from engine.state import DEFAULT_STATE, apply_state

LOCATION = "Дорога в Фандалин"


def goblin(**over):
    entity = {"id": "g1", "name": "Гоблин засады", "kind": "creature", "location": LOCATION,
              "status": "active", "threat": "minor", "life_state": "alive", "hp": 8, "max_hp": 8}
    entity.update(over)
    return entity


def scene(text=""):
    return {"location": LOCATION, "time": "День 1, 10:01",
            "participants": ["Пук пук", "Гоблин засады"], "situation": text}


def combat_state(entities=None, **over):
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Пук пук", "race": "человек", "class": "воин", "hp": 12, "max_hp": 12,
                  "character_setup_pending": False, "scene": scene(),
                  "world_entities": entities if entities is not None else [goblin()]})
    state.update(over)
    return state


class StableDefenceTest(unittest.TestCase):
    """Защита не зависит от того, что мастер написал в этот ход."""

    def test_same_threat_means_same_defence(self):
        first, second = goblin(id="a", name="Гоблин-1"), goblin(id="b", name="Гоблин-2")
        self.assertEqual(creature_defense(first), creature_defense(second))

    def test_defence_matches_profile_of_its_threat(self):
        self.assertEqual(creature_defense(goblin()), PROFILES["minor"][0])

    def test_defence_does_not_follow_threat_upgrade(self):
        # Существо ранят и оно становится опаснее — но попадать по нему проще не стало.
        entity = goblin(combat_profile={"defense": 10, "attack": 2, "dice": "1d4"})
        before = creature_defense(entity)
        entity["threat"] = "elite"
        self.assertEqual(creature_defense(entity), before)

    def test_profile_keeps_stored_defence(self):
        entity = goblin(threat="minor", combat_profile={"defense": 10})
        entity["threat"] = "elite"
        self.assertEqual(profile(entity)["defense"], 10)

    def test_defence_is_bounded(self):
        self.assertEqual(creature_defense(goblin(combat_profile={"defense": 99})), 30)
        self.assertEqual(creature_defense(goblin(combat_profile={"defense": 1})), 5)


class SituationTest(unittest.TestCase):
    """Поправка — только на явно названное, и в ограниченном диапазоне."""

    def test_plain_situation_adds_nothing(self):
        self.assertEqual(situation_modifier("Меч свистит в воздухе.", "Гоблин засады"), 0)

    def test_partial_cover_adds_two(self):
        reply = "Гоблин засады частично укрыт за стволом."
        self.assertEqual(situation_modifier(reply, "Гоблин засады"), 2)

    def test_heavy_cover_adds_five(self):
        reply = "Гоблин засады укрыт на три четверти за повозкой."
        self.assertEqual(situation_modifier(reply, "Гоблин засады"), 5)

    def test_prone_target_is_easier_in_melee_and_harder_at_range(self):
        reply = "Гоблин засады лежит на земле."
        self.assertEqual(situation_modifier(reply, "Гоблин засады", ranged=False), -2)
        self.assertEqual(situation_modifier(reply, "Гоблин засады", ranged=True), 2)

    def test_fleeing_target_is_harder(self):
        self.assertGreater(situation_modifier("Гоблин засады убегает в заросли.",
                                              "Гоблин засады"), 0)

    def test_aimed_shot_is_easier(self):
        self.assertLess(situation_modifier("Пук пук целится в гоблина засады.",
                                           "Гоблин засады", ranged=True), 0)

    def test_modifier_is_clamped_both_ways(self):
        heavy = ("Гоблин засады укрыт на три четверти, убегает, лежит на земле, "
                 "целится, вплотную, в упор, в свалке, опасаясь задеть.")
        self.assertEqual(situation_modifier(heavy, "Гоблин засады", ranged=True), 7)
        # Верхняя граница достижима и обязана держать.
        self.assertEqual(SITUATION_LIMIT[1], 7)

    def test_prone_melee_is_the_floor(self):
        # Ближний бой по лежачему — самое простое попадание в словаре правил.
        # Ниже этой отметки текущие правила уйти не могут; нижняя граница
        # остаётся сторожем на случай новых пунктов.
        easiest = "Гоблин засады лежит на земле."
        self.assertEqual(situation_modifier(easiest, "Гоблин засады", ranged=False), -2)
        self.assertEqual(SITUATION_LIMIT[0], -4)
        self.assertGreaterEqual(SITUATION_LIMIT[0], -4)

    def test_mixed_ranged_case_cancels_out(self):
        # Лежачая цель для стрелка проще, прицельный выстрел — тоже; вместе ноль.
        mixed = "Гоблин засады лежит на земле, Пук пук целится."
        self.assertEqual(situation_modifier(mixed, "Гоблин засады", ranged=True), 0)

    def test_unknown_creature_gets_no_invented_number(self):
        state = combat_state()
        self.assertEqual(attack_defense(state, None, "Атака."), 10)


class HeroCoverTest(unittest.TestCase):
    def test_hero_cover_comes_from_state(self):
        self.assertEqual(hero_cover(combat_state(cover="нет")), 0)
        self.assertEqual(hero_cover(combat_state(cover="половина")), 2)
        self.assertEqual(hero_cover(combat_state(cover="полное")), 5)

    def test_unknown_cover_word_adds_nothing(self):
        self.assertEqual(hero_cover(combat_state(cover="как-то так")), 0)


class TargetLookupTest(unittest.TestCase):
    def test_finds_by_identifier(self):
        state = combat_state()
        found = attack_target(state, {"world_target_id": "g1", "target": "кто угодно"})
        self.assertEqual(found["id"], "g1")

    def test_finds_by_name(self):
        state = combat_state()
        found = attack_target(state, {"target": "Гоблин засады"})
        self.assertEqual(found["id"], "g1")

    def test_ignores_creature_in_another_location(self):
        state = combat_state(entities=[goblin(location="Тракт")])
        self.assertIsNone(attack_target(state, {"target": "Гоблин засады"}))

    def test_ambiguous_name_returns_nothing(self):
        state = combat_state(entities=[goblin(id="a"), goblin(id="b")])
        self.assertIsNone(attack_target(state, {"target": "Гоблин засады"}))


class ProseIsIgnoredTest(unittest.TestCase):
    """Главное: число в прозе мастера больше не становится сложностью."""

    def setUp(self):
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                           "OPENAI_BASE_URL": "http://invalid.invalid",
                                           "SAVES_DIR": tempfile.mkdtemp(prefix="alpha55-")})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _attack(self, prose):
        state = combat_state(entities=[goblin(combat_profile={"defense": 10})])
        state["pending_check"] = None
        reply = (f"Пук пук рубит гоблина засады длинным мечом.\n\n"
                 f"Атака длинным мечом по гоблину засады, {prose}. "
                 f"Модификатор +5.  \nКоманда: `/roll 1d20+5`")
        messages = [{"role": "user", "content": "атакую зелёноголового"},
                    {"role": "assistant", "content": reply}]
        proposed = {"kind": "attack", "title": "Атака длинным мечом",
                    "target": "Гоблин засады", "world_target_id": "g1", "ability": "str"}
        out = apply_state(deepcopy(messages), state, None, None,
                          inline_delta={"pending_check": proposed},
                          fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))
        return (out.get("pending_check") or {}).get("dc")

    def test_prose_dc_thirteen_is_ignored(self):
        self.assertEqual(self._attack("Защита 13"), 10)

    def test_prose_dc_fifteen_is_ignored(self):
        # Ровно этот ход из журнала: тот же гоблин вдруг стал крепче.
        self.assertEqual(self._attack("DC 15"), 10)

    def test_cover_in_prose_still_adjusts(self):
        self.assertEqual(self._attack("Защита 15, цель укрыта на три четверти"), 15)
        self.assertEqual(self._attack("Защита 13, цель частично укрыта"), 12)

    def test_non_attack_check_takes_server_dc_not_prose(self):
        """Для check/save сложность назначает движок; число из прозы мастера не механика."""
        state = combat_state()
        state["pending_check"] = None
        reply = "Пук пук всматривается в заросли.\n\nПроверка Внимательности, DC 13. " \
                "Модификатор +0. Команда: `/roll 1d20+0`"
        messages = [{"role": "user", "content": "ищу стрелка"},
                    {"role": "assistant", "content": reply}]
        proposed = {"kind": "check", "title": "Внимательность", "ability": "wis"}
        out = apply_state(deepcopy(messages), state, None, None,
                          inline_delta={"pending_check": proposed},
                          fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))
        self.assertEqual((out.get("pending_check") or {}).get("dc"), 12)

    def test_scene_dc_modifier_moves_the_server_dc(self):
        state = combat_state()
        state["pending_check"] = None
        reply = "Пук пук всматривается в заросли.\n\nПроверка Внимательности, DC 13. " \
                "Модификатор +0. Команда: `/roll 1d20+0`"
        messages = [{"role": "user", "content": "ищу стрелка"},
                    {"role": "assistant", "content": reply}]
        proposed = {"kind": "check", "title": "Внимательность", "ability": "wis"}
        out = apply_state(deepcopy(messages), state, None, None,
                          inline_delta={"pending_check": proposed, "dc_modifier": 3},
                          fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))
        self.assertEqual((out.get("pending_check") or {}).get("dc"), 15)


if __name__ == "__main__":
    unittest.main()

class CreatureDifficultyTest(unittest.TestCase):
    """Класс сложности у каждого существа свой и не прыгает между ходами."""

    def _check(self, state, proposed, title="Проверка", formula="1d20+2", **delta):
        reply = f"{title}, DC 13. Модификатор +2. Команда: `/roll {formula}`"
        messages = [{"role": "user", "content": "действую"}, {"role": "assistant", "content": reply}]
        return apply_state(deepcopy(messages), state, None, None,
                           inline_delta={"pending_check": proposed, **delta},
                           fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))

    def test_threat_sets_the_class(self):
        from campaign import creature_difficulty
        self.assertEqual(creature_difficulty(goblin()), 8)  # гоблин
        self.assertEqual(creature_difficulty({"kind": "npc", "name": "Страж"}), 10)  # человек
        self.assertEqual(creature_difficulty(goblin(threat="elite")), 16)  # тролль
        self.assertEqual(creature_difficulty(goblin(threat="legendary")), 18)

    def test_same_enemies_share_the_class(self):
        from campaign import creature_difficulty
        self.assertEqual(creature_difficulty(goblin(id="a")), creature_difficulty(goblin(id="b")))

    def test_class_is_fixed_and_survives_threat_upgrade(self):
        from campaign import creature_difficulty
        entity = goblin(combat_profile=profile(goblin()))
        self.assertEqual(entity["combat_profile"]["dc"], 8)
        entity["threat"] = "elite"
        self.assertEqual(creature_difficulty(entity), 8)

    def test_check_against_goblin_uses_its_class(self):
        state = combat_state()
        state["pending_check"] = None
        out = self._check(state, {"kind": "check", "title": "Убеждение", "target": "Гоблин засады"},
                          title="Проверка Убеждения")
        self.assertEqual((out.get("pending_check") or {}).get("dc"), 8)

    def test_check_against_human_uses_ten(self):
        human = {"id": "h1", "name": "Страж ворот", "kind": "npc", "location": LOCATION, "status": "active"}
        state = combat_state(entities=[human])
        state["pending_check"] = None
        out = self._check(state, {"kind": "check", "title": "Убеждение", "target": "Страж ворот"},
                          title="Проверка Убеждения")
        self.assertEqual((out.get("pending_check") or {}).get("dc"), 10)

    def test_check_without_creature_target_stays_twelve(self):
        state = combat_state()
        state["pending_check"] = None
        out = self._check(state, {"kind": "check", "title": "Атлетика"}, title="Проверка Атлетики")
        self.assertEqual((out.get("pending_check") or {}).get("dc"), 12)

    def test_scene_modifier_moves_the_creature_class(self):
        state = combat_state()
        state["pending_check"] = None
        out = self._check(state, {"kind": "check", "title": "Убеждение", "target": "Гоблин засады"},
                          title="Проверка Убеждения", dc_modifier=2)
        self.assertEqual((out.get("pending_check") or {}).get("dc"), 10)
