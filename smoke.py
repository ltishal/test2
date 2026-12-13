"""One real model call, end to end — narration and state extraction.

Every other test in this project is offline. Nothing here has ever proved that the pinned
`openai` client, the configured endpoint and the state protocol work together against a real
model. This does, in about thirty seconds, and prints the numbers the eval cannot invent:
finish_reason, token counts and latency.

    OPENAI_API_KEY=... OPENAI_MODEL=... python smoke.py
    python smoke.py --base-url https://host/v1 --api-key K --model M

Exit code 0 means both calls returned something the engine could use.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from copy import deepcopy

ACTION = "Осматриваю повозку и прислушиваюсь к шуму за поворотом."


def _bootstrap(argv):
    """Let CLI flags configure the endpoint before app.py reads the environment."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--api-key")
    pre.add_argument("--model")
    pre.add_argument("--base-url")
    pre.add_argument("--provider")
    known, _ = pre.parse_known_args(argv)
    if known.api_key:
        os.environ["OPENAI_API_KEY"] = known.api_key
    if known.model:
        os.environ["OPENAI_MODEL"] = known.model
    if known.base_url:
        os.environ["OPENAI_BASE_URL"] = known.base_url
    if known.provider:
        os.environ["LLM_PROVIDER"] = known.provider
    # A smoke run must never end up in the corpus that measures real play.
    if not os.environ.get("TURN_JOURNAL"):
        os.environ["TURN_JOURNAL"] = os.path.join(
            tempfile.mkdtemp(prefix="smoke-journal-"), "turns.jsonl")


def _state():
    from engine.state import DEFAULT_STATE
    state = deepcopy(DEFAULT_STATE)
    state.update({"name": "Руна", "race": "человек", "class": "маг",
                  "background": "Ученица башни.", "hp": 12, "max_hp": 12,
                  "scene": {"location": "Тракт", "goal": ""}, "world_minute": 480})
    return state


def _diff(before, after, limit=12):
    keys = [key for key in set(before) | set(after) if before.get(key) != after.get(key)]
    return sorted(keys)[:limit]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    _bootstrap(argv)

    parser = argparse.ArgumentParser(description="Один реальный вызов модели")
    parser.add_argument("--limit", type=int, default=600, help="max_tokens для нарратива")
    parser.add_argument("--skip-extract", action="store_true")
    # уже применены в _bootstrap(); объявлены, чтобы argparse их не отверг
    parser.add_argument("--api-key", help=argparse.SUPPRESS)
    parser.add_argument("--model", help=argparse.SUPPRESS)
    parser.add_argument("--base-url", help=argparse.SUPPRESS)
    parser.add_argument("--provider", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    import app
    from engine.turns import prepare_narration

    print(f"ревизия   : {app.APP_REVISION}")
    print(f"провайдер : {app.PROVIDER} (выбран: {app.PROVIDER_CONFIG.source})")
    print(f"модель    : {app.MODEL}")
    print(f"extract   : {app.EXTRACT_MODEL}")
    print(f"endpoint  : {app.BASE_URL or 'https://api.openai.com/v1'}")
    print()

    state = _state()
    messages, _inline = prepare_narration(
        [{"role": "user", "content": ACTION}], state, {"content": ACTION}, None, None,
        setup_turn=False, party=None, inline_state_enabled=False,
    )
    print(f"1) нарратив — запрос {sum(len(m['content']) for m in messages)} символов")

    options = app._narration_options(messages, args.limit, False, app.CHAT_REASONING_EFFORT)
    started = time.perf_counter()
    try:
        response = app.client.chat.completions.create(**options)
    except Exception as exc:                       # noqa: BLE001
        print(f"   ОШИБКА: {type(exc).__name__}: {exc}")
        print("\nПроверьте OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL.")
        return 1
    latency = (time.perf_counter() - started) * 1000
    choice = response.choices[0]
    reply = choice.message.content or ""
    usage = getattr(response, "usage", None)
    print(f"   {latency:.0f} мс | finish_reason={getattr(choice, 'finish_reason', '?')} | "
          f"символов={len(reply)}")
    if usage is not None:
        print(f"   токены: вход={getattr(usage, 'prompt_tokens', '?')} "
              f"выход={getattr(usage, 'completion_tokens', '?')} "
              f"всего={getattr(usage, 'total_tokens', '?')}")
    else:
        print("   токены: провайдер не вернул usage")
    print(f"   начало ответа: {reply[:160]!r}")
    if not reply.strip():
        print("   ОШИБКА: пустой ответ")
        return 1
    if getattr(choice, "finish_reason", None) == "length":
        print("   ВНИМАНИЕ: ответ обрезан по лимиту — поднимите --limit")
    print()

    if args.skip_extract:
        print("2) извлечение состояния — пропущено")
        return 0

    print("2) извлечение состояния (тот самый второй вызов модели)")
    before = _state()
    turn = [{"role": "user", "content": ACTION},
            {"role": "assistant", "content": reply}]
    started = time.perf_counter()
    with app.app.app_context():
        try:
            after = app.extract_state(turn, deepcopy(before), "smoke", None, inline_delta=None)
        except Exception as exc:                   # noqa: BLE001
            print(f"   ОШИБКА: {type(exc).__name__}: {exc}")
            print("\nМастер ответил, но лист не обновился. Смотрите лог выше: там причина.")
            return 1
    latency = (time.perf_counter() - started) * 1000
    changed = _diff(before, after)
    print(f"   {latency:.0f} мс | изменилось ключей: {len(changed)}")
    print(f"   ключи: {changed or 'нет'}")
    if "hp" in changed:
        print(f"   hp: {before.get('hp')} -> {after.get('hp')}")
    if "world_minute" in changed:
        print(f"   время: {before.get('world_minute')} -> {after.get('world_minute')}")
    if app.JOURNAL is not None:
        print(f"   журнал (временный): записано {app.JOURNAL.written}, ошибок {app.JOURNAL.errors}")
    print()
    print("ГОТОВО: оба вызова прошли." if changed else
          "ГОТОВО с оговоркой: состояние не изменилось — проверьте, ожидали ли вы изменений.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
