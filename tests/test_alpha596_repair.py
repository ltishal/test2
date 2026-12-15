"""Three fixes, one each: the ruler, the fence, and the second question.

C — the eval could not tell "nothing to apply" from "applied nothing", and scored an archetype
that deliberately carries no engine fields as seven dead deltas out of eight.

B — the inline path threw away a perfectly good delta because the model wrapped it in a
markdown fence inside markers that already delimit it, then paid for a second extraction call.

A — refusals were recorded and never acted on. Now a shape refusal earns exactly one narrow
retry, evidence refusals earn none, and the retry is merged by the same functions as the
first pass.
"""
import json
import unittest
from unittest.mock import patch

from engine import repair
from engine.journal import TurnJournal, read_entries
from engine.rejections import DUPLICATE, EVIDENCE, OVERFLOW, SHAPE, Rejections
from engine.turn_protocol import DeltaStream, payload_json


class FenceTest(unittest.TestCase):
    """B: presentation is not a protocol error."""

    def test_fenced_body_is_parsed_and_flagged(self):
        value, cleaned = payload_json('```json\n{"hp": 1}\n```')
        self.assertEqual(value, {"hp": 1})
        self.assertTrue(cleaned)

    def test_throat_clearing_before_the_object_is_tolerated(self):
        value, cleaned = payload_json('Вот изменения листа:\n{"hp": 1}')
        self.assertEqual(value, {"hp": 1})
        self.assertTrue(cleaned)

    def test_a_clean_body_is_not_touched(self):
        value, cleaned = payload_json('{"hp": 1}')
        self.assertEqual(value, {"hp": 1})
        self.assertFalse(cleaned, "чистый блок не должен считаться вылеченным")

    def test_a_damaged_object_still_fails(self):
        """Tolerance stops where reading stops. A syntax error is not presentation.

        This test used to open with `{"hp": 1,}` as its example of a damaged object. Since
        5.9.8 that is no longer damaged: a comma before a closing bracket has exactly one
        reading, and production was paying two extraction calls to refuse it. What remains
        genuinely unreadable is an object that never closes, or one written with the wrong
        quoting - there is no single thing those could mean.
        """
        for text in ('{"hp": 1', "{'hp': 1}", '{"hp": "1"', '{"hp": 1}}}}}'):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    payload_json(text)
        with self.assertRaises(ValueError):
            payload_json('просто текст без объекта')

    def test_stream_records_that_it_had_to_clean(self):
        stream = DeltaStream()
        stream.feed('Герой ждёт.\n[[STATE_DELTA]]\n```json\n{"hp": 7}\n```\n[[/STATE_DELTA]]')
        self.assertEqual(stream.finish(), {"hp": 7})
        self.assertTrue(stream.cleaned)

    def test_text_after_the_block_is_still_refused(self):
        stream = DeltaStream()
        stream.feed('[[STATE_DELTA]]\n{"hp": 7}\n[[/STATE_DELTA]]\nи ещё слова')
        self.assertIsNone(stream.finish())
        self.assertEqual(stream.reason, "текст после блока")


class KindTest(unittest.TestCase):
    """A rests on this: only SHAPE is worth asking about again."""

    def test_fields_are_collected_in_order_and_once(self):
        box = Rejections()
        box.add("facts[1]", "нет subject")
        box.add("quests[0]", "нет name")
        box.add("facts[2]", "нет id")
        self.assertEqual(box.fields(), ("facts", "quests"))

    def test_evidence_is_never_a_repair_target(self):
        box = Rejections()
        box.add("item_transfers[0]", "передача не подтверждена", kind=EVIDENCE)
        self.assertEqual(box.fields(), ())
        self.assertIsNone(repair.brief(box), "спрашивать заново не о чем")

    def test_duplicate_is_not_a_defect_at_all(self):
        box = Rejections()
        box.add("npc_actions[1]", "действие уже записано", kind=DUPLICATE)
        self.assertEqual(box.fields(), ())
        self.assertIsNone(repair.brief(box))

    def test_fields_outside_the_repairable_set_are_ignored(self):
        box = Rejections()
        box.add("item_transfers[0]", "нет id предмета")
        box.add("inventory_remove[0]", "нет ни id, ни названия")
        self.assertEqual(box.fields(), (), "перенос и списание не повторяем: двойное списание")

    def test_counts_keep_overflow_visible(self):
        box = Rejections()
        box.add("facts[1]", "нет id", kind=OVERFLOW)
        self.assertEqual(box.counts()[OVERFLOW], 1)

    def test_brief_names_the_field_and_the_reason(self):
        box = Rejections()
        box.add("facts[2]", "нет id")
        text = repair.brief(box)
        self.assertTrue(text.startswith(repair.HEADER))
        self.assertIn("facts[2]: нет id", text)
        self.assertIn("только эти ключи: facts", text)
        self.assertIn("не придумывай подтверждений", text)


