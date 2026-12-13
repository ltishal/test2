"""Model providers for the narrator eval.

`OpenAIProvider` talks to a real endpoint. `ScriptedProvider` reproduces, offline, the
failure modes a real narration model actually produces (truncation, trailing commas,
stringified ints, missing protocol block). The scripted numbers say nothing about how any
real model scores — they exist so the harness can be trusted before it is pointed at one.
"""
import json
import time
from dataclasses import dataclass, field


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


def _stringify_numbers(value):
    if isinstance(value, dict):
        return {k: (str(v) if type(v) is int else _stringify_numbers(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_stringify_numbers(v) for v in value]
    return value


class ScriptedProvider:
    """Replays a labelled archetype so the harness can be validated without a key."""
    measured = False

    def __init__(self, archetype, scenario):
        self.archetype = archetype
        self.scenario = scenario

    def complete(self, messages, limit, mode):
        if mode == "extract":
            return ModelReply(*self._extract(), measured=False)
        return ModelReply(*self._narrate(), measured=False)

    def _payload(self):
        delta = self.scenario.delta
        if self.archetype == "string-numbers":
            return _dump(_stringify_numbers(delta))
        if self.archetype == "unknown-keys":
            return _dump({**delta, "bogus_key": 1})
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

    def _extract(self):
        if self.archetype == "truncated":
            # A verbose model that ran into max_tokens mid-object.
            return '{"scene": {"location": "Мост через Бр', "length"
        return self._payload(), "stop"

    def _narrate(self):
        reply = self.scenario.reply
        if self.archetype == "no-inline":
            return reply, "stop"
        if self.archetype == "truncated":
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
    "unknown-keys": "лишний ключ: соло применяет, co-op отбраковывает",
    "irrelevant": "ключи вне движка: парсится, типы верные, не меняет ничего",
    "trailing-comma": "висячая запятая: JSON не парсится ни там, ни там",
    "truncated": "обрыв по max_tokens: ретрай и StateUnavailable",
    "no-inline": "нет блока [[STATE_DELTA]] в нарративе",
}


def make_scripted(archetype, scenario):
    return ScriptedProvider(archetype, scenario)
