"""Validated, data-driven equipment; no executable model-supplied code."""
import re

from campaign import formula_key
from engine.arsenal import (ARMOR_BASE, ARMOR_DEFENSE_MAX, ELEMENT_LABEL, ENCHANTMENTS, SHIELD_BASE,
                            SHIELD_BONUS_MAX, WEAPON_BASE, dice_with_bonus, parse_variant)
from engine.world import key, records

ELEMENTS = {'physical','fire','cold','lightning','poison','arcane','radiant','shadow'}
PHYSICAL_DAMAGE = {
    'slashing', 'piercing', 'bludgeoning', 'рубящий', 'колющий', 'дробящий', 'физический',
}
# Каталог — это база обычного снаряжения из engine/arsenal.py: одна запись на
# предмет, без магии. Варианты (редкость, зачарование) в каталог не пишутся —
# их собирает arsenal.make_variant() и несёт поле mechanics предмета.
WEAPONS = {name: row['dice'] for name, row in WEAPON_BASE.items()}
ARMOR = {name: row['defense'] for name, row in ARMOR_BASE.items()}
SHIELDS = {name: row['bonus'] for name, row in SHIELD_BASE.items()}


def equipment_spec(raw):
    if not isinstance(raw, dict): return None
    slot = raw.get('slot')
    if slot == 'weapon':
        dice = raw.get('dice')
        parts = formula_key(dice) if isinstance(dice,str) else None
        if not parts or parts[0] > 4 or parts[1] > 12 or parts[2] or not -3 <= parts[4] <= 6:
            return None
        if parts[0]*parts[1]+parts[4] > 36: return None
        element = raw.get('element', 'physical')
        if not isinstance(element, str):
            return None
        element = key(element)
        if element in PHYSICAL_DAMAGE:
            element = 'physical'
        if element not in ELEMENTS:
            return None
        stat = raw.get('stat','str')
        if stat not in ('str','dex','int','wis','cha'): return None
        ammo = raw.get('ammo')
        if ammo is not None and ammo not in ('arrow', 'bolt'): return None
        extra = {}
        if raw.get('enchant_dice') is not None or raw.get('enchant_element') is not None:
            # Кубик зачарования: своя кость и своя стихия, отличная от физической.
            enchant_dice, enchant_element = raw.get('enchant_dice'), raw.get('enchant_element')
            if not isinstance(enchant_dice, str) or not isinstance(enchant_element, str):
                return None
            parts = formula_key(enchant_dice)
            if not parts or parts[0] > 4 or parts[1] > 12 or parts[2] or not -3 <= parts[4] <= 6:
                return None
            if parts[0] * parts[1] + parts[4] > 36:
                return None
            enchant_element = key(enchant_element)
            if enchant_element in PHYSICAL_DAMAGE:
                enchant_element = 'physical'
            if enchant_element not in ELEMENTS or enchant_element == 'physical':
                return None
            extra = {'enchant_dice': enchant_dice, 'enchant_element': enchant_element}
        spec = {'slot':slot,'dice':dice,'element':element,'stat':stat, **extra}
        if ammo: spec['ammo'] = ammo
        return spec
    if slot == 'armor':
        defense = raw.get('defense'); dex_cap = raw.get('dex_cap',0)
        if type(defense) is not int or not 10 <= defense <= 20 or type(dex_cap) is not int or not 0 <= dex_cap <= 5:
            return None
        return {'slot':slot,'defense':defense,'dex_cap':dex_cap}
    if slot == 'shield':
        bonus = raw.get('bonus')
        if type(bonus) is not int or not 1 <= bonus <= 4:
            return None
        return {'slot':slot,'bonus':bonus}
    return None


def weapon_spec(name):
    name = key(name)
    row = WEAPON_BASE.get(name)
    if row is not None:
        spec = {'slot': 'weapon', 'dice': row['dice'], 'element': 'physical', 'stat': row['stat']}
        if row.get('ammo'):
            spec['ammo'] = row['ammo']
        return spec
    # Вариант, названный в прозе («Топор огня +2»), получает характеристики из
    # базы: редкость и зачарование не нужно вносить в каталог отдельной строкой.
    variant = parse_variant(name)
    if not variant:
        return None
    base_id, enchantment, plus = variant
    base = WEAPON_BASE.get(base_id)
    if not base:
        return None
    spec = {'slot': 'weapon', 'dice': dice_with_bonus(base['dice'], plus),
            'element': 'physical', 'stat': base['stat']}
    if enchantment:
        spec['enchant_dice'] = ENCHANTMENTS[enchantment]['dice']
        spec['enchant_element'] = ENCHANTMENTS[enchantment]['element']
    if base.get('ammo'):
        spec['ammo'] = base['ammo']
    return spec


def armor_spec(name):
    """Характеристики доспеха по имени: база или вариант («Кожаная броня огня +2»)."""
    name = key(name)
    row = ARMOR_BASE.get(name)
    if row is not None:
        return {'slot': 'armor', 'defense': row['defense'], 'dex_cap': row['dex_cap']}
    variant = parse_variant(name)
    if not variant or variant[0] not in ARMOR_BASE:
        return None
    base_id, _, plus = variant
    row = ARMOR_BASE[base_id]
    return {'slot': 'armor', 'defense': min(ARMOR_DEFENSE_MAX, row['defense'] + plus),
            'dex_cap': row['dex_cap']}


