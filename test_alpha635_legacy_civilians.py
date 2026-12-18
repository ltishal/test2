"""Alpha 6.3.5: старые сохранения — мирный NPC, которому движок до 6.3.1 поставил normal.

До alpha 6.3.1 «мастер не назвал threat» значило normal: торговец, получивший удар,
записывался в сейв как threat normal с 21 HP, Защитой 12 и ценой победы 50 опыта.
6.3.1 научил выбирать civilian, но уже записанные в сохранение сущности не трогал —
такой торговец оставался «normal» навсегда.

Теперь migrate_legacy_peaceful() (engine/world.py) переводит такую запись в civilian:
8 HP, Защита 10, атака 1, 1d4, мана 0, цена победы 5 опыта. Зовётся на входе в бой
(engine/combat.py, combat_turn) и на входе в ход (engine/state.py, apply_state).

Чего миграция НЕ трогает (чтобы не переписать чужие решения):
  * класс, названный мастером — threat_source: master (его теперь ставит merge_entities,
    когда threat пришёл в патче мира);
  * профиль со своим содержимым — стиль, сопротивления, умения, своя Защита;
  * враждебных (status «враждебен» / encounter_position), существ, сбежавших,
    мёртвых и побеждённых;
  * сущность без HP — движок её бойцом ещё не считал;
  * HP не по умолчанию из строки normal (не 21) — число назвал кто-то другой.
"""
import json
import unittest
from copy import deepcopy

from campaign import roll_result
from engine.combat import VICTORY_XP, combat_turn, profile
from engine.state import DEFAULT_STATE, apply_state
from engine.world import (CIVILIAN_HP, LEGACY_NORMAL_HP, legacy_peaceful_normal,
                          migrate_legacy_peaceful, THREAT_HP)

LOCATION = "Двор"
NAME = "Торговец Тарек"
NORMAL_PROFILE = {"defense": 12, "dc": 10, "attack": 3, "dice": "1d6+1", "mana_pool": 8,
                  "style": "balanced", "resistances": {}, "abilities": []}
CIVILIAN_PROFILE = profile({"threat": "civilian"})


def old_merchant(**over):
    """Как записал движок alpha 6.3.0 в сейв: normal, 21 HP, нетронутый профиль normal."""
    entity = {"id": "t1", "name": NAME, "kind": "npc", "role": "торговец", "location": LOCATION,
              "status": "стоит", "life_state": "alive", "threat": "normal",
              "hp": LEGACY_NORMAL_HP, "max_hp": LEGACY_NORMAL_HP,
              "combat_profile": deepcopy(NORMAL_PROFILE)}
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


class LegacySignatureTest(unittest.TestCase):
    """Кого именно миграция считает наследием alpha ≤ 6.3.0."""

    def test_civilian_tariff_numbers_are_what_the_migration_writes(self):
        self.assertEqual(LEGACY_NORMAL_HP, 21)
        self.assertEqual(CIVILIAN_HP, 8)
        self.assertEqual(CIVILIAN_PROFILE, {"defense": 10, "dc": 10, "attack": 1, "dice": "1d4",
                                            "mana_pool": 0, "style": "balanced",
                                            "resistances": {}, "abilities": []})

    def test_old_merchant_with_normal_profile_is_legacy(self):
        self.assertTrue(legacy_peaceful_normal(old_merchant()))

    def test_old_merchant_without_profile_is_legacy(self):
        entity = old_merchant()
        entity.pop("combat_profile")
        self.assertTrue(legacy_peaceful_normal(entity))

    def test_partly_wounded_old_merchant_is_legacy(self):
        self.assertTrue(legacy_peaceful_normal(old_merchant(hp=5, max_hp=21)))

    def test_master_named_threat_is_not_legacy(self):
        self.assertFalse(legacy_peaceful_normal(old_merchant(threat_source="master")))

    def test_custom_profile_is_not_legacy(self):
        for change in ({"style": "caster"}, {"defense": 14}, {"attack": 5}, {"dice": "2d6"},
                       {"mana_pool": 12}, {"resistances": {"fire": "resistant"}},
                       {"abilities": [{"name": "Огненный шар"}]}):
            with self.subTest(change=change):
                entity = old_merchant()
                entity["combat_profile"] = {**NORMAL_PROFILE, **change}
                self.assertFalse(legacy_peaceful_normal(entity))

    def test_hostile_npc_is_not_legacy(self):
        self.assertFalse(legacy_peaceful_normal(old_merchant(status="враждебен")))
        self.assertFalse(legacy_peaceful_normal(old_merchant(encounter_position="front")))

    def test_creature_is_not_legacy(self):
        self.assertFalse(legacy_peaceful_normal(old_merchant(kind="creature")))

    def test_escaped_and_dead_are_not_legacy(self):
        self.assertFalse(legacy_peaceful_normal(old_merchant(status="убежал")))
        self.assertFalse(legacy_peaceful_normal(old_merchant(life_state="dead", hp=0, status="погиб")))
        self.assertFalse(legacy_peaceful_normal(old_merchant(life_state="defeated", hp=0)))

    def test_hpless_npc_is_not_legacy(self):
        entity = old_merchant()
        entity.pop("hp"), entity.pop("max_hp")
        self.assertFalse(legacy_peaceful_normal(entity))

    def test_unusual_max_hp_is_not_legacy(self):
        self.assertFalse(legacy_peaceful_normal(old_merchant(hp=30, max_hp=30)))
        self.assertFalse(legacy_peaceful_normal(old_merchant(hp=21, max_hp=30)))


