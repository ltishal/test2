"""Нулевое состояние существ: один владелец, односторонний переход, честный контекст.

Стенд: Йорен погиб от удара, но движок вернул его в «побеждён» — и на следующем
ходу рассказ достроил живого из покойника, отдав его имя случайному путнику.
Тесты держат обе половины: смерть не отменяется, а труп не участвует в сцене.
"""
import unittest

from engine.death import (ENTITY_DEAD_TEXT, ENTITY_DOWN_TEXT, TERMINAL_LIFE,
                          entity_terminal, entity_zero_text)
from engine.world import (apply_npc_damage, life_state, merge_entities,
                          name_of_the_dead, sync_life, world_context)


OREN = {"id": "oren-1", "name": "Йорен", "kind": "npc", "location": "опушка",
        "role": "путник", "hp": 4, "max_hp": 12, "life_state": "alive",
        "status": "в бою"}


def state(*entities, location="опушка"):
    return {"scene": {"location": location, "participants": []},
            "world_entities": [dict(e) for e in entities]}


class VocabularyTest(unittest.TestCase):
    def test_zero_text_speaks_for_the_state(self):
        self.assertEqual(entity_zero_text({"life_state": "dead"}), ENTITY_DEAD_TEXT)
        self.assertEqual(entity_zero_text({"life_state": "destroyed"}), ENTITY_DEAD_TEXT)
        self.assertEqual(entity_zero_text({"life_state": "alive"}), ENTITY_DOWN_TEXT)
        self.assertEqual(entity_zero_text({"hp": 0}), ENTITY_DOWN_TEXT)

    def test_terminal_is_narrow(self):
        for alive in ("alive", "defeated", "unconscious", None):
            self.assertFalse(entity_terminal({"life_state": alive}), alive)
        for dead in TERMINAL_LIFE:
            self.assertTrue(entity_terminal({"life_state": dead}), dead)
        self.assertFalse(entity_terminal(None))


class DeathIsOneWayTest(unittest.TestCase):
    def test_killing_blow_records_death_not_defeat(self):
        entities = [dict(OREN)]
        outcome = {"id": "oren-1", "hp_after": 0, "hp_before": 4, "max_hp": 12}
        apply_npc_damage(entities, outcome, lethal=True)
        self.assertEqual(entities[0]["hp"], 0)
        self.assertEqual(entities[0]["life_state"], "dead")
        self.assertEqual(entities[0]["status"], ENTITY_DEAD_TEXT)

    def test_non_lethal_blow_still_defeats(self):
        entities = [dict(OREN)]
        apply_npc_damage(entities, {"id": "oren-1", "hp_after": 0}, lethal=False)
        self.assertEqual(entities[0]["life_state"], "defeated")
        self.assertEqual(entities[0]["status"], ENTITY_DOWN_TEXT)

    def test_zeroing_hits_does_not_downgrade_a_death(self):
        """Главный дефект стенда: смерть уже записана, обнуление её не отменяет."""
        dead = dict(OREN, hp=0, life_state="dead", status=ENTITY_DEAD_TEXT)
        entities = [dead]
        apply_npc_damage(entities, {"id": "oren-1", "hp_after": 0})
        self.assertEqual(entities[0]["life_state"], "dead")
        self.assertEqual(entities[0]["status"], ENTITY_DEAD_TEXT)

    def test_narration_cannot_revive_the_dead(self):
        dead = dict(OREN, hp=0, life_state="dead", status=ENTITY_DEAD_TEXT)
        st = state(dead)
        reply = "Йорен поднимается на ноги и смотрит на тебя."
        patches = [{"id": "oren-1", "kind": "npc", "name": "Йорен",
                    "status": "жив, поднялся", "hp": 6,
                    "evidence": "Йорен поднимается на ноги"}]
        merged = merge_entities(st, patches, reply)
        self.assertEqual(life_state(merged[0]), "dead")
        self.assertEqual(merged[0]["hp"], 0)

    def test_defeated_stays_defeated(self):
        down = dict(OREN, hp=0, life_state="defeated", status=ENTITY_DOWN_TEXT)
        merged = merge_entities(state(down), [], "Тишина.")
        self.assertEqual(life_state(merged[0]), "defeated")


