"""База обычного снаряжения и генерация вариантов поверх неё.

База — только обычные вещи: ни магии, ни редкости, ни зачарований. Это один
справочник, из которого растут все остальные предметы игры:

  WEAPON_BASE  — оружие: кинжал, меч, топор, лук, арбалет...
  ARMOR_BASE   — доспехи
  SHIELD_BASE  — щиты

Вариант (редкость, зачарование, бонус) не хранится в базе: его собирает
make_variant() из базовой записи и отдаёт обычной записью инвентаря с полем
mechanics. Поэтому добавить «Пламенный топор +2» или «Топор мороза +1» не
нужно — достаточно базового «топора». Вариант собирается поверх любой из трёх
баз: у оружия редкость и зачарование поднимают кость урона, а зачарование ещё и
добавляет свой кубик урона своей стихии; у доспеха — КБ, у щита — прибавку к КБ. Обычный вариант без зачарования
совпадает с базой.

Цена (price) — в медных монетах: 1 см = 10 мм, 1 зм = 100 мм.
"""
import random
import re
from uuid import uuid4

# База оружия: только обычные предметы.
#   dice   — кость урона
#   stat   — характеристика атаки (str или dex)
#   damage — тип урона обычного оружия
#   ammo   — боеприпас для дальнобойного (arrow / bolt)
#   props  — свойства оружия
#   weight — вес
#   price  — цена в медных монетах
WEAPON_BASE = {
    "кинжал": {"name": "Кинжал", "dice": "1d4", "stat": "str", "damage": "колющий",
               "props": ("лёгкое", "метательное"), "weight": 0.5, "price": 20},
    "короткий меч": {"name": "Короткий меч", "dice": "1d6", "stat": "str", "damage": "колющий",
                     "props": ("лёгкое",), "weight": 1.0, "price": 100},
    "длинный меч": {"name": "Длинный меч", "dice": "1d8", "stat": "str", "damage": "рубящий",
                    "props": ("универсальное",), "weight": 1.5, "price": 150},
    "двуручный меч": {"name": "Двуручный меч", "dice": "2d6", "stat": "str", "damage": "рубящий",
                      "props": ("двуручное",), "weight": 3.0, "price": 500},
    "топор": {"name": "Топор", "dice": "1d6", "stat": "str", "damage": "рубящий",
              "props": ("лёгкое", "метательное"), "weight": 1.0, "price": 50},
    "боевой топор": {"name": "Боевой топор", "dice": "1d8", "stat": "str", "damage": "рубящий",
                     "props": ("универсальное",), "weight": 2.0, "price": 100},
    "двуручный топор": {"name": "Двуручный топор", "dice": "1d12", "stat": "str", "damage": "рубящий",
                        "props": ("двуручное",), "weight": 3.5, "price": 300},
    "булава": {"name": "Булава", "dice": "1d6", "stat": "str", "damage": "дробящий",
               "props": (), "weight": 2.0, "price": 50},
    "дубина": {"name": "Дубина", "dice": "1d4", "stat": "str", "damage": "дробящий",
               "props": ("лёгкое",), "weight": 1.0, "price": 2},
    "копье": {"name": "Копьё", "dice": "1d6", "stat": "str", "damage": "колющий",
              "props": ("метательное", "досягаемость"), "weight": 1.5, "price": 10},
    "посох": {"name": "Посох", "dice": "1d6", "stat": "str", "damage": "дробящий",
              "props": ("двуручное",), "weight": 2.0, "price": 2},
    "боевой посох": {"name": "Боевой посох", "dice": "1d6", "stat": "str", "damage": "дробящий",
                     "props": ("универсальное",), "weight": 2.0, "price": 2},
    "короткий лук": {"name": "Короткий лук", "dice": "1d6", "stat": "dex", "damage": "колющий",
                     "ammo": "arrow", "props": ("двуручное", "боеприпас"), "weight": 1.0, "price": 250},
    "длинный лук": {"name": "Длинный лук", "dice": "1d8", "stat": "dex", "damage": "колющий",
                    "ammo": "arrow", "props": ("двуручное", "боеприпас"), "weight": 1.0, "price": 500},
    "лук": {"name": "Лук", "dice": "1d6", "stat": "dex", "damage": "колющий",
            "ammo": "arrow", "props": ("двуручное", "боеприпас"), "weight": 1.0, "price": 250},
    "легкий арбалет": {"name": "Лёгкий арбалет", "dice": "1d8", "stat": "dex", "damage": "колющий",
                       "ammo": "bolt", "props": ("двуручное", "боеприпас"), "weight": 2.5, "price": 250},
    "тяжелый арбалет": {"name": "Тяжёлый арбалет", "dice": "1d10", "stat": "dex", "damage": "колющий",
                        "ammo": "bolt", "props": ("двуручное", "боеприпас"), "weight": 4.0, "price": 500},
    "арбалет": {"name": "Арбалет", "dice": "1d8", "stat": "dex", "damage": "колющий",
                "ammo": "bolt", "props": ("двуручное", "боеприпас"), "weight": 3.0, "price": 250},
}

