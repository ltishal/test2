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
from copy import deepcopy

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


# ---------------------------------------------------------------------------
# Что делать после гибели
# ---------------------------------------------------------------------------
# Смерть решена. Остался вопрос, которого движок раньше не задавал: что дальше.
# Три исхода, и выбирает игрок — в момент гибели, а не заранее: он только что
# увидел, как умер, и решение принимает с этим знанием.

NEW_LIFE = "new_life"
REWIND = "rewind"
END = "end"

DEATH_CHOICES = {
    NEW_LIFE: {
        "label": "Новая жизнь",
        "summary": "Другой герой в том же мире",
        "detail": ("Мир, NPC, квесты и последствия остаются. Начинается другой "
                   "герой первого уровня — с пустым кошельком и без вещей."),
        "cost": "Прошлый герой остаётся в списке павших.",
    },
    REWIND: {
        "label": "Откат",
        "summary": "Вернуться к мгновению до гибели",
        "detail": ("История отматывается на один ход назад — к состоянию перед "
                   "смертельным ударом. Всё, что случилось после, стирается."),
        "cost": "Каждый откат записывается в лист.",
    },
    END: {
        "label": "Конец истории",
        "summary": "Закрыть книгу на этой странице",
        "detail": ("История заканчивается. Ходы больше не принимаются, "
                   "остаётся лист и последняя сцена."),
        "cost": "Вернуться можно только загрузкой сохранения.",
    },
}

CHOICE_ALIASES = {
    "новая жизнь": NEW_LIFE, "новый герой": NEW_LIFE, "новая": NEW_LIFE,
    "new_life": NEW_LIFE, "new": NEW_LIFE,
    "откат": REWIND, "вернуть": REWIND, "назад": REWIND, "rewind": REWIND,
    "конец": END, "конец истории": END, "финал": END, "end": END,
}

# Поля героя, которые новая жизнь сбрасывает. Мир не трогает.
HERO_RESET = {
    "name": "", "race": "", "class": "", "background": "",
    "level": 1, "xp": 0, "xp_next": 100,
    "hp": 10, "max_hp": 10, "gold": 0, "silver": 0, "copper": 0,
    "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
    "proficiencies": [], "skills": [], "abilities": [],
    "inventory": [], "conditions": [], "relationships": [],
    "dc_modifier": 0, "dc_modifier_reasons": [],
    "position": "стоит", "cover": "нет", "weapon_in_hand": "", "restrained": False,
    "level_history": [], "level_pending": 0,
}

# Следы прошлой жизни: их нельзя тащить в нового героя.
HERO_SCRUB = ("down", "death_choice", "checkpoint", "pending_check", "combat",
              "hero_form", "active_effects", "mana", "max_mana", "effect_log",
              "revived", "armor_equipped")


def normalize_choice(value):
    """Код или русское слово. Неизвестное — None, а не «новая жизнь» наугад."""
    if not isinstance(value, str):
        return None
    choice = value.strip().casefold()
    if choice in DEATH_CHOICES:
        return choice
    return CHOICE_ALIASES.get(choice)


def choice_catalog(state=None):
    """Три исхода для интерфейса. Откат помечается недоступным без снимка."""
    state = state if isinstance(state, dict) else {}
    available = checkpoint_state(state) is not None
    catalog = []
    for choice in (NEW_LIFE, REWIND, END):
        entry = {"choice": choice, **DEATH_CHOICES[choice],
                 "available": True if choice != REWIND else available}
        catalog.append(entry)
    return catalog


def death_choice_pending(state):
    """Незакрытое решение после гибели или None."""
    value = state.get("death_choice")
    if isinstance(value, dict) and value.get("pending"):
        return value
    return None


def is_finished(state):
    return isinstance(state.get("finished"), dict)


def finished_story(state):
    value = state.get("finished")
    return value if isinstance(value, dict) else None


def begin_choice(state):
    """Герой погиб окончательно — предлагаем решить, что дальше.

    Вызывается на каждом пересчёте, поэтому идемпотентна: пока решение
    не принято, оно не пересоздаётся и счётчик смертей не растёт.
    """
    if is_finished(state):
        return state
    down = down_state(state)
    if not down or down["state"] != DEAD:
        if death_choice_pending(state):
            state.pop("death_choice", None)
        return state
    if death_choice_pending(state):
        return state
    state["deaths"] = int(state.get("deaths", 0) or 0) + 1
    state["death_choice"] = {
        "pending": True,
        "since": _minute(state),
        "cause": down.get("cause") or "",
        "deaths": state["deaths"],
        "rewind_available": checkpoint_state(state) is not None,
    }
    # Мёртвый герой не может держать незавершённую проверку.
    state["pending_check"] = None
    return state