def shield_spec(name):
    name = key(name)
    bonus = SHIELDS.get(name)
    if bonus:
        return {'slot': 'shield', 'bonus': bonus}
    variant = parse_variant(name)
    if not variant or variant[0] not in SHIELD_BASE:
        return None
    base_id, _, plus = variant
    return {'slot': 'shield', 'bonus': min(SHIELD_BONUS_MAX, SHIELD_BASE[base_id]['bonus'] + plus)}


def ammo_kind(item):
    fields = (item.get('name'), item.get('id')) if isinstance(item, dict) else (item,)
    for field in fields:
        name = key(field)
        if name in ('arrow', 'arrows') or re.search(r'\bстрел(?:а|ы|у)?\b', name):
            return 'arrow'
        if name in ('bolt', 'bolts') or re.search(r'\bболт(?:ы|ов)?\b', name):
            return 'bolt'
    return None


def ammo_count(item):
    count = item.get('quantity', 1) if isinstance(item, dict) else 1
    return count if type(count) is int and count > 0 else 0


def ammo_available(state, kind):
    return sum(ammo_count(item) for item in state.get('inventory', []) if ammo_kind(item) == kind)


def require_ammo(state, kind):
    if not ammo_available(state, kind):
        raise ValueError('Для выстрела нет боеприпасов.')


def consume_ammo(state, kind):
    require_ammo(state, kind)
    inventory = state['inventory']
    for index, item in enumerate(inventory):
        if ammo_kind(item) == kind and (count := ammo_count(item)):
            if count == 1:
                del inventory[index]
            else:
                inventory[index] = {**item, 'quantity': count - 1}
            break
    label = 'Стрелы' if kind == 'arrow' else 'Болты'
    return f'{label}: −1, осталось {ammo_available(state, kind)}.'


def _upgrade_enchantment(spec, name):
    """Старое сохранение: оружие-чар хранило стихию вместо отдельного кубика.

    Имя варианта однозначно говорит, какой чар лежит на оружии, поэтому
    возвращаем кубик чара и оставляем основной кубик физическим.
    """
    if (not isinstance(spec, dict) or spec.get('slot') != 'weapon'
            or spec.get('enchant_dice') or spec.get('element', 'physical') == 'physical'):
        return spec
    variant = parse_variant(name)
    if not variant or not variant[1] or variant[1] not in ENCHANTMENTS:
        return spec
    charm = ENCHANTMENTS[variant[1]]
    return {**spec, 'element': 'physical', 'enchant_dice': charm['dice'],
            'enchant_element': charm['element']}


def weapon_damage_text(spec):
    """Урон оружия одной строкой: «1d6+2 (физический) + 1d4 (огонь)»."""
    if not isinstance(spec, dict) or spec.get('slot') != 'weapon' or not spec.get('dice'):
        return ''
    element = spec.get('element', 'physical')
    text = str(spec['dice'])
    if spec.get('enchant_dice'):
        if element != 'physical':
            text += f" ({ELEMENT_LABEL.get(element, element)})"
        enchant = spec.get('enchant_element', 'physical')
        text += f" + {spec['enchant_dice']} ({ELEMENT_LABEL.get(enchant, enchant)})"
    else:
        text += f" ({ELEMENT_LABEL.get(element, element)})"
    return text


def item_spec(state, item):
    name = item.get('name') if isinstance(item,dict) else item
    builtin = weapon_spec(name)
    if isinstance(item,dict):
        spec = equipment_spec(item.get('mechanics'))
        if spec:
            if builtin and builtin.get('ammo') and spec['slot'] == 'weapon':
                spec.update(ammo=builtin['ammo'], stat='dex')
            spec = _upgrade_enchantment(spec, name)
            return spec
    world_id = item.get('world_id') if isinstance(item,dict) else None
    matches = [e for e in records(state) if e.get('kind')=='item' and (e['id']==world_id if world_id else key(e['name'])==key(name))]
    if len(matches)==1:
        spec=equipment_spec(matches[0].get('mechanics'))
        if spec:
            if builtin and builtin.get('ammo') and spec['slot'] == 'weapon':
                spec.update(ammo=builtin['ammo'], stat='dex')
            spec = _upgrade_enchantment(spec, name)
            return spec
    if builtin: return builtin
    return armor_spec(name) or shield_spec(name)


EQUIP_FIELDS = {'weapon': ('weapon_in_hand', 'weapon_equipped_id'),
                'armor': ('armor_equipped', 'armor_equipped_id'),
                'shield': ('shield_equipped', 'shield_equipped_id')}


def _builtin_spec(slot, name):
    if slot == 'weapon':
        return weapon_spec(name)
    if slot == 'armor':
        return armor_spec(name)
    if slot == 'shield':
        return shield_spec(name)
    return None


def equipped(state, slot):
    field, ident_field = EQUIP_FIELDS[slot]
    name = state.get(field)
    if not name: return None
    matches=[item for item in state.get('inventory',[]) if key(item.get('name') if isinstance(item,dict) else item)==key(name)]
    ident=state.get(ident_field)
    if ident:
        exact=[item for item in matches if isinstance(item,dict) and item.get('id')==ident]
        if exact: matches=exact
    if len(matches)==1: spec=item_spec(state,matches[0])
    else:  # Legacy saves may contain only the built-in equipped name.
        spec=_builtin_spec(slot, name)
    return spec if spec and spec['slot']==slot else None


def shield_bonus(state):
    """Прибавка к КБ от щита в руке; без щита — ноль."""
    spec = equipped(state, 'shield')
    return spec['bonus'] if spec else 0