# База доспехов: defense — КБ доспеха, dex_cap — сколько Ловкости он пускает.
ARMOR_BASE = {
    "кожаная броня": {"name": "Кожаная броня", "defense": 11, "dex_cap": 5, "weight": 5.0, "price": 500},
    "кожаный доспех": {"name": "Кожаный доспех", "defense": 11, "dex_cap": 5, "weight": 5.0, "price": 500},
    "клепаная кожа": {"name": "Клёпаная кожа", "defense": 12, "dex_cap": 5, "weight": 6.5, "price": 4500},
    "чешуйчатый доспех": {"name": "Чешуйчатый доспех", "defense": 14, "dex_cap": 0, "weight": 22.0, "price": 5000},
    "кольчуга": {"name": "Кольчуга", "defense": 16, "dex_cap": 0, "weight": 27.5, "price": 7500},
    "латы": {"name": "Латы", "defense": 18, "dex_cap": 0, "weight": 32.5, "price": 150000},
}

# База щитов: bonus — прибавка к КБ, пока щит в руке.
SHIELD_BASE = {
    "щит": {"name": "Щит", "bonus": 2, "weight": 3.0, "price": 1000},
}

# Все базы по виду снаряжения: вариант (редкость, зачарование) собирается поверх любой из них.
BASES = {"weapon": WEAPON_BASE, "armor": ARMOR_BASE, "shield": SHIELD_BASE}

# Потолки характеристик варианта: те же границы, что принимает equipment.equipment_spec().
ARMOR_DEFENSE_MAX = 20
SHIELD_BONUS_MAX = 4

# Редкость варианта. bonus — прибавка к урону (плоский «+N» в кости),
# price_x — множитель цены базы, enchantment — разрешено ли зачарование.
RARITIES = {
    "обычный": {"bonus": 0, "price_x": 1, "enchantment": False},
    "необычный": {"bonus": 1, "price_x": 4, "enchantment": False},
    "редкий": {"bonus": 1, "price_x": 12, "enchantment": True},
    "очень редкий": {"bonus": 2, "price_x": 40, "enchantment": True},
    "легендарный": {"bonus": 3, "price_x": 120, "enchantment": True},
}

# Зачарования: имя в родительном падеже («Топор огня»), стихия, своя
# прибавка к урону и свой кубик урона этой стихии. Кубик чара добавляется
# к основному кубику оружия: «Топор огня +2» бьёт 1d6+2 физическим
# и отдельно 1d4 огнём.
ENCHANTMENTS = {
    "огня": {"element": "fire", "bonus": 1, "dice": "1d4"},
    "мороза": {"element": "cold", "bonus": 1, "dice": "1d4"},
    "молний": {"element": "lightning", "bonus": 1, "dice": "1d4"},
    "яда": {"element": "poison", "bonus": 1, "dice": "1d4"},
    "света": {"element": "radiant", "bonus": 1, "dice": "1d4"},
    "теней": {"element": "shadow", "bonus": 1, "dice": "1d4"},
    "чар": {"element": "arcane", "bonus": 1, "dice": "1d4"},
}

