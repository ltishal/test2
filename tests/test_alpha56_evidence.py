"""Alpha 5.4.4: улика по словам, hp решает смерть, льгота не платится дважды.

Все три дефекта найдены в журнале 12:46–12:49, не придуманы.

1. Улика сравнивалась посимвольно. В реплике «...не поднимается; бой...», в evidence
   «...не поднимается.». Один знак — и патч существа отбрасывался целиком, молча.
   Лучник выжил при 1 HP не потому, что так задумано, а потому что точка с запятой
   случайно спасла его от собственной смерти.

2. Как только улику начнёшь сравнивать по-человечески, всплывает вторая беда: проза
   объявляет «побеждён», урон дал 7 из 8 HP, и существо с 1 HP умирает от описания.
   Поэтому hp стало единственным источником смерти: положительный hp отменяет
   объявленную гибель.

3. Льгота за положение цели применялась дважды: движок снижал DC на 2, а мастер
   независимо писал 2d20kh1. В журнале это ровно так и вышло — DC 8 и бросок с
   преимуществом. Теперь ситуацию оплачивает либо формула, либо DC, но не обе.
"""
import os
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from engine.combat import announced_advantage, attack_defense, situation_modifier
from engine.state import DEFAULT_STATE, apply_state
from engine.world import evidence_ok, merge_entities
from campaign import pending_check

ARCHER = "2f530ad926ff46e08b7eb5e9e18848da"
LOCATION = "Дорога в Фандалин"


def archer(hp=1, **over):
    entity = {"id": ARCHER, "name": "Гоблин-лучник засады", "kind": "creature",
              "location": LOCATION, "status": "active", "life_state": "alive",
              "threat": "minor", "hp": hp, "max_hp": 8}
    entity.update(over)
    return entity


def state(entities=None):
    value = deepcopy(DEFAULT_STATE)
    value.update({"name": "Пук пук", "race": "человек", "class": "воин", "hp": 8, "max_hp": 12,
                  "character_setup_pending": False, "cover": "нет",
                  "weapon_in_hand": "длинный меч", "world_minute": 601,
                  "scene": {"id": "s1", "location": LOCATION, "time": "День 1, 10:01",
                            "goal": "Отбиться от засады",
                            "participants": ["Пук пук", "Гоблин-лучник засады"],
                            "situation": "бой"},
                  "world_entities": entities if entities is not None else [archer()]})
    return value


REPLY_TURN3 = ("Удар сбивает гоблина с ног. Он падает в заросли и больше не поднимается; "
               "бой с лучником окончен.")
EVIDENCE_TURN3 = "Он падает в заросли и больше не поднимается."


class EvidenceTest(unittest.TestCase):
    """Улика — цитата по смыслу, а не побайтово."""

    def test_semicolon_instead_of_period_still_counts(self):
        self.assertTrue(evidence_ok(EVIDENCE_TURN3, REPLY_TURN3))
        self.assertNotIn(EVIDENCE_TURN3, REPLY_TURN3)   # посимвольно не совпадает

    def test_exact_quote_counts(self):
        self.assertTrue(evidence_ok("бой с лучником окончен", REPLY_TURN3))

    def test_short_evidence_is_rejected(self):
        # «упал» найдётся где угодно и ничего не подтверждает.
        self.assertFalse(evidence_ok("упал", REPLY_TURN3))

    def test_evidence_absent_from_reply_is_rejected(self):
        self.assertFalse(evidence_ok("Гоблин вскидывает лук и стреляет",
                                     REPLY_TURN3))

    def test_evidence_from_another_turn_is_rejected(self):
        # Слова есть, но в другом порядке — это уже не цитата.
        self.assertFalse(evidence_ok("поднимается не больше и падает",
                                     REPLY_TURN3))


class DeathByHpTest(unittest.TestCase):
    """Смерть назначает hp, а не проза."""

    def _patch(self, hp):
        entities = [archer(hp=hp)] if hp is not None else [
            {"id": ARCHER, "name": "Гоблин-лучник засады", "kind": "creature",
             "location": LOCATION, "status": "active", "life_state": "alive", "threat": "minor"}]
        # survivor_id — это то, что движок знает про урон: кого бросок оставил живым.
        out = merge_entities(state(entities),
                             [{"id": ARCHER, "name": "Гоблин-лучник засады", "kind": "creature",
                               "location": LOCATION, "status": "побеждён", "threat": "minor",
                               "evidence": EVIDENCE_TURN3}], REPLY_TURN3,
                             survivor_id=ARCHER if hp else None)
        return [e for e in out if e["id"] == ARCHER][0]

    def test_one_hp_survives_a_declared_defeat(self):
        # Ровно журнальный случай: 7 урона по 8 HP.
        entity = self._patch(1)
        self.assertEqual(entity["hp"], 1)
        self.assertEqual(entity["life_state"], "alive")
        self.assertEqual(entity["status"], "active")

    def test_narrative_kill_without_damage_still_works(self):
        # Сюжетная смерть без броска — законный приём, защита её не трогает.
        out = merge_entities(state([archer(hp=8)]),
                             [{"id": ARCHER, "name": "Гоблин-лучник засады", "kind": "creature",
                               "location": LOCATION, "status": "побеждён", "threat": "minor",
                               "evidence": EVIDENCE_TURN3}], REPLY_TURN3)
        entity = [e for e in out if e["id"] == ARCHER][0]
        self.assertNotEqual(entity["life_state"], "alive")

    def test_zero_hp_is_defeated(self):
        entity = self._patch(0)
        self.assertNotEqual(entity["life_state"], "alive")

    def test_story_npc_without_hp_can_still_die(self):
        # У NPC вне боя hp нет, и объявленная гибель должна проходить.
        entity = self._patch(None)
        self.assertNotEqual(entity["life_state"], "alive")


