"""Страховка для самих агентов: сканер ловит известный баг, мутатор видит охрану.

Эти тесты не про движок, а про инструменты: если сканер однажды перестанет замечать
запись life_state без охраны, лучше узнать это здесь, а не на следующем Йорене.
"""
import tempfile
import textwrap
import unittest
from pathlib import Path

from tools.agent import invariants, mutate, repro

GUARDLESS = '''
def apply_npc_damage(entities, outcome):
    for e in entities:
        if outcome and e['id']==outcome['id']:
            e['hp']=outcome['hp_after']
            if e['hp']==0: e['status']='побеждён (0 HP)'; e['life_state']='defeated'
    return entities
'''

GUARDED = '''
def apply_npc_damage(entities, outcome, *, lethal=False):
    for e in entities:
        if outcome and e['id']==outcome['id']:
            e['hp']=outcome['hp_after']
            if e['hp']==0:
                if lethal or entity_terminal(e):
                    e['life_state']='dead'
                else:
                    e['life_state']='defeated'
    return entities
'''


def make_diff(path, source_lines):
    body = "".join("+" + line + "\n" for line in source_lines)
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(source_lines)} @@\n{body}"


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "engine").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self, source, path="engine/world.py"):
        (self.root / path).write_text(source, encoding="utf-8")
        diff = make_diff(path, source.strip("\n").splitlines())
        return invariants.scan(diff, self.root)

    def test_guardless_zero_state_is_flagged(self):
        findings = self.scan(GUARDLESS)
        self.assertTrue(any(item.invariant == "INV-1" and item.function == "apply_npc_damage"
                            for item in findings), findings)

    def test_guarded_zero_state_is_clean(self):
        findings = self.scan(GUARDED)
        self.assertEqual([item for item in findings if item.invariant == "INV-1"], [])

    def test_gnu_diff_paths_are_resolved(self):
        """diff -ru пишет old600/engine/world.py — файл всё равно должен найтись."""
        (self.root / "engine" / "world.py").write_text(GUARDLESS, encoding="utf-8")
        diff = make_diff("old600/engine/world.py", GUARDLESS.strip("\n").splitlines())
        findings = invariants.scan(diff, self.root)
        self.assertTrue(any(item.function == "apply_npc_damage" for item in findings), findings)

    def test_duplicate_constant_is_flagged(self):
        source = "def f(obj):\n    if life_state(obj) not in ('dead','destroyed'):\n        obj['life_state']='defeated'\n"
        findings = self.scan(source)
        self.assertTrue(any(item.invariant == "INV-2" for item in findings), findings)

    def test_clean_diff_has_no_findings(self):
        source = "def f(x):\n    return x + 1\n"
        self.assertEqual(self.scan(source), [])


class MutateTest(unittest.TestCase):
    def test_candidates_find_guard_tokens_only_in_code(self):
        diff = ("--- a/engine/world.py\n+++ b/engine/world.py\n@@ -1,3 +1,3 @@\n"
                "+from engine.death import entity_terminal\n"
                "+    if entity_terminal(e):\n"
                "+    if life_state(e) in TERMINAL_LIFE:\n")
        self.assertEqual(sorted(mutate.candidates(diff)),
                         [("engine/world.py", "TERMINAL_LIFE"),
                          ("engine/world.py", "entity_terminal")])

    def test_import_line_is_not_mutated(self):
        source = ("from engine.death import entity_terminal\n"
                  "def f(e):\n"
                  "    return entity_terminal(e)\n")
        mutated, count = mutate.mutate_source(source, "entity_terminal")
        self.assertEqual(count, 1)
        self.assertIn("from engine.death import entity_terminal", mutated)
        self.assertIn("lambda *_a, **_k: False", mutated)

    def test_candidates_find_evidence_ok_for_inv6(self):
        diff = ("--- a/engine/constructor.py\n+++ b/engine/constructor.py\n@@ -1,3 +1,3 @@\n"
                "+        if not evidence_ok(evidence, reply):\n"
                "+            continue\n")
        self.assertEqual(mutate.candidates(diff), [("engine/constructor.py", "evidence_ok")])
        self.assertEqual(mutate.invariant_tokens("INV-6"), ("evidence_ok",))

    def test_evidence_ok_is_mutated_to_always_true(self):
        source = ("def apply_blueprints(state, proposals, reply):\n"
                  "    if not evidence_ok(evidence, reply):\n"
                  "        continue\n")
        mutated, count = mutate.mutate_source(source, "evidence_ok")
        self.assertEqual(count, 1)
        self.assertIn("if not (lambda *_a, **_k: True)(evidence, reply):", mutated)
        self.assertIn("def apply_blueprints", mutated)

    def test_definition_of_evidence_ok_is_not_mutated(self):
        source = ("def evidence_ok(evidence, source, *, min_words=3):\n"
                  "    return evidence in source\n")
        mutated, count = mutate.mutate_source(source, "evidence_ok")
        self.assertEqual(count, 0)
        self.assertEqual(mutated, source)

    def test_terminal_life_definition_is_kept(self):
        source = ('TERMINAL_LIFE = ("dead", "destroyed")\n'
                  "def f(e):\n"
                  "    return life_state(e) in TERMINAL_LIFE\n")
        mutated, count = mutate.mutate_source(source, "TERMINAL_LIFE")
        self.assertEqual(count, 1)
        self.assertIn('TERMINAL_LIFE = ("dead", "destroyed")', mutated)
        self.assertIn("life_state(e) in ()", mutated)


class FingerprintTest(unittest.TestCase):
    def test_fingerprint_keeps_the_things_we_argue_about(self):
        after = {"hp": 7, "max_hp": 12, "down": None, "death_mode": "standard",
                 "scene": {"location": "Опушка"},
                 "world_entities": [{"name": "Йорен", "life_state": "dead", "hp": 0, "status": "погиб"},
                                    {"name": "Тиша", "life_state": "alive", "hp": 7, "status": "в бою"}]}
        fp = repro.fingerprint(after)
        self.assertEqual(fp["scene"], "Опушка")
        self.assertEqual(fp["entities"][0][1], "dead")
        self.assertEqual(len(fp["entities"]), 2)

    def test_fingerprint_survives_missing_fields(self):
        self.assertEqual(repro.fingerprint({})["entities"], [])


if __name__ == "__main__":
    unittest.main()