ELEMENT_LABEL = {
    "physical": "физический", "fire": "огонь", "cold": "холод", "lightning": "молния",
    "poison": "яд", "radiant": "свет", "shadow": "тень", "arcane": "чары",
}

# Доли выпадения редкости при случайном варианте (порядок как в RARITIES).
RARITY_WEIGHTS = (60, 22, 11, 5, 2)

_DICE = re.compile(r"^(\d{1,2})d(\d{1,3})([+-]\d+)?$")


def _key(value):
    """Идентификатор базы: нижний регистр, без «ё» — как key() в engine/world.py."""
    return " ".join(value.casefold().replace("ё", "е").split()) if isinstance(value, str) else ""


def dice_with_bonus(dice, bonus):
    """«1d8» и +1 → «1d8+1»; «2d6» и +2 → «2d6+2». Ноль ничего не меняет."""
    match = _DICE.fullmatch(dice.strip()) if isinstance(dice, str) else None
    if not match or not bonus:
        return dice
    count, sides, extra = match.groups()
    total = int(extra or 0) + int(bonus)
    if not total:
        return f"{count}d{sides}"
    return f"{count}d{sides}{total:+d}"


_PLUS = re.compile(r"\s+\+(\d{1,2})$")


def parse_variant(name):
    """Разобрать имя варианта: «Топор огня +2» → («топор», «огня», 2).

    Имя собирается из любой базы — оружейной, доспешной или щитовой. Нужно,
    чтобы вариант, названный мастером в прозе, получал те же характеристики,
    что и make_variant(), и не требовал отдельной записи в базе. Если имя не
    собрано из базы — None.
    """
    text = _key(name)
    if not text:
        return None
    plus = 0
    match = _PLUS.search(text)
    if match:
        plus = int(match.group(1))
        text = text[:match.start()].strip()
    enchantment = None
    for charm in sorted(ENCHANTMENTS, key=len, reverse=True):
        if text.endswith(" " + charm):
            enchantment = charm
            text = text[: -len(charm) - 1].strip()
            break
    if base_kind(text) is None:
        return None
    if enchantment is None and plus == 0:
        return None  # это просто имя базы, а не вариант
    return text, enchantment, plus


def base_kind(base_id):
    """Вид снаряжения для базовой записи: weapon / armor / shield или None."""
    key = _key(base_id)
    for kind, rows in BASES.items():
        if key in rows:
            return kind
    return None


def base_mechanics(base_id):
    """Характеристики базовой вещи (без редкости и зачарования) или None."""
    key = _key(base_id)
    kind = base_kind(key)
    if kind is None:
        return None
    row = BASES[kind][key]
    if kind == "weapon":
        spec = {"slot": "weapon", "dice": row["dice"], "element": "physical", "stat": row["stat"]}
        if row.get("ammo"):
            spec["ammo"] = row["ammo"]
        return spec
    if kind == "armor":
        return {"slot": "armor", "defense": row["defense"], "dex_cap": row["dex_cap"]}
    return {"slot": "shield", "bonus": row["bonus"]}


def weapon_spec_of(base_id):
    """Боевые характеристики базового оружия (без редкости и зачарования)."""
    spec = base_mechanics(base_id)
    return spec if spec and spec["slot"] == "weapon" else None


