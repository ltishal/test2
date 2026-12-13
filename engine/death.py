"""Правило нуля хитов: что происходит с героем, когда hp дошёл до нуля.

Режим отвечает ровно на один вопрос — цена последнего удара. Он не трогает
ни Защиту, ни урон, ни сложность проверок, ни темп, ни тон повествования.
Тот же гоблин бьёт так же больно во всех трёх режимах: меняется только то,
что случается после обнуления hp.

    мягкий    — герой теряет сознание и приходит в себя. Смерти нет.
    обычный   — спасброски от смерти. Три успеха — очнулся, три провала — конец.
    жёсткий   — герой погибает. Вернуть его может только отдельное чудо.

Три решения, которые легко сделать неправильно:

1. Режим не влияет на бой. Это проверяется тестом: один и тот же бросок даёт
   одинаковую Защиту, DC и урон во всех режимах.

2. Смерть назначает движок, а не проза. В 5.4.4 это уже стоило крови на
   существах; здесь правило то же, только для героя.

3. Лечение поднимает само. Стабилизация союзником — это и есть лечение:
   отдельного «союзник сказал, что спас» нет, иначе снова верим словам.
"""
import re

SOFT = "soft"
STANDARD = "standard"
HARDCORE = "hardcore"

DEATH_SAVE_DC = 10
SOFT_WAKE_MINUTES = 10      # мягкий: очнулся сам через десять минут сцены
STABLE_WAKE_MINUTES = 60    # обычный: стабилен, очнулся через час

UNCONSCIOUS = "unconscious"
DYING = "dying"
STABLE = "stable"
DEAD = "dead"

DEATH_MODES = {
    SOFT: {
        "label": "Мягкий",
        "summary": "Герой теряет сознание, но не умирает",
        "detail": ("На нуле hp герой падает без сознания и через некоторое время "
                   "приходит в себя с 1 hp. Лечение поднимает сразу. Смерти нет."),
    },
    STANDARD: {
        "label": "Обычный",
        "summary": "Спасброски от смерти",
        "detail": ("На нуле hp герой при смерти. Каждый ход — спасбросок от смерти "
                   "(d20 против 10): три успеха — стабилизирован, три провала — погиб. "
                   "Двадцатка возвращает 1 hp, единица считается за два провала. "
                   "Союзник может стабилизировать или поднять лечением."),
    },
    HARDCORE: {
        "label": "Жёсткий",
        "summary": "Герой погибает окончательно",
        "detail": ("На нуле hp герой погибает сразу, без спасбросков. Лечение не "
                   "помогает. Вернуть его может только отдельное чудо — "
                   "воскрешение, объявленное в истории."),
    },
}

MODE_ALIASES = {
    "мягкий": SOFT, "лёгкий": SOFT, "легкий": SOFT, "soft": SOFT, "easy": SOFT,
    "обычный": STANDARD, "средний": STANDARD, "standard": STANDARD, "normal": STANDARD,
    "жёсткий": HARDCORE, "жесткий": HARDCORE, "хардкор": HARDCORE,
    "hardcore": HARDCORE, "hard": HARDCORE,
}

REVIVE_WORDS = re.compile(
    r"воскрес\w*|воскреш\w*|ожив\w*|вернул\w* к жизни|возвращ\w* к жизни",
    re.I,
)
# Отрицание перед чудом: «не возвращается к жизни», «никто не воскресил».
# Без этой проверки фраза о том, что герой НЕ встал, поднимала бы его.
NEGATION = re.compile(r"(?:\bне|\bникто\s+не|\bтак\s+и\s+не|\bбез)\s+(?:\w+\s+){0,2}$", re.I)


def normalize_death_mode(value):
    """Принимает код режима или русское слово. Неизвестное — обычный."""
    if not isinstance(value, str):
        return STANDARD
    mode = value.strip().casefold()
    if mode in DEATH_MODES:
        return mode
    return MODE_ALIASES.get(mode, STANDARD)


def death_mode_info(value):
    """Карточка режима для интерфейса: код, название, описание."""
    mode = normalize_death_mode(value)
    info = DEATH_MODES[mode]
    return {"mode": mode, **info}


def death_mode_catalog():
    """Полный список для выбора. Один и тот же порядок в интерфейсе и в промпте."""
    return [{"mode": mode, **DEATH_MODES[mode]} for mode in (SOFT, STANDARD, HARDCORE)]


# ---------------------------------------------------------------------------
# Состояние героя на нуле
# ---------------------------------------------------------------------------

