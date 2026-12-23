"""Persistent generated world entities. No predefined bestiary or item catalogue."""
import re
import json
from copy import deepcopy
from uuid import uuid4

from engine.morph import word_stem
from engine.turn_protocol import evidence_ok
from engine.death import TERMINAL_LIFE, entity_terminal, write_zero_state

KINDS = {'npc', 'creature', 'item', 'location', 'faction', 'ability', 'other'}
# Relative power within the world's fiction, not scaled to the player's level.
# civilian — мирный житель, не боец: тот, кому мастер не назначил класс угрозы (торговец, кузнец, крестьянин).
# За победу над ним платится 5 опыта, а не 50, как за бойца класса normal.
THREAT_HP = {'civilian': (6,10), 'minor': (4,12), 'normal': (13,30), 'dangerous': (31,65), 'elite': (66,130), 'legendary': (131,300)}
# Мелкие существа без threat — minor (8 HP, Защита 10, 25 опыта), а не normal.
# До 6.4.3 крыса без threat получала normal: 21 HP против 14 HP героя 1 уровня.
# Слово сравнивается по основе (engine/morph): «крыса», «крысы», «крысой» — одно и то же.
MINOR_CREATURE_WORDS = ('крыса', 'крысёнок', 'мышь', 'гоблин', 'паук', 'змея', 'ящерица',
                        'лягушка', 'жаба', 'скорпион', 'ворона', 'сороконожка', 'червь',
                        'слизень', 'кролик', 'белка')
MINOR_CREATURE_STEMS = frozenset(word_stem(word) for word in MINOR_CREATURE_WORDS)
TEXT_FIELDS = {'description': 600, 'location': 180, 'status': 120, 'traits': 400, 'owner': 120}
# Владелец (owner) — кому принадлежит NPC, существо или предмет: «хозяин лавки», «служитель храма».
# Поле текстовое и принимается только с цитатой из подтверждённой реплики, как и остальные TEXT_FIELDS.
ACCESS_CLOSED = re.compile(r'(?:проход|въезд|вход)\s+закрыт|перекрыт\w*\s+цепью|(?:мост|лавка)\s+закрыт\w*', re.I)
INTRODUCTION = re.compile(r'(?:—\s*Я\s+|представля(?:ется|ясь)\s*[,:—«„" ]*)([А-ЯЁ][а-яё-]{2,30})(?=[\s.,!?»:—"`]|$)')


def text(v, n):
    return v.strip()[:n] if isinstance(v, str) else ''


def key(v):
    return ' '.join(text(v, 160).casefold().replace('ё','е').split())


def records(state):
    value = state.get('world_entities')
    return [e for e in value if isinstance(e,dict) and isinstance(e.get('id'),str) and isinstance(e.get('name'),str)] if isinstance(value,list) else []

def entity_names(entity):
    aliases = entity.get('aliases')
    return [entity['name'], *(alias for alias in aliases if isinstance(alias, str))] if isinstance(aliases, list) else [entity['name']]


def name_forms(name):
    normalized = key(name)
    if not normalized or not all(word.isalpha() or '-' in word for word in normalized.split()):
        return ''
    forms = []
    for word in normalized.split():
        if word.endswith(('а', 'я')):
            variants = (word, word[:-1] + ('ой' if word.endswith('а') else 'ей'))
        elif word.endswith(('ь', 'й')):
            variants = (word, word[:-1] + 'ем')
        else:
            variants = (word, word + 'ом', word + 'ем')
        forms.append('(?:' + '|'.join(map(re.escape, variants)) + ')')
    return r'\b' + r'\s+'.join(forms) + r'\b'


DEAD_STATES = {'dead','destroyed','мертв','мертва','мертвый','мертвая','погиб','погибла','погибший','погибшая','убит','убита','убитый','убитая','уничтожен','уничтожена','уничтоженный'}
DOWN_STATES = {'defeated','unconscious','побежден','побеждена','без сознания','побежден (0 hp)'}

def life_state(entity):
    saved=entity.get('life_state')
    if saved in TERMINAL_LIFE: return saved
    status=key(entity.get('status'))
    if status in DEAD_STATES: return 'destroyed' if status.startswith(('уничтож','destroy')) else 'dead'
    if saved in ('unconscious','defeated'): return saved
    if status in DOWN_STATES or entity.get('hp')==0: return 'unconscious' if status in ('unconscious','без сознания') else 'defeated'
    return 'alive'

RETURN_TO_SCENE = re.compile(
    r'(?<!не )\b(?:возвраща(?:ется|ются)|вернул(?:ся|ась|ись)|вновь появил(?:ся|ась|ись))\b', re.I
)
ESCAPED_STATUS = re.compile(
    r'^(?:(?:fled|сбежал[аи]?|убежал[аи]?)(?:[\s.,:;!?]|$)|'
    r'(?:скрыл(?:ся|ась|ись)|уш[её]л|ушла)(?:[.,:;!?]|$|\s+'
    r'(?:в лес(?:у)?|в чащ[уе]|между (?:деревьями|стволами)|среди деревьев|из боя)\b))', re.I
)


def is_present(entity):
    return life_state(entity) == 'alive' and not ESCAPED_STATUS.search(key(entity.get('status')))


def sync_life(entity):
    """Привести запись к нулевому состоянию через единого писателя."""
    if entity.get('kind') in ('npc','creature'):
        state = life_state(entity)
        if state == 'alive':
            entity['life_state'] = state
        else:
            write_zero_state(entity, lethal=state in TERMINAL_LIFE, life=state,
                             status=entity.get('status') or None)
    return entity

def combat_ready(entity, threat):
    if (entity.get('kind') not in ('npc', 'creature')
            or not isinstance(threat, str) or threat not in THREAT_HP
            or life_state(entity) != 'alive'):
        return
    if 'hp' in entity or 'max_hp' in entity:
        # Боец уже есть (HP назначен), а класса нет — записываем класс, не трогая HP.
        # Иначе мирный NPC с готовым HP убивался бы по цене normal (50 опыта).
        if not isinstance(entity.get('threat'), str) or entity['threat'] not in THREAT_HP:
            entity['threat'] = threat
        return
    low, high = THREAT_HP[threat]
    hp = (low + high) // 2
    entity.update(threat=threat, hp=hp, max_hp=hp)


def hostile(entity):
    return bool(entity.get("encounter_position") or re.match(
        r"^(?:hostile|враждеб|напада|атакует)", key(entity.get("status"))
    ))


# Старые сохранения (alpha ≤ 6.3.0): мирному NPC движок сам ставил threat normal и
# числа из строки normal. Записей в сейве две: без профиля и с нетронутым профилем normal.
LEGACY_NORMAL_HP = sum(THREAT_HP['normal']) // 2        # 21
CIVILIAN_HP = sum(THREAT_HP['civilian']) // 2           # 8


def legacy_peaceful_normal(entity):
    """Мирный NPC из старого сохранения, которому движок проставил normal (до 6.3.1).

    Признаки: npc, живой и на сцене, threat normal, не враждебен (тот же порог, что у
    default_threat), есть HP (без HP движок ещё не считал его бойцом), оно не выше HP
    строки normal по умолчанию (21), и либо профиля нет, либо он — нетронутая строка
    normal: Защита 12, атака 3, 1d6+1, мана 8, стиль balanced, без сопротивлений и
    умений. Класс, названный мастером (threat_source: master), и профиль со своим
    содержимым — решение, а не наследие: не трогаем. Сбежавший — не мирный.
    """
    if not isinstance(entity, dict) or entity.get('kind') != 'npc':
        return False
    if entity.get('threat') != 'normal' or entity.get('threat_source') == 'master':
        return False
    if life_state(entity) != 'alive' or hostile(entity) or not is_present(entity):
        return False
    # Без HP движок существо ещё не считал бойцом (alpha 6.3.0): это не наследие.
    hp, max_hp = entity.get('hp'), entity.get('max_hp')
    if type(hp) is not int or hp < 0:
        return False
    if max_hp is not None and (type(max_hp) is not int or max_hp != LEGACY_NORMAL_HP):
        return False
    if hp > LEGACY_NORMAL_HP:
        return False
    stored = entity.get('combat_profile')
    if isinstance(stored, dict):
        from engine.combat import PROFILES
        defense, attack, dice, mana = PROFILES['normal']
        if (stored.get('defense') != defense or stored.get('attack') != attack
                or stored.get('dice') != dice or stored.get('mana_pool') != mana
                or stored.get('style', 'balanced') != 'balanced'
                or stored.get('resistances') or stored.get('abilities')):
            return False
    return True


