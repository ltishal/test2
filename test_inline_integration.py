"""Core route/SQLite integration with a fake model (no external API calls).
If Flask/OpenAI are unavailable, minimal import stubs are used, not HTTP tests.
"""
import importlib.util
import json
import logging
import os
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from campaign import facts_context
from engine.combat import combat_turn
from engine.constructor import learned_spell_from_story
from engine.quests import quest_context
from engine.state import narrated_letter_transfer
from engine.turn_protocol import START, END
from engine.turns import _synchronize_recap


class InlineIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.dict(os.environ, {'OPENAI_API_KEY':'test-only','YANDEX_API_KEY':'','SAVES_DIR':cls.temp.name,'INLINE_STATE_ENABLED':'1','OPENAI_BASE_URL':'http://invalid.invalid'}))
        modules={}
        if importlib.util.find_spec('flask') is None:
            fake=types.ModuleType('flask')
            class Flask:
                logger=logging.getLogger('rpg-test')
                def __init__(self,*a): pass
                def add_url_rule(self,*a,**kw): pass
                def route(self,*a,**kw): return lambda f:f
                def errorhandler(self,*a,**kw): return lambda f:f
                def before_request(self,f): return f
            fake.Flask=Flask
            for n in ('request','jsonify','Response','render_template','stream_with_context','current_app'):
                setattr(fake,n,object())
            modules['flask']=fake
        if importlib.util.find_spec('openai') is None:
            fake=types.ModuleType('openai'); fake.OpenAI=lambda **kwargs:object(); modules['openai']=fake
        with patch.dict(sys.modules,modules):
            spec=importlib.util.spec_from_file_location('rpg_test_app',Path(__file__).resolve().parents[1]/'app.py')
            mod=importlib.util.module_from_spec(spec)
            sys.modules[spec.name]=mod
            spec.loader.exec_module(mod)
        cls.mod=mod

    @classmethod
    def tearDownClass(cls):
        cls.mod._SUMMARY_EXECUTOR.shutdown(wait=True)
        cls.stack.close(); cls.temp.cleanup()

    def setUp(self):
        self.m=self.mod; self.owner='owner'; self.party=uuid4().hex; self.turn=uuid4().hex
        self.m.PARTIES.create(self.owner,self.party,{**self.m.DEFAULT_STATE,'name':'Лис','race':'Эльф','class':'Маг','background':'Скиталец'},[])
        self.data={'party_id':self.party,'request_id':self.turn,'revision':0,'action':{'content':'Осматриваю лес.'}}

    def stream(self, wire, *, attempts=None):
        class FakeStream:
            def __init__(self, text, finish):
                self.text, self.finish = text, finish

            def __iter__(self):
                for char in self.text:
                    yield types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(
                        finish_reason=None, delta=types.SimpleNamespace(content=char))])
                if isinstance(self.finish, Exception):
                    raise self.finish
                yield types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(
                    finish_reason=self.finish, delta=types.SimpleNamespace(content=None))])

            def close(self):
                pass

        streams = iter(FakeStream(*attempt) for attempt in (attempts or [(wire, 'stop')]))
        req = types.SimpleNamespace(get_json=lambda **kw: self.data, headers={}, cookies={})
        with patch.multiple(self.m, request=req, _owner=lambda: self.owner,
                            _check_presence=lambda *a, **kw: {'admitted': True},
                            _finish_chat_presence=lambda *a: None, _start_stream=lambda *a, **kw: next(streams),
                            Response=lambda value, **kw: value, stream_with_context=lambda value: value):
            answer = self.m.api_chat()
            return answer if isinstance(answer, str) else ''.join(answer)

    def commit(self):
        with patch.multiple(self.m,_owner=lambda:self.owner,_snapshot_response=lambda x:x,_schedule_summary=lambda *a,**kw:None):
            return self.m._commit_party_turn(self.data)

    def test_local_preview_retry_separate_from_final(self):
        self.data['preview_v1'] = True
        story = 'Дождь стихает.'
        wire = story + START + '{"scene":{"location":"Лес"}}' + END
        with patch.object(self.m, 'LOCAL_FAST', True):
            text = self.stream('', attempts=[('Обрыв', 'length'), (wire, 'stop')])
        frames = [json.loads(line) for line in text.splitlines()]
        self.assertIn(['preview', ''], frames)
        self.assertNotIn('STATE_DELTA', text)
        self.assertNotIn('location', text)
        self.assertEqual(''.join(v for k,v in frames if k=='reply'), story+self.m.TURN_COMPLETE)
        self.assertEqual(self.commit()['messages'][-1]['content'],story)

    def test_local_json_extraction(self):
        answer = types.SimpleNamespace(choices=[types.SimpleNamespace(
            finish_reason='stop', message=types.SimpleNamespace(content='{}'))])
        with patch.object(self.m, 'STATE_JSON_MODE', True), patch.object(
                self.m, '_measured_completion', return_value=answer) as send:
            self.assertEqual(self.m._fetch_state_delta(self.turn, [], False), {})
            self.assertEqual(send.call_args.kwargs['response_format'], {'type':'json_object'})

    def test_one_call_persists_world_and_retries_do_not_repeat(self):
        story='Перед тобой возникает Зеркальный волк.'
        wire=story+START+'{"world_entities":[{"kind":"creature","name":"Зеркальный волк","threat":"normal","evidence":"'+story+'"}],"scene":{"location":"Лес"}}'+END
        self.assertEqual(self.stream(wire),story+self.m.TURN_COMPLETE)
        with patch.object(self.m,'_measured_completion',side_effect=AssertionError('Second model call not allowed')):
            saved=self.commit(); replay=self.commit()
        self.assertEqual(saved['revision'],1)
        self.assertEqual(saved,replay)
        self.assertEqual(saved['state']['world_entities'][0]['name'],'Зеркальный волк')
        self.assertEqual(saved['messages'][-1]['content'],story)
        self.assertNotIn('_state_delta',saved['messages'][-1])

    def test_short_trade_turns_pay_and_receive_coins_once(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Лис', 'race': 'Эльф', 'class': 'Маг',
                 'scene': {'location': 'Рынок'}, 'gold': 1, 'silver': 0, 'copper': 0,
                 'inventory': [{'id': 'dagger', 'name': 'Кинжал', 'quantity': 2}]}
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, state, [])
        self.data.update(party_id=self.party, action={'content': 'Спрашиваю торговца о ценах.'})
        story = ('Торговец говорит: «Дорожный паёк — 3 см за штуку». В наличии 4 штуки. '
                 'Торговец добавляет: «Скупаю кинжалы по 2 см, до 2 штук».')
        self.stream(story + START + '{}' + END)
        quoted = self.commit()['state']
        self.assertEqual((quoted['gold'], quoted['silver']), (1, 0))
        self.assertEqual(quoted['inventory'], state['inventory'])
        _, shop = self.m._engine_command(quoted, '/shop', None)
        self.assertIn('Можно купить', shop)
        self.assertIn('Можно продать', shop)

        self.data.update(request_id=uuid4().hex, revision=1, action={'content': 'Куплю 2 дорожных пайка.'})
        self.assertIn('Куплено:', self.stream(''))
        bought = self.commit()['state']
        self.assertEqual((bought['gold'], bought['silver']), (0, 4))

        self.data.update(request_id=uuid4().hex, revision=2, action={'content': 'Продам два кинжала'})
        self.assertIn('Продано:', self.stream(''))
        saved = self.commit()
        self.assertEqual(self.commit(), saved)
        self.assertEqual(saved['state']['silver'], 8)
        self.assertEqual([(item['name'], item['quantity']) for item in saved['state']['inventory']],
                         [('Дорожный паёк', 2)])
        self.assertEqual({offer['item']: offer['stock'] for offer in saved['state']['shop_offers']},
                         {'Дорожный паёк': 2, 'Кинжал': 0})

    def test_trade_failure_preserves_wallet_inventory_and_stock(self):
        state = {**self.m.DEFAULT_STATE, 'race': 'Эльф', 'class': 'Маг',
                 'scene': {'location': 'Рынок'}, 'gold': 0, 'silver': 0, 'copper': 0,
                 'weapon_in_hand': 'Кинжал', 'inventory': ['Кинжал'],
                 'shop_offers': [
                     {'location': 'Рынок', 'item': 'Паёк', 'currency': 'silver', 'price': 3, 'stock': 2},
                     {'location': 'Рынок', 'item': 'Кинжал', 'currency': 'silver',
                      'price': 2, 'stock': 1, 'direction': 'sell'},
                 ]}
        before = json.dumps(state, ensure_ascii=False)
        for action, error in (('Куплю паёк', 'Недостаточно денег'),
                              ('Куплю 3 пайка', 'недостаточно товара'),
                              ('Продам кинжал', 'экипируйте другой предмет')):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, error):
                self.m._engine_command(state, action, None)
        self.assertEqual(json.dumps(state, ensure_ascii=False), before)
        self.assertIsNone(self.m._engine_command(state, 'Куплю паёк?', None))

    def test_interrupted_quest_turn_retries_safely_and_pays_once(self):
        quest = {'id': 'lens', 'name': 'Линза маяка', 'status': 'active',
                 'stages': [{'text': 'Вернуться с отметкой', 'done': False}],
                 'rewards': {'xp': 40, 'gold': 7}}
        state = {**self.m.DEFAULT_STATE, 'name': 'Эльза', 'race': 'человек', 'class': 'воин',
                 'scene': {'location': 'Маяк'}, 'gold': 2, 'quests': [quest]}
        opening = [{'role': 'assistant', 'content': 'Нора вручает карточку с оттиском белой цапли.'}]
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, state, opening)
        self.data.update(party_id=self.party, action={
            'content': 'Возвращаюсь с отметкой Норы и сдаю «Линзу маяка».'})
        partial = 'Мирон сверяет оттиск и протягивает'
        broken = self.stream('', attempts=[(partial, 'length'), (partial, ConnectionError('lost'))])
        self.assertNotIn(partial, broken)
        self.assertNotIn(self.m.TURN_COMPLETE, broken)
        snapshot = self.m.PARTIES.get(self.owner, self.party)
        self.assertEqual((snapshot['revision'], snapshot['state']['gold'], snapshot['messages']), (0, 2, opening))

        story = 'Мирон сверяет оттиск белой цапли и подтверждает сдачу квеста.\n+40 XP — квест «Линза маяка».'
        completed = {**quest, 'status': 'completed',
                     'stages': [{'text': 'Вернуться с отметкой', 'done': True}]}
        wire = story + START + json.dumps({'quests': [completed]}, ensure_ascii=False) + END
        self.assertEqual(self.stream(wire, attempts=[(partial, 'length'), (wire, 'stop')]),
                         story + self.m.TURN_COMPLETE)
        self.assertEqual(self.stream(''), story + self.m.TURN_COMPLETE)
        saved = self.commit()
        self.assertEqual((saved['revision'], saved['state']['gold'], saved['state']['xp']), (1, 9, 40))
        self.assertEqual(saved['messages'][0], opening[0])
        self.assertEqual(saved['messages'][-1]['content'], story)
        self.assertEqual(self.commit(), saved)

    def test_declined_weapon_blueprint_and_receipt_survive_equipping_and_reload(self):
        story = 'Мирон вручает тебе «Кедровый клинок». Механику «Кедрового клинка» подтвердили.'
        mechanics = {'slot': 'weapon', 'dice': '1d6', 'element': 'physical', 'stat': 'dex'}
        recipe = {'kind': 'item', 'name': 'Кедровый клинок', 'mechanics': mechanics,
                  'evidence': 'Механику «Кедрового клинка» подтвердили.'}
        self.assertEqual(self.stream(story + START + json.dumps({'blueprints': [recipe]}, ensure_ascii=False) + END),
                         story + self.m.TURN_COMPLETE)
        first = self.commit()
        self.assertEqual(self.commit(), first)
        current = self.m.PARTIES.get(self.owner, self.party)['state']
        project, = current['constructor']
        item, = current['inventory']
        self.assertEqual((item['recipe_id'], item['mechanics'], item['quantity']), (project['id'], mechanics, 1))
        equipped, reply = self.m._engine_command(current, '/equip Кедровый клинок', None)
        self.assertIn('Экипировано', reply)
        from engine.equipment import equipped as equipped_item
        self.assertEqual(equipped_item(equipped, 'weapon'), mechanics)
        self.assertIn('Кедровый клинок', self.m._engine_command(current, '/design', None)[1])
        from engine.combat import combat_turn
        equipped['scene'] = {'location': 'Полигон'}
        equipped['world_entities'] = [{'id': 'ash', 'kind': 'creature', 'name': 'Ясень',
                                       'location': 'Полигон', 'hp': 8, 'max_hp': 8, 'threat': 'minor'}]
        with patch('engine.combat.randint', return_value=5):
            _, attack = combat_turn(equipped, '/attack', 'Ясень', roller=lambda low, high: min(19, high))
        self.assertIn('кедровый клинок', attack.casefold())
        earlier = {'role': 'user', 'content': 'Проверяю проект.'}
        for reply, expected in (
            ('Мирон не вручает тебе «Кедровый клинок».', []),
            ('Мирон готов вручить тебе «Кедровый клинок».', []),
            ('Мирон уже вручает тебе «Кедровый клинок».', []),
        ):
            with self.subTest(reply=reply):
                state = {**current, 'inventory': []}
                updated = self.m.extract_state([earlier, {'role': 'assistant', 'content': reply}],
                                              state, inline_delta={})
                self.assertEqual(updated['inventory'], expected)
        grant = 'Мирон вручает тебе «Янтарный кинжал».'
        delta = {'world_entities': [{'kind': 'item', 'name': 'Янтарный кинжал',
                                     'mechanics': mechanics, 'evidence': grant}]}
        updated = self.m.extract_state([earlier, {'role': 'assistant', 'content': grant}],
                                      current, inline_delta=delta)
        self.assertEqual([p['name'] for p in updated['constructor']], ['Кедровый клинок', 'Янтарный кинжал'])
        self.assertEqual(updated['inventory'][-1]['mechanics'], mechanics)
        text = 'Мирон вручает тебе «Медный тесак»: 1d6 физического урона, Ловкость.'
        latest = self.m.extract_state([earlier, {'role': 'assistant', 'content': text}],
                                     current, inline_delta={})
        self.assertEqual(latest['inventory'][-1]['mechanics'], mechanics)
        self.assertEqual(latest['constructor'][-1]['name'], 'Медный тесак')

    def test_weapon_receipt_with_missing_inline_details_is_reconciled_before_commit(self):
        story = 'Мирон вручает тебе «Кедровый клинок» — лёгкое оружие с коротким лезвием.'
        wire = story + START + '{}' + END
        self.assertEqual(self.stream(wire), story + self.m.TURN_COMPLETE)
        mechanics = {'slot': 'weapon', 'dice': '1d6', 'element': 'physical', 'stat': 'dex'}
        delta = {'world_entities': [{'kind': 'item', 'name': 'Кедровый клинок',
                                     'mechanics': mechanics, 'evidence': story}]}
        response = types.SimpleNamespace(choices=[types.SimpleNamespace(
            finish_reason='stop', message=types.SimpleNamespace(content=json.dumps(delta)))])
        with patch.object(self.m, '_measured_completion', return_value=response) as extract:
            saved = self.commit()
            self.assertEqual(saved, self.commit())
        extract.assert_called_once()
        item, = saved['state']['inventory']
        project, = saved['state']['constructor']
        self.assertEqual((item['recipe_id'], item['mechanics']), (project['id'], mechanics))

    def test_two_mirons_keep_their_own_meeting_places_and_ids_after_reload(self):
        workshop = 'Мастерская Кедровой Гавани'
        gates = 'Ворота Кедровой Гавани'
        story = ('У ворот тебя встречает страж Мирон; он остаётся на посту и указывает дорогу к мастерской. '
                 'Там ты знакомишься с другим Мироном — оружейником, который занят работой у наковальни.')
        delta = {'scene': {'location': workshop}, 'world_entities': [
            {'name': 'Мирон', 'kind': 'npc', 'role': 'страж', 'location': workshop,
             'evidence': 'У ворот тебя встречает страж Мирон'},
        ]}
        self.stream(story + START + json.dumps(delta, ensure_ascii=False) + END)
        first = self.commit()
        world = {entry['role']: entry for entry in first['state']['world_entities']}
        self.assertEqual({role: entry['location'] for role, entry in world.items()},
                         {'страж': gates, 'оружейник': workshop})
        self.assertEqual(len({entry['id'] for entry in world.values()}), 2)
        fresh_story = 'У ворот Кедровой Гавани на посту стоит страж Мирон. Оружейник остаётся в мастерской.'
        self.data.update(revision=1, request_id=uuid4().hex, action={'content': 'Иду к воротам.'})
        self.stream(fresh_story + START + json.dumps({'scene': {'location': gates}}, ensure_ascii=False) + END)
        self.commit()
        saved = self.m.PARTIES.get(self.owner, self.party)
        self.assertCountEqual([(e['id'], e['role'], e['location']) for e in saved['state']['world_entities']],
                              [(e['id'], e['role'], e['location']) for e in world.values()])

    def test_live_miron_replies_keep_two_records_across_scenes(self):
        workshop, gates = 'Мастерская Кедровой Гавани', 'Ворота Кедровой Гавани'
        opening = ('У ворот тебя останавливает страж по имени Мирон — синий плащ застёгнут у горла.\n'
                   'В Мастерской Кедровой Гавани другой Мирон — оружейник в потемневшем кожаном фартуке.')
        exchanges = [
            (workshop, opening),
            (workshop, 'В мастерской Мирон-оружейник сверяет отметку с записью о линзе, которую приняла Нора.'),
            (gates, 'У ворот Мирон-страж отвечает, что ночью видел незнакомца у северной дороги.'),
            (gates, 'У караульного поста стоит Мирон — тот самый страж, который проверял твои бумаги.'),
        ]
        original = None
        for revision, (location, story) in enumerate(exchanges):
            self.data.update(revision=revision, request_id=uuid4().hex)
            self.stream(story + START + json.dumps({'scene': {'location': location}}, ensure_ascii=False) + END)
            saved = self.commit()
            people = saved['state']['world_entities']
            self.assertCountEqual([(npc['name'], npc['role'], npc['location']) for npc in people],
                                  [('Мирон', 'страж', gates), ('Мирон', 'оружейник', workshop)])
            ids = {npc['role']: npc['id'] for npc in people}
            self.assertNotEqual(ids['страж'], ids['оружейник'])
            if original is None:
                original = ids
            self.assertEqual(ids, original)
        self.assertEqual(saved, self.m.PARTIES.get(self.owner, self.party))

    def test_live_weapon_handoff_without_quotes_saves_validated_project(self):
        story = ('Мирон снимает Кедровый клинок с верстака и вкладывает его тебе в ладонь. '
                 'Рукоять гладкая, тёплая от мастерской.\n\n'
                 'Правила клинка подтверждены: простое лёгкое оружие ближнего боя; '
                 'при атаке использует Ловкость и наносит 1d6 физического урона. '
                 'Цена — 0: Мирон вручает его как подарок.')
        self.stream(story + START + '{}' + END)
        with patch.object(self.m, '_measured_completion', side_effect=AssertionError('Unexpected extraction')):
            self.commit()
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        project, = state['constructor']
        item, = state['inventory']
        self.assertEqual(item['recipe_id'], project['id'])
        self.assertEqual(item['mechanics'], {'slot': 'weapon', 'dice': '1d6', 'element': 'physical', 'stat': 'dex'})
        self.assertIn('"dice": "1d6"', self.m._engine_command(state, '/design Кедровый клинок', None)[1])
        equipped, _ = self.m._engine_command(state, '/equip Кедровый клинок', None)
        self.assertEqual(equipped['weapon_in_hand'], 'Кедровый клинок')
        before = self.m.DEFAULT_STATE | {'name': 'Вера', 'race': 'человек', 'class': 'следопыт'}
        hypothetical = 'Если Мирон снимает Кедровый клинок с верстака и вкладывает его тебе в ладонь. ' + story.split('\n\n')[1]
        result = self.m.extract_state([{'role': 'assistant', 'content': hypothetical}], before, inline_delta={})
        self.assertEqual(result['inventory'], [])
        self.assertEqual(result['constructor'], [])

    def test_live_lesson_saves_thunder_spell_and_uses_wisdom_in_combat(self):
        story = ('Ты выполняешь упражнение. Мирон кивает и подтверждает, что приём освоен.\n\n'
                 '— Точные правила: «Отзвук цапли» — магическая атака действием по одной цели. '
                 'Проверка атаки использует Мудрость; при попадании цель получает 1d6 громового урона. '
                 'Стоимость — 1 мана.\n\nМирон не просит повторять упражнение: приём изучен, но ману ты не тратила.')
        self.stream(story + START + '{}' + END)
        self.commit()
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        ability, = state['abilities']
        project, = state['constructor']
        self.assertEqual(ability['recipe_id'], project['id'])
        self.assertEqual({key: ability['mechanics'][key] for key in ('dice', 'stat', 'element', 'cost')},
                         {'dice': '1d6', 'stat': 'wis', 'element': 'thunder', 'cost': 1})
        self.assertIn('Отзвук цапли', self.m._engine_command(state, '/design Отзвук цапли', None)[1])
        with self.assertRaisesRegex(ValueError, 'уже знает'):
            self.m._engine_command(state, '/learn Отзвук цапли', None)
        state.update(stats={'int': 10, 'wis': 16}, mana=6, max_mana=6, scene={'location': 'Двор'},
                     world_entities=[{'id': 'ash', 'name': 'Ясень', 'kind': 'creature', 'location': 'Двор',
                                      'hp': 8, 'max_hp': 8, 'threat': 'minor'}])
        rolls = iter((20, 2, 7, 4, 1))
        fought, reply = combat_turn(state, '/cast', 'Отзвук цапли | Ясень', roller=lambda *_: next(rolls))
        self.assertIn('7+5', reply)
        self.assertIn('4, гром', reply)
        self.assertEqual((fought['mana'], fought['world_entities'][0]['hp']), (5, 4))
        unfinished = story.replace('приём освоен', 'приём не освоен').replace('приём изучен', 'приём не изучен')
        self.assertEqual(learned_spell_from_story(unfinished, 'Вера'), [])

    def test_state_extraction_retries_lighthouse_and_preserves_unsaved_draft(self):
        quest = {'id': 'lens', 'name': 'Линза маяка', 'giver': 'Мирон-оружейник',
                 'location': 'Мастерская Кедровой Гавани', 'status': 'active',
                 'stages': [{'text': 'Передать линзу Норе', 'done': False},
                            {'text': 'Предъявить отметку оружейнику', 'done': False}],
                 'rewards': {'gold': 7, 'xp': 40}}
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
            'name': 'Вера', 'race': 'человек', 'class': 'следопыт', 'gold': 2, 'quests': [quest],
        }, [])
        self.data.update(party_id=self.party, action={'content': 'Передаю линзу Норе на маяке.'})
        story = ('Нора принимает линзу и вручает тебе отметку с белой цаплей. '
                 'Осталось предъявить отметку оружейнику в мастерской.')
        self.stream(story)

        def response(content, finish='stop'):
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                finish_reason=finish, message=types.SimpleNamespace(content=content))])

        with patch.object(self.m, '_measured_completion',
                          side_effect=[response('', 'length'), response('неполная сверка')]):
            with self.assertRaises(self.m.StateUnavailable):
                self.commit()
        draft = self.m.PARTIES.get(self.owner, self.party)
        self.assertEqual((draft['revision'], draft['messages'], draft['state']['gold']), (0, [], 2))
        self.assertIsNotNone(draft['draft'])
        delta = {'quests': [{**quest, 'stages': [{**quest['stages'][0], 'done': True}, quest['stages'][1]]}],
                 'inventory': [{'name': 'Отметка с белой цаплей', 'quantity': 1}],
                 'resource_events': {'inventory': 'Нора принимает линзу и вручает тебе отметку с белой цаплей.'}}
        with patch.object(self.m, '_measured_completion', side_effect=[
            response('', 'length'), response(json.dumps(delta, ensure_ascii=False)),
        ]) as extract:
            saved = self.commit()
            self.assertEqual(saved, self.commit())
        self.assertGreater(extract.call_args_list[1].kwargs['max_tokens'], extract.call_args_list[0].kwargs['max_tokens'])
        # 5.9.7: the retry names the failure instead of repeating the request verbatim. A model
        # that ran out of tokens has no reason to behave differently otherwise.
        retry = extract.call_args.kwargs['messages'][-1]['content']
        self.assertIn('один компактный JSON-объект', retry)
        self.assertIn('ПРАВКА ФОРМАТА', retry)
        self.assertIn('обрезано по лимиту', retry, 'причина названа, а не «попробуй ещё раз»')
        state = saved['state']
        self.assertEqual((saved['revision'], state['gold'], state['xp']), (1, 2, 0))
        self.assertEqual(state['inventory'][0]['name'], 'Отметка с белой цаплей')
        self.assertEqual([stage['done'] for stage in state['quests'][0]['stages']], [True, False])
        context = quest_context([{**quest, 'status': 'completed'}], [])
        self.assertEqual((context[0]['giver'], context[0]['location']), (quest['giver'], quest['location']))

    def test_unicode_metadata_is_hidden_and_committed(self):
        story = 'Лина возвращается в таверну.'
        wire = story + '⟦STATE_DELTA⟧{"scene":{"location":"Таверна"}}⟦/STATE_DELTA⟧'
        self.assertEqual(self.stream(wire), story + self.m.TURN_COMPLETE)
        with patch.object(self.m, '_measured_completion', side_effect=AssertionError('Unexpected fallback')):
            saved = self.commit()
        self.assertEqual(saved['state']['scene']['location'], 'Таверна')
        self.assertEqual(saved['messages'][-1]['content'], story)

    def test_lighthouse_events_link_inventory_stages_and_payout_by_id(self):
        workshop, lighthouse = 'Мастерская Кедровой Гавани', 'Маяк Кедровой Гавани'
        actors = [
            {'id': 'smith', 'name': 'Мирон', 'role': 'оружейник', 'location': workshop, 'kind': 'npc'},
            {'id': 'guard', 'name': 'Мирон', 'role': 'страж', 'location': workshop, 'kind': 'npc'},
            {'id': 'nora', 'name': 'Нора', 'location': lighthouse, 'kind': 'npc'},
        ]
        contract = {'id': 'lens', 'name': 'Линза маяка', 'status': 'offered',
                    'rewards': {'gold': 7, 'xp': 40}, 'stages': [
            {'text': 'Забрать линзу', 'condition': {'event': 'receive_item', 'item': 'линза', 'npc_id': 'smith'}},
            {'text': 'Передать линзу', 'condition': {'event': 'deliver_item', 'item': 'линза', 'npc_id': 'nora'}},
            {'text': 'Получить карточку', 'condition': {'event': 'receive_item', 'item': 'карточка', 'npc_id': 'nora'}},
            {'text': 'Сдать карточку', 'condition': {'event': 'present_item', 'item': 'карточка', 'npc_id': 'smith'}},
        ]}
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
            'name': 'Василиса', 'race': 'человек', 'class': 'следопыт', 'gold': 2,
            'scene': {'location': workshop}, 'world_entities': actors,
        }, [])
        self.data.update(party_id=self.party)

        def play(action, story, delta):
            self.data.update(action={'content': action}, request_id=uuid4().hex)
            self.stream(story + START + json.dumps(delta, ensure_ascii=False) + END)
            saved = self.commit()
            self.assertEqual(saved, self.commit())
            self.data.update(revision=saved['revision'])
            return saved['state']

        state = play('Слушаю.', 'Мирон предлагает поручение «Линза маяка».', {'quests': [contract]})
        stages = state['quests'][0]['stages']
        self.assertEqual(state['quests'][0]['status'], 'offered')
        self.assertEqual(len({row['id'] for row in stages}), 4)

        def event(index, npc, evidence):
            stage = stages[index]
            return {'quest_id': 'lens', 'stage_id': stage['id'], 'event': stage['condition']['event'],
                    'item': stage['condition']['item'], 'npc_id': npc, 'evidence': evidence}

        accept = 'Поручение принято.'
        receipt = 'Оружейник Мирон передаёт тебе линзу.'
        forged = {**contract, 'status': 'completed', 'stages': [{**row, 'done': True} for row in stages]}
        street = 'Улицы Кедровой Гавани'
        state = play('Принимаю «Линзу маяка» и выхожу на улицу.', f'{accept} {receipt} Ты выходишь на улицу.',
                     {'quests': [forged], 'scene': {'location': street}, 'quest_events': [
            {'quest_id': 'lens', 'event': 'accept', 'evidence': accept}, event(0, 'smith', receipt),
        ]})
        self.assertEqual(state['quests'][0]['status'], 'active')
        self.assertEqual([row['done'] for row in state['quests'][0]['stages']], [True, False, False, False])
        self.assertEqual([row['name'] for row in state['inventory']], ['линза'])

        delivery, proof = 'Нора принимает линзу.', 'Нора вручает тебе карточку.'
        state = play('Передаю линзу и беру карточку.', f'{delivery} {proof}',
                     {'scene': {'location': lighthouse}, 'quest_events': [
                         event(2, 'nora', proof), event(1, 'nora', delivery), event(2, 'nora', proof),
                     ]})
        self.assertEqual([row['name'] for row in state['inventory']], ['карточка'])
        self.assertEqual((state['gold'], state['xp']), (2, 0))

        check = 'Страж Мирон проверяет карточку.'
        state = play('Показываю карточку стражу.', check, {
            'scene': {'location': workshop}, 'inventory_remove': [{'name': 'карточка', 'quantity': 1}],
            'resource_events': {'inventory': check}, 'quest_events': [event(3, 'guard', check), event(3, 'smith', check)],
        })
        self.assertEqual(state['quests'][0]['status'], 'active')
        self.assertEqual((state['gold'], state['xp']), (2, 0))
        self.assertEqual([row['name'] for row in state['inventory']], ['карточка'])
        check = 'Оружейник Мирон сверяет карточку с журналом.'
        state = play('Предъявляю карточку оружейнику.', check, {'quest_events': [event(3, 'smith', check)]})
        self.assertEqual(state['quests'][0]['status'], 'completed')
        self.assertEqual(state['quests'][0]['stages'][-1]['event']['npc_id'], 'smith')
        self.assertEqual((state['gold'], state['xp']), (9, 40))
        self.assertEqual([row['name'] for row in state['inventory']], ['карточка'])
        next_job = {**contract, 'id': 'second-lens'}
        state = play('Слушаю новое поручение.', 'Мирон предлагает новую «Линзу маяка».', {'quests': [next_job]})
        self.assertEqual({q['id']: q['status'] for q in state['quests']},
                         {'lens': 'completed', 'second-lens': 'offered'})

    def test_existing_smith_stays_in_workshop_when_hero_leaves_on_same_turn(self):
        gate, shop = 'Ворота Кедровой Гавани', 'Мастерская оружейника в Кедровой Гавани'
        before = {**self.m.DEFAULT_STATE, 'name': 'Василиса', 'race': 'человек', 'class': 'следопыт',
                  'scene': {'location': shop}, 'world_entities': [
                      {'id': 'guard', 'kind': 'npc', 'name': 'Мирон', 'location': gate, 'description': 'Страж у ворот.'},
                      {'id': 'smith', 'kind': 'npc', 'name': 'Мирон', 'location': shop, 'description': 'Оружейник.'},
                  ]}
        story = ('Мирон-оружейник подтверждает условия: линзу нужно передать Норе на маяке. '
                 'Ты выходишь из мастерской и направляешься по улицам к маяку; Нору пока не встретила.')
        state = self.m.extract_state([{'role': 'assistant', 'content': story}], before,
                                     inline_delta={'scene': {'location': 'Улицы Кедровой Гавани'}})
        self.assertCountEqual([(person['id'], person['location']) for person in state['world_entities']],
                              [('guard', gate), ('smith', shop)])

    def test_repeatable_title_pays_for_distinct_quest_ids(self):
        quest = {'id': 'first-job', 'name': 'Доставка', 'status': 'completed',
                 'rewards': {'gold': 7, 'xp': 40}, 'stages': [{'id': 'done', 'text': 'Сдать', 'done': True}]}
        second = {**quest, 'id': 'second-job', 'status': 'active',
                  'stages': [{'id': 'new-stage', 'text': 'Сдать', 'done': False}]}
        before = {**self.m.DEFAULT_STATE, 'race': 'человек', 'class': 'следопыт', 'gold': 9, 'xp': 40,
                  'quests': [quest, second], 'quest_xp_awards': ['доставка'], 'quest_xp_paid_ids': ['first-job']}
        finished = {**second, 'status': 'completed', 'stages': [{'id': 'new-stage', 'text': 'Сдача принята', 'done': True}]}
        updated = self.m.extract_state([{'role': 'assistant', 'content': 'Мирон принимает посылку.'}], before,
                                       inline_delta={'quests': [finished]})
        self.assertEqual((updated['gold'], updated['xp']), (16, 80))
        self.assertCountEqual(updated['quest_xp_paid_ids'], ['first-job', 'second-job'])

    def test_live_weapon_transfer_with_pronoun_keeps_recipe(self):
        story = ('Мирон-оружейник снимает Кедровый клинок со стойки и бесплатно передаёт его тебе. '
                 'Он подтверждает прежние правила: клинок наносит **1d6 физического урона от Ловкости**.')
        self.stream(story + START + '{}' + END)
        state = self.commit()['state']
        self.assertEqual(state['inventory'][0]['recipe_id'], state['constructor'][0]['id'])
        self.assertEqual(state['constructor'][0]['mechanics']['stat'], 'dex')
        self.assertIn('Экипировано', self.m._engine_command(state, '/equip Кедровый клинок', None)[1])

    def test_live_weapon_handoff_and_abbreviated_named_rules(self):
        story = ('Мирон снимает Кедровый клинок с верстака и вкладывает рукоятью вперёд в протянутую руку. '
                 'Подарок принят; платить не нужно.\n\nПравила Кедрового клинка подтверждены: '
                 'простое лёгкое оружие ближнего боя, урон **1d6 физического**, атака использует **Ловкость**.')
        self.stream(story + START + '{}' + END)
        state = self.commit()['state']
        item, = state['inventory']
        recipe, = state['constructor']
        self.assertEqual(item['recipe_id'], recipe['id'])
        self.assertEqual(recipe['mechanics']['dice'], '1d6')
        self.assertEqual(recipe['mechanics']['stat'], 'dex')
        self.assertIn('Экипировано', self.m._engine_command(state, '/equip Кедровый клинок', None)[1])

    def test_live_watch_quest_reconciles_acceptance_and_report_when_events_are_missing(self):
        location = 'Северная башня'
        quest = {'id': 'dozor_alla', 'name': 'Дозор', 'status': 'offered',
                 'rewards': {'gold': 7, 'xp': 40}, 'stages': [{
                     'text': 'Рассказать Алле, что дозорная цепь у ворот цела.',
                     'condition': {'event': 'report', 'location': location, 'npc': 'Алла'},
                 }]}
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
            'name': 'Мила', 'race': 'человек', 'class': 'следопыт', 'gold': 2,
            'scene': {'location': location}, 'world_entities': [
                {'id': 'alla', 'name': 'Алла', 'kind': 'npc', 'location': location},
            ],
        }, [])
        self.data.update(party_id=self.party)

        def step(action, story, delta):
            self.data.update(request_id=uuid4().hex, action={'content': action})
            self.stream(story + START + json.dumps(delta, ensure_ascii=False) + END)
            saved = self.commit()
            self.assertEqual(self.commit(), saved)
            self.data.update(revision=saved['revision'])
            return saved['state']

        step('Слушаю предложение.', 'Алла предлагает поручение «Дозор».', {'quests': [quest]})
        failed = step('Я принимаю поручение «Дозор».', 'Алла просит пока не принимать поручение.', {})
        self.assertEqual(failed['quests'][0]['status'], 'offered')
        self.assertIn('не подтверждён переход', failed['effect_log'][-1])
        accepted = step('Я принимаю поручение «Дозор» у Аллы. Доклад сделаю отдельно.',
                        'Алла коротко кивает, принимая твоё согласие. Поручение «Дозор» принято.',
                        {'quests': [{**quest, 'status': 'active'}]})
        self.assertEqual(accepted['quests'][0]['status'], 'active')
        self.assertEqual((accepted['gold'], accepted['xp']), (2, 0))
        not_done = step('Докладываю Алле: цепь у ворот порвалась.',
                        'Алла выслушивает доклад: дозорная цепь у ворот не цела.', {})
        self.assertEqual(not_done['quests'][0]['status'], 'active')
        done = step('Докладываю Алле: дозорная цепь у ворот цела.',
                    'Алла выслушивает доклад и принимает его: дозорная цепь у ворот цела.', {})
        self.assertEqual(done['quests'][0]['status'], 'completed')
        self.assertEqual((done['gold'], done['xp']), (9, 40))

    def test_lens_story_advances_only_with_matching_actor_and_possession(self):
        shop, lighthouse = 'Оружейная мастерская Кедровой Гавани', 'Маяк Кедровой Гавани'
        quest = {'id': 'lens', 'name': 'Линза маяка', 'status': 'offered', 'rewards': {'gold': 7, 'xp': 40},
                 'stages': [
                     {'text': 'Получить линзу', 'condition': {
                         'event': 'receive_item', 'npc': 'Мирон', 'role': 'оружейник',
                         'location': shop, 'item': 'Линза маяка'}},
                     {'text': 'Доставить линзу', 'condition': {
                         'event': 'deliver_item', 'npc': 'Нора', 'role': 'смотрительница маяка',
                         'location': 'Маяк', 'item': 'Линза маяка'}},
                     {'text': 'Получить карточку', 'condition': {
                         'event': 'receive_item', 'npc': 'Нора', 'location': 'Маяк',
                         'item': 'Карточка с белой цаплей'}},
                     {'text': 'Предъявить карточку', 'condition': {
                         'event': 'present_item', 'npc': 'Мирон', 'role': 'оружейник',
                         'location': shop, 'item': 'Карточка с белой цаплей'}},
                 ]}
        state = {**self.m.DEFAULT_STATE, 'name': 'Рада', 'race': 'человек', 'class': 'следопыт', 'gold': 2,
                 'scene': {'location': shop}, 'world_entities': [
                     {'id': 'smith', 'kind': 'npc', 'name': 'Мирон, оружейник', 'location': shop},
                     {'id': 'guard', 'kind': 'npc', 'name': 'Мирон, стражник', 'location': shop},
                 ]}
        history = []

        def step(action, reply, delta=None):
            nonlocal state
            history.extend([{'role': 'user', 'content': action}, {'role': 'assistant', 'content': reply}])
            state = self.m.extract_state(history, state, inline_delta=delta or {})
            return state

        step('Слушаю предложение.', 'Оружейник Мирон предлагает «Линзу маяка».', {'quests': [quest]})
        step('Принимаю поручение «Линза маяка».', '— Хорошо, Рада. Поручение за вами, — отвечает Мирон.')
        self.assertEqual(state['quests'][0]['status'], 'active')
        step('У верстака принимаю линзу у оружейника Мирона.',
             'Мирон снимает линзу с полки и передаёт её Раде.')
        self.assertEqual([item['name'] for item in state['inventory']], ['Линза маяка'])
        step('Передаю линзу смотрительнице Норе на маяке.', 'Нора принимает **Линзу маяка** из рук Рады.',
             {'scene': {'location': lighthouse}})
        nora, = [item for item in state['world_entities'] if item['name'] == 'Нора']
        self.assertEqual((nora['location'], nora['role']), (lighthouse, 'смотрительница'))
        self.assertEqual(state['quests'][0]['stages'][1]['event']['npc_id'], nora['id'])
        self.assertEqual(state['inventory'], [])
        step('Принимаю карточку у Норы.', 'Нора вручает тебе карточку с белой цаплей.')
        self.assertEqual([item['name'] for item in state['inventory']], ['Карточка с белой цаплей'])
        step('Предъявляю карточку стражу Мирону.', 'Стражник Мирон сверяет карточку.',
             {'scene': {'location': shop}})
        self.assertEqual(state['quests'][0]['status'], 'active')
        step('Предъявляю карточку оружейнику Мирону.', 'Оружейник Мирон сверяет карточку с журналом.')
        self.assertEqual(state['quests'][0]['status'], 'completed')
        self.assertEqual((state['gold'], state['xp']), (9, 40))
        self.assertCountEqual([entry['id'] for entry in state['world_entities']], ['smith', 'guard', nora['id']])

    def test_taya_accepts_and_receives_lens_in_one_committed_turn(self):
        shop = 'Мастерская оружейника Мирона, Каменный Брод'
        smith = {'id': 'smith', 'kind': 'npc', 'name': 'Мирон', 'role': 'оружейник', 'location': shop}
        quest = {'id': 'signal-lens', 'name': 'Сигнальная линза', 'status': 'active',
                 'event_driven': True, 'rewards': {'gold': 7, 'xp': 40}, 'stages': [
            {'id': 'get', 'text': 'Получить Сигнальную линзу у оружейника Мирона', 'done': False,
             'condition': {'event': 'receive_item', 'item': 'Сигнальная линза', 'npc_id': 'smith'}},
            {'id': 'deliver', 'text': 'Доставить линзу Норе', 'done': False,
             'condition': {'event': 'deliver_item', 'item': 'Сигнальная линза',
                           'npc': 'Нора', 'location': 'Сигнальная башня'}},
        ]}
        action = 'Соглашаюсь выполнить «Сигнальную линзу» и протягиваю ладонь оружейнику Мирону за линзой.'
        reply = ('— Берусь за «Сигнальную линзу», — подтверждает Мирон и снимает её с верстака. '
                 '— Отнеси Норе. Мне нужна её подписанная расписка, не просто слово. '
                 'Он кладёт линзу тебе на ладонь. Поручение принято, первый этап выполнен.')
        for status, story, expected in (
                ('offered', reply.replace('Поручение принято, первый этап выполнен.', ''), True),
                ('active', reply, True),
                ('offered', reply.replace('на ладонь', 'на верстак'), False),
                ('offered', reply.replace('Он кладёт линзу тебе на ладонь.',
                                           'К верстаку подходит Нора. Она кладёт линзу тебе на ладонь.'), False)):
            with self.subTest(status=status, story=story):
                self.party = uuid4().hex
                self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
                    'name': 'Тая', 'race': 'человек', 'class': 'следопыт', 'gold': 2,
                    'scene': {'location': shop}, 'world_entities': [smith],
                    'quests': [{**quest, 'status': status}],
                }, [])
                self.data.update(party_id=self.party, revision=0, request_id=uuid4().hex,
                                 action={'content': action})
                self.stream(story + START + '{}' + END)
                saved = self.commit()
                self.assertEqual(self.commit(), saved)
                state = saved['state']
                self.assertEqual([item['name'] for item in state['inventory']], ['Сигнальная линза'] if expected else [])
                self.assertEqual(state['quests'][0]['stages'][0]['done'], expected)
                self.assertEqual((state['gold'], state['xp']), (2, 0))
                self.assertNotIn('не подтвердил завершение', saved['messages'][-1]['content'])

    def test_live_lens_pronoun_handoff_and_full_payout(self):
        shop, tower = 'Мастерская оружейника Мирона', 'Сигнальная башня'
        lens, proof = 'Сигнальная линза', 'Подписанная расписка Норы'
        roster = [
            {'id': 'smith', 'kind': 'npc', 'name': 'Мирон', 'role': 'оружейник', 'location': shop},
            {'id': 'guard', 'kind': 'npc', 'name': 'Мирон', 'role': 'страж', 'location': shop},
            {'id': 'nora', 'kind': 'npc', 'name': 'Нора', 'role': 'смотрительница', 'location': tower},
        ]
        stages = [
            ('receive_item', 'Получить Сигнальную линзу от Мирона', 'smith', lens),
            ('deliver_item', 'Передать линзу Норе', 'nora', lens),
            ('receive_item', 'Получить подписанную расписку Норы', 'nora', proof),
            ('present_item', 'Предъявить расписку Мирону', 'smith', proof),
        ]
        quest = {'id': 'signal-lens', 'name': lens, 'status': 'offered', 'event_driven': True,
                 'rewards': {'gold': 7, 'xp': 40}, 'stages': [
                     {'id': str(index), 'text': label, 'done': False,
                      'condition': {'event': event, 'npc_id': actor, 'item': item}}
                     for index, (event, label, actor, item) in enumerate(stages)]}
        accept = 'Соглашаюсь выполнить «Сигнальную линзу» и протягиваю ладонь оружейнику Мирону за линзой.'
        vesta = ('— Договорились, — отвечает Мирон. Он берёт с верстака небольшую линзу в латунной оправе '
                 'и вкладывает её тебе в ладонь. — Нора знает, что делать. Квест «Сигнальная линза» принят.')
        lada = ('Мирон коротко кивает: «Договорились». Он снимает линзу с верстака и вкладывает её тебе в ладонь. '
                'Латунная оправа холодит пальцы; теперь Сигнальная линза у тебя. Задание принято.')
        alyona = ('Мирон коротко кивает: «Договорились. Семь золотых и сорок опыта — когда вернёшь расписку». '
                  'Он опускает линзу в твою раскрытую ладонь. Холодное стекло отзывается тусклым зеленоватым бликом.')
        separate = ('Мирон берёт Сигнальную линзу с верстака. '
                    'Мирон вкладывает её в твою протянутую ладонь. Поручение принято.')
        for story, delta in (
                (vesta, {}),
                (alyona, {}),
                (separate, {}),
                (lada, {'quest_events': [{'quest_id': quest['id'], 'stage_id': '0', 'event': 'receive_item',
                                          'npc_id': 'smith', 'item': lens,
                                          'evidence': 'Он снимает линзу с верстака и вкладывает её тебе в ладонь.'}]})):
            with self.subTest(story=story):
                self.party = uuid4().hex
                self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
                    'name': 'Лада', 'race': 'человек', 'class': 'следопыт', 'gold': 2,
                    'scene': {'location': shop}, 'world_entities': roster, 'quests': [quest],
                }, [])
                self.data.update(party_id=self.party, revision=0)

                def play(action, reply, changes=None):
                    self.data.update(action={'content': action}, request_id=uuid4().hex)
                    self.stream(reply + START + json.dumps(changes or {}, ensure_ascii=False) + END)
                    saved = self.commit()
                    self.assertEqual(self.commit(), saved)
                    self.data.update(revision=saved['revision'])
                    return saved['state']

                received = play(accept, story, delta)
                self.assertEqual(received['quests'][0]['current_stage'], 1)
                self.assertEqual(received['quests'][0]['stages'][0]['event']['npc_id'], 'smith')
                self.assertEqual([item['name'] for item in received['inventory']], [lens])
                again = play(accept, story, delta)
                self.assertEqual(again['inventory'], received['inventory'])
                takes = 'Она принимает из твоих рук Сигнальную линзу и бережно убирает её в деревянный футляр.'
                delivered = play('Передаю Сигнальную линзу смотрительнице Норе.',
                                 f'Внутри, у лестницы на верхнюю площадку, тебя встречает смотрительница Нора. {takes}',
                                 {'scene': {'location': tower}})
                self.assertEqual(delivered['quests'][0]['current_stage'], 2)
                self.assertEqual(delivered['inventory'], [])
                receipt = play('Прошу Нору выдать подписанную расписку.',
                               'Нора вручает тебе подписанную расписку Норы.')
                self.assertEqual([item['name'] for item in receipt['inventory']], [proof])
                self.assertEqual((receipt['gold'], receipt['xp']), (2, 0))
                paid = play('Показываю оружейнику Мирону подписанную расписку Норы и сдаю «Сигнальную линзу».',
                            'Оружейник Мирон сверяет подписанную расписку Норы. Поручение закрыто.',
                            {'scene': {'location': shop}})
                self.assertEqual(paid['quests'][0]['status'], 'completed')
                self.assertEqual((paid['gold'], paid['xp']), (9, 40))
                self.assertEqual(self.m.PARTIES.get(self.owner, self.party)['state']['quest_xp_paid_ids'],
                                 [quest['id']])

    def test_delivery_pronoun_requires_expected_recipient_in_same_paragraph(self):
        tower, lens = 'Сигнальная башня', 'Сигнальная линза'
        stage = {'id': 'd', 'text': 'Передать линзу Норе.', 'done': False,
                 'condition': {'event': 'deliver_item', 'item': lens, 'npc': 'Нора',
                               'role': 'смотрительница', 'location': tower}}
        quest = {'id': 'lens', 'name': lens, 'event_driven': True, 'status': 'active', 'stages': [stage]}
        takes = 'Она принимает из твоих рук Сигнальную линзу.'
        confirmed = 'Внутри тебя встречает смотрительница Нора. ' + takes
        for story, owned, success in (
                (confirmed, True, True),
                (confirmed, False, False),
                ('Тебя встречает смотрительница Нора. Тебя встречает Мира. ' + takes, True, False),
                ('Тебя встречает смотрительница Нора.\n' + takes, True, False),
                ('Тебя встречает смотрительница Нора. Если она примет Сигнальную линзу, то выдаст расписку.',
                 True, False),
        ):
            with self.subTest(story=story, owned=owned):
                before = {**self.m.DEFAULT_STATE, 'name': 'Алёна', 'race': 'человек', 'class': 'следопыт',
                          'scene': {'location': tower}, 'quests': [quest],
                          'inventory': [{'name': lens, 'quantity': 1}] if owned else []}
                updated = self.m.extract_state([
                    {'role': 'user', 'content': 'Передаю Сигнальную линзу смотрительнице Норе.'},
                    {'role': 'assistant', 'content': story},
                ], before, inline_delta={})
                self.assertEqual(updated['quests'][0]['stages'][0]['done'], success)
                self.assertEqual(len(updated['inventory']), int(owned and not success))
                if success:
                    nora, = [entity for entity in updated['world_entities'] if entity['name'] == 'Нора']
                    self.assertEqual(updated['quests'][0]['stages'][0]['event']['npc_id'], nora['id'])

    def test_unresolved_lens_handoff_is_not_committed_as_inventory_fact(self):
        shop = 'Мастерская Мирона'
        story = ('— Договорились, — отвечает страж Мирон. Он вкладывает линзу тебе в ладонь. '
                 'Теперь Сигнальная линза у тебя.')
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
            'name': 'Лада', 'race': 'человек', 'class': 'следопыт', 'scene': {'location': shop},
            'world_entities': [
                {'id': 'smith', 'kind': 'npc', 'name': 'Мирон', 'role': 'оружейник', 'location': shop},
                {'id': 'guard', 'kind': 'npc', 'name': 'Мирон', 'role': 'страж', 'location': shop},
            ],
            'quests': [{'id': 'lens', 'name': 'Сигнальная линза', 'status': 'offered', 'event_driven': True,
                        'stages': [{'id': 'receipt', 'text': 'Получить линзу от оружейника', 'done': False,
                                    'condition': {'event': 'receive_item', 'item': 'Сигнальная линза',
                                                  'npc_id': 'smith'}}]}],
        }, [])
        self.data.update(party_id=self.party, request_id=uuid4().hex,
                         action={'content': 'Соглашаюсь выполнить «Сигнальную линзу» и прошу оружейника Мирона передать линзу.'})
        delta = {'npc_actions': [{'id': 'unverified-lens', 'actor': 'Мирон',
                                  'evidence': 'Он вкладывает линзу тебе в ладонь.'}]}
        self.stream(story + START + json.dumps(delta, ensure_ascii=False) + END)
        saved = self.commit()
        self.assertEqual(saved['state']['inventory'], [])
        self.assertFalse(saved['state']['quests'][0]['stages'][0]['done'])
        self.assertEqual(saved['state']['facts'], [])
        self.assertIn('Получение предмета «Сигнальная линза» пока не подтверждено',
                      saved['messages'][-1]['content'])
        self.assertNotIn('Сигнальная линза у тебя', saved['messages'][-1]['content'])
        self.assertIn('Текущий этап', saved['messages'][-1]['resolution'])

    def test_taya_guard_mentioned_at_gate_keeps_id_on_first_visit(self):
        shop, gate = 'Мастерская оружейника Мирона, Каменный Брод', 'Ворота Каменного Брода'
        state = {**self.m.DEFAULT_STATE, 'name': 'Тая', 'race': 'человек', 'class': 'следопыт',
                 'scene': {'location': shop}}
        intro = ('В мастерской оружейник Мирон показывает линзу. '
                 'Иара? Нет — у ворот служит другой Мирон, страж.')
        state = self.m.extract_state([{'role': 'assistant', 'content': intro}], state, inline_delta={})
        initial_ids = {entry['role']: entry['id'] for entry in state['world_entities']}
        self.assertEqual(set(initial_ids), {'страж', 'оружейник'})
        self.assertEqual(next(entry['location'] for entry in state['world_entities']
                              if entry['role'] == 'страж'), 'Ворота')
        story = ('До ворот Каменного Брода ты добираешься за четыре минуты. '
                 'У прохода дежурит Мирон-страж — тот самый, что служит у ворот, не оружейник из мастерской.')
        state = self.m.extract_state([{'role': 'assistant', 'content': story}], state, inline_delta={
            'scene': {'location': gate}, 'world_entities': [
                {'kind': 'npc', 'role': 'страж', 'name': 'Мирон', 'location': gate,
                 'evidence': 'У прохода дежурит Мирон-страж'},
            ],
        })
        roster = [(entry['role'], entry['location'], entry['id']) for entry in state['world_entities']]
        self.assertCountEqual(roster, [('страж', gate, initial_ids['страж']),
                                       ('оружейник', shop, initial_ids['оружейник'])])

    def test_taya_projects_match_confirmed_narration_without_exact_delta_quote(self):
        weapon = ('Мирон помечает параметры. — Лёгкое оружие, рубящий урон, атака от Ловкости. '
                  'Такой чертёж утверждаю. **Чертёж «Клинок Брода» утверждён.** '
                  'Оружие не изготовлено и не передано; оплаты не было.')
        rules = {'slot': 'weapon', 'dice': '1d6', 'element': 'physical', 'stat': 'dex'}
        ability = ('Он заносит **«Искру Брода»** в черновик проекта умения: '
                   '**1d4 урона молнией, расход 1 маны, перезарядка два раунда**. '
                   'Это только проект — Тая не изучила умение.')
        weapon_without_delta = ('Мирон вписывает название и характеристики в одну строку. — Теперь ясно: '
                                '**«Клинок Брода» — лёгкое оружие, 1d6 рубящего урона, атака от Ловкости. '
                                'Запись утверждаю.**')
        before = {**self.m.DEFAULT_STATE, 'name': 'Тая', 'race': 'человек', 'class': 'следопыт'}
        for reply, delta in (
                (weapon, {'blueprints': [{'kind': 'item', 'name': 'Клинок Брода', 'mechanics': rules,
                                         'evidence': 'Такой чертёж утверждаю.'}]}),
                (weapon_without_delta, {})):
            with self.subTest(reply=reply):
                first = self.m.extract_state([{'role': 'user', 'content': 'Прошу чертёж «Клинок Брода».'},
                    {'role': 'assistant', 'content': reply}], before, inline_delta=delta)
                self.assertEqual(first['constructor'][0]['mechanics'], rules)
                self.assertEqual(first['inventory'], [])
                second = self.m.extract_state([{'role': 'user', 'content': 'Прошу записать умение «Искра Брода».'},
                    {'role': 'assistant', 'content': ability}], first, inline_delta={})
                self.assertEqual({row['name'] for row in second['constructor']}, {'Клинок Брода', 'Искра Брода'})
                self.assertEqual(second['abilities'], [])
                learned, message = self.m._engine_command(second, '/learn Искра Брода', None)
                self.assertIn('Изучено', message)
                self.assertEqual(learned['abilities'][0]['mechanics']['cooldown'], 2)

    def test_unsaved_weapon_confirmation_is_corrected_in_committed_chat(self):
        story = 'Мирон осматривает чертёж. Чертёж «Клинок Брода» утверждён.'
        self.stream(story + START + '{}' + END)
        saved = self.commit()
        self.assertEqual(saved['state']['constructor'], [])
        self.assertIn('Конструктор пока не подтвердил проект', saved['messages'][-1]['content'])

    def test_browser_lens_replay_recovers_npc_id_and_written_proof(self):
        shop, gate, tower = 'Мастерская оружейника Мирона', 'Ворота Каменного Брода', 'Сигнальная башня'
        smith = {'id': 'actual-smith', 'kind': 'npc', 'name': 'Мирон', 'role': 'оружейник', 'location': shop}
        lens, proof = 'Сигнальная линза', 'Расписка Норы'
        quest = {'id': 'signal-lens', 'name': lens, 'status': 'offered',
                 'rewards': {'gold': 7, 'xp': 40}, 'stages': [
            {'text': 'Получить сигнальную линзу у оружейника Мирона', 'condition': {
                'event': 'receive_item', 'npc_id': 'npc_miron_weaponsmith', 'item': lens, 'location': shop}},
            {'text': 'Доставить сигнальную линзу смотрительнице Норе', 'condition': {
                'event': 'deliver_item', 'npc_id': 'npc_nora_tower', 'item': lens, 'location': tower}},
            {'text': 'Вернуться к оружейнику Мирону с распиской Норы', 'condition': {
                'event': 'present_item', 'npc_id': 'npc_miron_weaponsmith', 'item': proof, 'location': shop}},
        ]}
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, self.m.DEFAULT_STATE | {
            'name': 'Ирина', 'race': 'человек', 'class': 'следопыт', 'gold': 2,
            'scene': {'location': shop}, 'world_entities': [smith],
        }, [])
        self.data.update(party_id=self.party)

        def play(action, story, delta=None):
            self.data.update(action={'content': action}, request_id=uuid4().hex)
            self.stream(story + START + json.dumps(delta or {}, ensure_ascii=False) + END)
            saved = self.commit()
            self.assertEqual(saved, self.commit())
            self.data.update(revision=saved['revision'])
            return saved

        play('Слушаю условия.', 'Мирон предлагает поручение «Сигнальная линза».', {'quests': [quest]})
        saved = play('Соглашаюсь выполнить «Сигнальную линзу» и протягиваю ладонь оружейнику Мирону за линзой.',
                     'Мирон коротко кивает и вкладывает в твою ладонь Сигнальную линзу. Поручение принято.')
        state = saved['state']
        self.assertEqual([row['name'] for row in state['inventory']], [lens])
        self.assertEqual(state['quests'][0]['stages'][0]['condition']['npc_id'], smith['id'])

        saved = play('Иду к воротам и знакомлюсь со стражем.',
                     'У ворот тебя останавливает стражник. Он представляется Мироном — это страж у ворот, не оружейник.',
                     {'scene': {'location': gate}})
        mirons = {row['role']: row['id'] for row in saved['state']['world_entities'] if row['name'] == 'Мирон'}
        self.assertEqual(set(mirons), {'страж', 'оружейник'})
        self.assertNotEqual(mirons['страж'], mirons['оружейник'])

        saved = play('Иду до сигнальной башни. Если линза у меня, передаю её смотрительнице Норе.',
                     'Смотрительница Нора встречает тебя у входа. Сигнальная линза при тебе. Передаёшь её Норе.',
                     {'scene': {'location': tower}})
        state = saved['state']
        self.assertEqual(state['quests'][0]['current_stage'], 2)
        self.assertEqual(state['inventory'], [])
        self.assertEqual((state['gold'], state['xp']), (2, 0))

        saved = play('Прошу Нору написать расписку сейчас.',
                     'Нора говорит, что позже напишет расписку. Пока её у тебя нет.',
                     {'world_entities': [{'kind': 'npc', 'name': 'Нора', 'location': tower,
                      'description': 'Смотрительница башни; расписку пока не написала.',
                      'evidence': 'Нора говорит, что позже напишет расписку.'}]})
        self.assertEqual(saved['state']['inventory'], [])
        saved = play('Прошу Нору вручить расписку сейчас.',
                     'Нора заполняет расписку и протягивает тебе руку.')
        self.assertEqual(saved['state']['inventory'], [])
        saved = play('Показываю расписку оружейнику Мирону и сдаю поручение «Сигнальная линза».',
                     'Оружейник Мирон сверяет расписку Норы. Поручение закрыто.',
                     {'scene': {'location': shop}})
        self.assertEqual((saved['state']['gold'], saved['state']['xp']), (2, 0))
        self.assertNotIn('Поручение закрыто', saved['messages'][-1]['content'])
        self.assertIn('Текущий этап', saved['messages'][-1]['resolution'])

        saved = play('Прошу Нору написать расписку сейчас.',
                     'Нора достаёт из ящика лист и чернильницу. Она заполняет расписку и протягивает тебе подписанный документ.',
                     {'scene': {'location': tower}})
        self.assertEqual([row['name'] for row in saved['state']['inventory']], [proof])
        nora = next(row for row in saved['state']['world_entities'] if row['name'] == 'Нора')
        self.assertNotIn('пока не написала', nora['description'])

        saved = play('Показываю расписку оружейнику Мирону и сдаю поручение «Сигнальная линза».',
                     'Мирон сверяет подпись и отметку на расписке Норы. Поручение закрыто.',
                     {'scene': {'location': shop}})
        self.assertEqual(saved['state']['quests'][0]['status'], 'completed')
        self.assertEqual((saved['state']['gold'], saved['state']['xp']), (9, 40))
        saved = play('Уточняю, закрыто ли поручение.', 'Мирон подтверждает, что поручение уже закрыто.')
        self.assertEqual((saved['state']['gold'], saved['state']['xp']), (9, 40))

    def test_browser_weapon_allows_slashing_and_combined_hand_destination(self):
        story = ('Мирон снимает Кедровый клинок с верстака и вкладывает рукоятью вперёд в твою протянутую руку. '
                 'Подарок принят: клинок принадлежит герою. Его подтверждённые правила — '
                 '**1d6 рубящего урона, атака использует Ловкость**.')
        self.stream(story + START + '{}' + END)
        state = self.commit()['state']
        item, = state['inventory']
        recipe, = state['constructor']
        self.assertEqual(item['recipe_id'], recipe['id'])
        self.assertEqual(recipe['mechanics'],
                         {'slot': 'weapon', 'dice': '1d6', 'element': 'physical', 'stat': 'dex'})
        self.assertIn('Экипировано', self.m._engine_command(state, '/equip Кедровый клинок', None)[1])

    def test_first_delivery_cannot_create_unproven_recipient(self):
        stage = {'id': 'handoff', 'text': 'Отнести линзу Норе', 'done': False, 'condition': {
            'event': 'deliver_item', 'item': 'линза', 'npc': 'Нора', 'role': 'смотрительница', 'location': 'Маяк'}}
        quest = {'id': 'lens', 'name': 'Линза маяка', 'event_driven': True, 'status': 'active',
                 'rewards': {'xp': 40}, 'stages': [stage]}
        action = {'role': 'user', 'content': 'Передаю линзу смотрительнице Норе.'}
        for story, items in (
            ('Нора принимает линзу.', []),
            ('Если Нора принимает линзу, она проверит стекло.', [{'name': 'линза', 'quantity': 1}]),
            ('Мира принимает линзу и говорит, что передаст её Норе.', [{'name': 'линза', 'quantity': 1}]),
        ):
            with self.subTest(story=story, items=items):
                updated = self.m.extract_state([action, {'role': 'assistant', 'content': story}],
                    {**self.m.DEFAULT_STATE, 'race': 'человек', 'class': 'следопыт',
                     'scene': {'location': 'Маяк'}, 'quests': [quest], 'inventory': items}, inline_delta={})
                self.assertEqual(updated['quests'][0]['status'], 'active')
                self.assertEqual(updated['world_entities'], [])
                self.assertEqual(updated['xp'], 0)

    def test_demonstrative_does_not_create_an_extra_miron(self):
        shop, gates = 'Мастерская оружейника Мирона', 'Городские ворота'
        before = {**self.m.DEFAULT_STATE, 'name': 'Софья', 'race': 'человек', 'class': 'следопыт',
                  'scene': {'location': shop}, 'world_entities': [
                      {'id': 'smith', 'kind': 'npc', 'name': 'Мирон', 'location': shop,
                       'description': 'Оружейник в мастерской; отличается от стражника Мирона у городских ворот.'},
                      {'id': 'guard', 'kind': 'npc', 'name': 'Мирон', 'location': gates,
                       'description': 'Стражник у городских ворот; отличается от оружейника Мирона.'},
                  ]}
        story = ('Этот Мирон — оружейник, не стражник Мирон у городских ворот; '
                 'оружейник молча кладёт ладонь на запертую коробку.')
        state = self.m.extract_state([{'role': 'assistant', 'content': story}], before, inline_delta={})
        self.assertCountEqual([(row['id'], row['location']) for row in state['world_entities']],
                              [('smith', shop), ('guard', gates)])

    def test_combat_quest_uses_server_defeat_from_attack(self):
        quest = {'id': 'hunt', 'name': 'Охота', 'event_driven': True, 'status': 'active',
                 'rewards': {'gold': 7, 'xp': 40}, 'stages': [
                     {'id': 'hunt-stage', 'text': 'Победить волка', 'done': False,
                      'condition': {'event': 'defeat', 'target_id': 'wolf'}},
                 ]}
        state = {**self.m.DEFAULT_STATE, 'race': 'человек', 'class': 'воин', 'name': 'Василиса',
                 'gold': 2, 'hp': 30, 'max_hp': 30, 'scene': {'location': 'Двор'}, 'quests': [quest],
                 'world_entities': [{'id': 'wolf', 'kind': 'creature', 'name': 'Волк',
                                     'location': 'Двор', 'threat': 'minor', 'hp': 1, 'max_hp': 8}]}
        with patch('engine.combat.randint', side_effect=lambda lower, upper: upper):
            updated, _ = self.m._engine_command(state, '/attack Волк', None)
        self.assertEqual(updated['quests'][0]['status'], 'completed')
        self.assertEqual(updated['quests'][0]['stages'][0]['event']['type'], 'defeat')
        self.assertEqual((updated['gold'], updated['xp']), (9, 65))
        self.assertEqual(state['quests'][0]['status'], 'active')

    def test_quest_coins_are_committed_once_alongside_xp(self):
        quest = {
            'id': 'parcel', 'name': 'Возвращение', 'status': 'active',
            'stages': [{'text': 'Вернуть посылку', 'done': False}],
            'rewards': {'xp': 50, 'gold': 6, 'silver': 2, 'copper': 3},
        }
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        state = {**state, 'gold': 4, 'silver': 3, 'copper': 2, 'quests': [quest]}
        self.party = uuid4().hex
        self.m.PARTIES.create(self.owner, self.party, state, [])
        self.data.update(party_id=self.party, action={'content': 'Возвращаю посылку.'})
        story = 'Посылка доставлена. Ты получаешь шесть золотых.'
        completed = {'id': 'parcel', 'name': 'Возвращение', 'status': 'completed',
                     'stages': [{'text': 'Вернуть посылку', 'done': True}]}
        delta = {'quests': [completed], 'gold': 10, 'resource_events': {'wallet': story}}
        wire = story + START + json.dumps(delta, ensure_ascii=False) + END
        self.assertEqual(self.stream(wire), story + self.m.TURN_COMPLETE)
        with patch.object(self.m, '_measured_completion', side_effect=AssertionError('Unexpected fallback')):
            saved = self.commit()
            self.assertEqual(saved, self.commit())
        self.assertIn('Золото 4 → 10', saved['messages'][-1]['resolution'])
        reloaded = self.m.PARTIES.get(self.owner, self.party)
        history = [*reloaded['messages'], {'role': 'user', 'content': 'Проверяю квест.'},
                   {'role': 'assistant', 'content': 'Посылка уже доставлена.'}]
        next_state = self.m.extract_state(history, reloaded['state'], inline_delta={'quests': [completed]})
        for updated in (reloaded['state'], next_state):
            self.assertEqual(updated['xp'], 50)
            self.assertEqual((updated['gold'], updated['silver'], updated['copper']), (10, 5, 5))

    def test_quest_coins_wait_for_completion_and_separate_payment_condition(self):
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        ordinary = {'id': 'open', 'name': 'Доклад', 'status': 'active', 'rewards': {'gold': 9},
                    'stages': [{'text': 'Сдать доклад', 'done': False}]}
        conditional = {'id': 'sealed', 'name': 'Печать', 'status': 'active',
                       'reward_condition': 'Печать не вскрыта', 'rewards': {'silver': 7}}
        state = {**state, 'quests': [ordinary, conditional]}
        history = [{'role': 'user', 'content': 'Показываю письмо.'},
                   {'role': 'assistant', 'content': 'Письмо принято. Печать ещё не проверили.'}]
        closed = [{**quest, 'status': 'completed'} for quest in state['quests']]
        pending = self.m.extract_state(history, state, inline_delta={'quests': closed})
        self.assertEqual({q['id']: q['status'] for q in pending['quests']},
                         {'open': 'active', 'sealed': 'completed'})
        self.assertEqual((pending['gold'], pending['silver']), (0, 0))
        evidence = 'Проверяющий подтверждает, что печать не вскрыта.'
        history += [{'role': 'user', 'content': 'Жду проверки.'},
                    {'role': 'assistant', 'content': evidence}]
        event = {'id': 'sealed', 'outcome': 'met', 'evidence': evidence}
        paid = self.m.extract_state(history, pending, inline_delta={'reward_outcomes': [event, event]})
        self.assertEqual((paid['gold'], paid['silver']), (0, 7))

    def test_settlement_cannot_add_new_quest_reward_terms(self):
        quest = {'id': 'parcel', 'name': 'Возвращение', 'status': 'active',
                 'rewards': {'xp': 50, 'gold': 2}}
        state = {**self.m.PARTIES.get(self.owner, self.party)['state'], 'quests': [quest]}
        evidence = 'Награда за возвращение посылки — 6 серебряных.\n+999 XP'
        history = [{'role': 'user', 'content': 'Сдаю посылку.'},
                   {'role': 'assistant', 'content': evidence}]
        patch = {**quest, 'status': 'completed',
                 'rewards': {'xp': 500, 'gold': 20, 'silver': 6, 'copper': 99},
                 'reward_terms_evidence': evidence}
        updated = self.m.extract_state(history, state, inline_delta={
            'quests': [patch], 'silver': 6, 'resource_events': {'wallet': evidence},
        })
        self.assertEqual(updated['quests'][0]['rewards'], quest['rewards'])
        self.assertNotIn('reward_terms_evidence', updated['quests'][0])
        self.assertEqual((updated['xp'], updated['gold'], updated['silver'], updated['copper']),
                         (50, 2, 0, 0))
        unsupported = self.m.extract_state(history, state, inline_delta={
            'quests': [{**patch, 'reward_terms_evidence': 'Мастер обещал много монет.'}],
        })
        self.assertEqual(unsupported['quests'][0]['rewards'], quest['rewards'])
        self.assertEqual(unsupported['silver'], 0)

    def test_prose_and_historical_awards_do_not_mutate_balance(self):
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        state.update(xp=38, gold=2, xp_event_ids=['legacy-event'])
        history = [{'role': 'assistant', 'content': 'Старый ответ.\n+300 XP'},
                   {'role': 'user', 'content': 'Открываю дверь.'}]
        evidence = 'Ты открываешь дверь и получаешь 500 золотых в награду.\n+5000 XP'
        history.append({'role': 'assistant', 'content': evidence})
        updated = self.m.extract_state(history, state, inline_delta={
            'xp': 5000, 'gold': 502, 'resource_events': {'wallet': evidence},
        })
        self.assertEqual((updated['xp'], updated['gold'], updated['xp_event_ids']), (38, 2, ['legacy-event']))
        state.pop('xp_event_ids')
        self.assertEqual(self.m.extract_state(history, state, inline_delta={})['xp'], 38)
        history[-1]['content'] = 'Под камнем ты находишь 3 золотых.'
        found = self.m.extract_state(history, state, inline_delta={
            'gold': 5, 'resource_events': {'wallet': history[-1]['content']},
        })
        self.assertEqual((found['xp'], found['gold']), (38, 5))

    def test_clue_has_fixed_xp_and_cannot_repay_under_a_new_fact_id(self):
        story = 'Письмо доказывает, что смотритель — похититель линзы.'
        fact = {'id': 'stolen-lens', 'subject': 'Письмо', 'detail': story, 'status': 'confirmed'}
        event = {'kind': 'decisive_clue', 'source_id': fact['id'], 'evidence': story, 'xp': 5000}
        wire = story + START + json.dumps({'facts': [fact], 'achievement_events': [event, event]}) + END
        self.stream(wire)
        saved = self.commit()
        self.assertEqual(saved, self.commit())
        self.assertEqual(saved['state']['xp'], 15)
        self.assertIn('Опыт 0 → 15 XP', saved['messages'][-1]['resolution'])
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        followup = saved['messages'] + [{'role': 'user', 'content': 'Сверяюсь с уликой.'},
                                       {'role': 'assistant', 'content': story}]
        repeated = self.m.extract_state(followup, state, inline_delta={
            'facts': [{**fact, 'id': 'another-id'}],
            'achievement_events': [{**event, 'source_id': 'another-id'}],
        })
        self.assertEqual(repeated['xp'], 15)

    def test_obstacle_uses_server_check_and_rejects_ordinary_door(self):
        pair = self.m.PARTIES.get(self.owner, self.party)
        state = pair['state']
        self.stream('Спаси пленника из ловушки. Атлетика DC 18. /roll 1d20+3')
        with patch.object(self.m, '_measured_completion', return_value=types.SimpleNamespace(choices=[
            types.SimpleNamespace(message=types.SimpleNamespace(content='{}'), finish_reason='stop'),
        ])):
            state = self.commit()['state']
        check = state['pending_check']
        evidence = 'Ты освобождаешь пленника из ловушки.'
        event = {'kind': 'obstacle', 'source_id': check['id'], 'evidence': evidence}
        history = [{'role': 'user', 'content': '[[БРОСОК]] 1d20+3 = 21.'},
                   {'role': 'assistant', 'content': evidence}]
        # Серверный DC препятствия (12) — «серьёзное препятствие», 75 XP.
        for success, expected in ((True, 75), (False, 0)):
            updated = self.m.extract_state(history, state, result={
                'check': check, 'success': success, 'total': 21 if success else 8,
            }, inline_delta={'achievement_events': [event]})
            self.assertEqual(updated['xp'], expected)
        story = 'Ты открываешь обычную дверь.'
        history[-1]['content'] = story
        self.assertEqual(self.m.extract_state(history, state, result={'check': check, 'success': True},
                         inline_delta={'achievement_events': [{**event, 'evidence': story}]})['xp'], 0)

    def test_metadata_is_hidden_with_inline_state_disabled(self):
        story = 'Лина позволяет Забытому взять её за руку.'
        delta = {'facts': [{'id': 'npc-action:lina-accepts-hand', 'subject': 'Лина',
                           'detail': story, 'source': 'Видимое повествование',
                           'holder': '', 'status': 'confirmed'}]}
        wire = story + '⟦STATE_DELTA⟧' + json.dumps(delta, ensure_ascii=False) + '⟦/STATE_DELTA⟧'
        response = types.SimpleNamespace(choices=[types.SimpleNamespace(
            finish_reason='stop', message=types.SimpleNamespace(content=json.dumps(delta)))])
        with patch.object(self.m, 'INLINE_STATE_ENABLED', False):
            self.assertEqual(self.stream(wire), story + self.m.TURN_COMPLETE)
            with patch.object(self.m, '_measured_completion', return_value=response) as call:
                saved = self.commit()
            self.assertEqual(call.call_count, 1)
        self.assertEqual(saved['messages'][-1]['content'], story)
        self.assertEqual(saved['state']['facts'][0]['id'], 'npc-action:lina-accepts-hand')

    def test_legacy_npc_action_requires_confirmation_in_visible_story(self):
        detail = 'Лина позволяет Забытом взять её за руку; напряжение в её пальцах понемногу слабеет.'
        fact = {'id': 'npc-action:lina-accepts-hand', 'subject': 'Лина', 'detail': detail,
                'source': 'Видимое повествование', 'holder': '', 'status': 'confirmed'}
        state = self.m.PARTIES.get(self.owner, self.party)['state']
        for reply, expected in ((detail, [fact['id']]), ('Лина отдёргивает руку.', [])):
            with self.subTest(reply=reply):
                history = [{'role': 'user', 'content': 'Беру Лину за руку.'},
                           {'role': 'assistant', 'content': reply}]
                updated = self.m.extract_state(history, state, inline_delta={'facts': [fact]})
                self.assertEqual([record['id'] for record in updated['facts']], expected)

    def test_broken_metadata_uses_old_extractor(self):
        story='Ты входишь в город.'
        self.assertEqual(self.stream(story+START+'{broken'+END),story+self.m.TURN_COMPLETE)
        result=types.SimpleNamespace(choices=[types.SimpleNamespace(finish_reason='stop',message=types.SimpleNamespace(content='{"scene":{"location":"Город"}}'))])
        with patch.object(self.m,'_measured_completion',return_value=result) as call:
            saved=self.commit()
        self.assertEqual(call.call_count,1)
        self.assertEqual(saved['state']['scene']['location'],'Город')

    def test_inline_signed_npc_damage(self):
        state={**self.m.DEFAULT_STATE,'race':'Эльф','class':'Маг','world_entities':[{'id':'wolf','name':'Волк','kind':'creature','hp':20,'max_hp':20}], 'pending_check':{'id':'check','kind':'damage','expr':'1d8','target':'Волк','world_target_id':'wolf','effect':''}}
        from campaign import roll_result
        roll=roll_result(state['pending_check'],{'expr':'1d8','rolls':[7],'check_id':'check'})
        history=[{'role':'user','content':'[[БРОСОК]] 1d8 = 7.'},{'role':'assistant','content':'Волк отступает.'}]
        with patch.object(self.m,'_measured_completion',side_effect=AssertionError('Unexpected call')):
            updated=self.m.extract_state(history,state,roll and 'test',roll,inline_delta={})
        self.assertEqual(updated['world_entities'][0]['hp'],13)
        self.assertEqual(state['world_entities'][0]['hp'],20)
        self.assertEqual(updated['hp'],state['hp'])
        self.assertIsNone(updated['pending_check'])

    def test_effects_commit_and_retry(self):
        import json
        story='На тебя падает проклятие, лишающее сил.'
        delta={'effects':[{'type':'damage','target':'hero','amount':3,'evidence':story}], 'hp_delta':-3,'hp_event':story}
        self.assertEqual(self.stream(story+START+json.dumps(delta,ensure_ascii=False)+END),story+self.m.TURN_COMPLETE)
        with patch.object(self.m,'_measured_completion',side_effect=AssertionError('Unexpected call')):
            saved=self.commit(); replay=self.commit()
        self.assertEqual(saved['state']['hp'],self.m.DEFAULT_STATE['hp']-3)
        self.assertEqual(saved,replay)
        self.assertIn('HP',saved['messages'][-1]['resolution'])

    def test_effects_clock_and_signed_damage(self):
        state={**self.m.DEFAULT_STATE,'race':'Эльф','class':'Маг','world_minute':100,'hp':10,'max_hp':10,
               'pending_check':{'id':'c','kind':'damage','expr':'1d8','effect':'hero_damage'}}
        from campaign import roll_result
        roll=roll_result(state['pending_check'],{'expr':'1d8','rolls':[4],'check_id':'c'})
        story='Удар наносит четыре единицы урона.'
        history=[{'role':'user','content':'[[БРОСОК]] 1d8 = 4.'},{'role':'assistant','content':story}]
        delta={'effects':[{'type':'damage','target':'hero','amount':4,'evidence':story}]}
        updated=self.m.extract_state(history,state,'test',roll,inline_delta=delta)
        self.assertEqual(updated['hp'],6)
        self.assertIn('не применён',updated['effect_log'][0])

    def test_effect_fields_not_overwritten_by_fallback(self):
        state={**self.m.DEFAULT_STATE,'race':'Эльф','class':'Маг','mana':2,'max_mana':10}
        history=[{'role':'user','content':'Смотрю.'},{'role':'assistant','content':'Лес тих.'}]
        result=types.SimpleNamespace(choices=[types.SimpleNamespace(finish_reason='stop',message=types.SimpleNamespace(content='{"mana":999,"active_effects":[{"id":"bad"}],"hero_form":{"form":"bad"}}'))])
        with patch.object(self.m,'_measured_completion',return_value=result):
            updated=self.m.extract_state(history,state,'test')
        self.assertEqual(updated['mana'],2); self.assertEqual(updated['active_effects'],[]); self.assertNotIn('hero_form',updated)

    def test_rejected_effect_keeps_the_story_and_names_the_refusal(self):
        """Was `test_rejected_effect_is_not_in_published_story`, and the assertion was inverted.

        That version required the master's text to be *deleted* whenever an effect was refused.
        The invariant it protected is real - the player must not be left believing in something
        the engine did not apply - but deletion was not what protected it. The refusal goes into
        `reply["resolution"]`, the confirmed-result strip shown right beside the narration, and
        that strip is the whole reason the player can tell the two apart.

        What deletion actually cost was the scene: on a turn with any refused effect the player
        got "Сцена продолжается. Подтверждённый результат хода указан ниже." and nothing else -
        no surroundings, no description, no story - which is what a live game started doing
        after character creation. Retrying could not help, because this was the designed output
        rather than an error path.

        So the assertion moves to the invariant rather than the remedy: the story stays, and the
        refusal is still named where the player will see it.
        """
        import json
        story = 'Мост замерзает.'
        delta = {'effects': [{'type': 'environment', 'target': 'unknown', 'environment': 'лёд', 'evidence': story}]}
        self.stream(story + START + json.dumps(delta, ensure_ascii=False) + END)
        with patch.object(self.m, '_measured_completion', side_effect=AssertionError('Unexpected call')):
            saved = self.commit()
        self.assertIn(story, saved['messages'][-1]['content'])
        self.assertIn('Цель не найдена', saved['messages'][-1]['resolution'])

    def test_long_narration_preserves_the_player_action_for_the_clock(self):
        state = {**self.m.DEFAULT_STATE, 'race': 'Эльф', 'class': 'Маг', 'world_minute': 600}
        history = [
            {'role': 'user', 'content': '/wait 10'},
            {'role': 'assistant', 'content': 'Мир продолжается. ' * 180},
        ]
        updated = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual(updated['world_minute'], 610)

    def test_paralysis_blocks_attack_and_expires_during_wait(self):
        state = {**self.m.DEFAULT_STATE, 'race': 'Эльф', 'class': 'Маг', 'world_minute': 600,
                 'active_effects': [{'id': 'hold', 'type': 'control', 'target': 'hero',
                                     'control': 'paralysis', 'expires': 605}]}
        history = [{'role': 'user', 'content': 'Атакую.'}, {'role': 'assistant', 'content': 'Герой атакует.'}]
        with self.assertRaisesRegex(ValueError, 'паралич'):
            self.m.extract_state(history, state, inline_delta={})
        history = [{'role': 'user', 'content': '/wait 5'}, {'role': 'assistant', 'content': 'Проходит пять минут.'}]
        updated = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual(updated['active_effects'], [])

    def test_observed_compound_damage_is_committed_when_inline_mechanics_are_missing(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Лея', 'race': 'человек', 'class': 'маг',
                 'hp': 7, 'max_hp': 7}
        story = ('Тренировка заканчивается двумя отдельными попаданиями по Лее:\n\n'
                 '- Мягкий дротик попадает на тренировочной отметке: **1 HP урона**.\n'
                 '- Пружинный маятник срабатывает независимо и наносит ещё **2 HP урона**.')
        history = [{'role': 'user', 'content': 'Запускаю два тренажёра.'},
                   {'role': 'assistant', 'content': story}]
        next_state = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual(next_state['hp'], 4)
        self.assertEqual(len(next_state['effect_log']), 2)
        self.assertEqual(self.m.extract_state(history, next_state, inline_delta={})['hp'], 4)
        partial = {'effects': [{'type': 'damage', 'target': 'hero', 'amount': 1,
                               'evidence': 'Мягкий дротик попадает на тренировочной отметке'}]}
        self.assertEqual(self.m.extract_state(history, state, inline_delta=partial)['hp'], 4)
        history[0]['content'] = 'Напомни, сколько тренировочного урона я получила.'
        self.assertEqual(self.m.extract_state(history, state, inline_delta={})['hp'], 7)

    def test_observed_exchange_and_insufficient_funds_without_poisoned_turn(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Лея', 'race': 'человек', 'class': 'маг',
                 'gold': 10}
        action = 'Соглашаюсь на размен: отдаю ровно одну золотую монету и принимаю ровно десять серебряных.'
        story = 'Геллен принимает одну золотую монету и отсчитывает десять серебряных. Обмен состоялся.'
        history = [{'role': 'user', 'content': action}, {'role': 'assistant', 'content': story}]
        after = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual((after['gold'], after['silver']), (9, 10))
        story = 'Геллен отдал тебе дорожный паёк за три серебряных.'
        history = [{'role': 'user', 'content': 'Покупаю паёк.'}, {'role': 'assistant', 'content': story}]
        delta = {'purchase': {'item': 'паёк', 'quantity': 1, 'currency': 'silver', 'price': 3, 'evidence': story}}
        rejected = self.m.extract_state(history, state, inline_delta=delta)
        self.assertEqual(rejected['inventory'], [])
        self.assertIn('Покупка не состоялась', rejected['effect_log'][-1])
        bought = self.m.extract_state(history, after, inline_delta=delta)
        self.assertEqual((bought['gold'], bought['silver']), (9, 7))

    def test_existing_peaceful_npc_is_bound_to_an_announced_roll_without_dc(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Лея', 'race': 'человек', 'class': 'маг',
                 'hp': 7, 'max_hp': 7, 'scene': {'location': 'Двор'},
                 'world_entities': [{'id': 'mara', 'name': 'Мара', 'kind': 'npc', 'location': 'Двор'}]}
        story = 'Мара начинает первой. Бросок за Мару: **/roll 1d20+2**. Пока бросок не разрешён, исход удара открыт.'
        history = [{'role': 'user', 'content': 'Начинаю учебный спарринг.'},
                   {'role': 'assistant', 'content': story}]
        updated = self.m.extract_state(history, state, inline_delta={})
        npc, = updated['world_entities']
        self.assertEqual(npc['id'], 'mara')
        self.assertGreater(npc['hp'], 0)
        check = updated['pending_check']
        self.assertEqual((check['actor_id'], check['kind'], check['dc']), ('mara', 'attack', 10))
        from campaign import roll_result, rules_result
        roll = roll_result(check, {'expr': '1d20+2', 'rolls': [12], 'check_id': check['id'], 'npc_attack_damage': 4})
        self.assertTrue(roll['success'])
        self.assertEqual(rules_result(updated, roll)['hp_after'], 7)

    def test_authoritative_http_command_skips_model_and_commits_only_once(self):
        if not hasattr(self.m.app, 'test_client'):
            self.skipTest('Flask is required to test the HTTP interface')
        self.data['action'] = {'content': '/attack Мара'}
        state = {**self.m.DEFAULT_STATE, 'name': 'Лея', 'race': 'человек', 'class': 'маг',
                 'scene': {'location': 'Двор'}, 'world_entities': [
                     {'id': 'mara', 'name': 'Мара', 'kind': 'npc', 'location': 'Двор', 'hp': 12, 'max_hp': 12}
                 ]}
        token = 'A' * 43
        party_id = uuid4().hex
        self.m.PARTIES.create(self.m._owner(token), party_id, state, [])
        self.data['party_id'] = party_id
        with self.m.app.test_client() as http, patch.multiple(
            self.m, _check_presence=lambda *args, **kwargs: {'admitted': True},
            _schedule_summary=lambda *args, **kwargs: None,
        ), patch.object(self.m, '_start_stream', side_effect=AssertionError('Model should not narrate direct action')), patch.object(
            self.m, '_measured_completion', side_effect=AssertionError('Model should not resolve direct action')
        ):
            http.set_cookie(self.m.OWNER_COOKIE, token)
            first = http.post('/api/chat', json=self.data)
            self.assertIn('Инициатива', first.get_data(as_text=True))
            pending = http.get('/api/parties/' + party_id).get_json()
            self.assertNotIn('_engine_state', pending['draft']['reply'])
            committed = http.post('/api/state', json=self.data).get_json()
            replay = http.post('/api/state', json=self.data).get_json()
        self.assertEqual(committed['revision'], 1)
        self.assertEqual(committed, replay)
        self.assertNotIn('_engine_state', committed['messages'][-1])

    def test_alpha41_ranged_hit_and_miss_are_signed_and_spent_once(self):
        import json
        if not hasattr(self.m.app, 'test_client'):
            self.skipTest('Flask is required to test the HTTP interface')
        token = 'R' * 43
        pid = uuid4().hex
        state = {**self.m.DEFAULT_STATE, 'name': 'Торвин', 'race': 'Дворф', 'class': 'Следопыт',
                 'stats': {'str': 11, 'dex': 16}, 'scene': {'location': 'Тропа'},
                 'inventory': ['длинный лук', {'id': 'arrows', 'name': 'стрелы', 'quantity': 20}],
                 'world_entities': [
                     {'id': 'forest', 'kind': 'creature', 'name': 'Лесной гоблин', 'location': 'Тропа',
                      'hp': 8, 'max_hp': 8, 'threat': 'minor'},
                     {'id': 'road', 'kind': 'creature', 'name': 'Дорожный гоблин', 'location': 'Тропа',
                      'hp': 8, 'max_hp': 8, 'threat': 'minor'}]}
        self.m.PARTIES.create(self.m._owner(token), pid, state, [])
        story = 'Атака из длинного лука по лесному гоблину: **/roll 1d20+3**.'
        with self.m.app.test_client() as http, patch.multiple(
            self.m, _check_presence=lambda *a, **kw: {'admitted': True},
            _schedule_summary=lambda *a, **kw: None,
        ):
            http.set_cookie(self.m.OWNER_COOKIE, token)

            def advance(revision, action, narration, changes):
                wire = narration + START + json.dumps(changes, ensure_ascii=False) + END
                body = {'party_id': pid, 'revision': revision, 'request_id': uuid4().hex, 'action': action}
                with patch.object(self.m, '_start_stream', side_effect=lambda *a, **kw: fake_stream(wire)):
                    response = http.post('/api/chat', json=body)
                    self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                    self.assertIn(self.m.TURN_COMPLETE, response.get_data(as_text=True))
                saved = http.post('/api/state', json=body)
                self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
                self.assertEqual(saved.json, http.post('/api/state', json=body).json)
                return saved.json

            def fake_stream(wire):
                class Stream(list):
                    def close(self):
                        pass
                return Stream([types.SimpleNamespace(usage=None, choices=[
                    types.SimpleNamespace(finish_reason='stop', delta=types.SimpleNamespace(content=wire))
                ])])

            move = {'content': 'Беру длинный лук и выпускаю одну обычную стрелу в лесного гоблина.'}
            first = advance(0, move, story, {})
            check = first['state']['pending_check']
            self.assertEqual((check['expr'], check['world_target_id'], check['dc']), ('1d20+5', 'forest', 10))
            self.assertNotIn('/roll', first['messages'][-1]['content'])
            self.assertEqual(first['state']['inventory'][1]['quantity'], 20)
            self.assertEqual(http.post('/api/roll', json={'party_id': pid, 'revision': 1,
                                                         'expr': '1d20+3'}).status_code, 400)
            with patch.object(self.m, 'roll_dice', side_effect=[
                {'expr': '1d20+5', 'rolls': [13]}, {'expr': '1d8', 'total': 4}
            ]):
                rolled = http.post('/api/roll', json={'party_id': pid, 'revision': 1, 'expr': '1d20+5'})
            self.assertTrue(rolled.json['success'])
            hit = 'Стрела попадает в цель. Теперь брось урон: /roll 1d8.'
            second = advance(1, {'content': 'Бросаю.', 'roll_receipt': rolled.json['receipt']}, hit,
                             {'pending_check': {'kind': 'damage', 'target': 'Лесной гоблин'},
                              'inventory_remove': [{'name': 'стрелы', 'quantity': 1}],
                              'resource_events': {'inventory': hit}})
            self.assertEqual(second['state']['inventory'][1]['quantity'], 19)
            self.assertEqual([e['hp'] for e in second['state']['world_entities']], [4, 8])
            self.assertIsNone(second['state']['pending_check'])
            self.assertNotIn('/roll', second['messages'][-1]['content'])
            third = advance(2, move, story, {})
            self.assertEqual(third['state']['inventory'][1]['quantity'], 19)
            with patch.object(self.m, 'roll_dice', return_value={'expr': '1d20+5', 'rolls': [1]}):
                rolled = http.post('/api/roll', json={'party_id': pid, 'revision': 3, 'expr': '1d20+5'})
            self.assertFalse(rolled.json['success'])
            miss = 'Стрела проходит мимо.'
            fourth = advance(3, {'content': 'Бросаю.', 'roll_receipt': rolled.json['receipt']}, miss,
                             {'world_entities': [{'id': 'forest', 'status': 'побеждён', 'evidence': miss}]})
            self.assertEqual(fourth['state']['inventory'][1]['quantity'], 18)
            self.assertEqual([e['hp'] for e in fourth['state']['world_entities']], [4, 8])
            self.assertIn('промах', fourth['messages'][-1]['resolution'])
            self.assertEqual(http.get('/api/parties/' + pid).json['state'], fourth['state'])

    def test_alpha411_miss_at_unregistered_target_spends_arrow(self):
        from campaign import roll_result
        state = {**self.m.DEFAULT_STATE, 'name': 'Кочка', 'race': 'дворф', 'class': 'следопыт',
                 'stats': {'dex': 16}, 'weapon_in_hand': 'длинный лук',
                 'inventory': ['длинный лук', {'id': 'arrows', 'name': 'обычные стрелы', 'quantity': 16}]}
        history = [{'role': 'user', 'content': 'Беру длинный лук и выпускаю одну стрелу в Стального Манекена.'},
                   {'role': 'assistant', 'content': 'Атака длинным луком по Стальному Манекену: DC 16, /roll 1d20+5.'}]
        announced = self.m.extract_state(history, state, inline_delta={
            'pending_check': {'kind': 'attack', 'target': 'Стальной Манекен'}})
        check = announced['pending_check']
        self.assertEqual((check['dc'], check['ammo']), (16, 'arrow'))
        self.assertNotIn('world_target_id', check)
        self.assertEqual(announced['inventory'][1]['quantity'], 16)
        for die, expected_check in ((10, None), (15, 'damage')):
            result = roll_result(check, {'check_id': check['id'], 'expr': '1d20+5', 'rolls': [die]})
            reply = 'Стрела отскакивает от брони.' if die == 10 else 'Стрела попадает. Урон: /roll 1d8.'
            resolved = history + [{'role': 'user', 'content': f'[[БРОСОК]] 1d20+5 = {die + 5}.'},
                                  {'role': 'assistant', 'content': reply}]
            updated = self.m.extract_state(resolved, announced, result=result, inline_delta={
                'pending_check': {'kind': 'damage'}, 'inventory_remove': [{'name': 'обычные стрелы', 'quantity': 1}],
                'resource_events': {'inventory': reply}})
            self.assertEqual(updated['inventory'][1]['quantity'], 15)
            self.assertEqual((updated['pending_check'] or {}).get('kind'), expected_check)

    def test_alpha41_spell_formula_is_not_a_hit_and_completed_rest_moves_clock(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Ника', 'race': 'Эльф', 'class': 'Маг',
                 'hp': 4, 'max_hp': 7, 'mana': 1, 'max_mana': 6, 'world_minute': 700}
        story = ('Ника завершает урок и изучает «Искру тумана»: заклинание наносит 1d4 урона молнией, '
                 'стоит две маны и перезаряжается за два раунда. Она не применяет его.')
        history = [{'role': 'user', 'content': 'Заканчиваю урок.'},
                   {'role': 'assistant', 'content': story}]
        updated = self.m.extract_state(history, state, inline_delta={'hp_delta': -4, 'hp_event': story})
        self.assertEqual(updated['hp'], 4)
        self.assertEqual(updated['abilities'][0]['mechanics']['cooldown'], 2)
        narration = 'Восемь часов проходят спокойно. Отдых завершён.'
        history = [{'role': 'user', 'content': 'Устраиваю долгий отдых.'},
                   {'role': 'assistant', 'content': narration}]
        for delta in ({}, {'elapsed': {'minutes': 480, 'evidence': narration}}):
            rested = self.m.extract_state(history, updated, inline_delta=delta)
            self.assertEqual((rested['world_minute'], rested['hp'], rested['mana']), (1180, 7, 6))
        downed = self.m.extract_state(history, {**updated, 'hp': 0}, inline_delta={})
        self.assertEqual((downed['world_minute'], downed['hp']), (1180, 0))

    def test_alpha411_narrated_purchase_settles_against_starting_stock(self):
        from engine.economy import current_offers, merge_offers
        state = {**self.m.DEFAULT_STATE, 'name': 'Ника', 'race': 'человек', 'class': 'следопыт',
                 'silver': 10, 'scene': {'location': 'Двор'}}
        state['shop_offers'] = merge_offers(state, [],
            'Торговец Орен: «Дорожный паёк — 3 серебряных. Осталось два».')
        receipt = 'Орен называет цену дорожного пайка — 3 серебряных. Ты платишь и получаешь паёк.'
        remaining = 'Торговец подтверждает: «Дорожный паёк — 3 серебряных. Осталась одна штука».'
        history = [{'role': 'user', 'content': 'Покупаю один паёк.'},
                   {'role': 'assistant', 'content': receipt + ' ' + remaining}]
        delta = {'purchase': {'item': 'дорожного пайка', 'price': 3, 'currency': 'silver',
                              'quantity': 1, 'evidence': receipt}}
        updated = self.m.extract_state(history, state, inline_delta=delta)
        self.assertEqual((updated['silver'], updated['inventory'][0]['quantity']), (7, 1))
        offer, = current_offers(updated)
        self.assertEqual(offer['stock'], 1)
        self.assertEqual(self.m.extract_state(history, updated, inline_delta=delta)['silver'], 7)

    def test_alpha413_counter_stock_and_both_rations_survive_shop_command(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Ника', 'race': 'человек', 'class': 'маг',
                 'silver': 10, 'scene': {'location': 'Двор'}}
        opening = ('У прилавка Орена лежат два дорожных пайка, каждый обёрнут промасленной тканью; '
                   'сквозь неё проступают очертания чёрного хлеба и солонины. Осмотр не находит ничего '
                   'необычного: товар цел, цена — 3 серебряных за каждый. Ника ничего не покупает.')
        recheck = ('Орен пододвигает к краю прилавка дощечку с выведенной мелом ценой: '
                   '**дорожный паёк — 3 серебряных**. На прилавке остаются оба пайка. Покупки не было.')
        for reply in (opening, recheck):
            with self.subTest(reply=reply):
                history = [{'role': 'user', 'content': 'Уточняю у Орена цену и остаток. Пока ничего не покупаю.'},
                           {'role': 'assistant', 'content': reply}]
                updated = self.m.extract_state(history, state, inline_delta={})
                _, shop = self.m._engine_command(updated, '/shop', None)
                self.assertIn('в наличии: 2', shop)
                bought, _ = self.m._engine_command(updated, '/buy дорожный паёк', None)
                self.assertEqual(bought['silver'], 7)
                _, shop = self.m._engine_command(bought, '/shop', None)
                self.assertIn('в наличии: 1', shop)

    def test_alpha5_group_turn_commits_once_and_switches_after_reload(self):
        from unittest.mock import patch
        if not hasattr(self.m.app, 'test_client'):
            self.skipTest('Flask is required to test the HTTP interface')
        state = {**self.m.DEFAULT_STATE, 'name': 'Кочка', 'race': 'дворф', 'class': 'следопыт',
                 'hp': 40, 'max_hp': 40, 'scene': {'location': 'Тропа'},
                 'weapon_in_hand': 'длинный лук', 'stats': {'dex': 16},
                 'inventory': [{'id': 'arrows', 'name': 'стрелы', 'quantity': 20}],
                 'world_entities': [
                     {'id': ident, 'name': ident, 'kind': 'creature', 'location': 'Тропа',
                      'hp': hp, 'max_hp': 8, 'threat': 'minor', 'status': 'враждебен'}
                     for ident, hp in [('cart', 1), ('branch', 8), ('forest', 8)]
                 ]}
        party_id = uuid4().hex
        with self.m.app.test_client() as client, patch.multiple(
            self.m, _check_presence=lambda *a, **kw: {'admitted': True},
            _schedule_summary=lambda *a, **kw: None,
        ), patch.object(self.m, '_start_stream', side_effect=AssertionError('Model should not roll initiative')):
            token = 'G' * 43
            client.set_cookie(self.m.OWNER_COOKIE, token)
            self.m.PARTIES.create(self.m._owner(token), party_id, state, [])

            def commit(revision, target, numbers):
                payload = {'party_id': party_id, 'request_id': uuid4().hex, 'revision': revision,
                           'action': {'content': '/attack ' + target}}
                with patch('engine.combat.randint', side_effect=numbers):
                    chat = client.post('/api/chat', json=payload)
                    self.assertEqual(chat.status_code, 200, chat.get_data(as_text=True))
                    self.assertIn(self.m.TURN_COMPLETE, chat.get_data(as_text=True))
                committed = client.post('/api/state', json=payload)
                self.assertEqual(committed.status_code, 200, committed.get_data(as_text=True))
                self.assertEqual(committed.json, client.post('/api/state', json=payload).json)
                return committed.json

            first = commit(0, 'cart', [20, 10, 9, 8, 11, 3, 1, 1])
            reloaded = client.get('/api/parties/' + party_id).json
            self.assertEqual(first['state'], reloaded['state'])
            initiative = reloaded['state']['combat']['initiative']
            second = commit(1, 'forest', [11, 2, 1, 1])['state']
            self.assertEqual(second['combat']['initiative'], initiative)
            self.assertEqual((second['combat']['round'], second['inventory'][0]['quantity']), (2, 18))
            self.assertEqual([npc['hp'] for npc in second['world_entities']], [0, 8, 6])
            self.assertEqual(second['xp'], 25)

    def test_alpha51_spoken_formula_is_attached_to_learned_card(self):
        from engine.combat import hero_ability
        state = {**self.m.DEFAULT_STATE, 'name': 'Руна', 'race': 'человек', 'class': 'маг',
                 'hp': 12, 'max_hp': 12}
        reply = ('Лея диктует: «Запиши так: **1d4 урона холодом, одна мана, перезарядка один раунд**». '
                 'Ты переписываешь формулу. Лея проверяет запись: «Теперь ты знаешь “Искру тумана”». '
                 'Урок завершён. Заклинание изучено, но в этом ходу не использовано.')
        history = [{'role': 'user', 'content': 'Завершаю урок.'}, {'role': 'assistant', 'content': reply}]
        updated = self.m.extract_state(history, state, inline_delta={'abilities': [
            {'name': 'Искра тумана', 'description': '1d4 холодом', 'recharge': 'unlimited'}]})
        move = hero_ability(updated, 'Искра тумана')
        self.assertEqual((move['element'], move['cost'], move['cooldown'], updated['hp']), ('cold', 1, 1, 12))
        history[-1]['content'] = reply.replace('Урок завершён. Заклинание изучено', 'Урок не завершён. Заклинание не изучено')
        incomplete = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual(incomplete['abilities'], [])

    def test_alpha51_fire_without_retrieval_and_rest_recap(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Руна', 'race': 'человек', 'class': 'маг',
                 'hp': 17, 'max_hp': 24, 'inventory': [
                     'длинный лук', {'id': 'arrows', 'name': 'обычные стрелы', 'quantity': 20}]}
        history = [{'role': 'user', 'content': 'Беру длинный лук и выпускаю одну стрелу по мишени. Стрелу не подбираю.'},
                   {'role': 'assistant', 'content': 'Ты выпускаешь стрелу в мишень. Стрела врезается в манекен.'}]
        updated = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual(updated['inventory'][1]['quantity'], 19)
        self.assertEqual(_synchronize_recap('В инвентаре осталось 18 обычных стрел.', updated,
                                                   {'check': {'ammo': 'arrow'}}),
                         'В инвентаре осталось 19 обычных стрел.')
        reply = 'Восемь часов спустя отдых завершён. Текущие HP по листу: **17 из 24**.'
        history[-2]['content'] = 'Устраиваю долгий отдых и сплю восемь часов.'
        history[-1]['content'] = reply
        rested = self.m.extract_state(history, {**updated, 'world_minute': 60}, inline_delta={})
        self.assertEqual((rested['world_minute'], rested['hp']), (540, 24))
        self.assertIn('**24/24**', _synchronize_recap(reply, rested, None))

    def test_alpha51_named_npc_attack_against_armor_binds_and_resolves(self):
        from campaign import roll_result, rules_result
        state = {**self.m.DEFAULT_STATE, 'name': 'Кочка', 'race': 'дворф', 'class': 'следопыт',
                 'hp': 13, 'max_hp': 24, 'armor_equipped': 'кожаный доспех', 'stats': {'dex': 16},
                 'scene': {'location': 'Тропа'}, 'world_entities': [
                     {'id': 'forest', 'name': 'Гоблин у леса', 'kind': 'creature',
                      'location': 'Тропа', 'hp': 8, 'max_hp': 8, 'threat': 'minor'}]}
        history = [{'role': 'user', 'content': 'Говорю с Сильдаром.'},
                   {'role': 'assistant', 'content': 'Гоблин у леса бросается ближе и атакует Кочку. '
                                                     'Бросок атаки: 1d20+2 против КБ 13. Команда: /roll 1d20+2'}]
        next_state = self.m.extract_state(history, state, inline_delta={})
        check = next_state['pending_check']
        self.assertEqual((check['kind'], check['actor_id'], check['dc']), ('attack', 'forest', 14))
        result = roll_result(check, {'expr': '1d20+2', 'rolls': [17], 'check_id': check['id'],
                                     'npc_attack_damage': 3})
        self.assertEqual(rules_result(next_state, result)['hp_after'], 10)

    def test_alpha51_exchange_accepts_formatted_settlement_and_empty_shop(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Кочка', 'race': 'дворф', 'class': 'следопыт',
                 'silver': 5, 'scene': {'location': 'Застава'}, 'shop_offers': [
                     {'offer_id': 'ration', 'location': 'Застава', 'item': 'паёк', 'stock': 0,
                      'currency': 'silver', 'price': 5}
                 ]}
        direct, _ = self.m._engine_command(state, '/exchange silver 1 copper', None)
        self.assertEqual((direct['silver'], direct['copper']), (4, 10))
        action = 'Соглашаюсь. Отдаю ровно одну серебряную монету, получаю ровно десять медных.'
        reply = 'Торговец принимает **одну серебряную** и отсчитывает **десять медных**. Размен состоялся.'
        history = [{'role': 'user', 'content': action}, {'role': 'assistant', 'content': reply}]
        for evidence in ('Торговец принимает одну серебряную и отсчитывает десять медных.', 'Размен завершён.'):
            with self.subTest(evidence=evidence):
                updated = self.m.extract_state(history, state, inline_delta={
                    'exchange': {'from': 'silver', 'to': 'copper', 'amount': 1, 'evidence': evidence}})
                self.assertEqual((updated['silver'], updated['copper']), (4, 10))
        history[-1]['content'] = 'Торговец готов отсчитать десять медных.'
        self.assertEqual(self.m.extract_state(history, state, inline_delta={})['silver'], 5)

    def test_alpha51_sealed_letter_survives_handout_and_goes_to_named_guard(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Ива', 'race': 'человек', 'class': 'маг',
                 'scene': {'location': 'Портовый архив'}, 'inventory': []}
        opening = 'Страж Орен несёт караул; торговец Орен держит прилавок. Архивистка Дара хранит письмо.'
        state = self.m.extract_state([{'role': 'user', 'content': 'Осматриваюсь.'},
                                     {'role': 'assistant', 'content': opening}], state, inline_delta={})
        self.assertEqual(len([npc for npc in state['world_entities'] if npc['name'] == 'Орен']), 2)
        self.assertIn('Дара', [npc['name'] for npc in state['world_entities']])
        action = 'Прошу дать запечатанное письмо. Принимаю его, если Дара согласна.'
        reply = 'Затем протягивает запечатанный конверт. Печать цела; теперь письмо у тебя.'
        history = [{'role': 'user', 'content': action}, {'role': 'assistant', 'content': reply}]
        received = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual(len(received['inventory']), 1)
        self.assertEqual(self.m.extract_state(history, received, inline_delta={})['inventory'], received['inventory'])
        history = [{'role': 'user', 'content': 'Передаю стражу запечатанное письмо от Дары.'},
                   {'role': 'assistant', 'content': 'Страж Орен принимает запечатанный конверт и проверяет печать.'}]
        delivered = self.m.extract_state(history, received, inline_delta={})
        self.assertEqual(delivered['inventory'], [])
        self.assertIn('Страж Орен', [fact.get('holder') for fact in delivered['facts']])
        history[-1]['content'] = 'Страж Орен отказывается, письмо остаётся у тебя.'
        self.assertEqual(self.m.extract_state(history, received, inline_delta={})['inventory'], received['inventory'])

    def test_save_name_preserves_cyrillic_and_never_includes_path_separators(self):
        self.assertEqual(self.m._safe_name('Тест Alpha 2.1 — Лея'), 'Тест Alpha 2.1 — Лея')
        self.assertEqual(self.m._safe_name('../..'), '')
        self.assertLessEqual(len(self.m._safe_name('я' * 300).encode()), 128)

    def test_alpha513_escort_keeps_npc_location_when_name_is_claimed_elsewhere(self):
        hero = {**self.m.DEFAULT_STATE, 'name': 'Путник', 'race': 'человек', 'class': 'следопыт'}
        old, outside, inn, mill = 'Ниша водосброса', 'Переулок за трактиром', 'Таверна', 'Лаз у мельницы'
        thomas = {'id': 'original', 'kind': 'npc', 'name': 'Томас', 'location': old,
                  'hp': 6, 'max_hp': 8, 'aliases': ['Подросток из водосброса']}
        state = {**hero, 'scene': {'location': old}, 'world_entities': [thomas]}
        moves = (
            (outside, 'Вы возвращаетесь через водосброс. Томас держится рядом и молча слушает.'),
            (inn, 'Вы с Томасом направляетесь в таверну. Внутри пахнет прелым элем. Томас обнимает сестру.'),
            (mill, 'Томас остаётся рядом с сестрой. Ты добираешься до лаза у мельницы.'),
        )
        for location, story in moves:
            state = self.m.extract_state([{'role': 'user', 'content': 'Иду дальше.'},
                                          {'role': 'assistant', 'content': story}], state,
                                         inline_delta={'scene': {'location': location}})
        saved, = state['world_entities']
        self.assertEqual((saved['id'], saved['location'], saved['hp'], saved['aliases']),
                         ('original', inn, 6, thomas['aliases']))

        evidence = 'Подросток не поднимает нож.'
        story = evidence + '\n\n— Томас, — отвечает он. Его слова пока ничем не подтверждены.'
        for identity in ({'id': 'original'}, {'new_entity': True}, {}):
            with self.subTest(identity=identity):
                updated = self.m.extract_state([{'role': 'user', 'content': 'Кто ты?'},
                                                 {'role': 'assistant', 'content': story}], state,
                                                inline_delta={'world_entities': [{
                                                    'kind': 'npc', 'name': 'Томас', 'location': mill,
                                                    'evidence': evidence, **identity}]})
                self.assertEqual(updated['world_entities'], state['world_entities'])
        real_homonym = 'Другой человек по имени Томас подходит к мельнице. Это мельник из соседней деревни.'
        introduced = self.m.extract_state([{'role': 'user', 'content': 'Кто там?'},
                                           {'role': 'assistant', 'content': real_homonym}], state,
                                          inline_delta={'world_entities': [{
                                              'kind': 'npc', 'name': 'Томас', 'location': mill,
                                              'evidence': real_homonym, 'new_entity': True}]})
        self.assertEqual(len({npc['id'] for npc in introduced['world_entities']}), 2)

    def test_alpha513_witnessed_reunion_reaches_model_in_crowded_scene(self):
        reunion = {'id': 'npc-action:reunion', 'kind': 'npc_action', 'subject': 'Томас',
                   'detail': 'Увидев брата, она бросается к нему; Томас обнимает её.',
                   'status': 'confirmed', 'location': 'Таверна'}
        noise = [{'id': 'npc-action:mill-' + str(i), 'kind': 'npc_action', 'subject': 'Мельник',
                  'status': 'confirmed', 'detail': 'Мельник осматривает мельницу и боковой лаз.'}
                 for i in range(35)]
        context = facts_context([reunion, {**reunion, 'id': 'same-witness'}] + noise,
                                       'Осматриваю боковой лаз у мельницы.')
        self.assertEqual(sum(fact['detail'] == reunion['detail'] for fact in context), 1)
        self.assertLessEqual(len(context), 12)

    def test_alpha512_mechanic_and_homonymous_npcs_are_recorded_on_opening(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Нерис', 'race': 'полуэльф', 'class': 'следопыт',
                 'scene': {'location': 'Двор станции'}}
        story = ('Возле лестницы механик Ильва проверяет связку инструментов. '
                 'Торговец Тарен раскладывает товар у прилавка; страж Тарен несёт караул.')
        history = [{'role': 'user', 'content': 'Осматриваюсь во дворе.'},
                   {'role': 'assistant', 'content': story}]
        updated = self.m.extract_state(history, state, inline_delta={})
        people = updated['world_entities']
        self.assertEqual({(npc['name'], npc['role']) for npc in people},
                         {('Ильва', 'механик'), ('Тарен', 'страж'), ('Тарен', 'торговец')})
        self.assertEqual(len({npc['id'] for npc in people}), 3)

    def test_alpha512_confirmed_loan_is_added_once(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Нерис', 'race': 'полуэльф', 'class': 'следопыт',
                 'inventory': [{'name': 'Штифты', 'quantity': 1}]}
        action = 'С штифтом возвращаюсь к Ильве. Прошу одолжить её разводной ключ и объясняю ситуацию.'
        reply = 'Ильва смотрит на купленный штифт и протягивает тебе разводной ключ: — Возвращай.'
        history = [{'role': 'user', 'content': action}, {'role': 'assistant', 'content': reply}]
        borrowed = self.m.extract_state(history, state, inline_delta={})
        self.assertEqual([item['name'] for item in borrowed['inventory']], ['Штифты', 'разводной ключ'])
        self.assertEqual(self.m.extract_state(history, borrowed, inline_delta={})['inventory'], borrowed['inventory'])
        structured = self.m.extract_state(history, state, inline_delta={
            'inventory': [{'name': 'Разводной ключ', 'quantity': 1}], 'resource_events': {'inventory': reply}})
        self.assertEqual(sum(item['name'].casefold() == 'разводной ключ' for item in structured['inventory']), 1)
        history[-1]['content'] = 'Если попросишь, Ильва протягивает тебе разводной ключ.'
        self.assertEqual(self.m.extract_state(history, state, inline_delta={})['inventory'], state['inventory'])

    def test_alpha512_explicit_prose_skill_check_creates_the_card(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Нерис', 'race': 'полуэльф', 'class': 'следопыт'}
        reply = ('Чтобы осмотреть место, проверь **Внимательность, DC 13, модификатор +3**. '
                 'Если заметишь что-то за ограждением, опишу находку отдельно.')
        history = [{'role': 'user', 'content': 'Осматриваю ограждение.'},
                   {'role': 'assistant', 'content': reply}]
        updated = self.m.extract_state(history, state, inline_delta={})
        check = updated['pending_check']
        self.assertEqual((check['kind'], check['dc'], check['expr']), ('check', 12, '1d20+3'))
        history[-1]['content'] = 'Если решишь осмотреться, проверь Внимательность, DC 13, модификатор +3.'
        self.assertIsNone(self.m.extract_state(history, state, inline_delta={})['pending_check'])

    def test_alpha512_two_narrated_practice_shots_spend_ammo_only_on_resolution(self):
        from campaign import roll_result
        from engine.equipment import ammo_available
        state = {**self.m.DEFAULT_STATE, 'name': 'Нерис', 'race': 'полуэльф', 'class': 'следопыт',
                 'scene': {'location': 'Полигон'}, 'stats': {'dex': 17},
                 'inventory': ['короткий лук', {'name': 'стрелы', 'quantity': 20}]}
        samples = (
            ('Стреляю одной стрелой из короткого лука в Левый манекен. Стрелу не подбираю.',
             'Ты выпускаешь стрелу в Левый манекен у стойки. Брось атаку коротким луком, '
             'против защиты учебного манекена. Команда: /roll 1d20+5', 10, 8, True),
            ('Выстрел из короткого лука по правому манекену за ограждением. После выстрела стрелу не подбираю.',
             'Ты выпускаешь стрелу. Атака коротким луком по Правому манекену за ограждением, '
             'с помехой из-за укрытия в три четверти: /roll 2d20kl1+5.', 15, 7, False),
        )
        history = []
        for count, (action, announcement, dc, die, success) in zip((20, 19), samples):
            history.extend([{'role': 'user', 'content': action}, {'role': 'assistant', 'content': announcement}])
            prepared = self.m.extract_state(history, state, inline_delta={})
            check = prepared['pending_check']
            self.assertEqual((check['dc'], check['expr'], check['ammo']), (dc, '1d20+5', 'arrow'))
            self.assertEqual(ammo_available(prepared, 'arrow'), count)
            roll = roll_result(check, {'expr': check['expr'], 'check_id': check['id'], 'rolls': [die]})
            self.assertEqual(roll['success'], success)
            history.extend([{'role': 'user', 'content': '/roll 1d20+5'},
                            {'role': 'assistant', 'content': 'Стрела попадает.' if success else 'Промах.'}])
            state = self.m.extract_state(history, prepared, result=roll, inline_delta={})
            self.assertEqual(ammo_available(state, 'arrow'), count - 1)
            self.assertEqual(self.m.extract_state(history, state, result=roll, inline_delta={})['inventory'],
                             state['inventory'])

    def test_alpha512_installed_pin_is_spent_once_under_its_inventory_name(self):
        from campaign import roll_result
        state = {**self.m.DEFAULT_STATE, 'name': 'Нерис', 'race': 'полуэльф', 'class': 'следопыт',
                 'inventory': [{'name': 'Штифты', 'quantity': 2}, 'разводной ключ']}
        action = 'Выравниваю гнездо под штифт.'
        announce = 'Проверь Ловкость рук, DC 10. Команда: /roll 1d20+2. Если удастся, можно будет вставить целый штифт.'
        history = [{'role': 'user', 'content': action}, {'role': 'assistant', 'content': announce}]
        prepared = self.m.extract_state(history, state, inline_delta={})
        check = prepared['pending_check']
        roll = roll_result(check, {'expr': check['expr'], 'check_id': check['id'], 'rolls': [15]})
        reply = 'Гнездо выровнено. Стопорный **штифт вставляется в гнездо**. Колокол готов к проверке.'
        history.extend([{'role': 'user', 'content': '/roll 1d20+2'}, {'role': 'assistant', 'content': reply}])
        updated = self.m.extract_state(history, prepared, result=roll, inline_delta={
            'inventory_remove': [{'name': 'стопорный штифт', 'quantity': 1}],
            'resource_events': {'inventory': reply}})
        self.assertEqual(updated['inventory'], [{'name': 'Штифты', 'quantity': 1}, 'разводной ключ'])
        self.assertEqual(self.m.extract_state(history, updated, result=roll, inline_delta={})['inventory'],
                         updated['inventory'])
        recap = [{'role': 'user', 'content': 'Вставляю штифт, если ещё не установлен.'},
                 {'role': 'assistant', 'content': 'Штифт уже установлен в гнезде. Подан сигнал.'}]
        self.assertEqual(self.m.extract_state(recap, updated, inline_delta={})['inventory'], updated['inventory'])

    def test_alpha511_health_recap_only_corrects_hero_hp(self):
        story = ('У гоблина HP: 3/8. У его союзника текущее здоровье: 2/8. '
                 'Текущие HP по листу: **17 из 24**. Текущее здоровье героя: 17/24.')
        updated = _synchronize_recap(story, {'hp': 24, 'max_hp': 24}, None)
        self.assertEqual(updated, ('У гоблина HP: 3/8. У его союзника текущее здоровье: 2/8. '
                                   'Текущие HP по листу: **24/24**. Текущее здоровье героя: 24/24.'))

    def test_alpha511_reported_zero_stock_blocks_buy_and_survives_repeat_quote(self):
        from engine.economy import current_offers, merge_offers
        state = {**self.m.DEFAULT_STATE, 'name': 'Руна', 'race': 'человек', 'class': 'лучник',
                 'scene': {'location': 'Двор'}, 'silver': 20, 'inventory': []}
        price = 'Торговец сообщает: дорожный паёк — 5 серебряных'
        state['shop_offers'] = merge_offers(state, [], price + '; в продаже осталось два.')
        offer_id = current_offers(state)[0]['offer_id']
        for stock in ('в продаже осталось 0', 'в продаже осталось **ноль**',
                      'в продаже не осталось ни одного'):
            with self.subTest(stock=stock):
                story = price + '; ' + stock + '.'
                closed = {**state, 'shop_offers': merge_offers(state, [], story)}
                self.assertEqual(current_offers(closed), [])
                saved, = current_offers(closed, include_sold_out=True)
                self.assertEqual((saved['offer_id'], saved['stock']), (offer_id, 0))
                closed['shop_offers'] = merge_offers(closed, [], price + '.')
                with self.assertRaises(ValueError):
                    self.m._engine_command(closed, '/buy ' + offer_id, None)
                self.assertEqual((closed['silver'], closed['inventory']), (20, []))
                closed['shop_offers'] = merge_offers(closed, [], price + '; в продаже осталось три.')
                reopened, = current_offers(closed)
                self.assertEqual((reopened['offer_id'], reopened['stock']), (offer_id, 3))
        unsupported = {'item': 'дорожный паёк', 'currency': 'silver', 'price': 5, 'stock': 0,
                       'evidence': price}
        unchanged = {**state, 'shop_offers': merge_offers(state, [unsupported], price)}
        self.assertEqual(current_offers(unchanged)[0]['stock'], 2)

    def test_letter_roles_in_parentheses_do_not_hide_namesakes(self):
        letter = {'id': 'seal', 'name': 'Запечатанное письмо', 'quantity': 1}
        candidates = [
            {'id': 'guard', 'name': 'Орен (страж)', 'kind': 'npc', 'location': 'Двор'},
            {'id': 'merchant', 'name': 'Орен', 'kind': 'npc', 'role': 'торговец', 'location': 'Двор'},
        ]
        ambiguous = 'Передаю запечатанное письмо Орену.'
        explicit = 'Передаю запечатанное письмо стражу Орену.'
        merchant = 'Торговец Орен принимает запечатанное письмо.'
        guard = 'Орен (страж) принимает запечатанное письмо.'
        self.assertIsNone(narrated_letter_transfer([letter], ambiguous, merchant, candidates, 'Двор'))
        self.assertIsNone(narrated_letter_transfer([letter], explicit, merchant, candidates, 'Двор'))
        transfer = narrated_letter_transfer([letter], explicit, guard, candidates, 'Двор')
        self.assertEqual(transfer['holder_id'], 'guard')

    def test_rejected_letter_does_not_complete_quest_or_pay(self):
        letter = {'id': 'seal', 'name': 'Запечатанное письмо', 'quantity': 1}
        quest = {'id': 'delivery', 'name': 'Письмо для стража', 'status': 'active',
                 'stages': [{'text': 'Вручить письмо стражу', 'done': False}],
                 'rewards': {'xp': 50, 'silver': 6}}
        state = {**self.m.DEFAULT_STATE, 'name': 'Дана', 'race': 'человек', 'class': 'следопыт',
                 'scene': {'location': 'Двор'}, 'silver': 4, 'inventory': [letter], 'quests': [quest],
                 'world_entities': [
                     {'id': 'guard', 'name': 'Орен (страж)', 'kind': 'npc', 'location': 'Двор'},
                     {'id': 'merchant', 'name': 'Орен', 'kind': 'npc', 'role': 'торговец', 'location': 'Двор'},
                 ]}
        wrong = 'Торговец Орен принимает запечатанное письмо.\n+50 XP — квест «Письмо для стража».'
        history = [{'role': 'user', 'content': 'Передаю запечатанное письмо Орену.'},
                   {'role': 'assistant', 'content': wrong}]
        completed = {**quest, 'status': 'completed', 'stages': [{'text': 'Вручить письмо стражу', 'done': True}]}
        rejected = self.m.extract_state(history, state, inline_delta={
            'quests': [completed], 'silver': 10, 'resource_events': {'wallet': wrong.splitlines()[0]},
        })
        self.assertEqual(rejected['inventory'], [letter])
        self.assertEqual(rejected['quests'][0]['status'], 'active')
        self.assertEqual((rejected['xp'], rejected['silver']), (0, 4))
        history += [{'role': 'user', 'content': 'Передаю запечатанное письмо стражу Орену.'},
                    {'role': 'assistant', 'content': 'Орен (страж) принимает запечатанное письмо.'}]
        delivered = self.m.extract_state(history, rejected, inline_delta={'quests': [completed]})
        self.assertEqual(delivered['inventory'], [])
        self.assertEqual(delivered['quests'][0]['status'], 'completed')
        self.assertEqual((delivered['xp'], delivered['silver']), (50, 10))
        self.assertEqual([f['holder_id'] for f in delivered['facts'] if f.get('holder')], ['guard'])
        self.assertEqual(self.m.extract_state(history, delivered, inline_delta={}), delivered)

    def test_alpha511_letter_requires_same_npc_in_action_and_reply(self):
        letter = {'id': 'seal', 'name': 'Запечатанное письмо', 'quantity': 1}
        state = {**self.m.DEFAULT_STATE, 'name': 'Ива', 'race': 'человек', 'class': 'маг',
                 'scene': {'location': 'Архив'}, 'inventory': [letter],
                 'world_entities': [
                     {'id': 'guard', 'name': 'Орен', 'kind': 'npc', 'role': 'страж', 'location': 'Архив'},
                     {'id': 'merchant', 'name': 'Орен', 'kind': 'npc', 'role': 'торговец', 'location': 'Архив'},
                 ]}
        action = 'Передаю запечатанное письмо стражу Орену.'
        wrong = 'Торговец Орен принимает запечатанное письмо.'
        right = 'Страж Орен принимает запечатанное письмо.'
        for request, reply in ((action, wrong), ('Передаю письмо Орену.', right),
                               (action, right.rstrip('.') + ', если ты согласишься.')):
            with self.subTest(request=request, reply=reply):
                history = [{'role': 'user', 'content': request}, {'role': 'assistant', 'content': reply}]
                updated = self.m.extract_state(history, state, inline_delta={
                    'item_transfers': [{'id': 'seal', 'quantity': 1, 'holder': 'Торговец Орен',
                                        'evidence': reply}],
                    'inventory_remove': [{'id': 'seal', 'quantity': 1}],
                    'resource_events': {'inventory': reply},
                    'facts': [{'id': 'letter', 'subject': 'Запечатанное письмо', 'detail': 'Передано.',
                               'holder': 'Торговец Орен', 'status': 'confirmed'}],
                })
                self.assertEqual(updated['inventory'], [letter])
                self.assertFalse(any(fact.get('holder') for fact in updated['facts']))
                self.assertTrue(any('Уточните получателя' in log for log in updated['effect_log']))

        party_id, request_id = uuid4().hex, uuid4().hex
        narrated = [{'role': 'user', 'content': action},
                    {'role': 'assistant', 'content': 'Ты вручаешь **запечатанное письмо** стражу Орену.'}]
        delivered = self.m.extract_state(narrated, state, inline_delta={})
        self.assertEqual(delivered['inventory'], [])
        self.assertEqual([(fact['holder'], fact['holder_id']) for fact in delivered['facts'] if fact.get('holder')],
                         [('Страж Орен', 'guard')])
        self.m.PARTIES.create(self.owner, party_id, state, [])
        self.m.PARTIES.stage(self.owner, party_id, 0, request_id, {'role': 'user', 'content': action},
                             {'role': 'assistant', 'content': right, '_state_delta': {}})
        self.data.update(party_id=party_id, request_id=request_id)
        committed = self.commit()
        self.assertEqual(committed, self.commit())
        self.assertEqual(committed['revision'], 1)
        self.assertEqual(committed['state']['inventory'], [])
        fact, = [fact for fact in committed['state']['facts'] if fact.get('holder')]
        self.assertEqual((fact['holder'], fact['holder_id']), ('Страж Орен', 'guard'))
        self.assertEqual(self.m.PARTIES.get(self.owner, party_id)['state'], committed['state'])

    def test_signed_npc_attack_damage_survives_http_roll_and_turn_commit(self):
        if not hasattr(self.m.app, 'test_client'):
            self.skipTest('Flask is required to test the HTTP interface')
        token = 'B' * 43
        owner = self.m._owner(token)
        check = {'id': 'bound-attack', 'actor_id': 'wolf', 'kind': 'attack', 'expr': '1d20+3', 'dc': 10}
        state = {**self.m.DEFAULT_STATE, 'name': 'Лея', 'race': 'человек', 'class': 'маг',
                 'hp': 7, 'max_hp': 7, 'pending_check': check,
                 'world_entities': [{'id': 'wolf', 'name': 'Волк', 'kind': 'creature',
                                     'hp': 10, 'max_hp': 10, 'threat': 'minor'}]}
        party_id = uuid4().hex
        self.data['party_id'] = party_id
        self.m.PARTIES.create(owner, party_id, state, [])
        with self.m.app.test_client() as http, patch.multiple(
            self.m, _check_presence=lambda *args, **kwargs: {'admitted': True},
            _schedule_summary=lambda *args, **kwargs: None,
        ), patch.object(self.m.random, 'randint', side_effect=[14, 3]):
            http.set_cookie(self.m.OWNER_COOKIE, token)
            result = http.post('/api/roll', json={**self.data, 'expr': check['expr']}).get_json()
            self.assertEqual(result['npc_attack_damage'], 3)
            action = {'role': 'user', 'content': 'Связанный бросок.', 'roll_receipt': result['receipt']}
            verified = self.m._signed_roll(action, state, [], party={'id': party_id, 'revision': 0})
            self.m.PARTIES.stage(owner, party_id, 0, self.turn, {**action, 'roll': verified}, {
                'role': 'assistant', 'content': 'Волк успевает вцепиться в рукав.', '_state_delta': {},
            })
            saved = http.post('/api/state', json=self.data).get_json()
        self.assertIsNone(saved['state']['pending_check'])
        self.assertEqual(saved['state']['hp'], 4)

    def test_alpha31_direct_equipment_clock_and_legacy_inventory(self):
        state={**self.m.DEFAULT_STATE,'race':'Эльф','class':'Маг','name':'Лис','world_minute':600,'world_second':54,
               'scene':{'location':'Лес'},'inventory':[{'id':'blade','name':'Ледяная игла','mechanics':{'slot':'weapon','dice':'2d6+1','element':'cold','stat':'dex'}}]}
        state['active_effects']=[{'id':'p','type':'schedule','target':'hero','name':'Яд','operation':'damage','amount':1,'interval':1,'next_tick':601,'remaining':1}]
        updated,_=self.m._engine_command(state,'/equip blade',None)
        self.assertEqual(updated['weapon_in_hand'],'Ледяная игла')
        self.assertEqual(updated['weapon_equipped_id'],'blade')
        self.assertEqual((updated['world_minute'],updated['world_second']),(601,0))
        self.assertEqual(updated['hp'],state['hp']-1)
        self.assertEqual(updated['active_effects'],[])
        view,_=self.m._engine_command(updated,'/wallet',None)
        self.assertEqual(view['world_minute'],601)
        self.assertEqual(view['world_second'],0)

    def test_alpha31_model_receives_resources_and_cooldown(self):
        state={**self.m.DEFAULT_STATE,'name':'Лис','race':'Эльф','class':'Маг','mana':4,'max_mana':12,
               'combat_rounds':8,'ability_cooldowns':{'искры':11},'world_minute':600,'world_second':42}
        self.party=uuid4().hex; self.data['party_id']=self.party
        self.m.PARTIES.create(self.owner,self.party,state,[])
        captured=[]; original=self.m._messages_with_memory
        def capture(messages,*args,**kwargs):
            captured.extend(messages)
            return original(messages,*args,**kwargs)
        with patch.object(self.m,'_messages_with_memory',side_effect=capture):
            self.stream('Лес тих.'+START+'{}'+END)
        joined='\n'.join(m['content'] for m in captured)
        self.assertIn('"mana": 4',joined)
        self.assertIn('"max_mana": 12',joined)
        self.assertIn('"искры": 2',joined)
        self.assertIn('"second": 42',joined)

    def test_alpha31_diag_is_closed_and_get_never_pings(self):
        req=types.SimpleNamespace(authorization=None,method='GET')
        with patch.dict(os.environ,{'TOKEN_ADMIN_PASSWORD':''}),patch.multiple(self.m,request=req,Response=lambda *args:args):
            self.assertEqual(self.m.api_diag()[1],404)
        with patch.dict(os.environ,{'TOKEN_ADMIN_PASSWORD':'secret'}),patch.multiple(self.m,request=req,Response=lambda *args:args):
            self.assertEqual(self.m.api_diag()[1],401)
        req.authorization=types.SimpleNamespace(type='basic',username='admin',password='secret')
        with patch.dict(os.environ,{'TOKEN_ADMIN_PASSWORD':'secret'}),patch.multiple(self.m,request=req,jsonify=lambda x:x),patch.object(self.m,'_paid_completion',side_effect=AssertionError('GET must not generate')):
            self.assertIn('model',self.m.api_diag())

    def test_alpha31_legacy_paid_endpoints_default_denied(self):
        req=types.SimpleNamespace(get_json=lambda **kw:{'messages':[{'role':'user','content':'test'}]},cookies={},headers={})
        with patch.multiple(self.m,request=req,jsonify=lambda x:x,ALLOW_LEGACY_LLM=False,_owner=lambda:'owner'):
            self.assertEqual(self.m.api_chat()[1],403)
            self.assertEqual(self.m.api_state()[1],403)

    def test_alpha31_budget_precedes_provider_and_kill_switch(self):
        from engine.api_budget import ApiBudget, BudgetExceeded
        fake=types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=lambda **kw:'ok')))
        with tempfile.TemporaryDirectory() as path:
            guard=ApiBudget(Path(path)/'budget.sqlite3',global_calls=1,owner_calls=1,global_units=100)
            with patch.multiple(self.m,API_BUDGET=guard,client=fake,_owner=lambda:'owner'),patch.dict(os.environ,{'API_ENABLED':'1'}):
                self.assertEqual(self.m._paid_completion(messages=[{'content':'x'}],max_tokens=10),'ok')
                with self.assertRaises(BudgetExceeded): self.m._paid_completion(messages=[{'content':'x'}],max_tokens=10)
            with patch.multiple(self.m,client=fake),patch.dict(os.environ,{'API_ENABLED':'0'}):
                with self.assertRaisesRegex(BudgetExceeded,'отключена'): self.m._paid_completion(messages=[],max_tokens=1)

    def test_confirmed_long_rest_restores_health_and_keeps_new_damage(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Ива', 'race': 'человек', 'class': 'маг',
                 'hp': 3, 'max_hp': 7, 'mana': 10, 'max_mana': 12, 'world_minute': 1088}
        finished = 'Долгий отдых завершён.'
        incident = 'Дротик наносит Иве 1 HP урона.'
        reply = finished + ' ' + incident
        history = [{'role': 'user', 'content': 'Отдыхаю.'}, {'role': 'assistant', 'content': reply}]
        changes = {'rest_event': {'kind': 'long_rest', 'evidence': finished},
                   'effects': [{'type': 'damage', 'target': 'hero', 'amount': 1, 'evidence': incident}]}
        updated = self.m.extract_state(history, state, inline_delta=changes)
        self.assertEqual((updated['hp'], updated['mana']), (6, 12))

    def test_custom_recipe_registered_and_learned_by_server_command(self):
        state = {**self.m.DEFAULT_STATE, 'name': 'Ива', 'race': 'человек', 'class': 'маг', 'world_minute': 1088}
        reply = 'Тренер записал проект «Рывок тени».'
        item = {'kind': 'ability', 'name': 'Рывок тени', 'evidence': reply,
                'mechanics': {'dice': '1d4', 'element': 'shadow', 'cost': 2, 'cooldown': 2}}
        history = [{'role': 'user', 'content': 'Разрабатываю способность.'}, {'role': 'assistant', 'content': reply}]
        catalog = self.m.extract_state(history, state, inline_delta={'blueprints': [item]})
        self.assertIn('Рывок тени', self.m._engine_command(catalog, '/design', None)[1])
        learned, response = self.m._engine_command(catalog, '/learn Рывок тени', None)
        self.assertIn('Изучено', response)
        self.assertEqual(learned['world_minute'], 1098)
        self.assertEqual(learned['abilities'][0]['mechanics']['cooldown'], 2)
        self.assertEqual(catalog['abilities'], [])

    def test_memory_distinguishes_intent_from_committed_trade(self):
        dialogue = self.m._dialogue_messages([
            {'role': 'user', 'content': 'Покупаю паёк.'},
            {'role': 'assistant', 'content': 'Сцена продолжается.', 'resolution': 'Отклонено: покупка не состоялась.'},
        ])
        self.assertIn('[Итог движка] Отклонено', dialogue[1]['content'])

    # --- Alpha 6.1.1: журнал, откат и серверный DC -----------------------
    def _journal_entries(self, turn_id):
        path = self.m.JOURNAL.path
        entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [entry for entry in entries if entry.get("turn_id") == turn_id]

    def test_journal_entry_carries_the_party_id(self):
        story = "Ты осматриваешь лес."
        wire = story + START + json.dumps({"scene": {"location": "Поляна"}}, ensure_ascii=False) + END
        self.stream(wire)
        self.commit()
        entries = self._journal_entries(self.turn)
        self.assertTrue(entries, "ход не попал в журнал")
        self.assertEqual(entries[-1]["party_id"], self.party)
        self.assertEqual(entries[-1]["mode"], "inline")

    def test_fallback_turn_is_marked_and_keeps_inline_refusals(self):
        action = {"role": "user", "content": "Иду дальше."}
        reply = {"role": "assistant", "content": "Ты идёшь дальше.",
                 "_state_delta": {"world_minute": 5},
                 "_state_delta_rejected": ["hp_delta: ожидался целое, получено str"],
                 "_state_delta_reason": "отклонён: hp_delta"}
        self.m.PARTIES.stage(self.owner, self.party, 0, self.turn, action, reply)
        real = self.m.extract_state
        calls = []

        def fake(messages, state, turn_id=None, result=None, **kwargs):
            calls.append(kwargs)
            if kwargs.get("inline_delta") is not None:
                raise self.m.StateUnavailable("inline не применился")
            return real(messages, state, turn_id, result, **kwargs)

        with patch.object(self.m, "extract_state", side_effect=fake), \
                patch.object(self.m, "_fetch_state_delta", return_value={}):
            self.commit()
        self.assertNotIn("inline_delta", calls[-1])
        self.assertEqual(calls[-1].get("mode"), "fallback")
        self.assertEqual(calls[-1].get("party_id"), self.party)
        entries = self._journal_entries(self.turn)
        self.assertEqual(entries[-1]["mode"], "fallback")
        self.assertEqual(entries[-1]["party_id"], self.party)
        self.assertIn("hp_delta: ожидался целое, получено str", entries[-1]["rejected"])
        self.assertEqual(entries[-1]["reject_reason"], "отклонён: hp_delta")

    def test_missing_inline_block_is_a_fallback_turn_with_its_reason(self):
        action = {"role": "user", "content": "Осматриваюсь."}
        reply = {"role": "assistant", "content": "Ты осматриваешься.",
                 "_state_delta_reason": "блока нет"}
        self.m.PARTIES.stage(self.owner, self.party, 0, self.turn, action, reply)
        with patch.object(self.m, "_fetch_state_delta", return_value={}):
            self.commit()
        entries = self._journal_entries(self.turn)
        self.assertEqual(entries[-1]["mode"], "fallback")
        self.assertEqual(entries[-1]["party_id"], self.party)
        self.assertEqual(entries[-1]["reject_reason"], "блока нет")
