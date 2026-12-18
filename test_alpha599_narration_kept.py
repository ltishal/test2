# -*- coding: utf-8 -*-
"""The narrator used to be silenced by an internal refusal.

The player reported: after character creation the master answered only "Сцена продолжается.
Подтверждённый результат хода указан ниже. Текущее место: ..." and nothing else - no scene, no
surroundings, no description. That line was not a model answer and not an error: it was a
substitution in commit_party_turn that replaced the whole narration whenever the effect log held
a refusal.

These tests pin the two halves of the fix: a non-empty narration is never replaced, and the stub
survives only for a narration that is genuinely empty.
"""
import re
import unittest
from inspect import getsource

from engine.turns import narration_over_refusals

REFUSAL = "Эффект 1 не применён: Нет подтверждения в повествовании"
REJECTED = "Отклонено: покупка не состоялась."

STORY = ("Ворота дрожат от ветра. Каменные ниши по обе стороны затянуло плющом, "
         "и в глубине двора кто-то тихо переступает с ноги на ногу.")


class StorySurvivesARefusalTest(unittest.TestCase):
    def test_the_scene_is_not_replaced(self):
        """The exact regression: a refusal used to wipe everything the master wrote."""
        self.assertEqual(
            narration_over_refusals(STORY, [REFUSAL], [], "Заброшенный монастырь — ворота"),
            STORY)

    def test_the_same_holds_for_other_refusal_lines(self):
        for line in (REFUSAL, REJECTED, "Эффект 12 не применён: некорректные данные"):
            with self.subTest(line=line[:24]):
                self.assertEqual(narration_over_refusals(STORY, [line], [], "Тракт"), STORY)

    def test_no_refusal_at_all_changes_nothing(self):
        self.assertEqual(narration_over_refusals(STORY, [], [], "Тракт"), STORY)

    def test_the_resolution_strip_is_where_the_refusal_belongs(self):
        """The information was never lost: it reaches the player through `resolution`.

        This is why the stub said nothing new - `details.extend(effect_log)` puts the same
        refusal into the confirmed-result strip beside the narration.
        """
        from engine import turns
        source = getsource(turns.commit_party_turn)
        self.assertIn("details.extend(effect_log)", source)
        self.assertIn('reply["resolution"]', source)


class EmptyNarrationStillGetsAStubTest(unittest.TestCase):
    """The one case the stub is good at, kept deliberately."""

    def test_empty_text_with_a_refusal_gets_the_stub(self):
        self.assertEqual(
            narration_over_refusals("", [REFUSAL], [], "Заброшенный монастырь — ворота"),
            "Сцена продолжается. Подтверждённый результат хода указан ниже. "
            "Текущее место: Заброшенный монастырь — ворота.")

    def test_whitespace_counts_as_empty(self):
        self.assertTrue(narration_over_refusals("   \n ", [REFUSAL], [], None)
                        .startswith("Сцена продолжается."))

    def test_the_stub_omits_an_unknown_location(self):
        self.assertEqual(
            narration_over_refusals(None, [REFUSAL], [], None),
            "Сцена продолжается. Подтверждённый результат хода указан ниже.")

    def test_an_empty_turn_without_refusal_stays_empty(self):
        """No refusal, no story: inventing one here would be worse than silence."""
        self.assertEqual(narration_over_refusals("", [], [], "Тракт"), "")


class StaleRefusalTest(unittest.TestCase):
    def test_a_line_from_the_previous_turn_cannot_blank_this_one(self):
        """The log can be carried forward. A carried refusal is not news."""
        self.assertEqual(narration_over_refusals("", [REFUSAL], [REFUSAL], "Тракт"), "")

    def test_a_new_line_beside_a_stale_one_still_counts(self):
        both = [REFUSAL, "Отклонено: покупка не состоялась."]
        self.assertIn("Сцена продолжается", narration_over_refusals("", both, [REFUSAL], None))


class TheGuardIsNotCalledUnconditionallyTest(unittest.TestCase):
    def test_commit_no_longer_assigns_the_stub_directly(self):
        """The shape of the old bug: an unconditional assignment inside the commit path."""
        from engine import turns
        source = getsource(turns.commit_party_turn)
        self.assertNotIn('reply["content"] = "Сцена продолжается', source,
                         "заглушка снова присваивается напрямую и затрёт рассказ")
        self.assertIn("narration_over_refusals(", source)


if __name__ == "__main__":
    unittest.main()