def migrate_legacy_peaceful(entities):
    """Старые сохранения: мирного NPC из класса normal переводит в civilian.

    Меняет запись на месте, возвращает id переведённых. Идемпотентно: threat
    становится civilian, и повторный вызов уже не находит записи. HP — из строки
    civilian (8), но не больше, чем было: раненый остаётся раненым. Профиль —
    строка civilian (Защита 10, атака 1, 1d4, мана 0).
    """
    if not isinstance(entities, list):
        return []
    from engine.combat import profile
    changed = []
    for entity in entities:
        if not legacy_peaceful_normal(entity):
            continue
        hp = entity.get('hp') if type(entity.get('hp')) is int else LEGACY_NORMAL_HP
        entity['threat'] = 'civilian'
        entity['max_hp'] = CIVILIAN_HP
        entity['hp'] = max(0, min(hp, CIVILIAN_HP))
        if isinstance(entity.get('combat_profile'), dict):
            entity['combat_profile'] = profile({'threat': 'civilian'})
        changed.append(entity.get('id'))
    return changed


def minor_creature(entity):
    """Мелкое существо (крыса, мышь, гоблин...): без threat это minor, а не normal."""
    if not isinstance(entity, dict) or entity.get("kind") != "creature":
        return False
    return any(word_stem(word) in MINOR_CREATURE_STEMS
               for word in re.findall(r"[а-я]+", key(entity.get("name"))))


def default_threat(entity):
    """Класс угрозы тому, кому мастер его не назначил.

    Мирный NPC (торговец, кузнец, крестьянин) — гражданский: 8 HP, Защита 10, 5 опыта за победу.
    Мелкое существо (крыса, мышь, гоблин...) — minor: 8 HP, Защита 10, 25 опыта. Иначе существо
    или тот, кто уже враждебен либо в бою, — normal, как раньше: засада и звери платят по
    боевой таблице, даже если threat не проставлен. Класс, названный мастером, важнее.
    """
    threat = entity.get("threat")
    if isinstance(threat, str) and threat in THREAT_HP:
        return threat
    if entity.get("kind") == "npc" and not hostile(entity):
        return "civilian"
    if minor_creature(entity):
        return "minor"
    return "normal"


def add_known_name(entity, name, entities):
    if not name or any(key(name) == key(alias) for alias in entity_names(entity)):
        return
    aliases = entity_names(entity)[1:]
    # For titles used before an introduction, retain the title as a searchable alias.
    if len(entity['name'].split()) > 1:
        entity['name'], aliases = name, [entity['name'], *aliases]
    else:
        aliases.append(name)
    entity['aliases'] = aliases[:8]


def infer_introduction(entities, reply, scene):
    intro = INTRODUCTION.search(reply)
    if not intro or not isinstance(scene, dict):
        return
    previous_text = reply[max(0, intro.start() - 170):intro.start()]
    before = set(re.findall(r'\w+', previous_text.casefold().replace('ё', 'е')))
    local = key(scene.get('location'))
    candidates = []
    for entity in entities:
        if entity.get('kind') != 'npc' or not local or key(entity.get('location')) != local:
            continue
        tokens = set(key(entity['name']).split())
        score = len((tokens - {'с', 'у', 'на', 'в', 'из'}) & before)
        if score >= 2:
            candidates.append((score, entity))
    candidates.sort(key=lambda value: value[0], reverse=True)
    if (candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0])
            and not remote_name_claim(entities, intro[1], local, reply)):
        add_known_name(candidates[0][1], intro[1], entities)


UNVERIFIED_NAME = re.compile(
    r'\b(?:назвал(?:ся|ась)|называ(?:ет|ют) себя|представил(?:ся|ась))\b|'
    r'\b(?:личность|слова|имя)\b[^.!?\n]{0,55}\bне подтвержд', re.I
)


def unverified_npc_name(name, reply):
    if not key(name) or not UNVERIFIED_NAME.search(reply):
        return False
    clean = re.sub(r'[*_`]', '', reply).casefold().replace('ё', 'е')
    return bool(re.search(r'(?:^|\n)\s*[—–]\s*(?:я\s+)?' + re.escape(key(name)) + r'\s*[,!.—–]|'
                          r'\b(?:назвал(?:ся|ась)|называет себя|представил(?:ся|ась))\s+'
                          + (name_forms(name) or r'(?!)'), clean))


def remote_name_claim(entities, name, location, reply):
    return location and unverified_npc_name(name, reply) and any(
        entry.get('kind') == 'npc' and key(entry.get('location')) not in ('', location)
        and any(key(alias) == key(name) for alias in entity_names(entry)) for entry in entities
    )


def name_of_the_dead(entities, name):
    """Имя принадлежит погибшему. Живой NPC с тем же именем — отдельная запись.

    Не путать с remote_name_claim: там имя звучит из чужого места, здесь — из прошлого.
    """
    return bool(name) and any(
        entry.get('kind') in ('npc', 'creature') and entity_terminal(entry)
        and any(key(alias) == key(name) for alias in entity_names(entry))
        for entry in entities)


