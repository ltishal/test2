"""Level curve (engine/rewards.py).

The numbers below are the game's balance contract, written out explicitly so that a
silent change to LEVEL_THRESHOLDS fails here instead of reaching players.
"""
import unittest

from engine.rewards import LEVEL_THRESHOLDS, level_for_xp, xp_threshold_for_level

# XP at which each level begins.
EXPECTED_THRESHOLDS = {2: 100, 3: 250, 4: 500, 5: 1000, 6: 2000,
                       7: 3500, 8: 5500, 9: 8000, 10: 12000}

# XP at which the level above begins, from 11 upward (+5000 per level).
EXPECTED_NEXT = {1: 100, 2: 250, 3: 500, 4: 1000, 5: 2000, 6: 3500, 7: 5500,
                 8: 8000, 9: 12000, 10: 17000, 11: 22000, 12: 27000, 13: 32000,
                 14: 37000, 15: 42000, 16: 47000, 17: 52000, 18: 57000, 19: 62000}


class LevelCurveTest(unittest.TestCase):
    def test_threshold_table_is_unchanged(self):
        self.assertEqual(LEVEL_THRESHOLDS, EXPECTED_THRESHOLDS)

    def test_next_threshold_is_unchanged(self):
        actual = {level: xp_threshold_for_level(level) for level in EXPECTED_NEXT}
        self.assertEqual(actual, EXPECTED_NEXT)

    def test_explicit_thresholds_belong_to_their_level(self):
        """A threshold is the first XP of the level it maps to, not the last of the previous one."""
        for level, xp in EXPECTED_THRESHOLDS.items():
            with self.subTest(level=level):
                self.assertEqual(level_for_xp(xp), level)
                self.assertEqual(level_for_xp(xp - 1), level - 1)

    def test_next_threshold_starts_the_next_level(self):
        """state['xp_next'] is the XP at which the level above begins."""
        for level, xp in EXPECTED_NEXT.items():
            with self.subTest(level=level):
                self.assertEqual(level_for_xp(xp), level + 1)
                self.assertEqual(level_for_xp(xp - 1), level)

    def test_curve_is_monotonic_and_reaches_every_level(self):
        levels = [level_for_xp(xp) for xp in range(0, 100001)]
        self.assertEqual(levels, sorted(levels))
        self.assertEqual(set(levels), set(range(1, 21)))

    def test_level_never_advances_by_more_than_one_per_xp(self):
        levels = [level_for_xp(xp) for xp in range(0, 100001)]
        jumps = [later - earlier for earlier, later in zip(levels, levels[1:])]
        self.assertEqual(max(jumps), 1)

    def test_max_level_is_twenty(self):
        self.assertEqual(level_for_xp(xp_threshold_for_level(19)), 20)
        self.assertEqual(level_for_xp(10 ** 9), 20)

    def test_non_positive_xp_is_first_level(self):
        self.assertEqual(level_for_xp(0), 1)
        self.assertEqual(level_for_xp(-5), 1)

    def test_level_one_reports_the_first_threshold(self):
        self.assertEqual(xp_threshold_for_level(1), 100)
        self.assertEqual(xp_threshold_for_level(0), 100)


if __name__ == '__main__':
    unittest.main()
