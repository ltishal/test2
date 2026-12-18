"""Alpha 6.3.3: фаззинг переходов состояния — hp, life_state, инвентарь.

Тот класс бага, что был в change_pool: правило соблюдается в трёх местах и нарушено
в четвёртом. Перебор руками ловит только те пути, о которых подумал автор теста;
здесь стохастика с фиксированным зерном гоняет тысячи переходов через те же
функции, что вызывает бой, и проверяет инварианты после каждого шага.

Нашёл он ровно одно: уничтоженное существо (life_state='destroyed') после
следующего удара становилось 'dead' — вид терминального состояния терялся.
Исправлено единым писателем в engine/death.py (write_zero_state), он же
проверяется здесь на прочность.
"""
import random
import unittest
from copy import deepcopy

from engine.death import (DEAD, TERMINAL_LIFE, entity_terminal, is_dead, down_state,
                          settle_zero, sync, tick, write_zero_state)
from engine.economy import COINS, apply_exchange, apply_purchase
from engine.effects import change_pool
from engine.equipment import ammo_available, consume_ammo
from engine.world import (DEAD_STATES, DOWN_STATES, apply_npc_damage, life_state,
                          merge_entities, sync_life)

DEAD_WORDS = ["погиб", "убит", "мёртв", "уничтожен", "dead"]
DOWN_WORDS = ["побеждён", "без сознания", "defeated", "unconscious"]
ALIVE_WORDS = ["жив", "в бою", "убегает", "смотрит"]
REPLY = "Гоблин падает и замирает. Потом он встаёт и говорит, что жив. Гоблин побеждён и лежит."
EVIDENCE = "Гоблин падает и замирает."
SEEDS = (20261218, 7, 11, 13, 42)
STEPS = 1500


def npc(rnd, life=None):
    maximum = rnd.randint(1, 40)
    return {"id": "e1", "name": "Гоблин", "kind": rnd.choice(["npc", "creature"]),
            "hp": rnd.randint(0, maximum), "max_hp": maximum,
            "life_state": life or rnd.choice(["alive", "alive", "defeated", "dead", "destroyed"]),
            "status": rnd.choice(["в бою", "побеждён (0 HP)", "погиб", "уничтожен", "жив"]),
            "location": "лес", "role": "разбойник"}


def check_entity(test, entity, before_terminal, context):
    """Инварианты существа после любого перехода."""
    test.assertTrue(0 <= entity["hp"] <= entity["max_hp"], f"{context}: hp {entity['hp']}/{entity['max_hp']}")
    test.assertIn(type(entity["hp"]), (int,), context)
    if before_terminal:
        test.assertTrue(entity_terminal(entity), f"{context}: смерть отменилась ({entity.get('life_state')})")
        test.assertEqual(entity["life_state"], before_terminal,
                         f"{context}: вид терминального состояния понижен")
    if entity["hp"] == 0:
        test.assertNotEqual(life_state(entity), "alive", f"{context}: hp=0, а существо живо")
    if life_state(entity) in TERMINAL_LIFE:
        test.assertEqual(entity["hp"], 0, f"{context}: терминальное состояние с хитами")
    test.assertIn(entity["life_state"], {"alive", "defeated", "unconscious", *TERMINAL_LIFE}, context)


