"""Alpha 6.3.4: последствия убийства мирных NPC — свидетели и репутация.

Убийство гражданского (threat='civilian') было только строкой опыта в 5 XP:
свидетель расправы никак не реагировал, а дурная слава героя нигде не
копилась. Теперь движок, признав победу (award_victory — одна точка и для
/attack, и для рассказа), спрашивает engine/crime.py:

  * кто видел — живые NPC в той же локации, кроме самой жертвы;
  * у каждого свидетеля отношение к герою падает на 40 (0 → -40);
  * на -40 и ниже свидетель становится враждебным (status, hostile());
  * свидетель попадает в «связи» (relationships) с пометкой, что он видел;
  * репутация героя (state['reputation']) падает на 15 за каждого свидетеля.

Без свидетелей — ни отношения, ни репутация не меняются: некому рассказать.
Существа (волки) свидетелями не считаются, мёртвые, побеждённые и сбежавшие —
тоже. Репутация — поле сервера: рассказ её не двигает.
"""
import unittest
from copy import deepcopy

from campaign import roll_result
from engine.combat import VICTORY_XP, combat_turn
from engine.crime import (HOSTILE_STATUS, REPUTATION_PER_WITNESS, WITNESS_ATTITUDE,
                          record_civilian_kill, witnesses)
from engine.state import DEFAULT_STATE, apply_state
from engine.turn_protocol import validate_delta_report
from engine.world import hostile

LOCATION = "Двор"
NAME = "Торговец Тарек"
WITNESS = "Кузнец Бран"


def npc(**over):
    """Жертва: мирный NPC, уже мёртвый от удара героя."""
    entity = {"id": "t1", "name": NAME, "kind": "npc", "role": "торговец", "location": LOCATION,
              "status": "погиб", "threat": "civilian", "hp": 0, "max_hp": 8, "life_state": "dead"}
    entity.update(over)
    return entity


def witness(**over):
    entity = {"id": "w1", "name": WITNESS, "kind": "npc", "role": "кузнец", "location": LOCATION,
              "status": "стоит", "life_state": "alive"}
    entity.update(over)
    return entity


def state(entities, **over):
    base = deepcopy(DEFAULT_STATE)
    base.update({"name": "Пук", "race": "человек", "class": "воин", "character_setup_pending": False,
                 "scene": {"location": LOCATION, "time": "День 1, 10:00", "participants": [], "situation": ""},
                 "world_entities": entities})
    base.update(over)
    return base


def delta_apply(messages, st, result=None, **delta):
    return apply_state(deepcopy(messages), st, None, result, inline_delta=delta,
                       fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))


def hero(entities):
    return {"name": "Лея", "hp": 20, "max_hp": 20, "xp": 0, "gold": 10, "silver": 0, "copper": 0,
            "scene": {"location": LOCATION}, "stats": {"dex": 14, "int": 16},
            "reputation": 0, "relationships": [], "world_entities": entities}


