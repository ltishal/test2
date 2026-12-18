"""Level curve (engine/rewards.py).

The numbers below are the game's balance contract, written out explicitly so that a
silent change to LEVEL_THRESHOLDS fails here instead of reaching players.

Alpha 6.3.4 changed the curve on purpose, and the contract was moved with it:
levels 2-10 are untouched; above 10 the flat "+5000 per level" (ten equal steps)
became a growing step (3200, 3600, ... 6800, +400 each). The sum is the same
50 000 XP, so level 20 is still reached at 62 000 XP. At the ceiling xp_next now
equals the threshold of level 20 itself (62 000) instead of 67 000, the start of
a level 21 that does not exist — the XP bar is full at level 20.
"""
import unittest

from engine.rewards import MAX_LEVEL, LEVEL_THRESHOLDS, level_for_xp, xp_threshold_for_level

# XP at which each level begins.
EXPECTED_THRESHOLDS = {2: 100, 3: 250, 4: 500, 5: 1000, 6: 2000,
                       7: 3500, 8: 5500, 9: 8000, 10: 12000,
                       11: 15200, 12: 18800, 13: 22800, 14: 27200, 15: 32000,
                       16: 37200, 17: 42800, 18: 48800, 19: 55200, 20: 62000}

# XP at which the level above begins.
EXPECTED_NEXT = {1: 100, 2: 250, 3: 500, 4: 1000, 5: 2000, 6: 3500, 7: 5500,
                 8: 8000, 9: 12000, 10: 15200, 11: 18800, 12: 22800, 13: 27200,
                 14: 32000, 15: 37200, 16: 42800, 17: 48800, 18: 55200, 19: 62000}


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

    def test_steps_above_ten_grow(self):
        """Было десять ровных ступеней по 5000; теперь каждая следующая больше."""
        steps = [LEVEL_THRESHOLDS[level] - LEVEL_THRESHOLDS[level - 1] for level in range(11, 21)]
        self.assertEqual(steps, [3200, 3600, 4000, 4400, 4800, 5200, 5600, 6000, 6400, 6800])
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(len(set(steps)), len(steps), "ступени не должны быть равны")

    def test_the_tail_still_sums_to_fifty_thousand(self):
        """Потолок не уехал: 20-й уровень по-прежнему на 62 000 XP."""
        self.assertEqual(LEVEL_THRESHOLDS[20], 62000)
        self.assertEqual(LEVEL_THRESHOLDS[20] - LEVEL_THRESHOLDS[10], 50000)

    def test_ceiling_reports_its_own_threshold(self):
        """На 20-м уровне xp_next — порог самого 20-го, а не несуществующего 21-го."""
        self.assertEqual(xp_threshold_for_level(MAX_LEVEL), LEVEL_THRESHOLDS[20])
        self.assertEqual(xp_threshold_for_level(MAX_LEVEL), 62000)
        self.assertEqual(xp_threshold_for_level(MAX_LEVEL + 5), 62000)

    def test_xp_bar_is_full_at_the_ceiling(self):
        """state['xp'] / state['xp_next'] на 20-м уровне — 100%."""
        xp = LEVEL_THRESHOLDS[20]
        self.assertEqual(level_for_xp(xp), MAX_LEVEL)
        self.assertEqual(xp, xp_threshold_for_level(level_for_xp(xp)))
        self.assertEqual(MAX_LEVEL, 20)


if __name__ == '__main__':
    unittest.main()
