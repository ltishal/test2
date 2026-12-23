"""Alpha 6.3.0: опыт за победу над существом, на которое герой напал первым.

Раньше рассказ платил опыт за победу только за того, кто сам напал (hostile до удара:
засада, враги в сцене). Герой, который шёл войной на всех подряд, не получал ничего
и так и оставался на первом уровне. Теперь платит класс угрозы, а кто начал бой — не важно.

Заодно: мирный NPC, у которого ещё не было HP, при нападении героя становится бойцом
своего класса — иначе удару не по чему считаться, смерть не записать и опыт не за что дать.
"""
import unittest
from copy import deepcopy

from campaign import roll_result
from engine.combat import VICTORY_XP, combat_turn, hostile
from engine.state import DEFAULT_STATE, apply_state
from engine.world import THREAT_HP

LOCATION = "Двор"
NAME = "Торговец Тарен"


def npc(**over):
    entity = {"id": "t1", "name": NAME, "kind": "npc", "role": "торговец", "location": LOCATION,
              "status": "стоит", "threat": "normal", "hp": 6, "max_hp": 6, "life_state": "alive"}
    entity.update(over)
    return entity


def state(entities):
    base = deepcopy(DEFAULT_STATE)
    base.update({"name": "Пук", "race": "человек", "class": "воин", "character_setup_pending": False,
                 "scene": {"location": LOCATION, "time": "День 1, 10:00", "participants": [], "situation": ""},
                 "world_entities": entities})
    return base


def delta_apply(messages, st, result=None, **delta):
    return apply_state(deepcopy(messages), st, None, result, inline_delta=delta,
                       fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))


def hero(entities):
    return {"name": "Лея", "hp": 20, "max_hp": 20, "xp": 0, "gold": 10, "silver": 0, "copper": 0,
            "scene": {"location": LOCATION}, "stats": {"dex": 14, "int": 16},
            "world_entities": entities}


class NarrativeKillXpTest(unittest.TestCase):
    """Подтверждённый удар героя по рассказу: убил — получил опыт по классу угрозы."""

    def strike(self, entity, rolls=(8,)):
        check = {"id": "c1", "kind": "damage", "title": "Удар", "target": entity["name"], "dc": None,
                 "expr": "1d8+3", "effect": "", "ability": "str", "world_target_id": entity["id"]}
        st = state([entity])
        st["pending_check"] = check
        result = roll_result(check, {"expr": "1d8+3", "rolls": list(rolls), "check_id": "c1"})
        return delta_apply([{"role": "user", "content": "[[БРОСОК]] 1d8+3 = 11."},
                            {"role": "assistant", "content": "Ты сбиваешь торговца с ног."}], st, result)

    def test_peaceful_npc_killed_by_hero_pays_by_its_threat_class(self):
        for threat, expected in (("minor", VICTORY_XP["minor"]), ("normal", VICTORY_XP["normal"]),
                                 ("dangerous", VICTORY_XP["dangerous"])):
            with self.subTest(threat=threat):
                entity = npc(threat=threat, hp=4, max_hp=4)
                self.assertFalse(hostile(entity), "NPC не враждебен — герой напал первым")
                out = self.strike(entity)
                self.assertEqual(out["world_entities"][0]["hp"], 0)
                self.assertEqual(out["xp"], expected)

    def test_ambusher_who_attacked_first_pays_the_same_table(self):
        entity = npc(status="враждебен", hp=4, max_hp=4)
        self.assertTrue(hostile(entity))
        self.assertEqual(self.strike(entity)["xp"], VICTORY_XP["normal"])

    def test_surviving_throw_pays_nothing(self):
        entity = npc(hp=30, max_hp=30)
        out = self.strike(entity)
        self.assertEqual(out["world_entities"][0]["hp"], 19)
        self.assertEqual(out["xp"], 0)

    def test_missing_hp_on_the_entity_blocks_xp(self):
        # Без HP движок не считает урон: герою не за что давать опыт, пока существо не стало бойцом.
        entity = npc(hp=None, max_hp=None)
        entity.pop("hp"), entity.pop("max_hp")
        out = self.strike(entity)
        self.assertEqual(out["xp"], 0)


class HplessNpcBecomesACombatantTest(unittest.TestCase):
    """Герой напал в рассказе — NPC получает класс угрозы и HP, удар становится возможен."""

    REPLY = ("Пук рубит торговца. Атака мечом по торговцу Тарену, Защита 12. Модификатор +5.\n"
             "Команда: `/roll 1d20+5`")

    def attack(self, entity):
        proposed = {"kind": "attack", "title": "Атака мечом", "target": NAME,
                    "world_target_id": entity["id"], "ability": "str"}
        return delta_apply([{"role": "user", "content": "нападаю на торговца"},
                            {"role": "assistant", "content": self.REPLY}],
                           state([entity]), pending_check=proposed)

    def test_attack_gives_the_npc_hp_of_its_class(self):
        # Мирный NPC без threat — гражданский (alpha 6.3.1): 8 HP, Защита 10, 5 опыта.
        entity = npc()
        entity.pop("threat"), entity.pop("hp"), entity.pop("max_hp")
        out = self.attack(entity)
        struck = out["world_entities"][0]
        self.assertEqual(struck["threat"], "civilian")
        self.assertEqual((struck["hp"], struck["max_hp"]), (sum(THREAT_HP["civilian"]) // 2,) * 2)
        self.assertEqual(out["pending_check"]["dc"], 10, "сложность удара — Защита класса civilian")

    def test_attack_keeps_the_class_the_npc_already_has(self):
        entity = npc(threat="elite")
        entity.pop("hp"), entity.pop("max_hp")
        out = self.attack(entity)
        struck = out["world_entities"][0]
        self.assertEqual(struck["threat"], "elite")
        self.assertEqual(struck["hp"], sum(THREAT_HP["elite"]) // 2)


class TurnKillXpTest(unittest.TestCase):
    """Тот же опыт и через приказ /attack: мирный NPC, убитый по инициативе героя."""

    def test_engine_kill_of_peaceful_npc_pays_by_threat(self):
        for threat, expected in (("minor", VICTORY_XP["minor"]), ("elite", VICTORY_XP["elite"])):
            with self.subTest(threat=threat):
                entity = npc(threat=threat, status="стоит", hp=1, max_hp=6)
                self.assertFalse(hostile(entity))
                out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
                self.assertEqual(out["world_entities"][0]["hp"], 0)
                self.assertEqual(out["xp"], expected)

    def test_ambusher_kill_pays_the_same(self):
        entity = npc(status="враждебен", hp=1, max_hp=6)
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(out["xp"], VICTORY_XP["normal"])

    def test_dead_npc_is_not_paid_twice(self):
        entity = npc(hp=1, max_hp=6)
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        paid = out["xp"]
        with self.assertRaises(ValueError):
            combat_turn(out, "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(paid, VICTORY_XP["normal"])


if __name__ == "__main__":
    unittest.main()