def make_variant(base_id, *, rarity="обычный", enchantment=None, item_id=None):
    """Собрать вариант снаряжения из базовой записи: оружие, доспех или щит.

    База не меняется: редкость, зачарование и бонус живут только в варианте.
    У оружия бонус поднимает кость урона, а зачарование добавляет свой кубик
    урона своей стихии, у доспеха — прибавку к КБ, у щита — прибавку к КБ в руке. КБ доспеха не
    выше ARMOR_DEFENSE_MAX, бонус щита не выше SHIELD_BONUS_MAX.
    Обычный вариант без зачарования совпадает с базой.
    """
    base_id = _key(base_id)
    kind = base_kind(base_id)
    if kind is None:
        raise KeyError(f"В базе снаряжения нет «{base_id}».")
    if rarity not in RARITIES:
        raise KeyError(f"Неизвестная редкость «{rarity}».")
    rule = RARITIES[rarity]
    if enchantment is not None:
        if not rule["enchantment"]:
            raise ValueError(f"Редкость «{rarity}» не допускает зачарование.")
        if enchantment not in ENCHANTMENTS:
            raise KeyError(f"Неизвестное зачарование «{enchantment}».")
    base = BASES[kind][base_id]
    charm = ENCHANTMENTS[enchantment] if enchantment else None
    bonus = rule["bonus"] + (charm["bonus"] if charm else 0)
    mechanics = base_mechanics(base_id)
    suffix = f" {enchantment}" if enchantment else ""
    plus = f" +{bonus}" if bonus else ""
    price = max(1, round(base["price"] * rule["price_x"] * (2 if enchantment else 1)))
    if kind == "weapon":
        mechanics["dice"] = dice_with_bonus(base["dice"], bonus)
        mechanics["element"] = "physical"
        damage = ELEMENT_LABEL.get("physical", "physical")
        description = f"{rarity.capitalize()} {base['name'].lower()}: урон {mechanics['dice']} ({damage})."
        if charm:
            mechanics["enchant_dice"] = charm["dice"]
            mechanics["enchant_element"] = charm["element"]
            charm_damage = ELEMENT_LABEL.get(charm["element"], charm["element"])
            description = (f"{rarity.capitalize()} {base['name'].lower()}: урон {mechanics['dice']} ({damage}) "
                           f"+ {charm['dice']} ({charm_damage}).")
    elif kind == "armor":
        mechanics["defense"] = min(ARMOR_DEFENSE_MAX, base["defense"] + bonus)
        description = f"{rarity.capitalize()} {base['name'].lower()}: КБ {mechanics['defense']}."
    else:
        mechanics["bonus"] = min(SHIELD_BONUS_MAX, base["bonus"] + bonus)
        description = f"{rarity.capitalize()} {base['name'].lower()}: +{mechanics['bonus']} КБ."
    return {
        "id": item_id or uuid4().hex,
        "name": f"{base['name']}{suffix}{plus}",
        "quantity": 1,
        "base": base_id,
        "rarity": rarity,
        "enchantment": enchantment,
        "mechanics": mechanics,
        "weight": base["weight"],
        "price": price,
        "description": description,
    }


def roll_variant(rng=None, *, rarity=None, enchantment=None, base_id=None, kind="weapon"):
    """Случайный вариант из базы — для находок, добычи и витрины торговца.

    kind — какую базу брать, когда base_id не указан: weapon (по умолчанию),
    armor или shield. Явный base_id сам задаёт вид.
    """
    rng = rng or random.Random()
    if base_id is not None:
        base_id = _key(base_id)
        kind = base_kind(base_id) or kind
    if kind not in BASES:
        raise KeyError(f"Неизвестный вид снаряжения «{kind}».")
    if base_id is None:
        base_id = rng.choice(sorted(BASES[kind]))
    if rarity is None:
        rarity = rng.choices(list(RARITIES), weights=RARITY_WEIGHTS)[0]
    rule = RARITIES[rarity]
    if enchantment is None and rule["enchantment"] and rng.random() < 0.75:
        enchantment = rng.choice(sorted(ENCHANTMENTS))
    if enchantment is not None and not rule["enchantment"]:
        raise ValueError(f"Редкость «{rarity}» не допускает зачарование.")
    return make_variant(base_id, rarity=rarity, enchantment=enchantment)