def checkpoint_state(state):
    """Снимок до смертельного удара. Есть только у тех, кто погиб после 5.4.7."""
    value = state.get("checkpoint")
    if not isinstance(value, dict):
        return None
    snapshot = value.get("state")
    if not isinstance(snapshot, dict) or type(value.get("revision")) is not int:
        return None
    return value


def capture_checkpoint(updated, previous, revision):
    """Снимает точку возврата в миг гибели.

    Именно здесь, а не каждый ход: снимок нужен только откату, и хранить
    копию состояния на каждый ход было бы дорого без пользы.
    """
    down = down_state(updated)
    if not down or down["state"] != DEAD:
        return updated
    if (down_state(previous) or {}).get("state") == DEAD:
        return updated  # умер раньше — снимок уже снят
    if is_finished(updated):
        return updated
    snapshot = {key: value for key, value in previous.items()
                if key not in ("checkpoint", "death_choice")}
    updated["checkpoint"] = {"state": deepcopy(snapshot), "revision": revision,
                             "at": _minute(updated)}
    pending = death_choice_pending(updated)
    if pending:
        pending["rewind_available"] = True
    return updated


def restore_checkpoint(state):
    """Откат: состояние и ревизия до смертельного удара.

    Режим смерти не откатывается — это выбор игрока о правилах, а не событие
    мира. Иначе откат молча возвращал бы и настройку.
    """
    value = checkpoint_state(state)
    if not value:
        return None
    restored = deepcopy(value["state"])
    restored["death_mode"] = normalize_death_mode(state.get("death_mode"))
    restored["deaths"] = int(state.get("deaths", 0) or 0)
    restored["rewinds"] = int(state.get("rewinds", 0) or 0) + 1
    restored.pop("checkpoint", None)
    restored.pop("death_choice", None)
    restored.pop("down", None)
    restored.pop("finished", None)
    restored["pending_check"] = None
    return restored, value["revision"]


def new_life(state):
    """Новая жизнь: мир остаётся, герой другой.

    Мир — это то, что пережило героя: локации, NPC, квесты, факты, время.
    Сбрасывается только лист. Отдельно сохраняем павшего: его смерть должна
    остаться в памяти кампании, иначе решение «новая жизнь» отменяет сюжет.
    """
    down = down_state(state) or {}
    fallen = state.get("fallen")
    fallen = list(fallen) if isinstance(fallen, list) else []
    fallen.append({
        "name": state.get("name") or "Безымянный",
        "class": state.get("class") or "",
        "level": state.get("level") or 1,
        "at": _minute(state),
        "cause": down.get("cause") or "смерть",
    })
    state["fallen"] = fallen[-15:]
    state["deaths"] = int(state.get("deaths", 0) or 0)
    state.update(deepcopy(HERO_RESET))
    for key in HERO_SCRUB:
        state.pop(key, None)
    # Мастер должен провести создание нового героя, а не продолжать от лица старого.
    state["character_setup_pending"] = True
    return state


def end_story(state):
    """Конец истории. Ходы после этого не принимаются."""
    down = down_state(state) or {}
    state["finished"] = {
        "at": _minute(state),
        "hero": state.get("name") or "Герой",
        "class": state.get("class") or "",
        "level": state.get("level") or 1,
        "cause": down.get("cause") or "смерть",
        "deaths": int(state.get("deaths", 0) or 0),
        "location": (state.get("scene") or {}).get("location", "")
        if isinstance(state.get("scene"), dict) else "",
    }
    state["death_mode"] = normalize_death_mode(state.get("death_mode"))
    state.pop("death_choice", None)
    state.pop("checkpoint", None)
    state["pending_check"] = None
    return state


def resolve(state, choice):
    """Проводит выбранный исход. Откат сюда не входит — ему нужна база."""
    choice = normalize_choice(choice)
    if choice is None:
        return None
    if choice == REWIND:
        return restore_checkpoint(state)
    if choice == NEW_LIFE:
        return new_life(state)
    return end_story(state)


CHOICE_PROMPT = """
Гибель героя и выбор игрока.
Когда герой погиб окончательно, исход выбирает игрок, а не рассказчик:
новая жизнь в том же мире, откат к мгновению до удара или конец истории.
Не решай за него и не описывай заранее, что случится дальше.

  В мягком и обычном режиме смерть и так редка — не подводи к ней сюжетом
  в расчёте на откат.

Чудо возвращает героя только в той же сцене, где он погиб. После того как
решение предложено, воскрешение объявлять уже нельзя.
"""
