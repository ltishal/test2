"""NPC identity: namesakes, titled names and grammatical forms must not multiply entities."""
import unittest

from engine.world import (
    entry_roles,
    merge_entities,
    names_match,
    npc_title_and_name,
    role_from_word,
    role_near_name,
)

SCENE = {'location': 'Двор заставы'}
REPLY_NAMESAKE = 'Торговец Орен остаётся у прилавка.'


def namesakes():
    return [
        {'id': 'guard', 'kind': 'npc', 'name': 'Орен', 'role': 'страж', 'location': SCENE['location']},
        {'id': 'merchant', 'kind': 'npc', 'name': 'Орен', 'role': 'торговец', 'location': SCENE['location']},
    ]


def patch(name, reply, **extra):
    return {'kind': 'npc', 'name': name, 'location': SCENE['location'],
            'description': 'Н NPC на прежнем месте.', 'evidence': reply, **extra}


def merge(entities, patches, reply):
    return merge_entities({'scene': dict(SCENE), 'world_entities': entities}, patches, reply)


class TitledNameTest(unittest.TestCase):
    def test_title_before_and_after_name(self):
        for name in ('Торговец Орен', 'Орен (торговец)', 'Орен-торговец'):
            with self.subTest(name=name):
                self.assertEqual(npc_title_and_name(name), ('торговец', 'орен'))
                self.assertIsNone(npc_title_and_name('Орен')[0])

    def test_role_variants_map_to_canonical_role(self):
        for word in ('торговца', 'торговцу', 'купца', 'купцу', 'стражу', 'возницы'):
            with self.subTest(word=word):
                self.assertIsNotNone(role_from_word(word))
        for word in ('орена', 'Орен', 'торговый'):
            with self.subTest(word=word):
                self.assertIsNone(role_from_word(word))

    def test_names_match_tolerates_inflection_only(self):
        self.assertTrue(names_match('Орен', 'Орена'))
        self.assertTrue(names_match('Орен', 'орену'))
        self.assertFalse(names_match('Марк', 'Марта'))
        self.assertFalse(names_match('Орен', 'Оренбург'))


class NamesakeResolutionTest(unittest.TestCase):
    def test_titled_patch_updates_existing_local_npc(self):
        for name in ('Торговец Орен', 'Орен (торговец)'):
            with self.subTest(name=name):
                entities = merge(namesakes(), [patch(name, REPLY_NAMESAKE, new_entity=True)],
                                 REPLY_NAMESAKE)
                self.assertEqual([entry['id'] for entry in entities], ['guard', 'merchant'])

    def test_inflected_title_updates_existing_npc(self):
        for name in ('Торговца Орена', 'Торговцу Орену', 'Купца Орена', 'Стражу Орену'):
            with self.subTest(name=name):
                reply = f'{name} видно у прилавка.'
                entities = merge(namesakes(), [patch(name, reply, new_entity=True)], reply)
                self.assertEqual([entry['id'] for entry in entities], ['guard', 'merchant'])
                self.assertNotIn(name, [entry['name'] for entry in entities])

    def test_role_mismatch_creates_distinguishable_namesake(self):
        reply = 'Наниматель Орен ждёт у ворот.'
        entities = merge(namesakes(),
                         [patch('Наниматель Орен', reply, role='наниматель', new_entity=True)],
                         reply)
        self.assertEqual(len(entities), 3)
        self.assertEqual(entities[-1]['role'], 'наниматель')

    def test_namesake_elsewhere_is_a_new_entity(self):
        reply = 'Перед вами стоит Орен.'
        elsewhere = [{'id': 'gate', 'kind': 'npc', 'name': 'Орен', 'role': 'страж', 'location': 'Ворота'}]
        entities = merge(elsewhere, [patch('Орен', reply)], reply)
        self.assertEqual(len(entities), 2)
        self.assertEqual(entities[1]['location'], SCENE['location'])

    def test_explicit_new_entity_for_single_namesake_is_honoured(self):
        reply = 'Другой стражник по имени Орен входит во двор.'
        entities = merge([namesakes()[0]], [patch('Орен', reply, new_entity=True)], reply)
        self.assertEqual(len(entities), 2)


