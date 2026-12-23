"""Память кампании без обращения к модели.

Резюме прошлого раньше писала та же модель, что ведёт рассказ: отдельный
вызов `stage="summary"` раз в несколько ходов (app._refresh_summary). Это
платный запрос за пересказ того, что движок уже зафиксировал.

Здесь выжимка собирается детерминированно: из свёрнутого куска истории
берутся действие игрока и первая фраза ответа мастера, длинное режется.
Ноль запросов, ноль токенов, одинаковый результат на одинаковой истории.

Формат строки: «Игрок: … → Мастер: …». Свежие строки важнее старых: при
переполнении лимита выбрасываются самые древние, а не самые длинные.
"""

import re

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
_SPACES = re.compile(r"\s+")


def _one_line(text):
    return _SPACES.sub(" ", str(text or "")).strip()


def cut(text, limit):
    """Обрезать по границе слова и пометить обрез многоточием."""
    text = _one_line(text)
    if len(text) <= limit:
        return text
    head = text[:limit].rstrip()
    if " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:—–-") + "…"


def _reply(text, limit):
    first = _SENTENCE_END.split(_one_line(text), 1)[0]
    return cut(first if 25 <= len(first) <= limit else text, limit)


def digest(messages, *, max_chars=1200, action_chars=110, reply_chars=180):
    """Выжимка из свёрнутых реплик: «Игрок: … → Мастер: …».

    `max_chars` режет выжимку с конца списка (старые ходы уходят первыми),
    поэтому последние события всегда на месте.
    """
    lines, pending = [], ""
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        text = _one_line(message.get("content"))
        if not text:
            continue
        if role == "user":
            pending = cut(text, action_chars)
        elif role == "assistant":
            reply = _reply(text, reply_chars)
            if pending:
                lines.append(f"Игрок: {pending} → Мастер: {reply}")
                pending = ""
            else:
                lines.append(f"Мастер: {reply}")
    kept, used = [], 0
    for line in reversed(lines):
        extra = len(line) + (1 if kept else 0)
        if used + extra > max_chars:
            break
        kept.append(line)
        used += extra
    kept.reverse()
    return "\n".join(kept)


def fold(previous, messages, *, max_chars=1600, **kwargs):
    """previous + свежая выжимка; при переполнении уходят самые старые строки."""
    previous = (previous or "").strip()
    fresh = digest(messages, max_chars=max_chars, **kwargs)
    text = "\n".join(part for part in (previous, fresh) if part)
    if len(text) <= max_chars:
        return text
    lines = text.splitlines()
    while len(lines) > 1 and sum(len(line) + 1 for line in lines) > max_chars:
        lines.pop(0)
    return "\n".join(lines).strip()
