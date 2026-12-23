"""Campaign-local recipes evaluated by the existing rule engines."""
from copy import deepcopy

from engine.turn_protocol import evidence_ok
import re
from uuid import uuid4

from engine.arsenal import BASES, ENCHANTMENTS, RARITIES, base_kind, make_variant
from engine.combat import bounded_int, safe_ability
from engine.equipment import equipment_spec, item_spec
from engine.world import key, names_match, text

TYPES = {'item': 'Предмет', 'race': 'Раса', 'class': 'Класс',
         'spell': 'Заклинание', 'ability': 'Способность'}
STATS = ('str', 'dex', 'con', 'int', 'wis', 'cha')
RECIPE_LIMIT = 180
LEARNED_SPELL = re.compile(
    r'\b(?:изучил[аи]?|освоил[аи]?|изучает|осваивает)\s+[*_`]*[«"]([^»"\n]{3,100})[»"][*_`]*', re.I
)
NUMBER_WORDS = {'одна': 1, 'одну': 1, 'один': 1, 'две': 2, 'два': 2, 'три': 3,
                'четыре': 4, 'пять': 5, 'шесть': 6, 'семь': 7, 'восемь': 8}
NUMBER_TEXT = r'(?:[0-9]{1,2}|' + '|'.join(NUMBER_WORDS) + ')'
QUOTED_NAME = re.compile(r'[«“"]([^«“»”"\n]{3,100})[»”"]')
PROJECT_CONFIRMED = re.compile(
    r'\b(?:утверждаю|утвержд[её]н\w*|записан\w*|'
    r'заносит\b[^.!?;\n]{0,135}\bпроект\w*|вписывает\s+название\s+и\s+характеристики)\b', re.I,
)
PROJECT_UNCONFIRMED = re.compile(
    r'\b(?:если|возможно|вчера|ранее)\b|\bне\s+(?:утвержда\w*|утвержд[её]н\w*|записа\w*|заносит|вписывает)\b', re.I,
)
ELEMENT_NAMES = {'огн': 'fire', 'холод': 'cold', 'молни': 'lightning', 'гром': 'thunder', 'ядом': 'poison',
                 'магией': 'arcane', 'светом': 'radiant', 'тьмой': 'shadow', 'физическ': 'physical'}


def recipe_matches(state, reference):
    value = key(reference)
    entries = recipes(state)
    exact = [row for row in entries if row['id'] == reference or key(row['name']) == value]
    return exact or [row for row in entries if names_match(row['name'], reference)]


def recipes(state):
    raw = state.get('constructor')
    return [row for row in raw if isinstance(row, dict) and isinstance(row.get('id'), str)
            and isinstance(row.get('kind'), str) and row['kind'] in TYPES and text(row.get('name'), 100)] if isinstance(raw, list) else []


def attribute_bonuses(raw):
    if not isinstance(raw, dict):
        return {}
    return {stat: score for stat in STATS
            if type(score := raw.get(stat)) is int and 1 <= score <= 2}


VARIANT_FIELDS = ('base', 'rarity', 'enchantment')
VARIANT_BASES = {**BASES['weapon'], **BASES['armor'], **BASES['shield']}
# Какие поля mechanics сверяет конструктор с базой: у оружия — кость и стихия, у доспеха — КБ, у щита — бонус.
VARIANT_FIELDS_BY_SLOT = {'weapon': ('dice', 'element', 'stat', 'ammo', 'enchant_dice', 'enchant_element'),
                          'armor': ('defense', 'dex_cap'), 'shield': ('bonus',)}


def _variant_base(base, name, slot=None):
    """Базовая вещь варианта: явное base или самое длинное имя базы в названии.

    Ищет по всем трём базам — оружие, доспехи, щиты; slot сужает поиск до одной.
    """
    rows = BASES[slot] if slot in BASES else VARIANT_BASES
    keyed = key(base)
    if keyed:
        if keyed in rows:
            return keyed
        matches = [row for row in rows if names_match(row, keyed)]
        if len(matches) == 1:
            return matches[0]
        raise ValueError(f'В базе снаряжения нет «{base}». Допустимо: {", ".join(sorted(rows))}.')
    words = f' {key(name)} '
    found = [row for row in rows if f' {row} ' in words]
    longest = max((len(row) for row in found), default=0)
    best = [row for row in found if len(row) == longest]
    if len(best) == 1:
        return best[0]
    raise ValueError('Укажите base — базовый предмет из базы (например, «топор» или «кожаная броня»), чтобы собрать вариант.')


