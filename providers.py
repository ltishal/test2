"""Model providers for the narrator eval.

`OpenAIProvider` talks to a real endpoint. `ScriptedProvider` reproduces, offline, the
failure modes a real narration model actually produces (truncation, trailing commas,
stringified ints, missing protocol block). The scripted numbers say nothing about how any
real model scores — they exist so the harness can be trusted before it is pointed at one.
"""
import json
import time
from dataclasses import dataclass, field

from engine.repair import HEADER as REPAIR_HEADER, PARSE_HEADER


@dataclass
class ModelReply:
    text: str
    finish_reason: str = "stop"
    latency_ms: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    measured: bool = False

    @property
    def chars(self):
        return len(self.text)


class OpenAIProvider:
    """One endpoint, one model. Reads usage and wall time from the real call."""
    measured = True

    def __init__(self, model, api_key, base_url=None, timeout=120.0, temperature=0.0):
        from openai import OpenAI
        self.model = model
        self.temperature = temperature
        self.client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)

    def complete(self, messages, limit, mode):
        started = time.perf_counter()
        resp = self.client.chat.completions.create(
            model=self.model, messages=messages, max_tokens=limit,
            temperature=self.temperature,
        )
        latency = (time.perf_counter() - started) * 1000
        choice = resp.choices[0]
        usage = getattr(resp, "usage", None)
        return ModelReply(
            text=choice.message.content or "",
            finish_reason=getattr(choice, "finish_reason", "stop") or "stop",
            latency_ms=latency,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
            measured=True,
        )


def _dump(delta):
    return json.dumps(delta, ensure_ascii=False)


# One usable patch and two unusable ones inside the same list. The engine is expected to keep
# the first and refuse the others — the point of the archetype is that the refusal is now
# recorded instead of vanishing, not that the outcome changes.
BAD_NESTED = {
    "facts": [
        {"id": "стражник-мост", "subject": "Стражник", "detail": "Осматривает мост.", "status": "reported"},
        {"id": "улика-без-субъекта", "detail": "Запись без subject."},
        {"subject": "Безымянный", "detail": "Запись без id."},
        "вовсе не объект",
    ],
}

# What a model that understood the correction would send back. The third element of BAD_NESTED
# is not an object at all, so nothing can be repaired there — a fix that also invented a fact
# for it would be exactly the failure mode the repair brief tells the model not to produce.
REPAIRED_NESTED = {
    "facts": [
        {"id": "улика-без-субъекта", "subject": "Стражник",
         "detail": "Обронил клочок ткани у моста.", "status": "reported"},
        {"id": "безымянный", "subject": "Безымянный",
         "detail": "Запись со слов трактирщика.", "status": "reported"},
    ],
}