def merge_entities(state, proposals, reply, *, previous_scene=None, survivor_id=None):
    """Apply small evidence-grounded patches; identity and combat HP belong to the server."""
    result = deepcopy(records(state))
    by_id = {e['id']: e for e in result}
    infer_introduction(result, reply, state.get('scene'))
    if previous_scene is not None:
        move_scene_companions(result, previous_scene, state.get('scene'), reply)
    scene = state.get('scene')
    scene_location = scene.get('location') if isinstance(scene, dict) else None
    for patch in proposals[:12] if isinstance(proposals, list) else []:
        if not isinstance(patch,dict): continue
        evidence = text(patch.get('evidence'),600)
        if not evidence_ok(evidence, reply): continue
        entity_id = text(patch.get('id'),80)
        name = text(patch.get('name'),160)
        kind = patch.get('kind')
        if kind == 'npc' or by_id.get(entity_id, {}).get('kind') == 'npc':
            known_locations = [e.get('location') for e in result if e.get('kind') == 'npc']
            location_evidence = sighting_location(evidence, scene_location, (patch.get('location'), *known_locations))
            if location_evidence:
                patch = {**patch, 'location': location_evidence}
        location = key(patch.get('location') or scene_location)
        role_matches = []
        proposed_role = None
        implied_role = None
        if kind == 'npc' or by_id.get(entity_id, {}).get('kind') == 'npc':
            claimed_name = text(patch.get('known_name'), 100) or name or by_id.get(entity_id, {}).get('name')
            if remote_name_claim(result, claimed_name, location, reply):
                continue
            title, bare_name = npc_title_and_name(name)
            proposed_role = title or NPC_ROLES.get(key(patch.get('role')))
            if not proposed_role:
                # Модель часто присылает тёзку без поля role. Без роли второй Орен
                # молча сливался с первым: энциклопедия показывала одного человека
                # с чужой биографией. Роль берём из самой цитаты.
                implied_role = role_near_name(claimed_name, evidence)
            reference = f'{proposed_role} {bare_name}' if proposed_role and bare_name else name
            role_matches = local_npcs_by_title(result, reference, location)
        if entity_id:
            entity = by_id.get(entity_id)
            if entity is None: continue
            # An ID cannot be used to change the identity of another entity.
            matches_name = not name or any(key(name) == key(alias) for alias in entity_names(entity))
            if (not matches_name and entity not in role_matches) or (kind and kind != entity.get('kind')):
                continue
            if proposed_role and entity.get('role') and proposed_role not in entry_roles(entity):
                continue
        else:
            if not name or not isinstance(kind,str) or kind not in KINDS: continue
            matches = [e for e in result if e.get('kind')==kind and any(key(alias) == key(name) for alias in entity_names(e))]
            # Патч о живом человеке не переписывает запись погибшего: иначе биография
            # покойника переезжает на нового NPC, а карточка в энциклопедии остаётся одна.
            if kind in ('npc','creature') and any(entity_terminal(e) for e in matches):
                living = [e for e in matches if not entity_terminal(e)]
                if not living and name_of_the_dead(result, name):
                    continue
                matches = living
            location = key(patch.get('location'))
            if role_matches:
                matches = role_matches
            elif patch.get('new_entity') is True:
                matches = []
            elif location and kind in ('npc','creature','item','location'):
                same = [e for e in matches if key(e.get('location')) == location]
                unknown = [e for e in matches if not key(e.get('location'))]
                matches = same or (unknown if len(matches)==1 else [])
            deciding_role = proposed_role or implied_role
            if kind == 'npc' and deciding_role:
                matches = [e for e in matches if not entry_roles(e) or deciding_role in entry_roles(e)]
            if not matches and location and kind in ('creature', 'npc') and not patch.get('new_entity'):
                position = encounter_position(name)
                if position:
                    matches = [e for e in result if e.get('encounter_position') == position
                               and key(e.get('location')) == location]
                    if len(matches) == 1 and key(name) != key(matches[0]['name']):
                        aliases = entity_names(matches[0])[1:]
                        matches[0]['aliases'] = [*aliases, name][:8]
            if len(matches)>1: continue
            entity = matches[0] if matches else None
            if entity is None and kind == 'npc' and not (proposed_role or implied_role):
                # An explicit new_entity still wins for a single namesake, but once several
                # locals share the bare name the patch can no longer identify anyone:
                # it must not mint another copy on every turn.
                place = location or key(scene_location)
                namesakes = [e for e in result if e.get('kind') == 'npc' and place
                             and key(e.get('location')) == place
                             and any(names_match(alias, name) for alias in entity_names(e))]
                if len(namesakes) > 1:
                    continue
            if entity is None:
                entity = {'id':uuid4().hex,'name':name,'kind':kind}
                # Новый NPC/существо/предмет, названный в сцене без своего
                # location, живёт в текущей локации: иначе он невидим для
                # /shop, боя и энциклопедии (у записи пустое место).
                if kind in ('npc', 'creature', 'item') and not key(patch.get('location')):
                    place = text(scene_location, 180)
                    if place:
                        entity['location'] = place
                result.append(entity)
                by_id[entity['id']]=entity
        if (entity.get('kind') == 'npc' and entity.get('arrival_evidence')
                and key(patch.get('location')) not in ('', key(entity.get('location')))
                and not re.search(r'\b(?:приш[её]л|пришла|прибыл[аи]?|вернул(?:ся|ась)|'
                                  r'переехал[аи]?|вош[её]л|вошла|уш[её]л|ушла|'
                                  r'сопровождает|выводишь|приводишь|добралась|добрался)\b', evidence, re.I)):
            # A mention or a speech attributed to a familiar NPC does not move that NPC.
            patch = {k: v for k, v in patch.items() if k != 'location'}
        # Защищаем только ту цель, которую урон только что оставил живой. Всем остальным
        # проза может назначить гибель: сюжетная смерть без броска — законный приём.
        # А вот отменить результат броска описанием нельзя: иначе «больше не поднимается»
        # убивает существо с 1 HP, и следующий ход себе противоречит — «лежит, ещё жив».
        hp_alive = (survivor_id is not None and entity.get('id') == survivor_id
                    and type(entity.get('hp')) is int and entity['hp'] > 0)
        # Life-state is sticky; a model cannot resurrect by changing prose.
        if entity.get('kind') in ('npc','creature'):
            prior = life_state(entity)
            if prior in TERMINAL_LIFE: entity['life_state'] = prior
            elif key(patch.get('status')) in DEAD_STATES or (prior=='alive' and key(patch.get('status')) in DOWN_STATES):
                # hp принадлежит движку. Существо с положительным hp не гибнет от описания:
                # это решает урон числом. Иначе «больше не поднимается» убивает цель с 1 HP,
                # а на следующем ходу мастер сам себе противоречит — «лежит, ещё жив».
                if not hp_alive:
                    declared = text(patch.get('status'),120)
                    write_zero_state(entity, lethal=key(declared) in DEAD_STATES,
                                     life=life_state({**entity, 'status': declared}),
                                     status=declared)
            elif prior != 'alive': entity['life_state']=prior
        combat_ready(entity, patch.get('threat'))
        if isinstance(patch.get('threat'), str) and patch['threat'] in THREAT_HP:
            # Класс назвал мастер — migrate_legacy_peaceful такую запись не трогает.
            entity['threat_source'] = 'master'
        if (isinstance(patch.get('combat_profile'), dict) and type(entity.get('hp')) is int
                and not isinstance(entity.get('combat_profile'), dict)):
            from engine.combat import profile
            entity['combat_profile'] = profile(entity, patch['combat_profile'])
        # Death from the rules engine cannot be silently undone by narration.
        for field, limit in TEXT_FIELDS.items():
            value = text(patch.get(field),limit)
            if field == 'status' and hp_alive and (
                    key(value) in DEAD_STATES or key(value) in DOWN_STATES):
                continue
            if field == 'status' and (life_state(entity) != 'alive' or (
                    ESCAPED_STATUS.search(key(entity.get('status'))) and is_present({'status': value})
                    and not RETURN_TO_SCENE.search(evidence))):
                continue
            if value:
                entity[field] = value
        if entity.get('kind') == 'item' and not entity.get('mechanics'):
            from engine.equipment import equipment_spec
            spec=equipment_spec(patch.get('mechanics'))
            if spec: entity['mechanics']=spec
        if entity.get('kind') == 'npc' and not entity.get('role'):
            if proposed_role or implied_role:
                entity['role'] = proposed_role or implied_role
        sync_life(entity)
        entity['evidence']=evidence
        name_revealed = text(patch.get('known_name'), 100)
        if entity.get('kind') == 'npc' and name_revealed and name_revealed in evidence:
            add_known_name(entity, name_revealed, result)
        access = patch.get('access')
        if entity.get('kind') == 'location' and access in ('open', 'closed', 'restricted'):
            entity['access'] = access
        elif entity.get('kind') == 'location' and ACCESS_CLOSED.search(text(patch.get('description'), 600)):
            entity['access'] = 'closed'
    infer_introduction(result, reply, state.get('scene'))
    for entity in result:
        if entity.get('kind') == 'location' and not entity.get('access'):
            if ACCESS_CLOSED.search(text(entity.get('description'), 600)) or key(entity.get('status')) in ('closed', 'закрыт', 'закрыто'):
                entity['access'] = 'closed'
            elif key(entity.get('status')) == 'open':
                entity['access'] = 'open'
    for entity in result:
        sync_life(entity)
        if (entity.get('kind') == 'creature' and not entity.get('threat')
                and re.search(r'\bучебн\w* (?:существ\w*|голем\w*|конструкт\w*|манекен\w*|мишен\w*)',
                              text(entity.get('description'), 600), re.I)):
            combat_ready(entity, 'minor')
    return result