class CivilianKillConsequencesTest(unittest.TestCase):
    """engine/crime.py: кто свидетель, насколько падает отношение и репутация."""

    def test_witness_loses_attitude_and_turns_hostile(self):
        st = state([npc(), witness()])
        seen = record_civilian_kill(st, st["world_entities"][0])
        self.assertEqual([item["id"] for item in seen], ["w1"])
        brahn = st["world_entities"][1]
        self.assertEqual(brahn["attitude"], -WITNESS_ATTITUDE)
        self.assertEqual(brahn["status"], HOSTILE_STATUS)
        self.assertTrue(hostile(brahn), "метка враждебности должна работать для hostile()")

    def test_no_witnesses_no_consequences(self):
        st = state([npc()])
        self.assertEqual(record_civilian_kill(st, st["world_entities"][0]), [])
        self.assertEqual(st["reputation"], 0)
        self.assertEqual(st["relationships"], [])

    def test_reputation_falls_per_witness(self):
        st = state([npc(), witness(), witness(id="w2", name="Трактирщица Марта")])
        seen = record_civilian_kill(st, st["world_entities"][0])
        self.assertEqual(len(seen), 2)
        self.assertEqual(st["reputation"], -2 * REPUTATION_PER_WITNESS)

    def test_relationship_entry_names_witness_and_victim(self):
        st = state([npc(), witness()])
        record_civilian_kill(st, st["world_entities"][0])
        entry, = st["relationships"]
        self.assertEqual(entry["name"], WITNESS)
        self.assertEqual(entry["attitude"], -WITNESS_ATTITUDE)
        self.assertIn(NAME, entry["note"])

    def test_existing_relationship_entry_is_updated_not_duplicated(self):
        st = state([npc(), witness(attitude=10)],
                   relationships=[{"name": "кузнец бран", "attitude": 10, "note": "старое"}])
        record_civilian_kill(st, st["world_entities"][0])
        self.assertEqual(len(st["relationships"]), 1)
        entry = st["relationships"][0]
        self.assertEqual(entry["attitude"], 10 - WITNESS_ATTITUDE)
        self.assertIn(NAME, entry["note"])

    def test_dead_defeated_and_escaped_npcs_are_not_witnesses(self):
        dead = witness(id="w1", life_state="dead", hp=0, status="погиб")
        defeated = witness(id="w2", life_state="defeated", hp=0, status="побеждён")
        escaped = witness(id="w3", status="убежал")
        st = state([npc(), dead, defeated, escaped])
        self.assertEqual(witnesses(st, st["world_entities"][0]), [])

    def test_npc_in_another_location_is_not_a_witness(self):
        st = state([npc(), witness(location="Рынок")])
        self.assertEqual(witnesses(st, st["world_entities"][0]), [])
        self.assertEqual(record_civilian_kill(st, st["world_entities"][0]), [])
        self.assertEqual(st["reputation"], 0)

    def test_creature_is_not_a_witness(self):
        wolf = {"id": "wolf", "name": "Волк", "kind": "creature", "location": LOCATION,
                "status": "рычит", "life_state": "alive"}
        st = state([npc(), wolf])
        self.assertEqual(record_civilian_kill(st, st["world_entities"][0]), [])

    def test_second_call_for_the_same_victim_is_a_noop(self):
        st = state([npc(), witness()])
        victim = st["world_entities"][0]
        record_civilian_kill(st, victim)
        first = (st["reputation"], st["world_entities"][1]["attitude"], len(st["relationships"]))
        record_civilian_kill(st, victim)
        second = (st["reputation"], st["world_entities"][1]["attitude"], len(st["relationships"]))
        self.assertEqual(first, second)

    def test_kill_of_a_regular_enemy_is_not_a_crime(self):
        raider = npc(threat="normal", name="Наёмник", status="погиб")
        st = state([raider, witness()])
        self.assertEqual(record_civilian_kill(st, st["world_entities"][0]), [])
        self.assertEqual(st["reputation"], 0)
        self.assertEqual(st["world_entities"][1].get("attitude"), None)
        self.assertEqual(st["world_entities"][1]["status"], "стоит")

    def test_friendly_witness_is_not_instantly_hostile(self):
        friend = witness(attitude=60)
        st = state([npc(), friend])
        record_civilian_kill(st, st["world_entities"][0])
        self.assertEqual(friend["attitude"], 60 - WITNESS_ATTITUDE)
        self.assertEqual(friend["status"], "стоит")
        self.assertFalse(hostile(friend))

    def test_attitude_and_reputation_stay_within_bounds(self):
        st = state([npc(), witness(attitude=-80), witness(id="w2", name="Стражник")], reputation=-95)
        record_civilian_kill(st, st["world_entities"][0])
        self.assertEqual(st["world_entities"][1]["attitude"], -100)
        self.assertEqual(st["reputation"], -100)

    def test_second_witness_who_sees_another_murder_moves_further(self):
        victim2 = npc(id="t2", name="Пекарь")
        st = state([npc(), witness(), victim2])
        record_civilian_kill(st, st["world_entities"][0])
        record_civilian_kill(st, st["world_entities"][2])
        self.assertEqual(st["world_entities"][1]["attitude"], -2 * WITNESS_ATTITUDE)
        self.assertEqual(st["reputation"], -2 * REPUTATION_PER_WITNESS)