def variant_mechanics(raw, name):
    """Собрать вариант снаряжения из базы (engine/arsenal.py): редкость, зачарование, бонус.

    Мастер присылает только base/rarity/enchantment — характеристики и цена
    берутся из баз оружия, доспехов и щитов через make_variant(). Если указан
    slot, база ищется только в этом виде. Возвращает (mechanics, base, rarity,
    enchantment) или None, если вариант не запрошен.
    """
    rarity = raw.get('rarity')
    enchantment = raw.get('enchantment')
    base = text(raw.get('base'), 60)
    if rarity is None and enchantment is None and not base:
        return None
    if rarity is not None and rarity not in RARITIES:
        raise ValueError(f'Неизвестная редкость «{rarity}». Допустимо: {", ".join(RARITIES)}.')
    if enchantment is not None and enchantment not in ENCHANTMENTS:
        raise ValueError(f'Неизвестное зачарование «{enchantment}». Допустимо: {", ".join(ENCHANTMENTS)}.')
    slot = raw.get('slot')
    if slot is not None and slot not in BASES:
        raise ValueError('Вид снаряжения варианта — weapon, armor или shield.')
    rarity = rarity or 'обычный'
    base = _variant_base(base, name, slot)
    try:
        variant = make_variant(base, rarity=rarity, enchantment=enchantment)
    except (KeyError, ValueError) as error:
        raise ValueError(str(error))
    for field in VARIANT_FIELDS_BY_SLOT[base_kind(base)]:
        given = raw.get(field)
        if given is not None and given != variant['mechanics'].get(field):
            raise ValueError(f'Характеристика {field} не совпадает с базой «{base}» '
                             f'({rarity}{", " + enchantment if enchantment else ""}): '
                             f'ожидается {variant["mechanics"].get(field)!r}.')
    return variant['mechanics'], base, rarity, enchantment

def validate_blueprint(proposal, level):
    name = text(proposal.get('name'), 100)
    kind = proposal.get('kind')
    if not name or not isinstance(kind, str) or kind not in TYPES:
        raise ValueError('У проекта нужны известный тип и название.')
    raw = proposal.get('mechanics')
    raw = raw if isinstance(raw, dict) else {}
    description = text(proposal.get('description'), 450)
    extra = {}
    if kind == 'item':
        variant = variant_mechanics(raw, name)
        if variant:
            mechanics, base, rarity, enchantment = variant
            extra = {'base': base, 'rarity': rarity, 'enchantment': enchantment}
        else:
            mechanics = equipment_spec(raw) if raw else None
            if raw and not mechanics:
                raise ValueError('Характеристики оружия или брони выходят за пределы конструктора.')
    elif kind in ('spell', 'ability'):
        mechanics = safe_ability({**raw, 'name': name}, power=level)
        if not mechanics:
            raise ValueError('Формула, число попаданий или стоимость способности выходят за допустимые пределы.')
        if kind == 'spell' and mechanics['element'] != 'physical' and mechanics['cost'] == 0:
            mechanics['cost'] = 1
    else:
        bonuses = attribute_bonuses(raw.get('bonuses'))
        if sum(bonuses.values()) > (3 if kind == 'race' else 2):
            raise ValueError('Сумма бонусов характеристик слишком велика.')
        mechanics = {'bonuses': bonuses, 'trait': text(raw.get('trait'), 180)}
        if kind == 'class':
            hp_die = raw.get('hp_die', 8)
            stat = raw.get('casting_stat', 'int')
            if hp_die not in (6, 8, 10, 12) or type(hp_die) is not int or stat not in ('int', 'wis', 'cha'):
                raise ValueError('Класс требует кость здоровья d6–d12 и характеристику int, wis или cha.')
            mechanics.update(hp_die=hp_die, casting_stat=stat)
    return {'kind': kind, 'name': name, 'description': description, 'mechanics': mechanics, **extra}


def _has_project_name(name, evidence):
    return (re.search(r'(?<!\w)' + re.escape(key(name)) + r'(?!\w)',
                         ' '.join(evidence.casefold().replace('ё', 'е').split()))
            or any(names_match(name, match[1]) for match in QUOTED_NAME.finditer(evidence)))


