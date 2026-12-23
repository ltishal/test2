"""Свод правил мира: числа в одном месте.

Зачем. До 7.0.0 одни и те же числа лежали в двух модулях: сложность проверки
против существа — в campaign.CREATURE_DC, его боевой профиль и опыт за победу —
в engine.combat.PROFILES и VICTORY_XP. Пока числа приносила модель, расхождение
между копиями было не видно: она приносила свои. С 7.0.0 часть хода считает
движок (engine/brief.py) — время, урон, лут и проверку, — и ему нужен один
список, по которому можно сверить и DC, и кость урона, и длительность.

Модуль ничего не импортирует: его читают campaign.py, engine/combat.py и
engine/brief.py, поэтому цикла здесь быть не может.
"""

THREATS = ("civilian", "minor", "normal", "dangerous", "elite", "legendary")

# Сложность проверки против существа этого класса. Тот же словарь, что
# campaign.CREATURE_DC: там он теперь просто имя этого.
CHECK_DC = {"civilian": 10, "minor": 8, "normal": 10, "dangerous": 13, "elite": 16, "legendary": 18}
CHECK_DC_DEFAULT = 10
# Проверка против препятствия, а не существа: дверь, след, обрыв.
CHECK_DC_BASE = 12
CHECK_DC_LIMIT = (5, 30)
DC_MODIFIER_LIMIT = 10

# Боевой профиль класса угрозы: (Защита, бонус атаки, кость урона, запас маны).
# Тот же словарь, что engine.combat.PROFILES.
THREAT_PROFILE = {
    "civilian": (10, 1, "1d4", 0),
    "minor": (10, 2, "1d4", 4),
    "normal": (12, 3, "1d6+1", 8),
    "dangerous": (14, 5, "1d8+2", 12),
    "elite": (16, 7, "2d6+3", 18),
    "legendary": (18, 9, "2d8+4", 24),
}

# Опыт за победу над существом класса угрозы (engine.combat.VICTORY_XP).
VICTORY_XP = {"civilian": 5, "minor": 25, "normal": 50, "dangerous": 100, "elite": 200, "legendary": 400}

# Сколько минут занимает действие, если рассказ не назвал время сам.
# Ключи — намерения (engine/intent.py), а не команды: это нижняя граница
# «сколько это вообще может длиться», а не расписание.
DURATIONS = {
    "look": 5,
    "talk": 5,
    "search": 10,
    "travel": 60,
    "rest_short": 60,
    "rest_long": 480,
}

# Сколько монет оставляет побеждённый: (золото, серебро, медь).
# Мирный житель не оставляет ничего: он не добыча.
LOOT = {
    "civilian": (0, 0, 0),
    "minor": (0, 0, 5),
    "normal": (0, 1, 5),
    "dangerous": (1, 0, 0),
    "elite": (2, 5, 0),
    "legendary": (5, 0, 0),
}

COINS = ("gold", "silver", "copper")


def clamp_dc(value):
    """DC всегда в пределах, которые принимает карточка проверки."""
    low, high = CHECK_DC_LIMIT
    return max(low, min(high, value))


def check_dc(threat=None, modifier=0):
    """DC проверки: против существа — по классу, против препятствия — базовая.

    Поправка сцены (dc_modifier) ограничена DC_MODIFIER_LIMIT, как и в
    campaign.server_check_dc: иначе один ход мог бы увести сложность куда угодно.
    """
    base = CHECK_DC[threat] if isinstance(threat, str) and threat in CHECK_DC else CHECK_DC_BASE
    if type(modifier) is not int:
        modifier = 0
    modifier = max(-DC_MODIFIER_LIMIT, min(DC_MODIFIER_LIMIT, modifier))
    return clamp_dc(base + modifier)


def damage_dice(threat=None):
    """Кость урона существа этого класса; для неизвестного — как у normal."""
    profile = THREAT_PROFILE.get(threat) if isinstance(threat, str) else None
    return (profile or THREAT_PROFILE["normal"])[2]


def threat_defense(threat=None):
    """Защита существа этого класса — DC попадания по нему."""
    profile = THREAT_PROFILE.get(threat) if isinstance(threat, str) else None
    return (profile or THREAT_PROFILE["normal"])[0]


def duration_minutes(kind):
    """Сколько минут занимает действие этого вида; 0 — движок не знает."""
    return DURATIONS.get(kind, 0) if isinstance(kind, str) else 0


def loot_coins(threat=None):
    """(золото, серебро, медь) с побеждённого; для неизвестного — пусто."""
    return LOOT.get(threat, (0, 0, 0)) if isinstance(threat, str) else (0, 0, 0)
