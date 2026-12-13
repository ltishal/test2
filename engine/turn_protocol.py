"""Optional one-call narration protocol. Metadata never enters the visible transcript."""
import json
import re
import math

START = '[[STATE_DELTA]]'
END = '[[/STATE_DELTA]]'
DELIMITERS = {START: END, '⟦STATE_DELTA⟧': '⟦/STATE_DELTA⟧'}
MAX_DELTA_CHARS = 24000
OBJECTS = set('scene elapsed clock_end pending_check cancel_check rest_event ability_event purchase exchange resource_events stats level_upgrade'.split())
ARRAYS = set('schedule resolve_events reward_outcomes achievement_events quest_events facts npc_actions inventory inventory_remove item_transfers notes quests conditions relationships faction_clocks dc_modifier_reasons proficiencies skills abilities languages world_entities effects shop_offers blueprints'.split())
STRINGS = set('name race class background position cover weapon_in_hand hp_event'.split())
INTS = set('world_minute hp max_hp hp_delta gold silver copper dc_modifier'.split())
IGNORED = set('xp xp_next level level_pending xp_event_ids quest_xp_awards quest_xp_paid_ids level_history last_state_event_id'.split())

# Всё, что мастер вправе предложить. Список собран из четырёх наборов выше:
# поле вне его — не «новое свойство листа», а мусор из ответа.
KNOWN_FIELDS = (OBJECTS | ARRAYS | STRINGS | INTS | IGNORED) | {
    'restrained',
    # Поля листа, которые не попали в наборы выше, но писать их можно:
    # agenda строит update_agenda из schedule и resolve_events.
    'agenda',
}

# Решает сервер, а не рассказ. Мастер объявляет смерть через hp_delta, а
# состояние нуля выводит движок: иначе «На улице тихо» с {"down": {"state":
# "dead"}} убивало живого героя с 4 HP, а постороннее поле оседало в листе.
SERVER_OWNED = {
    'down', 'death_mode', 'deaths', 'rewinds', 'death_choice', 'checkpoint',
    'finished', 'fallen', 'character_setup_pending', 'last_state_event_id',
}


def validate_delta(value):
    """Check envelope and basic types; semantic checks remain in extract_state."""
    if not isinstance(value, dict):
        return None
    def safe(v, depth=0):
        if depth > 12:
            return False
        if v is None or isinstance(v, bool):
            return True
        if isinstance(v, str):
            return len(v) <= 12000
        if type(v) is int:
            return abs(v) <= 10**9
        if type(v) is float:
            return math.isfinite(v) and abs(v) <= 10**9
        if isinstance(v, list):
            return len(v) <= 100 and all(safe(x, depth+1) for x in v)
        if isinstance(v, dict):
            return len(v) <= 100 and all(isinstance(k, str) and len(k) <= 100 and safe(x, depth+1) for k,x in v.items())
        return False
    if not safe(value):
        return None
    cleaned = {}
    for key, val in value.items():
        if key in IGNORED:
            continue
        if key in OBJECTS: valid = isinstance(val, dict)
        elif key in ARRAYS: valid = isinstance(val, list)
        elif key in STRINGS: valid = isinstance(val, str)
        elif key in INTS: valid = type(val) is int
        elif key == 'restrained': valid = type(val) is bool
        else: return None
        if not valid:
            return None
        cleaned[key] = val
    return cleaned


def check_delta_types(value):
    """Type problems with KNOWN keys only, for the solo extraction path.

    validate_delta rejects the whole envelope, unknown keys included, which is right for the
    inline block. The extraction path feeds apply_state, which already ignores unknown keys
    per field and sanitises bad effect payloads — rejecting those outright would turn a
    tolerated answer into a failed turn. What must not pass is a known key with the wrong
    type: {"hp_delta": "-3"} parses as JSON, fails apply_state's `type(...) is int` check and
    changes nothing, so the turn looks successful while the damage never lands.
    """
    if not isinstance(value, dict):
        return ["ожидался объект"]
    problems = []
    for key, val in value.items():
        if key in IGNORED:
            continue
        if key in OBJECTS:
            ok, expected = isinstance(val, dict), "объект"
        elif key in ARRAYS:
            ok, expected = isinstance(val, list), "массив"
        elif key in STRINGS:
            ok, expected = isinstance(val, str), "строка"
        elif key in INTS:
            ok, expected = type(val) is int, "целое число"
        elif key == 'restrained':
            ok, expected = type(val) is bool, "true/false"
        else:
            continue
        if not ok:
            problems.append(f"{key}: ожидался {expected}, получено {type(val).__name__}")
    return problems