PERSON_NAME = r"[А-ЯЁ][а-яё-]{2,30}(?: [А-ЯЁ][а-яё-]{2,30})?"
# Word -> canonical role. Inflections (кузнеца, кузнецу, кузнецами) are resolved by role_from_word(),
# synonyms collapse onto one canonical title so namesakes stay distinguishable by role alone.
NPC_ROLES = {
    # торговля, деньги, таверна
    'торговец': 'торговец', 'купец': 'торговец', 'торговка': 'торговец', 'лавочник': 'торговец',
    'лавочница': 'торговец', 'скупщик': 'торговец', 'перекупщик': 'торговец', 'барышник': 'торговец',
    'коробейник': 'торговец', 'негоциант': 'торговец', 'поставщик': 'торговец',
    'ростовщик': 'ростовщик', 'банкир': 'ростовщик', 'меняла': 'ростовщик',
    'трактирщик': 'трактирщик', 'трактирщица': 'трактирщик', 'шинкарь': 'трактирщик',
    'кабатчик': 'трактирщик', 'бармен': 'трактирщик', 'содержатель': 'трактирщик',
    'повар': 'повар', 'повариха': 'повар', 'кашевар': 'повар',
    'пекарь': 'пекарь', 'булочник': 'пекарь', 'хлебопек': 'пекарь',
    'мясник': 'мясник', 'рыбак': 'рыбак', 'рыболов': 'рыбак',
    'пивовар': 'пивовар', 'винодел': 'винодел', 'пасечник': 'пасечник',
    # ремесло и производство
    'кузнец': 'кузнец', 'кузнечиха': 'кузнец', 'литейщик': 'кузнец',
    'оружейник': 'оружейник', 'бронник': 'оружейник',
    'ювелир': 'ювелир', 'златокузнец': 'ювелир', 'гончар': 'гончар',
    'плотник': 'плотник', 'столяр': 'плотник', 'каменщик': 'каменщик', 'строитель': 'строитель',
    'шахтер': 'шахтер', 'рудокоп': 'шахтер', 'горняк': 'шахтер',
    'кожевник': 'кожевник', 'скорняк': 'кожевник', 'сапожник': 'сапожник', 'башмачник': 'сапожник',
    'портной': 'портной', 'швея': 'портной', 'портниха': 'портной', 'ткач': 'ткач', 'ткачиха': 'ткач',
    'стеклодув': 'стеклодув', 'часовщик': 'часовщик', 'красильщик': 'красильщик',
    'механик': 'механик', 'инженер': 'инженер', 'изобретатель': 'изобретатель', 'картограф': 'картограф',
    # знания, медицина, магия
    'алхимик': 'алхимик', 'зельевар': 'алхимик', 'травник': 'травник', 'аптекарь': 'аптекарь',
    'лекарь': 'лекарь', 'целитель': 'лекарь', 'знахарь': 'лекарь', 'врачеватель': 'лекарь', 'медик': 'лекарь',
    'писарь': 'писарь', 'переписчик': 'писарь', 'летописец': 'писарь',
    'книжник': 'книжник', 'библиотекарь': 'книжник', 'архивист': 'архивист', 'архивистка': 'архивист',
    'ученый': 'ученый', 'звездочет': 'звездочет', 'астроном': 'звездочет',
    'учитель': 'учитель', 'наставник': 'учитель', 'ученик': 'ученик', 'подмастерье': 'ученик',
    'студент': 'ученик', 'мастер': 'мастер', 'скульптор': 'скульптор',
    'художник': 'художник', 'живописец': 'художник',
    'маг': 'маг', 'чародей': 'маг', 'чародейка': 'маг', 'волшебник': 'маг', 'волшебница': 'маг',
    'колдун': 'маг', 'колдунья': 'маг', 'ведьма': 'маг', 'ведьмак': 'маг',
    'некромант': 'некромант', 'чернокнижник': 'некромант', 'демонолог': 'некромант',
    'друид': 'друид', 'шаман': 'шаман',
    'жрец': 'жрец', 'жрица': 'жрец', 'священник': 'жрец', 'священница': 'жрец',
    'монах': 'монах', 'монахиня': 'монах', 'послушник': 'монах',
    'пророк': 'пророк', 'оракул': 'пророк', 'гадалка': 'гадалка', 'предсказатель': 'гадалка',
    # земля, дороги, промыслы
    'земледелец': 'земледелец', 'крестьянин': 'земледелец', 'фермер': 'земледелец', 'пахарь': 'земледелец',
    'мельник': 'мельник', 'пастух': 'пастух', 'свинопас': 'пастух',
    'охотник': 'охотник', 'зверолов': 'охотник', 'егерь': 'охотник',
    'лесник': 'лесник', 'лесничий': 'лесник', 'следопыт': 'следопыт', 'садовник': 'садовник',
    'прачка': 'прачка', 'трубочист': 'трубочист', 'мусорщик': 'мусорщик',
    'конюх': 'конюх', 'конюший': 'конюх', 'возница': 'возница', 'кучер': 'возница', 'извозчик': 'возница',
    'моряк': 'моряк', 'матрос': 'моряк', 'боцман': 'моряк', 'шкипер': 'моряк',
    'лодочник': 'лодочник', 'перевозчик': 'лодочник', 'паромщик': 'лодочник',
    'проводник': 'проводник', 'спутник': 'спутник',
    # служба и быт
    'слуга': 'слуга', 'служанка': 'слуга', 'горничная': 'слуга', 'лакей': 'слуга',
    'дворецкий': 'слуга', 'прислужник': 'слуга',
    # военное дело и порядок
    'воин': 'воин', 'солдат': 'воин', 'боец': 'воин', 'ратник': 'воин', 'легионер': 'воин',
    'гвардеец': 'воин', 'ветеран': 'воин',
    'рыцарь': 'рыцарь', 'паладин': 'рыцарь', 'наемник': 'наемник',
    'страж': 'страж', 'стражник': 'страж', 'охранник': 'страж', 'дозорный': 'страж', 'вахтенный': 'страж',
    'сторож': 'сторож', 'телохранитель': 'телохранитель', 'вышибала': 'вышибала',
    'капитан': 'капитан', 'сотник': 'капитан', 'командир': 'капитан', 'офицер': 'капитан',
    'сержант': 'капитан', 'лейтенант': 'капитан', 'генерал': 'генерал',
    'лучник': 'лучник', 'арбалетчик': 'лучник', 'стрелок': 'лучник',
    'копейщик': 'копейщик', 'пикинер': 'копейщик', 'мечник': 'мечник',
    'гладиатор': 'гладиатор', 'дуэлянт': 'дуэлянт', 'наездник': 'наездник', 'всадник': 'наездник',
    'палач': 'палач', 'экзекутор': 'палач', 'тюремщик': 'тюремщик', 'надзиратель': 'тюремщик',
    # власть и управление
    'король': 'король', 'королева': 'король', 'царь': 'король', 'царица': 'король',
    'монарх': 'король', 'правитель': 'король',
    'князь': 'князь', 'княгиня': 'князь', 'герцог': 'герцог', 'герцогиня': 'герцог',
    'граф': 'граф', 'графиня': 'граф', 'барон': 'барон', 'баронесса': 'барон', 'лорд': 'лорд', 'леди': 'леди',
    'вождь': 'вождь', 'старейшина': 'вождь', 'староста': 'вождь', 'атаман': 'вождь', 'главарь': 'вождь',
    'судья': 'судья', 'магистрат': 'судья', 'чиновник': 'чиновник',
    'сборщик': 'сборщик', 'мытарь': 'сборщик', 'глашатай': 'глашатай', 'герольд': 'глашатай',
    'гонец': 'гонец', 'курьер': 'гонец', 'посыльный': 'гонец',
    'советник': 'советник', 'министр': 'советник', 'дипломат': 'дипломат', 'посол': 'дипломат',
    'наниматель': 'наниматель', 'заказчик': 'наниматель', 'работодатель': 'наниматель',
    'смотритель': 'смотритель', 'смотрительница': 'смотрительница',
    # криминал
    'вор': 'вор', 'воровка': 'вор', 'карманник': 'вор', 'взломщик': 'вор',
    'разбойник': 'разбойник', 'бандит': 'разбойник', 'грабитель': 'разбойник', 'мародер': 'разбойник',
    'пират': 'пират', 'корсар': 'пират', 'убийца': 'убийца', 'ассасин': 'убийца',
    'шпион': 'шпион', 'разведчик': 'шпион', 'соглядатай': 'шпион',
    'контрабандист': 'контрабандист', 'браконьер': 'браконьер',
    'мошенник': 'мошенник', 'шарлатан': 'мошенник', 'аферист': 'мошенник',
    # сцена, искусство, изгои
    'бард': 'бард', 'менестрель': 'бард', 'певец': 'бард', 'музыкант': 'бард',
    'скоморох': 'бард', 'трубадур': 'бард', 'актер': 'актер', 'артист': 'актер',
    'танцор': 'танцор', 'танцовщица': 'танцор', 'шут': 'шут',
    'нищий': 'нищий', 'попрошайка': 'нищий', 'бродяга': 'бродяга',
    'путник': 'путник', 'странник': 'путник', 'паломник': 'путник',
    'раб': 'раб', 'рабыня': 'раб', 'невольник': 'раб', 'пленник': 'пленник', 'узник': 'пленник',
    # прочее
    'дворф': 'дворф',
}
ROLE_WORD = r"(?i:" + '|'.join(NPC_ROLES) + r")"
ROLE_NAME = re.compile(rf"\b({ROLE_WORD})(?:-{ROLE_WORD})?\s+(?:(?i:по имени)\s+)?({PERSON_NAME})\b")
PERSON_ACTION = re.compile(
    rf"\b({PERSON_NAME})\s+(?i:удерживает поводья|держит поводья|правит повозкой)\b"
)
ROLE_NAME_REVERSED = re.compile(
    rf"\b({PERSON_NAME})\s*(?:,\s*|[—–]\s*)(?:(?i:портовый)\s+)?"
    rf"(?:(?i:тот самый|та самая)\s+)?(?:(?i:дворф)-)?({ROLE_WORD})\b"
)
NPC_OTHER_ROLE = re.compile(
    rf'\b(?i:другим) ({PERSON_NAME})\s*[—–]\s*(?i:оружейником)\b'
)
NPC_NAME_TITLE = re.compile(rf'\b({PERSON_NAME})-({ROLE_WORD})\b')
NPC_INTRODUCED_ROLE = re.compile(
    rf'\b(?i:представляется)\s+([А-ЯЁ][а-яё-]{{2,30}})\s*[—–-]\s*(?i:это)\s+({ROLE_WORD})\b'
)
NPC_DELIVERY = re.compile(
    rf'(?:^|(?<=[.!?])\s+)((?:На|В|У) [а-яё-]+(?: [а-яё-]+){{0,5}}) '
    rf'({PERSON_NAME}) (?i:(?:оказывается на месте и )?принимает (?:письмо|посылку|доставку))\b'
)
GOBLIN_ENCOUNTER = re.compile(r'\b(?:трое|три|3)\s+(?:[а-яё-]+\s+){0,2}гоблин(?:а|ов)\b', re.I)
GOBLIN_REINFORCEMENTS = re.compile(
    r'(?<!не )\b(?:выходит|показывается|появляется) второй гоблин\b'
    r'[^.!?]{0,120}?(?<!не )\b(?:выходит|показывается|появляется) третий\b'
    r'[^.!?]{0,80}[.!?]\s+(?:теперь\s+)?их\s+(?:трое|три|3)\b', re.I,
)
GOBLIN_POSITIONS = {
    'повозка': r'целит(?:ся|ься)|у повозк|ближайш|засадник',
    'ветви': r'перекрыва\w* дорогу|ветв|попер[её]к',
    'лес': r'пятится|к лесу|у леса|\b(?:(?:у|с|от) (?:самого )?края|на (?:самом )?краю) леса\b|лесно[йго]+|отступа',
}
# Position aliases connect initial narration to later model patches.
GOBLIN_NAMES = {'повозка': 'Гоблин у повозки', 'ветви': 'Гоблин за поваленными ветвями',
                'лес': 'Гоблин у леса'}