def down_state(state):
    """Текущее состояние на нуле hp или None, если герой в строю."""
    value = state.get("down")
    if not isinstance(value, dict):
        return None
    if value.get("state") not in (UNCONSCIOUS, DYING, STABLE, DEAD):
        return None
    return value


def is_down(state):
    return down_state(state) is not None


def is_dead(state):
    value = down_state(state)
    return bool(value and value.get("state") == DEAD)


def is_dying(state):
    value = down_state(state)
    return bool(value and value.get("state") == DYING)


def _minute(state):
    value = state.get("world_minute")
    return value if type(value) is int and value >= 0 else 0


def _fresh(mode, minute):
    if mode == SOFT:
        return {"state": UNCONSCIOUS, "since": minute,
                "wake_at": minute + SOFT_WAKE_MINUTES, "cause": "потеря сознания"}
    if mode == HARDCORE:
        return {"state": DEAD, "since": minute, "cause": "смерть"}
    return {"state": DYING, "since": minute, "successes": 0, "failures": 0,
            "cause": "смертельные раны"}


def _wake(state, hp=1):
    """Герой встаёт: состояние снято, hp восстановлен."""
    state.pop("down", None)
    state["hp"] = max(1, min(hp, int(state.get("max_hp", 1) or 1)))
    return state


def enter_zero(state, mode=None):
    """Герой только что дошёл до нуля. Возвращает новое состояние."""
    mode = mode or normalize_death_mode(state.get("death_mode"))
    state["death_mode"] = mode
    state["down"] = _fresh(mode, _minute(state))
    return state


def damage_while_down(state, amount=1):
    """Удар по уже лежащему герою. В обычном режиме добавляет провалы."""
    down = down_state(state)
    if not down:
        return state
    if down["state"] == DYING:
        down["failures"] = min(3, int(down.get("failures", 0) or 0) + max(1, int(amount)))
        if down["failures"] >= 3:
            down["state"] = DEAD
            down["cause"] = "смертельные раны"
    elif down["state"] in (UNCONSCIOUS, STABLE):
        # Лежачего добивают. В мягком режиме он всё равно не умирает.
        if normalize_death_mode(state.get("death_mode")) == HARDCORE:
            down["state"] = DEAD
    return state


def death_save(state, total, natural):
    """Спасбросок от смерти. total — итог d20, natural — выпавшее число."""
    down = down_state(state)
    if not down or down["state"] != DYING:
        return state
    if natural == 20:
        return _wake(state, 1)
    if natural == 1:
        down["failures"] = min(3, int(down.get("failures", 0) or 0) + 2)
    elif type(total) is int and total >= DEATH_SAVE_DC:
        down["successes"] = min(3, int(down.get("successes", 0) or 0) + 1)
    else:
        down["failures"] = min(3, int(down.get("failures", 0) or 0) + 1)
    if down["failures"] >= 3:
        down["state"] = DEAD
        down["cause"] = "провал спасбросков от смерти"
    elif down["successes"] >= 3:
        down["state"] = STABLE
        down["wake_at"] = _minute(state) + STABLE_WAKE_MINUTES
    return state


def death_save_check(state):
    """Серверная проверка спасброска от смерти. Не зависит от текста мастера."""
    down = down_state(state)
    if not down or down["state"] != DYING:
        return None
    from uuid import uuid4
    return {
        "id": uuid4().hex,
        "scene_id": (state.get("scene") or {}).get("id", "") if isinstance(state.get("scene"), dict) else "",
        "kind": "save",
        "title": "Спасбросок от смерти",
        "description": ("Герой при смерти. Бросок d20: 10 и выше — успех, ниже — провал. "
                        "Три успеха стабилизируют, три провала означают смерть."),
        "target": state.get("name") or "Герой",
        "dc": DEATH_SAVE_DC,
        "expr": "1d20",
        "effect": "",
        "ability": "",
        "death_save": True,
        "successes": int(down.get("successes", 0) or 0),
        "failures": int(down.get("failures", 0) or 0),
    }


def revive(state):
    """Воскрешение: единственный путь назад из мёртвых. Требует объявленного чуда."""
    state.pop("down", None)
    state["hp"] = 1
    state["revived"] = int(state.get("revived", 0) or 0) + 1
    return state