class NpcTransitionFuzzTest(unittest.TestCase):
    """change_pool, apply_npc_damage, merge_entities и sync_life на одном существе."""

    def test_random_transitions_keep_the_invariants(self):
        for seed in SEEDS:
            rnd = random.Random(seed)
            for step in range(STEPS):
                # Движок нормализует запись при слиянии (sync_life) — стартуем с того же.
                entity = sync_life(npc(rnd))
                before_terminal = entity["life_state"] if entity_terminal(entity) else None
                op = rnd.choice(["pool", "pool", "damage", "damage", "merge", "merge", "sync"])
                context = f"seed={seed} step={step} op={op} before={before_terminal}"
                try:
                    if op == "pool":
                        delta = rnd.randint(-60, 20)
                        change_pool(entity, "hp", delta)
                    elif op == "damage":
                        outcome = {"id": "e1", "hp_after": rnd.choice([0, 0, rnd.randint(0, entity["max_hp"])]),
                                   "hp_before": entity["hp"], "max_hp": entity["max_hp"]}
                        apply_npc_damage([entity], outcome, lethal=rnd.choice([True, False]))
                    elif op == "merge":
                        patch = {"id": "e1", "name": "Гоблин", "kind": "npc",
                                 "status": rnd.choice(DEAD_WORDS + DOWN_WORDS + ALIVE_WORDS),
                                 "evidence": EVIDENCE}
                        merged = merge_entities(
                            {"scene": {"location": "лес", "participants": []}, "world_entities": [entity]},
                            [patch], REPLY)
                        entity = merged[0]
                    else:
                        sync_life(entity)
                except ValueError as exc:
                    # Единственный законный отказ: обычное лечение не поднимает с нуля.
                    self.assertIn("Обычное лечение не воскрешает", str(exc), context)
                    self.assertGreater(delta, 0, context)
                    continue
                check_entity(self, entity, before_terminal, context)

    def test_fuzz_sees_every_terminal_word(self):
        """Покрытие: если бы фаззер не задевал DEAD_STATES/DOWN_STATES, он бы молчал зря."""
        seen = set()
        for seed in SEEDS[:2]:
            rnd = random.Random(seed)
            for _ in range(400):
                entity = npc(rnd, life="alive")
                word = rnd.choice(DEAD_WORDS + DOWN_WORDS + ALIVE_WORDS)
                merged = merge_entities(
                    {"scene": {"location": "лес", "participants": []}, "world_entities": [entity]},
                    [{"id": "e1", "name": "Гоблин", "kind": "npc", "status": word,
                      "evidence": EVIDENCE}], REPLY)
                seen.add(life_state(merged[0]))
        self.assertTrue({"dead", "defeated", "alive"} <= seen, seen)
        self.assertTrue(set(DEAD_WORDS) & DEAD_STATES)
        self.assertTrue(set(DOWN_WORDS) & DOWN_STATES)