class CorpseStaysOutOfSceneTest(unittest.TestCase):
    def corpse_and_traveller(self):
        dead = dict(OREN, hp=0, life_state="dead", status=ENTITY_DEAD_TEXT,
                    description="Путник с маленькой тележкой и фонарём.")
        alive = {"id": "trav-2", "name": "Безымянный путник с фонарём", "kind": "npc",
                 "location": "опушка", "role": "путник", "life_state": "alive",
                 "description": "Неизвестный путник, насторожен и держится на расстоянии."}
        return dead, alive

    def test_corpse_is_hidden_when_nobody_asked(self):
        dead, alive = self.corpse_and_traveller()
        st = state(dead, alive)
        shown = {e["name"] for e in world_context(st, "осматриваюсь", player_query="осматриваюсь")}
        self.assertIn("Безымянный путник с фонарём", shown)
        self.assertNotIn("Йорен", shown, "труп вернулся в сцену без запроса")

    def test_corpse_is_shown_to_whoever_names_him(self):
        dead, alive = self.corpse_and_traveller()
        st = state(dead, alive)
        query = "что там с Йореном"
        shown = {e["name"]: e for e in world_context(st, query, player_query=query)}
        self.assertIn("Йорен", shown, "о погибшем спросили — он должен быть виден")
        self.assertEqual(shown["Йорен"].get("life_state"), "dead")

    def test_ordinary_alive_npc_is_untouched_by_the_filter(self):
        st = state(dict(OREN))
        shown = [e["name"] for e in world_context(st, "осматриваюсь", player_query="осматриваюсь")]
        self.assertEqual(shown, ["Йорен"])


class EffectsFollowTheSameRuleTest(unittest.TestCase):
    def test_change_pool_does_not_downgrade_the_dead(self):
        """Найдено mutate.py: охрана в effects.change_pool тестами не была накрыта."""
        from engine.effects import change_pool
        dead = dict(OREN, hp=0, max_hp=12, life_state="dead", status=ENTITY_DEAD_TEXT)
        change_pool(dead, "hp", -1)
        self.assertEqual(dead["life_state"], "dead")
        self.assertEqual(dead["status"], ENTITY_DEAD_TEXT)


class DeadNameIsNotInheritedTest(unittest.TestCase):
    def setUp(self):
        self.dead = dict(OREN, hp=0, life_state="dead", status=ENTITY_DEAD_TEXT,
                         description="Путник с маленькой тележкой и фонарём.")

    def test_name_of_the_dead_is_detected(self):
        self.assertTrue(name_of_the_dead([self.dead], "Йорен"))
        self.assertFalse(name_of_the_dead([self.dead], "Йорен-младший"))
        self.assertFalse(name_of_the_dead([self.dead], ""))

    def test_living_namesake_does_not_overwrite_the_corpse(self):
        st = state(self.dead)
        reply = "Путник с фонарём смотрит на тебя. — Я Йорен, — говорит он."
        patches = [{"kind": "npc", "name": "Йорен", "role": "путник",
                    "status": "жив", "description": "Живой человек с фонарём.",
                    "evidence": "Я Йорен, — говорит он."}]
        merged = merge_entities(st, patches, reply)
        corpses = [e for e in merged if e["name"] == "Йорен"]
        self.assertEqual(len(corpses), 1, "имя погибшего слилось с живым")
        self.assertEqual(life_state(corpses[0]), "dead")
        self.assertEqual(corpses[0]["description"],
                         "Путник с маленькой тележкой и фонарём.")

    def test_sync_life_keeps_terminal_and_zeroes_hits(self):
        e = {"kind": "npc", "life_state": "destroyed", "hp": 5}
        sync_life(e)
        self.assertEqual(e["life_state"], "destroyed")
        self.assertEqual(e["hp"], 0)


if __name__ == "__main__":
    unittest.main()