def move_scene_companions(entities, previous_scene, scene, reply):
    """Persist accompaniment only when the narration confirms arrival in the new scene."""
    old = previous_scene.get('location') if isinstance(previous_scene, dict) else None
    new = scene.get('location') if isinstance(scene, dict) else None
    if not old or not new or key(new) == key(old):
        return
    clean = re.sub(r'[*_`]', '', reply).replace('ё', 'е')
    clauses = re.split(r'[.!?\n]+', clean)
    arrived = any(re.search(r'\b(?:прибываете|добираетесь|возвращаетесь|заходите|входите|'
                            r'выбираетесь|оказываетесь|пришли|добрались|вернулись)\b|^\s*внутри\b', clause, re.I)
                  and not re.search(r'\b(?:если|возможно|не)\b', clause, re.I) for clause in clauses)
    if not arrived:
        return
    participants = previous_scene.get('participants')
    participants = {key(name) for name in participants} if isinstance(participants, list) else set()
    people = {}
    for npc in entities:
        if npc.get('kind') == 'npc':
            people.setdefault(key(npc['name']), []).append(npc)
    for identity, namesakes in people.items():
        local = [entry for entry in namesakes if key(entry.get('location')) == key(old)]
        source = local or (namesakes if identity in participants else [])
        if len(source) != 1 or not is_present(source[0]):
            continue
        npc, = source
        name = name_forms(npc['name'])
        if not name:
            continue
        journey = (rf'\bвы с\s+{name}\s+(?:возвращаетесь|прибываете|добираетесь|заходите|входите|'
                   rf'направляетесь|выходите|пришли|добрались|вернулись)\b|'
                   rf'{name}\s+(?:держится рядом|ид[её]т рядом|сопровождает тебя)\b')
        evidence = next((clause.strip() for clause in clauses if re.search(journey, clause, re.I)
                         and not re.search(r'\b(?:если|возможно|останется|остается)\b', clause, re.I)), None)
        if evidence:
            npc['location'] = new
            npc['arrival_evidence'] = evidence[:180]


def encounter_position(value):
    if not re.search(r'\bгоблин', value, re.I):
        return None
    positions = [position for position, pattern in GOBLIN_POSITIONS.items()
                 if re.search(pattern, value, re.I)]
    return positions[0] if len(positions) == 1 else None


def entry_roles(entry):
    if title := npc_title_and_name(entry.get('name'))[0]:
        return {title}
    for field in ('role', 'description', 'traits'):
        primary = re.split(r'[.;!?,\n]|\bотличается\s+от\b', str(entry.get(field) or ''), maxsplit=1)[0]
        roles = {NPC_ROLES[role.casefold()] for role in re.findall(rf'\b{ROLE_WORD}\b', primary)}
        if roles:
            return roles
    return set()


CASE_TAILS = ('а', 'я', 'у', 'ю', 'ом', 'ем', 'е', 'ы', 'и', 'ой', 'ей', 'ам', 'ям', 'ами', 'ями', 'ах', 'ях')


ROLE_TAILS = CASE_TAILS + ('ого', 'его', 'ому', 'ему', 'ым', 'им', 'ых', 'их', 'ов', 'ев', 'ею', 'ью', 'ья', 'ье')


ADJECTIVE_TAILS = re.compile(
    r'(?<=\w{4})(?:ый|ий|ого|его|ому|ему|ым|им|ом|ем)$'
)


def name_stem(value):
    """Drop a trailing case ending so Марта and Марту compare equal."""
    normalized = key(value)
    for tail in sorted(CASE_TAILS, key=len, reverse=True):
        if normalized.endswith(tail) and len(normalized) - len(tail) >= 3:
            return normalized[:-len(tail)]
    return normalized


def _word_variant(first, second):
    """Word-level rules: case stems inside multi-word names, adjectives and -ок/-ка pairs."""
    if first == second:
        return True
    first_stem, second_stem = name_stem(first), name_stem(second)
    if (first_stem != first or second_stem != second) and first_stem == second_stem and len(first_stem) >= 3:
        return True
    if ADJECTIVE_TAILS.sub('', first) == ADJECTIVE_TAILS.sub('', second):
        return True
    if min(len(first), len(second)) >= 5:
        if first.endswith('ок') and first[:-2] + 'ка' == second:
            return True
        if second.endswith('ок') and second[:-2] + 'ка' == first:
            return True
    return False


def names_match(first, second):
    """Compare names tolerantly: an inflected or truncated form still names the same person."""
    first, second = key(first), key(second)
    if not first or not second:
        return False
    if first == second:
        return True
    short, long = sorted((first, second), key=len)
    if len(short) >= 4 and long.startswith(short) and long[len(short):] in CASE_TAILS:
        return True
    # Both forms differ only by their ending (Марта / Марту), so compare the stems.
    first_stem, second_stem = name_stem(first), name_stem(second)
    inflected = first_stem != first or second_stem != second
    if inflected and first_stem == second_stem and len(first_stem) >= 3:
        return True
    # Word by word, for multi-word names and forms the stem comparison misses.
    left, right = first.split(), second.split()
    return bool(left and right and len(left) == len(right)
                and all(_word_variant(a, b) for a, b in zip(left, right)))