class HeroTransitionFuzzTest(unittest.TestCase):
    """death.sync, tick и settle_zero на герое во всех трёх режимах."""

    def test_random_transitions_keep_the_invariants(self):
        for seed in SEEDS:
            rnd = random.Random(seed)
            for step in range(STEPS // 3):
                state = {"hp": rnd.randint(0, 20), "max_hp": 20, "world_minute": 100,
                         "death_mode": rnd.choice(["soft", "standard", "hardcore"])}
                was_dead = False
                for move in range(rnd.randint(1, 12)):
                    op = rnd.choice(["pool", "pool", "sync", "sync", "tick", "settle"])
                    context = f"seed={seed} step={step} move={move} op={op} state={state}"
                    try:
                        if op == "pool":
                            change_pool(state, "hp", rnd.randint(-25, 25))
                        elif op == "sync":
                            result = None
                            roll = rnd.random()
                            if roll < 0.3:
                                result = {"success": rnd.choice([True, False]),
                                          "check": rnd.choice([
                                              {"kind": "damage", "effect": "hero_damage"},
                                              {"kind": "attack", "target": "hero"},
                                              {"kind": "check"}])}
                            elif roll < 0.5:
                                result = {"check": {"death_save": True},
                                          "total": rnd.randint(1, 25), "rolls": [rnd.randint(1, 20)]}
                            sync(state, result=result)
                        elif op == "tick":
                            state["world_minute"] += rnd.randint(0, 30)
                            tick(state)
                        else:
                            settle_zero(state)
                    except ValueError as exc:
                        self.assertIn("Обычное лечение не воскрешает", str(exc), context)
                        continue
                    hp = state.get("hp")
                    self.assertIs(type(hp), int, context)
                    self.assertGreaterEqual(hp, 0, context)
                    self.assertLessEqual(hp, state["max_hp"], context)
                    down = down_state(state)
                    if down and down["state"] == DEAD:
                        self.assertEqual(hp, 0, context)
                    if was_dead:
                        self.assertTrue(is_dead(state), f"{context}: мёртвый ожил без revive()")
                    was_dead = was_dead or is_dead(state)


class InventoryTransitionFuzzTest(unittest.TestCase):
    """Покупка, размен и расход боеприпасов: кошелёк и количества не уходят в минус."""

    def test_random_purchases_keep_the_invariants(self):
        for seed in SEEDS:
            rnd = random.Random(seed)
            for step in range(STEPS // 3):
                state = {"gold": rnd.randint(0, 200), "silver": rnd.randint(0, 99),
                         "copper": rnd.randint(0, 99),
                         "inventory": [{"name": "Стрелы", "quantity": rnd.choice([1, 2, 5, 0, -1, None, "3"])}
                                       for _ in range(rnd.randint(0, 3))]}
                op = rnd.choice(["buy", "buy", "buy", "buy_change", "ammo", "exchange"])
                context = f"seed={seed} step={step} op={op} state={deepcopy(state)}"
                try:
                    if op in ("buy", "buy_change"):
                        apply_purchase(state, {"item": rnd.choice(["Стрелы", "Зелье", "Верёвка"]),
                                               "quantity": rnd.choice([1, 2, 5, 99, 100, 0, -1]),
                                               "currency": rnd.choice(list(COINS)),
                                               "price": rnd.choice([0, 1, 3, 10, 999])},
                                       make_change=op == "buy_change")
                    elif op == "ammo":
                        if ammo_available(state, "arrow"):
                            consume_ammo(state, "arrow")
                    else:
                        apply_exchange(state, {"from": rnd.choice(list(COINS)),
                                               "to": rnd.choice(list(COINS)),
                                               "amount": rnd.choice([1, 5, 10, 100])})
                except ValueError:
                    continue
                for coin in COINS:
                    self.assertIs(type(state.get(coin, 0)), int, context)
                    self.assertGreaterEqual(state.get(coin, 0), 0, f"{context}: {coin} в минусе")
                for item in state["inventory"]:
                    if isinstance(item, dict) and item.get("name") == "Зелье":
                        self.assertIs(type(item["quantity"]), int, context)
                        self.assertGreater(item["quantity"], 0, context)
                self.assertGreaterEqual(ammo_available(state, "arrow"), 0, context)


class SingleZeroWriterTest(unittest.TestCase):
    """Правило нулевого состояния живёт в одном месте и не понижает терминальное."""

    def test_destroyed_survives_damage_and_change_pool(self):
        golem = {"id": "c1", "name": "Голем", "kind": "creature", "hp": 0, "max_hp": 20,
                 "life_state": "destroyed", "status": "уничтожен"}
        change_pool(golem, "hp", -1)
        self.assertEqual(golem["life_state"], "destroyed")
        apply_npc_damage([golem], {"id": "c1", "hp_after": 0}, lethal=False)
        self.assertEqual(golem["life_state"], "destroyed")

    def test_writer_is_one_function_for_all_paths(self):
        import inspect
        from engine import effects, world
        source_world = inspect.getsource(world)
        source_effects = inspect.getsource(effects)
        for source in (source_world, source_effects):
            self.assertIn("write_zero_state(", source)
        self.assertNotIn("life_state']='dead'", source_world)
        self.assertNotIn("life_state']='dead'", source_effects)
        self.assertNotIn("life_state'] = 'dead'", source_world)

    def test_unconscious_stays_unconscious(self):
        entity = {"kind": "npc", "hp": 0, "max_hp": 10, "life_state": "unconscious",
                  "status": "без сознания"}
        sync_life(entity)
        self.assertEqual(entity["life_state"], "unconscious")

    def test_writer_refuses_to_revive_a_terminal_entity(self):
        dead = {"kind": "npc", "hp": 0, "max_hp": 10, "life_state": "dead", "status": "погиб"}
        write_zero_state(dead, lethal=False)
        self.assertEqual(dead["life_state"], "dead")
        self.assertTrue(entity_terminal(dead))


if __name__ == "__main__":
    unittest.main()