class MigrationTest(unittest.TestCase):
    """migrate_legacy_peaceful: запись меняется на месте, идемпотентно."""

    def test_old_merchant_becomes_civilian(self):
        entities = [old_merchant()]
        changed = migrate_legacy_peaceful(entities)
        self.assertEqual(changed, ["t1"])
        entity = entities[0]
        self.assertEqual(entity["threat"], "civilian")
        self.assertEqual((entity["hp"], entity["max_hp"]), (8, 8))
        self.assertEqual(entity["combat_profile"], CIVILIAN_PROFILE)

    def test_wounded_merchant_stays_wounded(self):
        entities = [old_merchant(hp=5, max_hp=21)]
        migrate_legacy_peaceful(entities)
        self.assertEqual((entities[0]["hp"], entities[0]["max_hp"]), (5, 8))

    def test_hpless_profile_is_not_invented(self):
        entity = old_merchant()
        entity.pop("combat_profile")
        migrate_legacy_peaceful([entity])
        self.assertNotIn("combat_profile", entity)
        self.assertEqual((entity["threat"], entity["hp"], entity["max_hp"]), ("civilian", 8, 8))

    def test_second_run_changes_nothing(self):
        entities = [old_merchant()]
        migrate_legacy_peaceful(entities)
        snapshot = deepcopy(entities)
        self.assertEqual(migrate_legacy_peaceful(entities), [])
        self.assertEqual(entities, snapshot)

    def test_master_named_and_hostile_are_left_alone(self):
        master = old_merchant(id="m1", threat_source="master")
        hostile = old_merchant(id="h1", status="враждебен")
        entities = [master, hostile]
        snapshot = deepcopy(entities)
        self.assertEqual(migrate_legacy_peaceful(entities), [])
        self.assertEqual(entities, snapshot)

    def test_none_and_garbage_do_not_crash(self):
        self.assertEqual(migrate_legacy_peaceful(None), [])
        self.assertEqual(migrate_legacy_peaceful([None, "npc", 42]), [])


class AttackCommandMigrationTest(unittest.TestCase):
    """/attack на старом сохранении: бой считается уже по гражданской строке."""

    def test_old_merchant_is_a_civilian_by_the_time_the_blow_lands(self):
        entity = old_merchant(hp=1, max_hp=21)
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        after = out["world_entities"][0]
        self.assertEqual(after["threat"], "civilian")
        self.assertEqual(after["max_hp"], 8)
        self.assertEqual(after["hp"], 0)
        self.assertEqual(out["xp"], VICTORY_XP["civilian"], "цена победы — гражданская, 5, а не 50")

    def test_full_hp_merchant_loses_civilian_amount_not_normal(self):
        entity = old_merchant()
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        after = out["world_entities"][0]
        self.assertEqual((after["hp"], after["max_hp"]), (4, 8), "8 HP минус 4 урона, а не 21 минус 4")

    def test_hit_difficulty_uses_civilian_defense(self):
        entity = old_merchant()
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(out["world_entities"][0]["combat_profile"]["defense"], 10)

    def test_master_named_normal_keeps_normal_price(self):
        entity = old_merchant(hp=1, max_hp=21, threat_source="master")
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        after = out["world_entities"][0]
        self.assertEqual((after["threat"], after["max_hp"]), ("normal", 21))
        self.assertEqual(out["xp"], VICTORY_XP["normal"])