def tick(state):
    """Время идёт: мягкий и стабильный герой приходят в себя сами."""
    down = down_state(state)
    if not down:
        return state
    wake_at = down.get("wake_at")
    if type(wake_at) is not int:
        return state
    if down["state"] not in (UNCONSCIOUS, STABLE):
        return state
    if _minute(state) >= wake_at:
        return _wake(state, 1)
    return state


def sync(state, *, result=None, revived=False):
    """Приводит состояние нуля в соответствие с hp.

    Порядок важен и был источником двух дефектов:
    сначала спасбросок, потом «мёртв», и только затем «hp > 0». Если проверять
    hp раньше смерти, зелье поднимает покойника — ровно это и случилось на стенде.
    """
    state["death_mode"] = normalize_death_mode(state.get("death_mode"))
    check = (result or {}).get("check") or {}
    if not isinstance(state.get("hp"), int):
        return state

    # 1. Спасбросок от смерти разрешается до всех остальных правил.
    if check.get("death_save") or check.get("title") == "Спасбросок от смерти":
        rolls = (result or {}).get("rolls") or []
        natural = rolls[0] if rolls and type(rolls[0]) is int else None
        if natural is not None:
            death_save(state, (result or {}).get("total"), natural)

    # hp читается ЗАНОВО: двадцатка уже могла поднять героя, и старое значение
    # вернуло бы его обратно в состояние при смерти.
    hp = state.get("hp")
    down = down_state(state)

    # 2. Мёртвого не поднимает ни лечение, ни отдых. Только revive().
    if down and down["state"] == DEAD:
        state["hp"] = 0
        return state

    # 3. Живой — в строю, любое лечение снимает состояние.
    if hp > 0:
        if down:
            state.pop("down", None)
        return state

    # 4. Только что упал.
    if down is None:
        return enter_zero(state, state["death_mode"])

    # 5. Удар по лежачему.
    if isinstance(result, dict) and result.get("success"):
        if check.get("kind") == "damage" and check.get("effect") == "hero_damage":
            damage_while_down(state, 1)
        elif check.get("kind") == "attack" and check.get("target"):
            damage_while_down(state, 1)

    state["hp"] = 0
    return tick(state)


def announced_revival(text):
    """Мастер объявил воскрешение. Нужна для перехода из мёртвых.

    Отрицание обязательно отсекается: реплика «он не возвращается к жизни»
    описывает смерть, а не чудо.
    """
    if not isinstance(text, str):
        return False
    for match in REVIVE_WORDS.finditer(text):
        before = text[max(0, match.start() - 24):match.start()]
        if NEGATION.search(before):
            continue
        return True
    return False


def status_line(state):
    """Короткая строка для листа и промпта."""
    down = down_state(state)
    if not down:
        return ""
    mode = normalize_death_mode(state.get("death_mode"))
    if down["state"] == DEAD:
        return "погиб"
    if down["state"] == DYING:
        return (f"при смерти (успехи {down.get('successes', 0)}/3, "
                f"провалы {down.get('failures', 0)}/3)")
    if down["state"] == STABLE:
        return "стабилизирован, без сознания"
    return "без сознания"


def allies_present(state):
    """Союзники рядом: живые NPC в той же локации, кроме самого героя."""
    from engine.world import key, life_state, records
    scene = state.get("scene") if isinstance(state.get("scene"), dict) else {}
    location = key(scene.get("location") or state.get("position") or "")
    hero = key(state.get("name") or "")
    found = []
    for entity in records(state):
        if entity.get("kind") != "npc":
            continue
        if life_state(entity) != "alive":
            continue
        if key(entity.get("name")) == hero:
            continue
        if location and entity.get("location") and key(entity["location"]) != location:
            continue
        found.append(entity.get("name"))
    return found


DEATH_PROMPT = """
Смерть героя.
У героя есть death_mode — это правило того, что происходит на нуле hp, и только оно.
Оно не меняет Защиту, урон, сложность проверок, темп и тон истории. Не упоминай
режим в тексте, не подстраивай под него опасность сцен и не намекай игроку,
что мир стал добрее или злее.

  мягкий   — герой падает без сознания и приходит в себя. Не описывай его смерть.
  обычный  — герой при смерти, идут спасброски от смерти. Смерть наступает
             только после третьего провала.
  жёсткий  — нулевой hp означает гибель. Описывай её прямо, без отсрочек.

Не объявляй исход сам: смотри на down в листе. Пока down отсутствует, герой
в сознании. Вернуть героя из мёртвых может только воскрешение, объявленное
в истории,— лечение мёртвого не поднимает.
"""