class AdvantageTest(unittest.TestCase):
    """Льгота за положение цели платится один раз."""

    PRONE = "Гоблин-лучник лежит раненый в зарослях. Ты наносишь удар по лежащей цели."

    def test_reads_advantage_from_formula(self):
        self.assertEqual(announced_advantage("Атака. `/roll 2d20kh1+5`"), "adv")
        self.assertEqual(announced_advantage("Атака. `/roll 2d20kl1+5`"), "dis")
        self.assertEqual(announced_advantage("Атака. `/roll 1d20+5`"), "")

    def test_prone_melee_does_not_discount_when_advantage_given(self):
        # Журнал 12:48: было DC 8 И 2d20kh1 одновременно.
        self.assertEqual(situation_modifier(self.PRONE, "Гоблин-лучник", advantage="adv"), 0)

    def test_prone_melee_discounts_when_formula_is_plain(self):
        self.assertEqual(situation_modifier(self.PRONE, "Гоблин-лучник"), -2)

    def test_prone_ranged_does_not_penalise_when_disadvantage_given(self):
        self.assertEqual(situation_modifier(self.PRONE, "Гоблин-лучник", ranged=True,
                                            advantage="dis"), 0)

    def test_prone_ranged_penalises_when_formula_is_plain(self):
        self.assertEqual(situation_modifier(self.PRONE, "Гоблин-лучник", ranged=True), 2)

    def test_attack_defence_passes_advantage_through(self):
        value = state()
        target = value["world_entities"][0]
        self.assertEqual(attack_defense(value, target, self.PRONE, advantage="adv"), 10)
        self.assertEqual(attack_defense(value, target, self.PRONE), 8)


class AbilityFieldTest(unittest.TestCase):
    """В ability место характеристике, а не оружию."""

    def _check(self, ability):
        reply = "Атака длинным мечом.\n\nМодификатор +5. Команда: `/roll 1d20+5`."
        return pending_check(reply, {"kind": "attack", "title": "Атака длинным мечом",
                                     "target": "Гоблин-лучник", "ability": ability},
                             defense_dc=10) or {}

    def test_weapon_name_is_dropped(self):
        # Журнал 12:48: "ability": "длинный меч".
        self.assertEqual(self._check("длинный меч").get("ability"), "")

    def test_stat_is_kept(self):
        self.assertEqual(self._check("str").get("ability"), "str")

    def test_special_ability_is_kept(self):
        self.assertEqual(self._check("Второе дыхание").get("ability"), "Второе дыхание")


class JournalReplayTest(unittest.TestCase):
    """Сквозной прогон хода 3 из журнала: улика проходит, смерть не проходит."""

    def setUp(self):
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only", "YANDEX_API_KEY": "",
                                           "OPENAI_BASE_URL": "http://invalid.invalid",
                                           "SAVES_DIR": tempfile.mkdtemp(prefix="alpha544-")})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_seven_damage_on_eight_hp_leaves_the_archer_alive(self):
        from campaign import roll_result
        work = state([archer(hp=8)])
        check = {"id": "c1", "scene_id": "s1", "kind": "damage", "title": "Урон длинного меча",
                 "target": "Гоблин-лучник засады", "dc": None, "expr": "1d8+3", "effect": "",
                 "ability": "str", "world_target_id": ARCHER}
        work["pending_check"] = check
        result = roll_result(check, {"expr": "1d8+3", "rolls": [4], "check_id": "c1"})
        delta = {"world_entities": [{"id": ARCHER, "name": "Гоблин-лучник засады",
                                     "kind": "creature", "description": "Гоблин с коротким луком.",
                                     "location": LOCATION, "status": "побеждён",
                                     "threat": "minor", "evidence": EVIDENCE_TURN3}]}
        out = apply_state(
            [{"role": "user", "content": "[[БРОСОК]] 1d8+3 = 7."},
             {"role": "assistant", "content": REPLY_TURN3}],
            work, None, result, inline_delta=delta,
            fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("сеть")))
        entity = [e for e in out["world_entities"] if e["id"] == ARCHER][0]
        self.assertEqual(entity["hp"], 1, "урон 7 по 8 HP должен оставить 1 HP")
        self.assertEqual(entity["life_state"], "alive",
                         "описание не имеет права убить существо с 1 HP")


if __name__ == "__main__":
    unittest.main()
