"""One name comparison for the whole engine (Alpha 5.3.2).

The constructor used to carry its own names_match, which disagreed with engine.world
on consonant stems (Марк/Марку) and on -е endings (Анна/Анне). These tests hold the
single implementation in place and pin the forms it has to recognise.
"""
import unittest

from engine import constructor, world


class SingleNamesMatchTest(unittest.TestCase):
    def test_constructor_uses_the_world_implementation(self):
        self.assertIs(constructor.names_match, world.names_match)

    def test_consonant_stems_in_oblique_cases_match(self):
        for left, right in [('Марк', 'Марку'), ('Люк', 'Люка'), ('Орен', 'Орену')]:
            with self.subTest(left=left, right=right):
                self.assertTrue(world.names_match(left, right))

    def test_vowel_stems_in_oblique_cases_match(self):
        for left, right in [('Марта', 'Марту'), ('Анна', 'Анне'), ('Нора', 'Нору')]:
            with self.subTest(left=left, right=right):
                self.assertTrue(world.names_match(left, right))

    def test_multiword_names_match_word_by_word(self):
        self.assertTrue(world.names_match('Искра прилива', 'Искру прилива'))
        self.assertTrue(world.names_match('Клинок Брода', 'Клинка Брода'))

    def test_diminutive_pairs_kept_from_the_constructor(self):
        self.assertTrue(world.names_match('волчонок', 'волчонка'))

    def test_adjective_forms_kept_from_the_constructor(self):
        self.assertTrue(world.names_match('Гвинн Старого', 'Гвинн Старым'))

    def test_different_people_stay_different(self):
        for left, right in [('Марк', 'Марта'), ('Орен', 'Оренбург'), ('Марк', 'Марко'),
                            ('Элен', 'Эльза'), ('Кай', 'Кая')]:
            with self.subTest(left=left, right=right):
                self.assertFalse(world.names_match(left, right))

    def test_empty_names_never_match(self):
        for left, right in [('', ''), ('Марк', ''), ('', 'Марк'), (None, 'Марк')]:
            with self.subTest(left=left, right=right):
                self.assertFalse(world.names_match(left, right))


if __name__ == '__main__':
    unittest.main()