def role_from_word(word):
    """Map a role word in any grammatical form (торговец, торговца, кузнецами) to its canonical role."""
    word = key(word)
    if not word:
        return None
    if word in NPC_ROLES:
        return NPC_ROLES[word]
    if not any(word.endswith(tail) for tail in ROLE_TAILS):
        return None
    best = None
    for candidate in NPC_ROLES:
        if len(candidate) < 3 or abs(len(word) - len(candidate)) > 4:
            continue
        # Rank 0: the candidate is the stem and only a case ending was appended (барда -> бард).
        if word.startswith(candidate) and word[len(candidate):] in ROLE_TAILS:
            rank = 0
        else:
            # Rank 1: one drifting letter for a fleeting vowel (кузнец -> купцу, писарь -> писца).
            limit = min(len(word), len(candidate))
            common = 0
            while common < limit and word[common] == candidate[common]:
                common += 1
            if common < 3 or limit - common > 2 or abs(len(word) - len(candidate)) > 1:
                continue
            rank = 1
        score = (rank, abs(len(word) - len(candidate)), -len(candidate))
        if best is None or score < best[0]:
            best = (score, candidate)
    return NPC_ROLES[best[1]] if best else None


def npc_title_and_name(value):
    name = re.sub(r'^(?:этот|эта) ', '', key(value))
    if ' ' in name:
        head, _, rest = name.partition(' ')
        role = role_from_word(head)
        if role and rest.strip():
            return role, rest.strip()
    suffix = re.fullmatch(rf'(.+?)(?: \(({ROLE_WORD})\)|(?:-|,\s*)({ROLE_WORD}))', name)
    if suffix:
        return NPC_ROLES[suffix[2] or suffix[3]], suffix[1]
    return None, name


def role_near_name(name, evidence):
    """Роль, которая в цитате стоит вплотную к имени: «стражник Орен», «Кузнецу Орену», «Орен-стражник», «Орен, стражник».

    Нужна только там, где модель прислала тёзку без поля role. Слова разбираем по отдельности,
    а не регуляркой по словарю: «кузнецу Орену» и «стражника Орена» в словаре не лежат.
    Роль считается только впритык слева, либо справа через дефис, запятую или
    скобку: иначе «Орен торговцев не любит» рождало бы лишнего тёзку.
    """
    if not name or not evidence:
        return None
    stem = name_stem(name)
    if len(stem) < 3:
        return None
    tails = set(CASE_TAILS) | {'ого', 'его', 'ому', 'ему', 'ым', 'им',
                               'ых', 'их', 'ов', 'ев', 'ею'}

    def is_name(token):
        return token == stem or (token.startswith(stem) and token[len(stem):] in tails)

    clean = evidence.casefold().replace('ё', 'е')
    tokens = re.findall(r'[-а-я]+', clean)
    for index, token in enumerate(tokens):
        if is_name(token) and index and (role := role_from_word(tokens[index - 1])):
            return role
    # Справа роль берём, только если она присоединена знаком:
    # «Орен-стражник», «Орен, стражник заставы». Просто «Орен стражник» без знака
    # не считаем: «Орен торговцев не любит» иначе рождало бы лишнего тёзку.
    form = re.escape(stem) + r'(?:(?:' + '|'.join(sorted(tails, key=len, reverse=True)) + r'))?'
    attached = re.search(form + r'\s*[-—,(]\s*([-а-я]+)', clean)
    return role_from_word(attached[1]) if attached else None


def local_npcs_by_title(entities, name, location):
    role, bare = npc_title_and_name(name)
    if not role or not location:
        return []
    matches = []
    for entry in entities:
        saved_location = key(entry.get('location'))
        if entry.get('kind') != 'npc' or not (
                saved_location == location or generic_sighting_place(saved_location, location)):
            continue
        aliases = [npc_title_and_name(alias) for alias in entity_names(entry)]
        if any(names_match(alias_name, bare) and (alias_role == role or role in entry_roles(entry))
               for alias_role, alias_name in aliases):
            matches.append(entry)
    exact = [entry for entry in matches if key(entry.get('location')) == location]
    return exact or matches


# Match explicit places in a sighting clause. Keep broader scene labels when they agree.
SIGHTING_PLACES = {
    'ворота': (r'(?:у|возле|около) (?:ворот|караульного поста)\b', 'Ворота'),
    'мастерская': (r'в мастерской\b|(?:у|за) (?:верстаком|наковальней)\b', 'Мастерская'),
}


def generic_sighting_place(saved_location, location):
    return saved_location in SIGHTING_PLACES and location.startswith(saved_location + ' ')


def sighting_location(clause, scene_location, known_locations=()):
    for stem, (pattern, label) in SIGHTING_PLACES.items():
        matched = re.search(r'\b' + pattern, clause, re.I)
        if not matched:
            continue
        prefix = re.sub(r'^\s*(?:нет\s*[—–-]|[—–-])\s*$', '', clause[:matched.start()], flags=re.I).strip()
        if prefix and not re.search(
                r'\b(?:стоит|дежурит|служит|оста[её]тся|работает|встреча\w*|видишь|занят\w*)\b'
                r'[^,;]{0,36}$', prefix, re.I):
            continue
        if re.search(r'\b(?:если|возможно|говорит|сказал|якобы|не)\b', prefix, re.I):
            continue
        remainder = clause[matched.end():]
        suffix = re.match(r'(?: [А-ЯЁ][а-яё-]+){1,3}\b', remainder)
        if suffix and not (NPC_NAME_TITLE.match(remainder.lstrip()) or ROLE_NAME_REVERSED.match(remainder.lstrip())
                           or ROLE_NAME.match(remainder.lstrip())):
            return label + suffix[0]
        if key(scene_location).startswith(stem):
            return scene_location
        known = {key(value): value for value in known_locations if key(value).startswith(stem)}
        concrete = {name: value for name, value in known.items() if name != stem}
        if len(concrete) == 1:
            return next(iter(concrete.values()))
        if len(known) == 1:
            return next(iter(known.values()))
        # A named compound such as «Мастерская Кедровой Гавани» gives the shared site.
        site = re.fullmatch(r'(?:Мастерская|Ворота)((?: [А-ЯЁ][а-яё-]+){1,3})', scene_location or '')
        if site:
            return label + site[1]
        if not scene_location or (stem == 'ворота' and re.search(
                r'\b(?:служит|дежурит|стоит|встреча\w*)\b', clause, re.I)):
            return label
    return None