def _project_passages(reply):
    sentences = list(re.finditer(r'[^.!?;\n]+', reply))
    for index, sentence in enumerate(sentences):
        names = list(QUOTED_NAME.finditer(sentence[0]))
        if len(names) != 1:
            continue
        name = names[0][1]
        nearby = [sentence]
        for neighbor in sentences[max(0, index - 1):index] + sentences[index + 1:index + 2]:
            if not any(not names_match(name, quote[1]) for quote in QUOTED_NAME.finditer(neighbor[0])):
                nearby.append(neighbor)
        passage = reply[min(row.start() for row in nearby):max(row.end() for row in nearby)].strip()
        if (len(passage) <= 600 and not PROJECT_UNCONFIRMED.search(sentence[0]) and any(
                PROJECT_CONFIRMED.search(row[0]) and not PROJECT_UNCONFIRMED.search(row[0]) for row in nearby)):
            yield name, sentence[0].strip(), passage


def narrated_projects(reply, action):
    """Recover only explicitly recorded, named recipes with visible rules."""
    requested = [match[1] for match in QUOTED_NAME.finditer(action)]
    for name, evidence, passage in _project_passages(reply):
        aliases = [alias for alias in requested if names_match(name, alias)]
        name = aliases[0] if len(aliases) == 1 else name
        clean = re.sub(r'[*_`]', '', passage)
        if re.search(r'\b(?:умени\w*|способност\w*|при[её]м\w*|заклинани\w*)\b', clean, re.I):
            mechanics = narrated_spell_mechanics(clean)
            if mechanics:
                kind = 'spell' if re.search(r'\bзаклинани\w*\b', clean, re.I) else 'ability'
                yield {'kind': kind, 'name': name, 'mechanics': mechanics, 'evidence': evidence}
            continue
        if re.search(r'\b(?:оружи\w*|клин(?:ок|к\w*)|меч\w*|кинжал\w*)\b', clean, re.I):
            mechanics = _narrated_weapon_mechanics(clean)
            if mechanics:
                yield {'kind': 'item', 'name': name, 'mechanics': mechanics, 'evidence': evidence}


def reconcile_project_claims(reply, state):
    """Keep the committed narration consistent with the saved catalogue."""
    for name, sentence, passage in _project_passages(reply):
        if recipe_matches(state, name):
            continue
        if PROJECT_CONFIRMED.search(sentence):
            reply = reply.replace(sentence, f'Конструктор пока не подтвердил проект «{name}»', 1)
        elif PROJECT_CONFIRMED.search(passage):
            # The nearby rule sentence can stay visible as a proposed design.
            reply = re.sub(r'(?<!\w)Запись утверждаю\b', 'Запись пока остаётся черновиком', reply,
                           count=1, flags=re.I)
    return reply


def apply_blueprints(state, proposals, reply):
    catalog = deepcopy(recipes(state))
    reports = []
    level = bounded_int(state.get('level'), 1, 20, 1)
    for proposal in proposals[:8] if isinstance(proposals, list) else []:
        if not isinstance(proposal, dict):
            continue
        evidence = text(proposal.get('evidence'), 600)
        # Улика — цитата по словам: мастер расставляет знаки по-своему, и одна
        # запятая роняла законную правку. Та же сверка, что в остальном движке.
        if not evidence_ok(evidence, reply):
            continue
        try:
            recipe = validate_blueprint(proposal, level)
            if not _has_project_name(recipe['name'], evidence) and not any(
                    names_match(recipe['name'], name) and evidence in passage
                    for name, _, passage in _project_passages(reply)):
                raise ValueError('Название проекта отсутствует в подтверждённой фразе.')
            existing = next((entry for entry in catalog if entry['kind'] == recipe['kind']
                             and names_match(entry['name'], recipe['name'])), None)
            if existing:
                if recipe['kind'] == 'item' and recipe['mechanics'] and not existing.get('mechanics'):
                    existing['mechanics'] = recipe['mechanics']
                    reports.append(f"Правила проекта записаны: {existing['name']}.")
                continue
            if len(catalog) >= RECIPE_LIMIT:
                raise ValueError('Список проектов этой партии заполнен.')
            recipe['id'] = uuid4().hex
            catalog.append(recipe)
            reports.append(f"Проект записан: {recipe['name']}.")
        except ValueError as error:
            reports.append(f"Проект отклонён: {text(proposal.get('name'), 100) or 'без названия'}. {error}")
    state['constructor'] = catalog
    return [line for line in reports if not (line.startswith('Проект отклонён: ')
            and any(line.startswith(f"Проект отклонён: {entry['name']}. ") for entry in catalog))]