class RepairTest(unittest.TestCase):
    """A: one narrow question, merged by the same functions."""

    def state(self):
        return {"facts": [{"id": "a", "subject": "A", "detail": "B", "status": "reported"}],
                "quests": [], "scene": {"location": "Мост"}, "world_minute": 10}

    def test_supplement_of_another_field_is_ignored(self):
        """The whitelist is the safety property: damage in a repair answer must not apply."""
        state = self.state()
        fields = ("facts",)
        repair.merge_repair(state, {"hp_delta": -3, "facts": [{"id": "b", "subject": "C",
                                                              "detail": "D"}]},
                            fields, latest="")
        self.assertNotIn("hp", state, "повтор не имеет права трогать здоровье")
        self.assertEqual({fact["id"] for fact in state["facts"]}, {"a", "b"})

    def test_hp_in_the_state_is_untouched(self):
        state = {**self.state(), "hp": 12}
        repair.merge_repair(state, {"hp": 0, "hp_delta": -12}, ("facts",), latest="")
        self.assertEqual(state["hp"], 12)

    def test_one_attempt_only(self):
        calls = []

        def fetch(messages):
            calls.append(messages[-1]["content"])
            return {"facts": [{"id": "x", "subject": "A", "detail": "B"}]}

        box = Rejections()
        box.add("facts[0]", "нет id")
        repair.attempt({"facts": []}, [{"role": "assistant", "content": "текст"}], box, fetch,
                       latest="текст")
        self.assertEqual(len(calls), 1, "одна попытка, не цикл")
        self.assertTrue(calls[0].startswith(repair.HEADER))

    def test_nothing_to_ask_means_no_call(self):
        calls = []

        def fetch(messages):
            calls.append(messages)
            return {"facts": []}

        box = Rejections()
        box.add("item_transfers[0]", "не подтверждена", kind=EVIDENCE)
        repair.attempt({"facts": []}, [], box, fetch, latest="")
        self.assertEqual(calls, [])

    def test_a_failed_repair_does_not_fail_the_turn(self):
        def fetch(messages):
            raise RuntimeError("провайдер упал")

        box = Rejections()
        box.add("facts[0]", "нет id")
        self.assertEqual(repair.attempt({"facts": []}, [], box, fetch, latest=""), [])

    def test_quests_go_through_the_same_merge(self):
        state = {"quests": [], "facts": [], "scene": {}, "world_minute": 0}
        applied = repair.merge_repair(
            state, {"quests": [{"name": "Найти кузнеца", "status": "active",
                                "stages": ["Спросить на рынке"]}]},
            ("quests",), latest="")
        self.assertEqual(applied, ["quests"])
        self.assertEqual(len(state["quests"]), 1)

    def test_ungrounded_npc_action_is_still_refused_on_retry(self):
        """The second chance does not lower the bar: grounding is checked again."""
        box = Rejections()
        state = {"facts": [], "scene": {}, "world_minute": 0}
        repair.merge_repair(state, {"npc_actions": [{"id": "шаг", "actor": "Волк",
                                                     "evidence": "Волк отступает."}]},
                            ("npc_actions",), latest="Ничего такого не было.",
                            rejected=box)
        self.assertEqual(state["facts"], [])
        self.assertIn("не подтверждено", box.entries()[0])


