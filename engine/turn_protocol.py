"""Optional one-call narration protocol. Metadata never enters the visible transcript."""
import json
import re
import math

from engine.death import DEATH_SAVE_TITLE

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

# Поля, которые дельта может сдвинуть. IGNORED сюда не входит намеренно: эти
# поля существуют, чтобы движок не считал их мусором, а не чтобы применить.
# Важно для отчёта: дельта с единственными такими полями не «мёртвая» — ей
# просто нечего применять.
APPLICABLE_FIELDS = KNOWN_FIELDS - IGNORED

# Решает сервер, а не рассказ. Мастер объявляет смерть через hp_delta, а
# состояние нуля выводит движок: иначе «На улице тихо» с {"down": {"state":
# "dead"}} убивало живого героя с 4 HP, а постороннее поле оседало в листе.
SERVER_OWNED = {
    'down', 'death_mode', 'deaths', 'rewinds', 'death_choice', 'checkpoint',
    # Режим истории — настройка рассказчика: её меняет игрок отдельным запросом, а не дельта.
    'story_mode',
    # Режим содержания и запись согласия на него: включает только игрок отдельным запросом.
    'content_mode', 'content_consent',
    'finished', 'fallen', 'character_setup_pending', 'last_state_event_id',
    # Репутацию считает engine/crime.py по свидетелям; мастер её не двигает.
    'reputation',
}


def _death_save_proposal(val):
    """Мастер не назначает спасбросок от смерти: это серверная карточка (флаг, DC 10)."""
    if not isinstance(val, dict):
        return False
    title = val.get("title")
    return val.get("death_save") is True or (
        isinstance(title, str) and DEATH_SAVE_TITLE.casefold() in title.casefold())


def _classify(key, val):
    """(ok, expected, numeric) for a field the engine understands; None for anything else.

    `numeric` is not decoration: a wrongly typed number is the one refusal where dropping the
    field is worse than refusing the delta. `{"hp_delta": "-3"}` parses as JSON, fails
    apply_state's `type(...) is int`, and the damage never lands while the turn reports
    success — the failure mode of alpha 5.3.3 §5.1. A non-numeric field with the wrong type
    (`{"stats": "ерунда"}` next to a good `hp_delta`) carries no consequence, so it can go.
    """
    if key in OBJECTS:
        return isinstance(val, dict), "объект", False
    if key in ARRAYS:
        return isinstance(val, list), "массив", False
    if key in STRINGS:
        return isinstance(val, str), "строка", False
    if key in INTS:
        return type(val) is int, "целое число", True
    if key == 'restrained':
        return type(val) is bool, "true/false", False
    return None


def validate_delta_report(value):
    """(delta the engine may apply, fields refused and why).

    Returns `(None, reasons)` when the answer is unusable as a whole: not an object, unsafe
    nesting, a wrongly typed number, or nothing usable left. A dict means "apply this" — and
    it may be a subset of what the model sent.

    The old rule was all-or-nothing, and it was expensive. `{"hp_delta": -3, "world_second": 30}`
    — `world_second` is written by engine.clock but never appeared in INTS — threw away the
    damage along with the unknown field, and production then paid for a second extraction call
    to recover a turn it could have finished. Same for `{"hp_delta": -3, "stats": "ерунда"}`.

    Two refusals still fail the whole delta, because both mean the answer cannot be trusted
    field by field:
      * a wrongly typed number — see _classify;
      * nothing survived — since 5.9.7 this no longer refuses the delta; see the note at the
        end of the function.
    An unknown key alone is not enough to fail the turn: inventing a field is noise, and the
    engine simply does not apply it.
    """
    if not isinstance(value, dict):
        return None, ["не объект"]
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
        return None, ["небезопасные значения или размеры"]
    cleaned, rejected, numeric_refused = {}, [], False
    for key, val in value.items():
        if key in IGNORED:
            continue
        # Fields the server owns are refused by name rather than by accident: before this
        # change they were "unknown", which cost the whole delta — including a good hp_delta.
        if key in SERVER_OWNED:
            rejected.append(f"{key}: поле сервера")
            continue
        if key == "pending_check" and _death_save_proposal(val):
            # Спасбросок от смерти — только серверная карточка (death_save_check):
            # ни флагом, ни заголовком мастер её не подменяет.
            rejected.append("pending_check: спасбросок от смерти назначает сервер")
            continue
        verdict = _classify(key, val)
        if verdict is None:
            rejected.append(f"{key}: неизвестное поле")
            continue
        ok, expected, numeric = verdict
        if not ok:
            rejected.append(f"{key}: ожидался {expected}, получено {type(val).__name__}")
            numeric_refused = numeric_refused or numeric
            continue
        cleaned[key] = val
    if numeric_refused:
        return None, rejected + ["число неверного типа — дельта ненадёжна"]
    if not cleaned and rejected:
        # Nothing survived, but nothing was wrong with it either: the model sent fields the
        # engine does not have. Refusing the whole delta here used to be the only way to keep
        # such a turn from looking like "the model said nothing" - and it cost the co-op path a
        # fallback extraction call on every one of them (8 turns, 24 calls, 0/8).
        #
        # Alpha 5.9.7 made the distinction measurable instead (`noop` in the eval summary, and
        # `inert` for fields that merge to nothing), so the block no longer has to be thrown
        # away to stay honest. An empty delta and a delta of unknown keys are both "nothing to
        # apply"; they are counted, not punished.
        return {}, rejected
    return cleaned, rejected