def apply_character_blueprints(state):
    """Apply custom starting traits once, while preserving older sheets."""
    chosen = {}
    for kind in ('race', 'class'):
        match = next((entry for entry in recipes(state) if entry['kind'] == kind
                      and key(entry['name']) == key(state.get(kind))), None)
        if match:
            chosen[kind] = match
    if not chosen or state.get('character_blueprints'):
        return
    stats = state.get('stats')
    stats = dict(stats) if isinstance(stats, dict) else {}
    for entry in chosen.values():
        mechanics = entry.get('mechanics') or {}
        for stat, bonus in attribute_bonuses(mechanics.get('bonuses')).items():
            stats[stat] = min(20, bounded_int(stats.get(stat), 1, 30, 10) + bonus)
    state['stats'] = stats
    if archetype := chosen.get('class'):
        mechanics = archetype['mechanics']
        state['casting_stat'] = mechanics['casting_stat']
        hp = max(1, mechanics['hp_die'] + (bounded_int(stats.get('con'), 1, 30, 10) - 10) // 2)
        state.update(hp=hp, max_hp=hp)
    state['character_blueprints'] = {kind: recipe['id'] for kind, recipe in chosen.items()}


def learn_blueprint(state, reference):
    matches = recipe_matches(state, reference)
    if len(matches) != 1 or matches[0]['kind'] not in ('spell', 'ability'):
        raise ValueError('Укажите точное имя или ID одного заклинания или умения из /design.')
    recipe = matches[0]
    owned = state.get('abilities')
    owned = owned if isinstance(owned, list) else []
    if any(isinstance(card, dict) and key(card.get('name')) == key(recipe['name']) for card in owned):
        raise ValueError('Герой уже знает эту способность.')
    if sum(isinstance(card, dict) and bool(card.get('recipe_id')) for card in owned) >= 2 + bounded_int(state.get('level'), 1, 20, 1):
        raise ValueError('Для текущего уровня все места для изучаемых проектов уже заняты.')
    mechanics = safe_ability(recipe.get('mechanics'), power=bounded_int(state.get('level'), 1, 20, 1))
    if not mechanics:
        raise ValueError('Правила способности пока слишком сильны для героя.')
    state['abilities'] = [*owned, {'name': recipe['name'], 'description': recipe['description'],
                                  'recipe_id': recipe['id'], 'mechanics': mechanics, 'recharge': 'unlimited'}]
    return f"Изучено: {recipe['name']}."


ITEM_RECEIPT = re.compile(
    r'\b(?:вручает|переда[её]т|протягивает|отда[её]т) (?:тебе|вам)\s+'
    r'[«"]([^»"\n]{3,100})[»"]|\b(?:ты получаешь|вы получаете)\s+[«"]([^»"\n]{3,100})[»"]', re.I
)
NAMED_WEAPON = r'[А-ЯЁ][а-яё-]{2,30}(?: [а-яё-]{2,24}){0,2} (?i:клинок|меч|кинжал|лук|арбалет|топор)'
WEAPON_HANDOFF = re.compile(
    rf'\b(?:(?i:вручает|переда[её]т|протягивает|отда[её]т) (?i:тебе|вам)\s+({NAMED_WEAPON})\b'
    rf'|(?i:снимает|бер[её]т|поднимает)\s+(?:(?i:готовый)\s+)?({NAMED_WEAPON})\b[^.!?]{{0,100}}\b'
    r'(?i:и (?:бесплатно )?(?:вкладывает (?:его |е[её] )?(?:рукоятью впер[её]д )?'
    r'(?:(?:тебе|вам) в (?:протянутую )?(?:ладонь|руку)|в (?:твою )?(?:протянутую )?(?:ладонь|руку))'
    r'|(?:вручает|переда[её]т|отда[её]т) (?:его |е[её] )?(?:тебе|вам)))\b)'
)


def equipment_receipts(reply):
    for sentence in re.split(r'[.!?;\n]+', re.sub(r'[*_`]', '', reply)):
        if re.search(r'\b(?:если|не|уже|может|мог\w*\s+бы|готов(?:а|ы)?|позже)\b', sentence, re.I):
            continue
        for match in ITEM_RECEIPT.finditer(sentence):
            yield match[1] or match[2], sentence.strip()
        for match in WEAPON_HANDOFF.finditer(sentence):
            yield match[1] or match[2], sentence.strip()


def attach_item_blueprints(state, reply=''):
    item_recipes = [row for row in recipes(state) if row['kind'] == 'item' and row.get('mechanics')]
    inventory = state.get('inventory')
    if not isinstance(inventory, list) or not item_recipes:
        return
    changed = []
    for item in inventory:
        entry = item if isinstance(item, dict) else {'name': item}
        matches = [row for row in item_recipes if names_match(row['name'], entry.get('name'))]
        if len(matches) == 1 and entry.get('recipe_id') in (None, matches[0]['id']):
            recipe = matches[0]
            changed.append({**entry, 'recipe_id': recipe['id'], 'mechanics': recipe['mechanics'],
                            **{field: recipe[field] for field in VARIANT_FIELDS if field in recipe}})
        else:
            changed.append(item)
    for name, _ in equipment_receipts(reply):
        matches = [row for row in item_recipes if names_match(row['name'], name)]
        if len(matches) != 1 or any(names_match(name, item.get('name') if isinstance(item, dict) else item)
                                    for item in changed):
            continue
        recipe = matches[0]
        changed.append({'id': uuid4().hex, 'name': recipe['name'], 'quantity': 1,
                        'recipe_id': recipe['id'], 'mechanics': recipe['mechanics'],
                        **{field: recipe[field] for field in VARIANT_FIELDS if field in recipe}})
    state['inventory'] = changed


PHYSICAL_DAMAGE_WORD = r'(?:физическ|рубящ|колющ|дробящ)\w*'
WEAPON_DICE = re.compile(rf'\b(\d{{1,2}}d\d{{1,2}}(?:[+-]\d{{1,2}})?)\s+{PHYSICAL_DAMAGE_WORD}\s+урон', re.I)
WEAPON_DAMAGE_LABEL = re.compile(rf'\bурон\s*[:—–-]?\s*(\d{{1,2}}d\d{{1,2}}(?:[+-]\d{{1,2}})?)\s+{PHYSICAL_DAMAGE_WORD}\b', re.I)
WEAPON_STAT = re.compile(r'\b(ловкост\w*|сил[ауыой])\b', re.I)
WEAPON_RULES = re.compile(r'\b(?:правила (?:клинка|оружия|меча|кинжала|лука|арбалета|топора) подтверждены'
                          r'|подтвержда\w* (?:прежние )?правила|клинок\s*[-—–]'
                          r'|(?:его|е[её]) подтвержд[её]нные правила\s*[-—–:])'
                          r'\s*:?([^.!?\n]{1,220})', re.I)
NAMED_WEAPON_RULES = re.compile(r'\bправила\s+([^.!?\n:]{3,100}?)\s+подтверждены\s*:([^.!?\n]{1,220})', re.I)


def _narrated_weapon_mechanics(rules):
    dice = {match.casefold() for match in WEAPON_DICE.findall(rules) + WEAPON_DAMAGE_LABEL.findall(rules)}
    stats = {'dex' if value.casefold().startswith('ловкост') else 'str' for value in WEAPON_STAT.findall(rules)}
    if len(dice) == 1 and len(stats) == 1:
        return equipment_spec({'slot': 'weapon', 'dice': dice.pop(), 'element': 'physical', 'stat': stats.pop()})
    return None


def equipment_blueprints(world_patches, inventory, reply):
    receipts = list(equipment_receipts(reply))
    if not receipts:
        return
    for entry in world_patches[:12] if isinstance(world_patches, list) else []:
        if not isinstance(entry, dict) or entry.get('kind') != 'item' or not equipment_spec(entry.get('mechanics')):
            continue
        evidence = entry.get('evidence')
        if not isinstance(evidence, str) or len(evidence.strip()) < 5 or evidence not in reply:
            continue
        receipt = next((sentence for name, sentence in receipts
                        if names_match(entry.get('name'), name)), None)
        if receipt:
            # Use the visible name and receipt; validate mechanical data in apply_blueprints.
            yield {**entry, 'evidence': receipt}
    for name, evidence in receipts:
        owned = [item for item in inventory if isinstance(item, dict) and names_match(item.get('name'), name)
                 and equipment_spec(item.get('mechanics'))]
        if len(owned) == 1:
            yield {'kind': 'item', 'name': owned[0]['name'], 'mechanics': owned[0]['mechanics'], 'evidence': evidence}
            continue
        rules = evidence
        if len(receipts) == 1 and (offset := reply.find(evidence)) >= 0:
            following = re.sub(r'[*_`]', '', reply[offset + len(evidence):offset + len(evidence) + 350])
            if separate_rules := WEAPON_RULES.search(following):
                rules += ' ' + separate_rules[1]
            elif (named_rules := NAMED_WEAPON_RULES.search(following)) and names_match(name, named_rules[1]):
                rules += ' ' + named_rules[2]
        if mechanics := _narrated_weapon_mechanics(rules):
            yield {'kind': 'item', 'name': name, 'mechanics': mechanics, 'evidence': evidence}


def unrecorded_weapon_receipt(state, reply):
    inventory = state.get('inventory') or []
    for name, evidence in equipment_receipts(reply):
        if re.search(r'\b(?:оружи\w*|клин(?:ок|к\w*)|кинжал\w*|меч\w*|арбалет\w*|лук)\b', evidence, re.I):
            if not any(names_match(name, item.get('name') if isinstance(item, dict) else item)
                       and item_spec(state, item) for item in inventory):
                return True
    return False


def narrated_spell_mechanics(value):
    clean = re.sub(r'[*_`]', '', value)
    formulae = re.findall(r'\b([1-6]d[0-9]{1,2}(?:[+-][0-9]{1,2})?)\s+(?:урона\s+)?([а-яё]+)', clean, re.I)
    costs = re.findall(rf'\b({NUMBER_TEXT})\s+(?:единиц\w*\s+)?ман[ыуа]\b', clean, re.I)
    if len(set(formulae)) != 1 or len(set(costs)) != 1:
        return None
    dice, damage = formulae[0]
    element = next((kind for stem, kind in ELEMENT_NAMES.items() if damage.casefold().startswith(stem)), None)
    if not element:
        return None
    cooldown = re.search(rf'\b(?:восстановление|перезарядка|перезаряжается за)\s*[:—–-]?\s*({NUMBER_TEXT})\s+раунд', clean, re.I)

    def parse_count(value):
        value = value.casefold()
        return int(value) if value.isdigit() else NUMBER_WORDS[value]

    mechanics = {'dice': dice, 'element': element, 'cost': parse_count(costs[0]),
                 'cooldown': parse_count(cooldown[1]) if cooldown else 0}
    stats = {stat for stem, stat in (('интеллект', 'int'), ('мудрост', 'wis'), ('харизм', 'cha'))
             if re.search(rf'\b{stem}\w*\b', clean, re.I)}
    if len(stats) == 1:
        mechanics['stat'] = stats.pop()
    return mechanics


def learned_spell_from_story(reply, hero_name=None):
    """Recover a completed lesson with an explicit hero, formula and cost."""
    heroes = ['ты']
    if key(hero_name):
        heroes.append(re.escape(key(hero_name)))
    subject = re.compile(r'(?:^|\s)(?:' + '|'.join(heroes) + r')\b', re.I)
    learned = []
    for match in LEARNED_SPELL.finditer(reply):
        prefix = re.split(r'[.!?;:\n«»"—]', reply[:match.start()])[-1]
        prefix = re.sub(r'[*_`]', '', prefix).casefold().replace('ё', 'е').strip()
        if not subject.match(prefix) or re.search(r'\b(?:не|если|бы|мож\w*|говор\w*|сказ\w*)\b', prefix, re.I):
            continue
        tail = re.split(r'[.!?\n]', reply[match.end():match.end()+220].lstrip(' :—–'), maxsplit=1)[0]
        mechanics = narrated_spell_mechanics(tail)
        if mechanics:
            learned.append({'kind': 'spell', 'name': match[1], 'description': 'Изучено в ходе приключения.',
                            'mechanics': mechanics, 'evidence': match[0]})
    if learned:
        return learned

    # An instructor may dictate the formula first, then confirm a single taught spell.
    evidence = reply[-600:].strip()
    if not re.search(r'\b(?:урок\s+заверш[её]н|заклинание\s+изучено|при[её]м\s+(?:изучен|освоен))\b',
                     evidence, re.I):
        return []
    if re.search(r'\b(?:не изучен\w*|не выучен\w*|не освоен\w*|не заверш[её]н\w*|если (?:ты|урок|при[её]м))\b', evidence, re.I):
        return []
    named = re.findall(r'\b(?:теперь\s+)?ты\s+знаешь\s+[«“"]([^»”"\n]{3,100})[»”"]', evidence, re.I)
    if not named and re.search(r'\b(?:ты\s+выполняешь\s+упражнение|подтверждает,\s+что\s+при[её]м\s+освоен)\b',
                               evidence, re.I):
        named = re.findall(r'\b(?:точные\s+)?правила\s*:\s*[«“"]([^»”"\n]{3,100})[»”"]', evidence, re.I)
    if len(set(named)) != 1:
        return []
    mechanics = narrated_spell_mechanics(evidence)
    if not mechanics:
        return []
    return [{'kind': 'spell', 'name': named[0], 'description': 'Изучено в ходе приключения.',
             'mechanics': mechanics, 'evidence': evidence}]


def attach_learned_spell(state, proposals):
    for proposed in proposals:
        recipe = next((row for row in recipe_matches(state, proposed['name']) if row['kind'] == 'spell'), None)
        if not recipe:
            continue
        owned = state.get('abilities') or []
        cards = [card for card in owned if isinstance(card, dict) and names_match(card.get('name'), recipe['name'])]
        card = cards[0] if len(cards) == 1 else None
        if card is not None:
            if not card.get('mechanics'):
                card.update(mechanics=recipe['mechanics'], recipe_id=recipe['id'])
        else:
            try:
                learn_blueprint(state, recipe['id'])
            except ValueError:
                pass


def constructor_context(state, query):
    entries = recipes(state)
    mentioned = key(query)
    ordered = sorted(reversed(entries), key=lambda row: key(row['name']) not in mentioned)
    return [{field: row[field] for field in ('id', 'kind', 'name', 'mechanics') if field in row}
            for row in ordered[:8]]


CONSTRUCTOR_PROMPT = """
КОНСТРУКТОР. Для новых проектов, созданных или изучаемых в этой сцене, верни blueprints:[{kind,name,description,mechanics,evidence}]. evidence — дословная фраза с полным названием. kind item: mechanics оружия {slot:weapon,dice,element,stat} или брони {slot:armor,defense,dex_cap}; для обычного предмета опусти mechanics. Для обычного рубящего, колющего и дробящего урона укажи element:physical. Для оружия от Ловкости укажи stat:dex. kind spell/ability: mechanics {dice,element,cost,cooldown,hits,automatic}; если правила явно задают характеристику атаки заклинанием, допиши stat (int/wis/cha). Числа проверяет сервер. kind race/class: mechanics {bonuses:{str/dex/con/int/wis/cha:1..2},trait}; для class также hp_die (6/8/10/12) и casting_stat (int/wis/cha). При создании героя с авторской расой или классом указывай характеристики до бонусов конструктора. Проект хранится отдельно: заклинание можно изучить через /learn, предмет можно получить в истории и экипировать. Для нового оружия укажи механику в blueprints. Вариант из базы: mechanics {base, rarity, enchantment} — base: имя базового оружия («топор», «длинный меч»); rarity: обычный, необычный, редкий, очень редкий или легендарный; enchantment: огня, мороза, молний, яда, света, теней или чар (только для редкого и выше). Кость, стихия, бонус и цену собирает сервер из базы; dice/element/stat не указывай, а если указал — они должны совпадать. Зачарование оружия добавляет свой кубик урона своей стихии: сервер сам пишет enchant_dice и enchant_element в mechanics, и в уроне он складывается с основным кубиком — не придумывай механику чара вручную. Если герой действительно получил предмет, назови полное имя в фразе о вручении и верни его в inventory с resource_events.inventory. Один чертёж без подтверждённой передачи предмет не выдаёт. Используй сохранённые проекты из constructor; не переопределяй уже утверждённые правила.
"""