def _stringify_numbers(value):
    if isinstance(value, dict):
        return {k: (str(v) if type(v) is int else _stringify_numbers(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_stringify_numbers(v) for v in value]
    return value


# The second extraction budget production retries with (app._fetch_state_delta: 3200 -> 6400).
# `truncated` cuts at any budget on purpose; a real model usually finishes the object once the
# retry doubles the limit. This is the limit at which the `truncated-budget` archetype does.
TRUNCATION_FITS_AT = 6400


class ScriptedProvider:
    """Replays a labelled archetype so the harness can be validated without a key."""
    measured = False

    def __init__(self, archetype, scenario):
        self.archetype = archetype
        self.scenario = scenario

    def complete(self, messages, limit, mode):
        if mode == "extract":
            return ModelReply(*self._extract(messages, limit), measured=False)
        return ModelReply(*self._narrate(limit), measured=False)

    def _payload(self):
        delta = self.scenario.delta
        if self.archetype in ("bad-nested", "repairable"):
            return _dump({**delta, **BAD_NESTED})
        if self.archetype == "string-numbers":
            return _dump(_stringify_numbers(delta))
        if self.archetype == "inert-facts":
            # The correct delta plus a field the engine accepts and merges to nothing. Nothing
            # about this turn is broken - it is the only case that makes `inert` observable,
            # and without a witness "inert is zero" cannot be told from "inert is broken".
            return _dump({**delta, "facts": []})
        if self.archetype == "unknown-keys":
            return _dump({**delta, "bogus_key": 1})
        if self.archetype == "bad-nested":
            return _dump({**delta, **BAD_NESTED})
        if self.archetype == "irrelevant":
            # Types are fine, keys are unknown to the engine: parses, applies nothing.
            return _dump({"mana": 999, "mood": "насторожен"})
        if self.archetype == "trailing-comma":
            return _dump(delta)[:-1] + ",}" if delta else '{"hp":1,}'
        if self.archetype == "fenced":
            return "```json\n" + _dump(delta) + "\n```"
        if self.archetype == "chatty":
            return "Вот изменения листа:\n" + _dump(delta)
        return _dump(delta)

    def _extract(self, messages=(), limit=None):
        last = messages[-1].get("content", "") if messages else ""
        corrected = PARSE_HEADER in last
        if self.archetype == "format-fixable":
            # Cut off mid-object, then answers in full once told why. The second answer is not
            # better because the model tried harder - it is better because it was told what was
            # wrong, which is the whole of the change in 5.9.7.
            return (self._payload(), "stop") if corrected else (
                '{"scene": {"location": "Мост че', "length")
        if self.archetype == "numbers-fixable":
            # "-3" instead of -3, then -3 once the type is named.
            return (self._payload(), "stop") if corrected else (
                _dump(_stringify_numbers(self.scenario.delta)), "stop")
        if self.archetype == "repairable" and last.startswith(REPAIR_HEADER):
            # The corrective request is the only thing this archetype answers honestly: it
            # fixes the two elements it can and says nothing about the one that is not an object.
            return _dump(REPAIRED_NESTED), "stop"
        if self.archetype == "truncated":
            # A verbose model that ran into max_tokens mid-object.
            return '{"scene": {"location": "Мост через Бр', "length"
        if self.archetype == "truncated-budget":
            # The same cut, but only while the budget is too small: once the retry doubles it
            # (3200 -> 6400), the model finishes the object. `truncated` is the hopeless case
            # and stays at 0/8; this one answers the question that fixture could not - does
            # the second attempt's larger limit actually save the turn.
            if limit is not None and limit >= TRUNCATION_FITS_AT:
                return self._payload(), "stop"
            return '{"scene": {"location": "Мост через Бр', "length"
        return self._payload(), "stop"

    def _narrate(self, limit=None):
        reply = self.scenario.reply
        if self.archetype == "no-inline":
            return reply, "stop"
        if self.archetype == "format-fixable":
            return reply + "\n[[STATE_DELTA]]\n{\"scene\": {\"location\": \"Мост че", "length"
        if self.archetype == "numbers-fixable":
            return (reply + "\n[[STATE_DELTA]]\n" + _dump(_stringify_numbers(self.scenario.delta))
                    + "\n[[/STATE_DELTA]]", "stop")
        if self.archetype in ("truncated", "truncated-budget"):
            # Ran out of max_tokens after opening the block: the marker is never closed.
            return reply + "\n[[STATE_DELTA]]\n{\"scene\": {\"location\": \"Мост че", "length"
        if self.archetype == "trailing-comma":
            return reply + "\n[[STATE_DELTA]]\n" + self._payload() + "\n[[/STATE_DELTA]]", "stop"
        return reply + "\n[[STATE_DELTA]]\n" + self._payload() + "\n[[/STATE_DELTA]]", "stop"


SCRIPTED_ARCHETYPES = {
    "strict": "корректный ответ: валидный JSON и блок протокола",
    "fenced": "JSON в ```json-обёртке (extract-путь это терпит)",
    "chatty": "JSON с пояснением перед ним (extract-путь это терпит)",
    "string-numbers": "числа строками: парсится, но в соло молча не применяется",
    "inert-facts": "верная дельта плюс пустой facts: поле принято, слито, ничего не сдвинуло",
    "unknown-keys": "лишний ключ: соло применяет, co-op отбраковывает",
    "irrelevant": "ключи вне движка: парсится, типы верные, не меняет ничего",
    "trailing-comma": "висячая запятая: JSON не парсится ни там, ни там",
    "truncated": "обрыв по max_tokens: ретрай и StateUnavailable",
    "truncated-budget": "обрыв на 3200, на 6400 модель дописывает объект: вторая попытка с удвоенным лимитом",
    "no-inline": "нет блока [[STATE_DELTA]] в нарративе",
    "bad-nested": "внутри facts один годный элемент и три негодных: применяется годный, отказы записываются",
    "format-fixable": "обрыв по max_tokens, но на названную причину модель отвечает короче и целиком",
    "numbers-fixable": "числа строками, но на названную причину присылает честные числа",
    "repairable": "тот же брак, но на корректирующий запрос модель отвечает исправленными элементами",
}


def make_scripted(archetype, scenario):
    return ScriptedProvider(archetype, scenario)
