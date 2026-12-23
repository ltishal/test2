"""Сводка хода: движок сам читает рассказ.

Alpha 7.0.0. До неё ход целиком приносила модель: отдельным вызовом (соло) или
блоком [[STATE_DELTA]] в самой реплике (партия). Движок проверял то, что она
написала, но не решал ничего сам.

Теперь часть хода считается здесь: сколько прошло времени, сколько урона
получил герой, сколько монет он нашёл. Читается та же проза, которую видит
игрок, и собирается обычная дельта — той же формы, что присылала модель, чтобы
дальше шёл тот же apply_state с теми же проверками улик. Ничего нового не
применяется: сводка проходит через validate_delta и все правила улик.

Правило одно: в сводку попадает только то, что в рассказе сказано прямо.
«Если бы», «мог бы», пересказ старого, число в перечислении — не попадает.
Лучше ход без времени, чем ход с выдуманным временем.
"""
import re

from engine.effects import damage_from_story

# Числительные словами: рассказ пишет «проходит десять минут», а не «10 минут».
NUMERALS = {
    "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
    "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "одиннадцать": 11, "двенадцать": 12, "пятнадцать": 15, "двадцать": 20,
    "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
}

HALF_HOUR = re.compile(r"\bполчас\w*", re.I)
HOUR_UNIT = re.compile(r"\bчас(?:а|ов|у|ик)?\b", re.I)
MINUTE_UNIT = re.compile(r"\bминут\w*", re.I)
# Слово, по которому видно, что время действительно прошло, а не обсуждается.
TIME_TRIGGER = re.compile(
    r"(?:проход\w*|прошл\w*|минул\w*|спустя|длит\w*|уходит|тянется|"
    r"прожда\w*|выжида\w*|позже|потрати\w*)", re.I)

COIN_WORDS = (("золот", "gold"), ("серебр", "silver"), ("медн", "copper"), ("медяк", "copper"))
COIN_AMOUNT = re.compile(r"(?<![\w-])(\d{1,4})\s*(\w+)(?:\s+\w+)?", re.I)
# Глагол получения: монеты прибавились, а не «в кошельке десять золотых».
COIN_VERB = re.compile(
    r"\b(?:наход\w*|наш[её]л\w*|нашла\w*|получ\w*|забира\w*|забра\w*|подбира\w*|"
    r"подня\w*|отсчит\w*|прибав\w*|перепад\w*|вруча\w*|вручи\w*|да[её]т|дают|"
    r"платят|отда\w*)\b", re.I)


def _sentences(text):
    """Предложения рассказа вместе с исходной подстрокой.

    Улика должна быть дословной цитатой: движок потом сверяет её с репликой.
    Поэтому здесь не пересобираю предложение, а отдаю его кусок как есть.
    """
    start = 0
    for match in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        piece = text[start:match.start()].strip()
        if piece:
            yield piece
        start = match.end()
    tail = text[start:].strip()
    if tail:
        yield tail


def _clean(value):
    return re.sub(r"[*_`]", "", value)


def _number(word):
    word = word.casefold()
    if word.isdigit():
        return int(word)
    return NUMERALS.get(word, 0)


def duration_in(sentence):
    """Сколько минут названо в предложении; 0 — не названо."""
    clean = _clean(sentence)
    if HALF_HOUR.search(clean):
        return 30
    for unit in (HOUR_UNIT, MINUTE_UNIT):
        match = unit.search(clean)
        if not match:
            continue
        before = re.findall(r"[A-Za-zА-Яа-яЁё]+|\d+", clean[:match.start()])
        count = 1
        if before:
            candidate = _number(before[-1])
            if candidate:
                count = candidate
        return count * (60 if unit is HOUR_UNIT else 1)
    return 0


def narration_elapsed(reply):
    """{minutes, evidence} по прямой фразе о прошедшем времени; иначе None."""
    if not isinstance(reply, str) or not reply:
        return None
    for sentence in _sentences(reply):
        if not TIME_TRIGGER.search(_clean(sentence)):
            continue
        minutes = duration_in(sentence)
        if 1 <= minutes <= 43200:
            return {"minutes": minutes, "evidence": sentence}
    return None


def narration_coins(reply):
    """Сколько монет герой получил по рассказу: {'gold': 2} и т.п."""
    found = {}
    if not isinstance(reply, str) or not reply:
        return found
    for sentence in _sentences(reply):
        clean = _clean(sentence)
        if not COIN_VERB.search(clean):
            continue
        for match in COIN_AMOUNT.finditer(clean):
            amount, word = int(match.group(1)), match.group(2).casefold()
            name = next((name for stem, name in COIN_WORDS if word.startswith(stem)), None)
            if not name or not 1 <= amount <= 10000:
                continue
            if COIN_VERB.search(clean[:match.start()]):
                found[name] = found.get(name, 0) + amount
    return found


def turn_brief(state, action, reply, *, result=None):
    """Дельта, которую движок считает сам по рассказу.

    Пустой словарь — законный ответ: в этом ходу из прозы ничего не следует.
    `result` здесь не нужен: бросок движок применяет сам, раньше сводки, и
    hp_delta поверх разрешённого броска не идёт (см. _apply_hp_and_death).
    """
    state = state if isinstance(state, dict) else {}
    if not isinstance(reply, str) or not reply:
        return {}
    brief = {}
    elapsed = narration_elapsed(reply)
    if elapsed:
        brief["elapsed"] = elapsed
    damage = damage_from_story(state, action if isinstance(action, str) else "", reply)
    if damage:
        brief["hp_delta"] = -sum(entry["amount"] for entry in damage)
        brief["hp_event"] = damage[0]["evidence"]
    for name, amount in narration_coins(reply).items():
        current = state.get(name, 0)
        brief[name] = (current if type(current) is int else 0) + amount
    return brief