class DeltaStream:
    """Incrementally hide a trailing metadata block, even across chunk boundaries."""
    def __init__(self):
        self.pending = ''
        self.hidden = ''
        self.end_marker = None
        self.overflow = False

    @property
    def in_delta(self):
        return self.end_marker is not None

    def feed(self, text):
        if self.in_delta:
            self._append(text)
            return ''
        self.pending += text
        matches = [(index, marker) for marker in DELIMITERS
                   if (index := self.pending.find(marker)) >= 0]
        if matches:
            index, marker = min(matches)
            visible = self.pending[:index]
            self.end_marker = DELIMITERS[marker]
            self._append(self.pending[index + len(marker):])
            self.pending = ''
            return visible
        # Preserve only a suffix that might be the start of a marker.
        keep = max((n for marker in DELIMITERS for n in range(1, len(marker))
                    if self.pending.endswith(marker[:n])), default=0)
        visible = self.pending[:-keep] if keep else self.pending
        self.pending = self.pending[-keep:] if keep else ''
        return visible

    def _append(self, text):
        if len(self.hidden)+len(text) > MAX_DELTA_CHARS:
            self.overflow = True
        if not self.overflow:
            self.hidden += text

    def finish(self):
        # A partial marker is not story content; discard it at end of stream.
        self.pending = ''
        if not self.in_delta or self.overflow or self.hidden.count(self.end_marker) != 1:
            return None
        payload, _, trailing = self.hidden.partition(self.end_marker)
        if trailing.strip():
            return None
        try:
            return validate_delta(json.loads(payload))
        except (ValueError, RecursionError):
            return None


PROTOCOL_PROMPT = '''
ПРОТОКОЛ ХОДА: сначала пиши обычный видимый ответ мастера по всем игровым правилам.
Затем в самом конце, после повествования и карточек, добавь служебный блок:
[[STATE_DELTA]]
{...}
[[/STATE_DELTA]]
Внутри строго один JSON-объект по правилам обновления состояния ниже. Не используй Markdown вокруг JSON.
Возвращай только новые изменения, подтверждённые видимой частью текущего ответа. Если ничего не изменилось, верни {}.
Если ход сложный и не можешь надёжно сформировать полный JSON, верни null: сервер применит прежний способ обновления.
Не показывай служебные поля в повествовании. Не придумывай результат серверного броска, HP после него, опыт и уровень.
'''


WORD_PATTERN = re.compile(r"\w+")


def evidence_ok(evidence, source, *, min_words=3):
    """Улика — цитата по словам, а не по символам.

    Мастер пересказывает свою же фразу и расставляет знаки по-своему. В журнале
    12:47 улика разошлась с репликой одним знаком: «...не поднимается;» против
    «...не поднимается.». При посимвольном сравнении урон и правки исчезали молча,
    а ход выглядел успешным.

    Сравниваю последовательность слов. Порог в три слова нужен, чтобы «упал»
    не подтверждало что угодно: короткая улика совпадёт где угодно.
    """
    if not isinstance(evidence, str) or not isinstance(source, str):
        return False
    phrase = evidence.strip()
    if len(phrase) < 5:
        return False
    # Точная цитата проходит как раньше: правило только расширяет приём, никогда
    # не сужает. Иначе короткая законная улика вроде «Показан метеор.» отвалилась бы.
    if phrase in source:
        return True
    # Послабление на пунктуацию — только для составной улики. Одно слово, которое
    # пришлось сопоставлять неточно, подтвердит что угодно.
    words = WORD_PATTERN.findall(phrase)
    if len(words) < min_words:
        return False
    haystack = " " + " ".join(WORD_PATTERN.findall(source)) + " "
    return (" " + " ".join(words) + " ") in haystack


def grounded_event(evidence, latest):
    """Дословная улика из последней реплики. Порог два слова: раньше хватало
    пяти символов, и «4 урона» проходило. Сужать это до трёх слов — ломать
    законные короткие цитаты."""
    return evidence_ok(evidence, latest, min_words=2)