class NarrativeTurnMigrationTest(unittest.TestCase):
    """Ход рассказом: миграция идёт на входе в apply_state."""

    REPLY = "Пук рубит торговца. Торговец Тарек падает навзничь и затихает."

    def test_quiet_turn_fixes_the_stale_record(self):
        out = delta_apply([{"role": "user", "content": "осматриваюсь"},
                           {"role": "assistant", "content": "Во дворе тихо."}],
                          state([old_merchant()]))
        entity = out["world_entities"][0]
        self.assertEqual((entity["threat"], entity["hp"], entity["max_hp"]), ("civilian", 8, 8))
        self.assertEqual(entity["combat_profile"], CIVILIAN_PROFILE)

    def test_confirmed_kill_pays_civilian_xp_and_names_witness(self):
        witness = {"id": "w1", "name": "Кузнец Бран", "kind": "npc", "role": "кузнец",
                   "location": LOCATION, "status": "стоит", "life_state": "alive"}
        check = {"id": "c1", "kind": "damage", "title": "Удар", "target": NAME, "dc": None,
                 "expr": "1d8+3", "effect": "", "ability": "str", "world_target_id": "t1"}
        st = state([old_merchant(hp=1, max_hp=21), witness])
        st["pending_check"] = check
        result = roll_result(check, {"expr": "1d8+3", "rolls": [8], "check_id": "c1"})
        out = delta_apply([{"role": "user", "content": "[[БРОСОК]] 1d8+3 = 11."},
                           {"role": "assistant", "content": self.REPLY}], st, result)
        after = {entity["id"]: entity for entity in out["world_entities"]}
        self.assertEqual(after["t1"]["threat"], "civilian")
        self.assertEqual(after["t1"]["hp"], 0)
        self.assertEqual(out["xp"], VICTORY_XP["civilian"])
        self.assertEqual(after["w1"]["attitude"], -40)
        self.assertEqual(out["reputation"], -15)

    def test_master_named_normal_survives_a_quiet_turn(self):
        entity = old_merchant(threat_source="master")
        out = delta_apply([{"role": "user", "content": "осматриваюсь"},
                           {"role": "assistant", "content": "Во дворе тихо."}],
                          state([entity]))
        self.assertEqual((out["world_entities"][0]["threat"], out["world_entities"][0]["max_hp"]),
                         ("normal", 21))


class NewMasterThreatIsMarkedTest(unittest.TestCase):
    """Класс, названный мастером сейчас, помечается и миграцией больше не трогается."""

    STORY = "Во дворе стоит торговец Грейс и раскладывает товар."

    def create(self, threat):
        patch = {"kind": "npc", "name": "Торговец Грейс", "role": "торговец", "location": LOCATION,
                 "threat": threat, "evidence": "стоит торговец Грейс"}
        return delta_apply([{"role": "user", "content": "осматриваюсь"},
                            {"role": "assistant", "content": self.STORY}],
                           state([]), world_entities=[patch])

    def test_threat_from_a_world_patch_is_marked_master(self):
        out = self.create("normal")
        grace, = [entity for entity in out["world_entities"] if entity.get("name") == "Торговец Грейс"]
        self.assertEqual(grace["threat"], "normal")
        self.assertEqual(grace["threat_source"], "master")

    def test_next_turn_leaves_the_master_named_class_alone(self):
        out = self.create("normal")
        again = delta_apply([{"role": "user", "content": "осматриваюсь"},
                             {"role": "assistant", "content": "Во дворе тихо."}],
                            out)
        grace, = [entity for entity in again["world_entities"] if entity.get("name") == "Торговец Грейс"]
        self.assertEqual((grace["threat"], grace["max_hp"]), ("normal", 21))

    def test_peaceful_npc_without_a_named_threat_gets_civilian_on_first_blow(self):
        out = self.create(None)
        again = delta_apply([{"role": "user", "content": "осматриваюсь"},
                             {"role": "assistant", "content": "Во дворе тихо."}],
                            out)
        grace, = [entity for entity in again["world_entities"] if entity.get("name") == "Торговец Грейс"]
        self.assertIsNone(grace.get("threat"), "тихий ход класс не выдумывает")
        self.assertIsNone(grace.get("threat_source"))
        grace.update(hp=1, max_hp=1, life_state="alive", status="стоит")
        killed, _ = combat_turn(hero(again["world_entities"]), "/attack", grace["name"],
                                roller=lambda low, high: high)
        after, = [entity for entity in killed["world_entities"] if entity["id"] == grace["id"]]
        self.assertEqual((after["threat"], after["max_hp"]), ("civilian", 1),
                         "класс — гражданский, а выданные HP движок не переписывает")
        self.assertEqual(after["combat_profile"]["defense"], 10)
        self.assertEqual(killed["xp"], VICTORY_XP["civilian"])


if __name__ == "__main__":
    unittest.main()