class EffectMetricTest(unittest.TestCase):
    """C: the ruler itself."""

    def classify(self, delta, protocol_ok=True, applied_ok=False):
        from eval.run import _classify_effect
        rec = {"delta": delta, "protocol_ok": protocol_ok, "applied_ok": applied_ok}
        _classify_effect(rec)
        return rec

    def test_keys_the_engine_never_applies_are_not_a_dead_delta(self):
        rec = self.classify({"mana": 999, "mood": "насторожен"})
        self.assertEqual(rec["applicable"], [])
        self.assertTrue(rec["noop"])
        self.assertFalse(rec["silent"], "это не находка, это нечего применять")

    def test_a_known_field_that_did_not_land_is_a_dead_delta(self):
        rec = self.classify({"hp_delta": -3})
        self.assertEqual(rec["applicable"], ["hp_delta"])
        self.assertFalse(rec["noop"])
        self.assertTrue(rec["silent"])

    def test_server_owned_and_ignored_fields_do_not_count(self):
        rec = self.classify({"xp": 50, "last_state_event_id": "x"})
        self.assertEqual(rec["applicable"], [])
        self.assertTrue(rec["noop"])

    def test_a_rejected_block_is_neither(self):
        rec = self.classify(None, protocol_ok=False)
        self.assertFalse(rec["silent"])
        self.assertFalse(rec["noop"])


class AppWiringTest(unittest.TestCase):
    """A end to end: the retry happens, costs one call, and lands in the journal."""

    def setUp(self):
        import os
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-only",
                                           "YANDEX_API_KEY": "",
                                           "SAVES_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        import app
        self.app = app
        self.path = os.path.join(self.temp.name, "turns.jsonl")
        self.saved_journal = app.JOURNAL
        app.JOURNAL = TurnJournal(self.path)
        self.addCleanup(setattr, app, "JOURNAL", self.saved_journal)
        self.saved_fetch = app._fetch_state_delta
        self.addCleanup(setattr, app, "_fetch_state_delta", self.saved_fetch)

    def run_turn(self, answers):
        """`answers` is called with the message list and returns a delta dict."""
        seen = []

        def fetch(_turn_id, messages, _is_setup):
            seen.append(messages[-1].get("content", ""))
            return answers(len(seen), messages)

        self.app._fetch_state_delta = fetch
        from eval.corpus import SCENARIOS, scenario_state
        scenario = next(s for s in SCENARIOS if s.id == "damage")
        messages = [{"role": "user", "content": scenario.action},
                    {"role": "assistant", "content": scenario.reply}]
        # Solo path: no inline block, so apply_state asks our fetch — and the repair can ask
        # it a second time through the same closure.
        state = self.app.extract_state(messages, scenario_state(scenario), "t", None)
        return state, seen, read_entries(self.path)[0]

    def test_shape_refusal_buys_exactly_one_retry_and_recovers_the_fact(self):
        def answers(call, messages):
            if call == 1:
                return {"facts": [{"id": "улика", "detail": "без субъекта"}]}
            return {"facts": [{"id": "улика", "subject": "Стражник", "detail": "Клочок ткани."}]}

        state, seen, entry = self.run_turn(answers)
        self.assertEqual(len(seen), 2, "ровно один повтор")
        self.assertTrue(seen[1].startswith(repair.HEADER))
        self.assertEqual([fact["id"] for fact in state["facts"]], ["улика"])
        self.assertEqual(entry["rejected"][0], "facts[0]: нет subject")
        self.assertEqual(entry["repaired"], ["facts"])

    def test_evidence_refusal_buys_no_retry(self):
        def answers(call, messages):
            return {"item_transfers": [{"id": "item-1", "quantity": 1, "holder": "Стражник",
                                        "evidence": "Ничего об этом не сказано."}]}

        state, seen, entry = self.run_turn(answers)
        self.assertEqual(len(seen), 1, "обоснование повтор не заслуживает")
        self.assertEqual(entry["repaired"], [])

    def test_a_clean_turn_costs_nothing_extra(self):
        def answers(call, messages):
            return {"hp_delta": -3, "hp_event": "три здоровья"}

        _state, seen, entry = self.run_turn(answers)
        self.assertEqual(len(seen), 1)
        self.assertEqual(entry["rejected"], [])
        self.assertEqual(entry["repaired"], [])

    def test_repair_cannot_smuggle_damage_in(self):
        """The whole safety argument for the retry, at the real entry point."""
        def answers(call, messages):
            if call == 1:
                return {"facts": [{"detail": "без id"}]}
            return {"hp": 0, "hp_delta": -30,
                    "facts": [{"id": "улика", "subject": "Стражник", "detail": "Клочок ткани."}]}

        state, _seen, _entry = self.run_turn(answers)
        self.assertEqual(state["hp"], 12, "здоровье не тронуто повтором")
        self.assertEqual(len(state["facts"]), 1)


if __name__ == "__main__":
    unittest.main()