class DuplicationGuardTest(unittest.TestCase):
    def test_bare_name_cannot_mint_a_namesake_every_turn(self):
        reply = 'Орен остаётся на месте.'
        state = {'scene': dict(SCENE), 'world_entities': namesakes()}
        for _ in range(10):
            state = {
                'scene': dict(SCENE),
                'world_entities': merge_entities(
                    state, [patch('Орен', reply, description='Тот же Орен.', new_entity=True)], reply),
            }
        entities = state['world_entities']
        self.assertLessEqual(len(entities), 3)
        self.assertLessEqual(sum(1 for entry in entities if not entry.get('role')), 1)
        self.assertEqual([entry['id'] for entry in entities if entry.get('role')],
                         ['guard', 'merchant'])


if __name__ == '__main__':
    unittest.main()


class RoleDictionaryTest(unittest.TestCase):
    """The role vocabulary must cover common professions and their inflections."""

    INFLECTED = {
        'кузнеца': 'кузнец', 'кузнецу': 'кузнец', 'кузнецом': 'кузнец', 'кузнецами': 'кузнец',
        'торговца': 'торговец', 'купцу': 'торговец', 'купцом': 'торговец',
        'трактирщика': 'трактирщик', 'трактирщицу': 'трактирщик',
        'лекаря': 'лекарь', 'знахарю': 'лекарь', 'жреца': 'жрец', 'жрицы': 'жрец',
        'барда': 'бард', 'менестреля': 'бард', 'мага': 'маг', 'ведьму': 'маг',
        'рыцаря': 'рыцарь', 'сотнику': 'капитан', 'палача': 'палач', 'короля': 'король',
        'старейшины': 'вождь', 'шута': 'шут', 'нищего': 'нищий', 'раба': 'раб',
        'писца': 'писарь', 'лесничего': 'лесник', 'конюшего': 'конюх', 'зельевара': 'алхимик',
        'охотниками': 'охотник', 'мельника': 'мельник', 'пиратами': 'пират',
        'оружейника': 'оружейник', 'архивистки': 'архивист',
    }

    NON_ROLES = ['орена', 'озерная', 'торговый', 'каменный', 'магнит', 'работа',
                 'шутка', 'сторожить', 'лекарство', 'воинственный', 'магия']

    def test_inflected_roles_resolve(self):
        for word, expected in self.INFLECTED.items():
            with self.subTest(word=word):
                self.assertEqual(role_from_word(word), expected)

    def test_synonyms_collapse_to_one_canonical_role(self):
        for word in ('купец', 'торговка', 'лавочник', 'коробейник', 'негоциант'):
            with self.subTest(word=word):
                self.assertEqual(role_from_word(word), 'торговец')
        for word in ('лекарь', 'целитель', 'знахарь', 'медик'):
            with self.subTest(word=word):
                self.assertEqual(role_from_word(word), 'лекарь')

    def test_ordinary_words_are_not_roles(self):
        for word in self.NON_ROLES:
            with self.subTest(word=word):
                self.assertIsNone(role_from_word(word))

    def test_vocabulary_is_wide_but_canonical(self):
        from engine.world import NPC_ROLES
        self.assertGreater(len(NPC_ROLES), 200)
        self.assertLess(len(set(NPC_ROLES.values())), len(NPC_ROLES))

    def test_inflected_title_updates_namesake_without_duplicate(self):
        reply = 'Трактирщицу Марту видно за стойкой.'
        existing = [{'id': 'ink', 'kind': 'npc', 'name': 'Марта', 'role': 'трактирщик',
                     'location': SCENE['location']}]
        entities = merge(existing, [patch('Трактирщицу Марту', reply, new_entity=True)], reply)
        self.assertEqual([entry['id'] for entry in entities], ['ink'])


class NameInflectionTest(unittest.TestCase):
    def test_stems_match_across_endings(self):
        self.assertTrue(names_match('Марта', 'Марту'))
        self.assertTrue(names_match('Анна', 'Анну'))
        self.assertTrue(names_match('Марк', 'Марку'))

    def test_different_people_stay_different(self):
        self.assertFalse(names_match('Марк', 'Марта'))
        self.assertFalse(names_match('Орен', 'Оренбург'))