def restore_scene_people(entities, scene, reply, previous_scene=None, hero_name=None):
    """Recover named people and clearly enumerated opponents omitted from a delta."""
    location = (scene.get('location') or '') if isinstance(scene, dict) else ''
    if isinstance(previous_scene, dict) and previous_scene.get('location') and re.search(
            r'\b(?:оба|обе|они)\b[^.]{0,50}\bоста[лются]+\w*\s+позади', reply, re.I):
        location = previous_scene['location']
    clean = re.sub(r'[*_`]', '', reply)
    found = []
    known_locations = [entry.get('location') for entry in entities if entry.get('kind') == 'npc']
    for clause in re.split(r'[.!?;\n]+', clean):
        place = sighting_location(clause, location, known_locations)
        for pattern, role_index, name_index in (
                (ROLE_NAME, 1, 2), (ROLE_NAME_REVERSED, 2, 1), (NPC_NAME_TITLE, 2, 1)):
            found.extend((m[role_index], m[name_index], place, clause) for m in pattern.finditer(clause)
                         if not re.search(r'\bне\s*$', clause[:m.start()], re.I))
        for match in NPC_INTRODUCED_ROLE.finditer(clause):
            # «Представляется Мироном — это страж ...» uses the instrumental.
            if not re.search(r'\b(?:не|если|возможно)\b', clause[:match.start()], re.I):
                base = re.sub(r'(?<=\w{3})ом$', '', match[1], flags=re.I)
                found.append((match[2], base, place, clause))
        for match in NPC_OTHER_ROLE.finditer(clause):
            names = {name for _, name, _, _ in found if re.fullmatch(name_forms(name) or '(?!)', key(match[1]))}
            if len(names) == 1:
                found.append(('оружейник', names.pop(), place, clause))
    found.extend(('возница', m[1], None, m[0]) for m in PERSON_ACTION.finditer(clean)
                 if len(m[1].split()) == 2 and not any(
                     entry.get('kind') == 'npc'
                     and any(key(alias) == key(m[1]) for alias in entity_names(entry))
                     for entry in entities))
    for role, name, place, clause in found:
        name = re.sub(r'^(?:этот|эта)\s+', '', name, flags=re.I)
        if key(name) == key(hero_name):
            continue
        role = NPC_ROLES[role.casefold()]
        _, bare = npc_title_and_name(name)
        if bare != key(name):
            name = name[:len(bare)]
        destination = place or location
        named = [entry for entry in entities if entry.get('kind') == 'npc'
                 and any(npc_title_and_name(alias)[1] == key(name) for alias in entity_names(entry))]
        local = [entry for entry in named
                 if not destination or key(entry.get('location')) in ('', key(destination))
                 or generic_sighting_place(key(entry.get('location')), key(destination))]
        if remote_name_claim(entities, name, key(destination), reply):
            continue
        same_role = [entry for entry in named if role in entry_roles(entry)
                     or any(npc_title_and_name(alias)[0] == role for alias in entity_names(entry))]
        matching = [entry for entry in same_role if entry in local]
        if matching:
            if len(matching) == 1 and (not matching[0].get('location') or generic_sighting_place(
                    key(matching[0].get('location')), key(destination))):
                matching[0]['location'] = destination
            continue
        # A turn may end at a different place than the conversation it describes.
        # A name and role alone do not establish a new encounter or relocation.
        if not place and len(same_role) == 1 and not re.search(
                r'\b(?:другой|другая|второй|вторая|т[её]зка)\b', clause, re.I):
            continue
        # Repair a previous fallback assignment when a direct encounter identifies a unique role.
        direct = re.search(r'\b(?:встреча\w*|видишь|стоит|дежурит|на посту)\b', clause, re.I)
        if place and direct and len(same_role) == 1:
            entry = same_role[0]
            old_location = key(entry.get('location'))
            colocated_namesake = any(other not in same_role and key(other.get('location')) == old_location
                                      for other in named)
            saved_place = sighting_location(entry.get('evidence') or '', entry.get('location'))
            if colocated_namesake and not entry.get('arrival_evidence') and not saved_place:
                entry.update(location=place, evidence=clause.strip())
                continue
        if len(local) == 1 and (len(name.split()) > 1 or not entry_roles(local[0])):
            if destination and not local[0].get('location'):
                local[0]['location'] = destination
            if role != 'дворф' or not local[0].get('role'):
                local[0]['role'] = role
            continue
        entry = {'id': uuid4().hex, 'kind': 'npc', 'name': name, 'location': destination,
                 'description': role.capitalize() + '.', 'role': role, 'life_state': 'alive'}
        if place:
            entry['evidence'] = clause.strip()
        entities.append(entry)

    for meeting in NPC_DELIVERY.finditer(clean):
        destination, name = meeting.groups()
        if key(name) == key(hero_name) or any(
                entry.get('kind') == 'npc' and any(key(alias) == key(name) for alias in entity_names(entry))
                for entry in entities):
            continue
        entities.append({'id': uuid4().hex, 'kind': 'npc', 'name': name, 'location': destination,
                         'description': 'Принял доставку.', 'evidence': meeting[0].strip(),
                         'life_state': 'alive'})
    if not location:
        return entities

    encounter = GOBLIN_ENCOUNTER.search(clean)
    reinforcements = GOBLIN_REINFORCEMENTS.search(clean) if not encounter else None
    if encounter or reinforcements:
        if encounter:
            description = clean[encounter.start():encounter.end() + 300]
        else:
            description = clean[max(0, reinforcements.start() - 120):reinforcements.end() + 150]
        positions = [position for position, pattern in GOBLIN_POSITIONS.items()
                     if re.search(pattern, description, re.I)]
        if len(positions) == 3 and re.search(r'\b(?:второй|другой)\b', description, re.I) and re.search(
                r'\bтретий\b', description, re.I):
            for position in positions:
                local = [entry for entry in entities if entry.get('kind') in ('npc', 'creature')
                         and key(entry.get('location')) == key(location)
                         and encounter_position(entry['name']) == position]
                if len(local) == 1:
                    combat_ready(local[0], 'minor')
                elif not local:
                    entry = {'id': uuid4().hex, 'kind': 'creature', 'name': GOBLIN_NAMES[position],
                             'location': location, 'life_state': 'alive', 'encounter_position': position}
                    combat_ready(entry, 'minor')
                    entities.append(entry)

    # A named list of creatures is grounded when the narrator introduces the names
    # alongside their common species and explicitly counts the opponents.
    group = re.search(r'\b(?:три|трое|3)\s+(?:\w+\s+){0,2}(?:голем|гоблин|страж|скелет|волк|орк|дух|существа)\w*\b', clean, re.I)
    if group:
        names = re.findall(r'«(' + PERSON_NAME + r')»', clean[group.end():group.end() + 330])
        if len(set(map(key, names))) == 3:
            for name in dict.fromkeys(names):
                if not any(entry.get('kind') == 'creature' and key(entry.get('location')) == key(location)
                           and any(key(name) == key(alias) for alias in entity_names(entry)) for entry in entities):
                    entry = {'id': uuid4().hex, 'kind': 'creature', 'name': name, 'location': location,
                             'life_state': 'alive'}
                    combat_ready(entry, 'minor')
                    entities.append(entry)
    record_goblin_escape(entities, scene, clean)
    return entities


GOBLIN_ESCAPE = re.compile(
    r'\b(?:третий\s+)?гоблин(?:\s+у леса)?\s+(?:вздрагивает и\s+)?'
    r'(?:уш[её]л|уходит|убежал|скрылся|скрывается|сбежал)\s+'
    r'(?:в лес(?:у)?|в чащ[уе]|между (?:деревьями|стволами)|среди деревьев)\b', re.I
)


def record_goblin_escape(entities, scene, reply):
    """Persist a confirmed escape when only one local goblin can be identified."""
    clean = re.sub(r'[*_`]', '', reply)
    match = GOBLIN_ESCAPE.search(clean)
    if not match:
        return
    prefix = re.split(r'[.!?;:\n—]', clean[:match.start()])[-1]
    if re.search(r'\b(?:если|возможно|кажется|мог|якобы|не)', prefix, re.I):
        return
    location = key(scene.get('location'))
    local = [entity for entity in entities if entity.get('kind') in ('npc', 'creature')
             and key(entity.get('location')) == location and life_state(entity) == 'alive'
             and any(re.search(r'\bгоблин', name, re.I) for name in entity_names(entity))]
    if len(local) > 1 and re.search(r'третий|у леса', match[0], re.I):
        local = [entity for entity in local if entity.get('encounter_position') == 'лес'
                 or encounter_position(entity['name']) == 'лес']
    if len(local) == 1:
        local[0]['status'] = 'сбежал'
        old = text(local[0].get('description'), 540)
        if not old.endswith('Скрылся в лесу.'):
            local[0]['description'] = (old + ' Скрылся в лесу.').strip()


