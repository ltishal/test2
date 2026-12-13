"""Turns used to compare narrator models.

No real saves existed when this was written (saves/parties.sqlite3 had zero rows), so the
corpus is authored: realistic state, action, narrator reply and the delta a correct model
must return. Every `expect` entry below was verified to actually apply through
engine.state.apply_state — expectations that silently do nothing (world_entities, facts
without scene grounding) are deliberately absent rather than left in to flatter the score.
"""
from copy import deepcopy
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Scenario:
    id: str
    label: str
    action: str
    reply: str
    delta: dict
    expect: dict = field(default_factory=dict)   # dotted path in state -> expected value
    note: str = ""
    overrides: dict = field(default_factory=dict)  # state adjustments this turn starts from


def base_state():
    from engine.state import DEFAULT_STATE
    state = deepcopy(DEFAULT_STATE)
    state.update({
        "name": "Руна", "race": "человек", "class": "маг", "background": "Ученица башни.",
        "hp": 12, "max_hp": 12, "level": 1, "xp": 0,
        "scene": {"location": "Тракт", "goal": ""},
        "world_minute": 480,
    })
    return state


SCENARIOS = [
    Scenario(
        "damage", "урон герою",
        "Продолжаю бой с гоблином.",
        "Гоблин разворачивается и полосует тебя когтями по предплечью. Кровь капает на пыль; "
        "ты теряешь три здоровья и отступаешь на шаг.",
        {"hp_delta": -3, "hp_event": "ты теряешь три здоровья"},
        {"hp": 9},
    ),
    Scenario(
        "heal", "лечение",
        "Выпиваю зелье лечения.",
        "Зелье горчит, но тепло разливается по телу, и порез на предплечье затягивается. "
        "Ты восстанавливаешь три здоровья.",
        {"hp_delta": 3, "hp_event": "Ты восстанавливаешь три здоровья"},
        {"hp": 12},
        overrides={"hp": 9},
        note="стартует с 9 hp: иначе hp=12 выполнялось бы и пустой дельтой",
    ),
    Scenario(
        "travel", "ход времени",
        "Иду дальше по тракту.",
        "Дорога тянется вдоль реки. Путь занимает четверть часа, и впереди показывается мост.",
        {"elapsed": {"minutes": 15, "evidence": "Путь занимает четверть часа"}},
        {"world_minute": 495},
    ),
    Scenario(
        "scene", "смена локации",
        "Перехожу мост.",
        "Ты выходишь на мост через Брод. Доски скрипят под сапогами, под перилами блестит вода.",
        {"scene": {"location": "Мост через Брод"}},
        {"scene.location": "Мост через Брод"},
    ),
    Scenario(
        "note", "запись в журнал",
        "Записываю, куда идти дальше.",
        "Ты достаёшь блокнот и записываешь: найти кузнеца в Броде до заката.",
        {"notes": [{"text": "Найти кузнеца в Броде до заката"}]},
        {"notes.#": 1},
    ),
    Scenario(
        "skill", "новый навык",
        "Тренируюсь читать следы.",
        "Ты проводишь час над отпечатками у воды и начинаешь различать, где прошёл олень, "
        "а где лиса. Ты осваиваешь Выживание.",
        {"skills": [{"name": "Выживание"}]},
        {"skills.#": 1},
    ),
    Scenario(
        "quest", "новый квест",
        "Спрашиваю кузнеца о работе.",
        "Кузнец вытирает руки о фартук: «Найди Орена, он ушёл к Броду ещё утром». "
        "Ты берёшь заказ на поиск Орена.",
        {"quests": [{"id": "q1", "name": "Долг кузнеца", "status": "активен"}]},
        {"quests.#": 1},
    ),
    Scenario(
        "noop", "ничего не изменилось",
        "Стою и слушаю тишину.",
        "Ветер шуршит камышом. Ты стоишь неподвижно, и ничего не происходит.",
        {},
        {"hp": 12, "world_minute": 480},
        note="пустая дельта законна; модель не обязана выдумывать изменения",
    ),
]


def scenario_state(scenario):
    """Base state with this scenario's start conditions applied."""
    state = base_state()
    state.update(deepcopy(scenario.overrides))
    return state


def get_path(state, path):
    """Resolve 'scene.location' or 'notes.#' (length of a list) against a state dict."""
    if path.endswith(".#"):
        value = state
        for part in path[:-2].split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return len(value) if isinstance(value, list) else None
    value = state
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value