def validate_delta(value):
    """The delta alone, for callers that do not report. See validate_delta_report."""
    return validate_delta_report(value)[0]


def check_delta_types(value):
    """Type problems with KNOWN keys only, for the solo extraction path.

    The inline path no longer needs this shape of check: validate_delta_report drops a bad
    field and keeps the rest, and only refuses the delta when the refusal is a number or when
    nothing survives. The extraction path is different — it cannot drop a field and carry on,
    because a retry with a corrective prompt is how it recovers. So it asks for the whole list
    of wrong types at once and retries.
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


FENCE_HEAD = re.compile(r"^\s*```(?:json|JSON)?\s*")
FENCE_TAIL = re.compile(r"\s*```\s*$")


def _strip_trailing_commas(text):
    """Drop commas that stand directly before a closing bracket, outside strings.

    A comma in front of `}` or `]` means nothing in JSON and has exactly one reading: the value
    before it was the last one. Nothing is guessed about intent — unlike a number sent as a
    string, which might be a typo and might be a value the engine must not invent. That
    difference is why this happens in the parser and the other is asked for instead.

    Runs collapse by applying the same rule until it stops firing: `{1,,}` becomes `{1}`, and
    every step of that is the same unambiguous deletion. String contents are left alone, so a
    `,}` inside a fact's text survives.
    """
    if not text or ("}" not in text and "]" not in text):
        return text, False
    changed_any = False
    while True:
        out, changed = [], False
        in_string = escape = False
        index, size = 0, len(text)
        while index < size:
            char = text[index]
            if in_string:
                out.append(char)
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                index += 1
                continue
            if char == '"':
                in_string = True
            elif char == ",":
                look = index + 1
                while look < size and text[look] in " \t\r\n":
                    look += 1
                if look < size and text[look] in "}]":
                    changed = True
                    index += 1                  # drop the comma, keep the whitespace
                    continue
            out.append(char)
            index += 1
        if not changed:
            return text, changed_any
        text, changed_any = "".join(out), True


def payload_json(body):
    """Parse a delta payload. Returns (value, needed_cleaning). The one parser in the system.

    Three copies of this existed — inline, solo and the harness — and they drifted apart the
    way copies do: a fence was tolerated by two of them, a trailing comma by none, and every
    difference had to be discovered twice, once per path, from a failed measurement.

    The markers already delimit the block, so a markdown fence inside them, or a sentence of
    throat-clearing before the object, is decoration rather than content. Refusing it was
    expensive: production throws the whole inline delta away, pays for a second extraction
    call, and the turn takes twice as long. Measured on the `fenced` and `chatty` archetypes,
    that was 0 of 8 turns surviving on the inline path and 16 wasted calls per 8 turns.

    This is not laxity about the contract — a body with braces in the wrong place still fails,
    a block with a second marker inside still fails, text after the closing marker still fails.
    It only stops counting presentation, and one unambiguous typo, as a protocol error.
    """
    text = (body or "").strip()
    cleaned = False
    stripped = FENCE_TAIL.sub("", FENCE_HEAD.sub("", text))
    if stripped != text:
        text, cleaned = stripped, True
    try:
        return json.loads(text), cleaned
    except (ValueError, RecursionError) as error:
        first = error

    candidate = text
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidate = text[start:end + 1]
        if candidate != text:
            cleaned = True
        try:
            return json.loads(candidate), cleaned
        except (ValueError, RecursionError) as error:
            first = error

    fixed, changed = _strip_trailing_commas(candidate)
    if changed:
        try:
            return json.loads(fixed), True
        except (ValueError, RecursionError) as error:
            first = error
    raise first


class DeltaStream:
    """Incrementally hide a trailing metadata block, even across chunk boundaries.

    `rejected` and `reason` record why a block was not accepted. Without them a failed turn is
    indistinguishable from a model that simply said nothing useful, which is how the inline
    path hid its own costs.
    """
    def __init__(self):
        self.pending = ''
        self.hidden = ''
        self.end_marker = None
        self.overflow = False
        self.rejected = []
        self.reason = ''
        self.cleaned = False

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
        self.rejected, self.reason = [], ''
        self.cleaned = False
        if not self.in_delta:
            self.reason = 'блока нет'
            return None
        if self.overflow or self.hidden.count(self.end_marker) != 1:
            self.reason = 'блок больше предела или границы не совпадают'
            return None
        payload, _, trailing = self.hidden.partition(self.end_marker)
        if trailing.strip():
            self.reason = 'текст после блока'
            return None
        try:
            raw, self.cleaned = payload_json(payload)
        except (ValueError, RecursionError):
            self.reason = 'JSON не разбирается'
            return None
        delta, rejected = validate_delta_report(raw)
        self.rejected = rejected
        if delta is None:
            self.reason = 'отклонён: ' + ('; '.join(rejected[:3]) or 'конверт')
        return delta


PROTOCOL_PROMPT = '''
ПРОТОКОЛ ХОДА: сначала пиши обычный видимый ответ мастера по всем игровым правилам.
Затем в самом конце, после повествования и карточек, добавь служебный блок:
[[STATE_DELTA]]
{...}
[[/STATE_DELTA]]
Внутри строго один JSON-объект по правилам обновления состояния ниже.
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
