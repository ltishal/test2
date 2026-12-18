"""Alpha 6.3.1: гражданский тариф за мирного NPC без класса угрозы.

Раньше «мастер не назначил threat» означало normal: торговец получал 21 HP, Защиту 12
и 50 опыта за победу — столько же, сколько наёмник или волк. Теперь мирный NPC без
threat (торговец, кузнец, крестьянин) — civilian: 8 HP, Защита 10, 5 опыта за победу.

Кто получил threat от мастера — платит по своей таблице. Враждебный NPC и существа
без threat остаются normal: засада и звери платят как прежде, 50 опыта.
"""
import unittest
from copy import deepcopy

from campaign import roll_result
from engine.combat import VICTORY_XP, combat_turn
from engine.state import DEFAULT_STATE, apply_state
from engine.world import THREAT_HP, default_threat

LOCATION = "Двор"
NAME = "Торговец Тарек"


def npc(**over):
    entity = {"id": "t1", "name": NAME, "kind": "npc", "role": "торговец", "location": LOCATION,
              "status": "стоит", "life_state": "alive"}
    entity.update(over)
    return entity


def creature(**over):
    entity = {"id": "w1", "name": "Волк", "kind": "creature", "location": LOCATION,
              "status": "рычит", "life_state": "alive"}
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


class DefaultThreatTest(unittest.TestCase):
    """Кому threat не назначен: мирный NPC — civilian, всё остальное — normal."""

    def test_peaceful_npc_without_threat_is_civilian(self):
        self.assertEqual(default_threat(npc()), "civilian")

    def test_hostile_npc_without_threat_is_normal(self):
        self.assertEqual(default_threat(npc(status="враждебен")), "normal")

    def test_npc_in_encounter_is_normal(self):
        self.assertEqual(default_threat(npc(encounter_position="front")), "normal")

    def test_creature_without_threat_is_normal(self):
        self.assertEqual(default_threat(creature()), "normal")

    def test_explicit_threat_is_kept(self):
        self.assertEqual(default_threat(npc(threat="elite")), "elite")
        self.assertEqual(default_threat(creature(threat="minor")), "minor")

    def test_civilian_tariff_numbers(self):
        self.assertEqual(VICTORY_XP["civilian"], 5)
        self.assertEqual(sum(THREAT_HP["civilian"]) // 2, 8)
        self.assertEqual(VICTORY_XP["normal"], 50, "боевая таблица не тронута")


class CivilianCombatTurnTest(unittest.TestCase):
    """Приказ /attack: мирный NPC без threat становится гражданским и платит 5 опыта."""

    def test_attack_on_peaceful_npc_gives_civilian_hp(self):
        entity = npc()
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        struck = out["world_entities"][0]
        self.assertEqual(struck["threat"], "civilian")
        self.assertEqual(struck["max_hp"], 8)

    def test_kill_of_peaceful_npc_pays_five_xp(self):
        entity = npc(hp=1, max_hp=1)
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(out["world_entities"][0]["hp"], 0)
        self.assertEqual(out["xp"], VICTORY_XP["civilian"])

    def test_ambusher_without_threat_still_pays_normal(self):
        entity = npc(status="враждебен", hp=1, max_hp=1)
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(out["xp"], VICTORY_XP["normal"])

    def test_creature_without_threat_still_pays_normal(self):
        entity = creature(hp=1, max_hp=1)
        out, _ = combat_turn(hero([entity]), "/attack", "Волк", roller=lambda low, high: high)
        self.assertEqual(out["xp"], VICTORY_XP["normal"])

    def test_explicit_threat_keeps_its_price(self):
        entity = npc(threat="elite", hp=1, max_hp=1)
        out, _ = combat_turn(hero([entity]), "/attack", NAME, roller=lambda low, high: high)
        self.assertEqual(out["xp"], VICTORY_XP["elite"])


class CivilianNarrativeTest(unittest.TestCase):
    """Рассказ: подтверждённый удар по мирному NPC без threat платит 5 опыта."""

    REPLY = ("Пук рубит торговца. Атака мечом по торговцу Тареку, Защита 12. Модификатор +5.\n"
             "Команда: `/roll 1d20+5`")

    def attack(self, entity):
        proposed = {"kind": "attack", "title": "Атака мечом", "target": NAME,
                    "world_target_id": entity["id"], "ability": "str"}
        return delta_apply([{"role": "user", "content": "нападаю на торговца"},
                            {"role": "assistant", "content": self.REPLY}],
                           state([entity]), pending_check=proposed)

    def strike(self, entity, rolls=(8,)):
        check = {"id": "c1", "kind": "damage", "title": "Удар", "target": entity["name"], "dc": None,
                 "expr": "1d8+3", "effect": "", "ability": "str", "world_target_id": entity["id"]}
        st = state([entity])
        st["pending_check"] = check
        result = roll_result(check, {"expr": "1d8+3", "rolls": list(rolls), "check_id": "c1"})
        return delta_apply([{"role": "user", "content": "[[БРОСОК]] 1d8+3 = 11."},
                            {"role": "assistant", "content": "Ты сбиваешь торговца с ног."}], st, result)

    def test_narrative_attack_marks_hpless_merchant_civilian(self):
        out = self.attack(npc())
        struck = out["world_entities"][0]
        self.assertEqual(struck["threat"], "civilian")
        self.assertEqual((struck["hp"], struck["max_hp"]), (8, 8))
        self.assertEqual(out["pending_check"]["dc"], 10, "сложность удара — Защита 10")

    def test_narrative_kill_of_peaceful_npc_pays_five_xp(self):
        # Сначала объявлена атака — торговец стал гражданским (8 HP), потом удар его добивает.
        struck = self.attack(npc())["world_entities"][0]
        struck["hp"] = 1
        out = self.strike(struck)
        self.assertEqual(out["world_entities"][0]["hp"], 0)
        self.assertEqual(out["xp"], VICTORY_XP["civilian"])

    def test_narrative_kill_of_ambusher_without_threat_pays_normal(self):
        out = self.strike(npc(status="враждебен", hp=1, max_hp=1))
        self.assertEqual(out["xp"], VICTORY_XP["normal"])


if __name__ == "__main__":
    unittest.main()