class RoleFromEvidenceTest(unittest.TestCase):
    """Роль тёзки берём из цитаты: модель часто не присылает поле role.
    """

    def test_role_before_the_name(self):
        for evidence in ('Стражник Орен окликает тебя от ворот.',
                         'Кузнец Орен гремит молотом.',
                         'Стражник Орена окликает.',
                         'Кузнецу Орену не до тебя.'):
            with self.subTest(evidence=evidence):
                self.assertTrue(role_near_name('Орен', evidence))

    def test_role_attached_after_the_name(self):
        for evidence, role in (('Орен-стражник у ворот.', 'страж'),
                               ('Орен, стражник заставы, молчит.', 'страж'),
                               ('Орен (торговец) кивает.', 'торговец')):
            with self.subTest(evidence=evidence):
                self.assertEqual(role_near_name('Орен', evidence), role)

    def test_a_mentioned_profession_is_not_a_role(self):
        # Иначе каждое упоминание ремесла рядом с именем рождало бы нового тёзку.
        for evidence in ('Орен торговцев не любит.',
                         'Ты спрашиваешь Орена о торговце.',
                         'Оренбург далеко.'):
            with self.subTest(evidence=evidence):
                self.assertIsNone(role_near_name('Орен', evidence))


class NamesakeRegistrationTest(unittest.TestCase):
    """Второй Орен регистрируется отдельно, а не стирает первого.
    """

    def merchant(self):
        return {'id': 'merchant', 'kind': 'npc', 'name': 'Орен', 'role': 'торговец',
                'location': SCENE['location'], 'description': 'Торговец у прилавка.'}

    def guard(self):
        return {'id': 'guard', 'kind': 'npc', 'name': 'Орен', 'role': 'страж',
                'location': SCENE['location'], 'description': 'Стражник у ворот.'}

    def test_second_namesake_is_registered_without_role_field(self):
        reply = 'Стражник Орен окликает тебя от ворот.'
        entities = merge([self.merchant()],
                         [patch('Орен', reply, description='Стражник у ворот.')], reply)
        self.assertEqual(len(entities), 2)
        self.assertEqual([entry.get('role') for entry in entities], ['торговец', 'страж'])

    def test_the_first_namesake_keeps_his_own_biography(self):
        reply = 'Стражник Орен окликает тебя от ворот.'
        entities = merge([self.merchant()],
                         [patch('Орен', reply, description='Стражник у ворот.')], reply)
        self.assertEqual(entities[0]['description'], 'Торговец у прилавка.')

    def test_the_same_person_is_updated_not_duplicated(self):
        reply = 'Торговец Орен кивает и называет цену.'
        entities = merge([self.merchant()],
                         [patch('Орен', reply, description='Торгует тканями.')], reply)
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]['description'], 'Торгует тканями.')

    def test_third_namesake_registers_too(self):
        reply = 'Кузнец Орен гремит молотом.'
        entities = merge([self.merchant(), self.guard()],
                         [patch('Орен', reply, description='Кузнец.')], reply)
        self.assertEqual(len(entities), 3)
        self.assertEqual(entities[2]['role'], 'кузнец')

    def test_unknown_role_still_does_not_mint_a_copy(self):
        # Роли нигде нет — различить нельзя, а копия на каждом ходу хуже пропуска.
        reply = 'Орен молча смотрит на тебя.'
        entities = merge([self.merchant(), self.guard()], [patch('Орен', reply)], reply)
        self.assertEqual(len(entities), 2)

    def test_namesakes_keep_distinguishable_roles(self):
        reply = 'Стражник Орен окликает тебя от ворот.'
        entities = merge([self.merchant()], [patch('Орен', reply)], reply)
        roles = [entry_roles(entry) for entry in entities]
        self.assertNotEqual(roles[0], roles[1])
        self.assertEqual(len({entry['id'] for entry in entities}), 2)