class NarrativeKillConsequencesTest(unittest.TestCase):
    """Рассказ: подтверждённый удар добивает гражданского — свидетель и репутация в итоге хода."""

    REPLY = "Пук рубит торговца. Торговец Тарек падает навзничь и затихает."

    def strike(self, entities, victim_id="t1"):
        check = {"id": "c1", "kind": "damage", "title": "Удар", "target": NAME, "dc": None,
                 "expr": "1d8+3", "effect": "", "ability": "str", "world_target_id": victim_id}
        st = state(entities)
        st["pending_check"] = check
        result = roll_result(check, {"expr": "1d8+3", "rolls": [8], "check_id": "c1"})
        return delta_apply([{"role": "user", "content": "[[БРОСОК]] 1d8+3 = 11."},
                            {"role": "assistant", "content": self.REPLY}], st, result)

    def test_witness_sees_the_kill_and_reputation_falls(self):
        victim = npc(hp=1, max_hp=8, life_state="alive", status="стоит")
        out = self.strike([victim, witness()])
        after = {entity["id"]: entity for entity in out["world_entities"]}
        self.assertEqual(after["t1"]["hp"], 0)
        self.assertIn(after["t1"]["life_state"], ("defeated", "dead"),
                      "движок записал победу над мирным — для свидетелей это расправа")
        self.assertEqual(after["w1"]["attitude"], -WITNESS_ATTITUDE)
        self.assertEqual(after["w1"]["status"], HOSTILE_STATUS)
        self.assertEqual(out["reputation"], -REPUTATION_PER_WITNESS)
        self.assertEqual(out["relationships"][-1]["name"], WITNESS)
        self.assertEqual(out["xp"], VICTORY_XP["civilian"], "опыт за мирного не изменился")

    def test_unseen_kill_leaves_reputation_alone(self):
        victim = npc(hp=1, max_hp=8, life_state="alive", status="стоит")
        out = self.strike([victim])
        self.assertEqual(out["world_entities"][0]["hp"], 0)
        self.assertEqual(out["reputation"], 0)
        self.assertEqual(out["relationships"], [])
        self.assertEqual(out["xp"], VICTORY_XP["civilian"])


class AttackCommandConsequencesTest(unittest.TestCase):
    """Приказ /attack: та же точка award_victory, те же последствия."""

    def test_attack_kill_with_a_witness_costs_reputation(self):
        victim = npc(hp=1, max_hp=1, life_state="alive", status="стоит")
        out, _ = combat_turn(hero([victim, witness()]), "/attack", NAME, roller=lambda low, high: high)
        after = {entity["id"]: entity for entity in out["world_entities"]}
        self.assertEqual(after["t1"]["hp"], 0)
        self.assertEqual(after["w1"]["attitude"], -WITNESS_ATTITUDE)
        self.assertEqual(after["w1"]["status"], HOSTILE_STATUS)
        self.assertEqual(out["reputation"], -REPUTATION_PER_WITNESS)
        self.assertEqual(out["xp"], VICTORY_XP["civilian"])

    def test_attack_kill_without_witnesses_leaves_reputation_alone(self):
        victim = npc(hp=1, max_hp=1, life_state="alive", status="стоит")
        out, _ = combat_turn(hero([victim]), "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(out["reputation"], 0)
        self.assertEqual(out["relationships"], [])


class ReputationIsServerOwnedTest(unittest.TestCase):
    """Репутацию двигает только движок: мастеру это поле не по рукам."""

    def test_delta_with_reputation_is_refused_by_name(self):
        delta, rejected = validate_delta_report({"hp_delta": -3, "hp_event": "удар", "reputation": 50})
        self.assertEqual(delta, {"hp_delta": -3, "hp_event": "удар"})
        self.assertIn("поле сервера", rejected[0])

    def test_model_supplied_reputation_does_not_land(self):
        st = state([npc(), witness()])
        out = apply_state([{"role": "user", "content": "стою"},
                           {"role": "assistant", "content": "На улице тихо."}],
                          st, None, None, inline_delta=None,
                          fetch_delta=lambda *a, **k: {"reputation": 50})
        self.assertEqual(out["reputation"], 0)

    def test_reputation_is_on_the_character_sheet_for_the_narrator(self):
        from engine.state import STATE_FIELDS
        self.assertIn("reputation", STATE_FIELDS)

    def test_default_state_has_reputation(self):
        self.assertEqual(DEFAULT_STATE["reputation"], 0)


if __name__ == "__main__":
    unittest.main()