def world_context(state, query, limit=12, *, player_query=None):
    """Small relevant subset, independent of total saved world size."""
    scene = state.get('scene') or {}
    scene = scene if isinstance(scene,dict) else {}
    location = key(scene.get('location'))
    people = scene.get('participants') or []
    people = {key(p) for p in people} if isinstance(people,list) else set()
    def tokens(value):
        return re.findall(r'\w+', value.casefold().replace('ё', 'е'))

    def mentions(name, source):
        candidates = tokens(name)
        width = len(candidates)
        if not width:
            return False
        return any(all(a == b or (len(a) >= 4 and len(b) >= 4
                                  and a[:min(5, len(a) - 1, len(b) - 1)]
                                  == b[:min(5, len(a) - 1, len(b) - 1)])
                       for a, b in zip(candidates, source[i:i + width]))
                   for i in range(len(source) - width + 1))

    explicit = tokens(query if player_query is None else player_query)
    words = {word[:5] for word in tokens(query) if len(word) >= 3}
    related = []
    for collection in ('quests', 'agenda'):
        entries = state.get(collection)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or entry.get('status') in ('completed', 'failed', 'resolved'):
                continue
            fields = ('name', 'title', 'description', 'reward_condition', 'actor', 'subject')
            related.append(tokens(' '.join(text(entry.get(field), 600) for field in fields)))
    effects = state.get('active_effects')
    affected = {effect.get('target') for effect in (effects if isinstance(effects, list) else [])
                if isinstance(effect, dict) and isinstance(effect.get('target'), str)
                and not (type(effect.get('expires')) is int and type(state.get('world_minute')) is int
                         and effect['expires'] <= state['world_minute'])}

    def score(e):
        name = key(e['name'])
        local = bool(location and (key(e.get('location'))==location or name==location))
        overlap = words & {w[:5] for w in tokens(name + ' ' + text(e.get('description'), 600)) if len(w) >= 3}
        names = [key(alias) for alias in entity_names(e)]
        return (any(mentions(alias, explicit) for alias in names), bool(set(names) & people),
                any(mentions(alias, source) for alias in names for source in related),
                e['id'] in affected, local, bool(e.get('arrival_evidence')), len(overlap))
    ranked = sorted(reversed(records(state)),key=score,reverse=True)
    budget = 3500
    selected = []
    for e in ranked:
        if len(selected) >= limit:
            break
        # Погибшего показываем только тем, кто о нём спросил. Иначе он стоит в контексте
        # рядом с похожим живым NPC, описания совпадают, и рассказ сшивает их в одного:
        # так убитый Йорен вернулся именем случайного путника с фонарём.
        if (e.get('kind') in ('npc','creature') and life_state(e) in TERMINAL_LIFE
                and not any(mentions(alias, explicit) for alias in entity_names(e))):
            continue
        entry = {k: text(e.get(k), n) for k,n in {'id':80,'name':160,'kind':30,'description':260,
                 'location':180,'role':40,'traits':160,'status':120,'threat':30,'form':120,'environment':160,
                 'access':24,'arrival_evidence':180}.items() if isinstance(e.get(k),str)}
        if isinstance(e.get('aliases'), list):
            entry['aliases'] = entity_names(e)[1:5]
        entry.update({k:e[k] for k in ('hp','max_hp','mana','max_mana','attitude') if type(e.get(k)) is int})
        if e.get('kind') in ('npc','creature'): entry['life_state']=life_state(e)
        if isinstance(e.get('mechanics'),dict): entry['mechanics']=e['mechanics']
        size = len(json.dumps(entry,ensure_ascii=False))
        if size <= budget:
            selected.append(entry)
            budget -= size
    return selected


def npc_damage(state, result):
    """Resolve signed damage only against an explicitly bound existing creature/NPC."""
    check = (result or {}).get('check') or {}
    ranged = check.get('kind') == 'attack' and check.get('ammo') and result.get('success') is True
    if not (ranged or check.get('kind') == 'damage') or check.get('effect') or not check.get('world_target_id'):
        return {}
    total = result.get('ranged_damage' if ranged else 'total')
    if type(total) is not int: return {}
    target = next((e for e in records(state) if e['id']==check['world_target_id']),None)
    if not target or life_state(target)!='alive' or type(target.get('hp')) is not int or type(target.get('max_hp')) is not int: return {}
    return {'id':target['id'],'name':target['name'],'hp_before':target['hp'],
            'hp_after':max(0,target['hp']-max(0,total)),'max_hp':target['max_hp']}


def bind_damage_target(state, check, proposal):
    if not isinstance(check,dict) or check.get('kind')!='damage' or check.get('effect') or not isinstance(proposal,dict): return
    entity_id = proposal.get('world_target_id')
    target = next((e for e in records(state) if e['id']==entity_id),None)
    if not entity_id and proposal.get('world_target') is True:
        matches = [e for e in records(state) if key(e['name'])==key(check.get('target'))
                   and e.get('kind') in {'npc','creature'} and type(e.get('hp')) is int]
        target = matches[0] if len(matches)==1 else None
    if (target and target.get('kind') in {'npc','creature'} and type(target.get('hp')) is int
            and key(check.get('target'))==key(target['name'])):
        check['world_target_id']=target['id']


def apply_npc_damage(entities, outcome, *, lethal=False):
    """Обнуление хитов: единственное место, где существо переходит в ноль.

    Смерть необратима. Раньше здесь безусловно писалось «побеждён», и это затирало
    «погиб», объявленный на этом же ходу: мастер убивал противника, движок возвращал
    его в «побеждён», и на следующем ходу рассказ достраивал живого из покойника.
    """
    for e in entities:
        if outcome and e['id']==outcome['id']:
            hp_after = outcome.get('hp_after')
            if type(hp_after) is not int or hp_after < 0:
                hp_after = 0
            if type(e.get('max_hp')) is int:
                hp_after = min(hp_after, e['max_hp'])
            # Смерть необратима: терминальному существу хиты не возвращаются,
            # сколько бы ни говорил outcome. Найдено фаззингом: труп с destroyed получал 36 хитов.
            if entity_terminal(e):
                hp_after = 0
            e['hp']=hp_after
            if e['hp']==0:
                write_zero_state(e, lethal=lethal or entity_terminal(e))
    return entities


NPC_CONTINUITY_PROMPT = (
    "\nПеред сценой сверь уже знакомых NPC, их последнее подтверждённое место "
    "и засвидетельствованные встречи в facts. Если персонаж был оставлен на месте, "
    "не переноси его вслед за игроком без нового события. При совместном прибытии "
    "обнови место существующей записи по ID. Совпадение имени или заявление о родстве — "
    "показание, пока личность явно не подтверждена. Не превращай забытое прошлое или "
    "противоречие в двойника, подмену либо новый квест о личности без ранее заложенной причины. "
    "Показания о прошлом не отменяют уже сыгранную встречу или завершённый квест.\n"
)


WORLD_PROMPT = '''
ДИНАМИЧЕСКИЙ МИР. Не ограничивай фантазию каталогом. Вноси в энциклопедию каждого названного NPC, которого герой действительно встретил, включая нанимателя и получателя доставки в промежуточной сцене. Если герой за ход посетил несколько мест, укажи место каждой встречи и процитируй фразу с ним. Для NPC с одинаковым именем сохраняй их роль и не заменяй место встречи итоговой локацией героя. Для новых значимых существ, NPC, предметов, локаций, фракций и способностей верни world_entities: [{kind,name,description,location,traits,status,evidence}]. kind: npc, creature, item, location, faction, ability или other. Для боевого существа можешь при создании или при вступлении ранее мирного NPC в бой указать threat: minor, normal, dangerous, elite, legendary (относительная сила в мире, не подстраивай под героя). Мирный NPC без threat (торговец, кузнец, крестьянин) считается civilian — не боец: 8 HP, Защита 10, 5 опыта за победу; враждебный NPC без threat считается normal; существо без threat — normal, а мелкие звери и гоблины (крыса, мышь, гоблин, паук, змея и подобные) — minor: 8 HP, Защита 10, 25 опыта. HP вычисляет сервер в пределах диапазона силы, не возвращай hp/max_hp. Для разных одноимённых объектов передавай new_entity:true только при первом появлении, для обновления обязательно ID; одноимённые NPC могут иметь одинаковое имя, поэтому для тёзки всегда указывай role — без неё записи не различить. Для предмета с экипировкой передай mechanics:{slot:weapon,dice,element,stat} или {slot:armor,defense,dex_cap}. Для обновления существующей записи используй точный id из world_entities контекста, не меняй имя и вид напрямую. Если NPC назвал своё имя, обнови прежний id и укажи known_name, подтверждённое фразой evidence; не создавай дубль. Для локации указывай access: open, closed или restricted по фактическому доступу, отдельно от факта обнаружения. evidence — дословная фраза нового видимого повествования, не фантазия игрока и не пересказ. Не сохраняй неподтверждённые догадки как события. Не воскрешай побеждённых существ без особого сюжетного разрешения. Для новой проверки урона по зарегистрированному существу добавь в pending_check точный world_target_id и target (имя этого существа). Если существо впервые создаётся этим же ходом, вместо ID передай world_target: true и точное имя target. npc_rule_effect — уже вычисленный итог броска по существу, не пересчитывай его. Не объявляй окончательное убийство до разрешения броска. Новые необычные свойства допустимы как сюжетные факты, но не создают автоматическую игровую механику сами по себе.
'''
