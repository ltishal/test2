"""Narrator model eval: does a candidate model produce state updates the engine can use?

Two paths are measured, because production really has two:
  extract — solo play. `apply_state` asks a second call for a JSON delta (app._fetch_state_delta).
  inline  — co-op. The delta rides inside the narration between [[STATE_DELTA]] markers.

Usage:
  python -m eval.run --provider scripted
  python -m eval.run --provider openai --model M --api-key K [--base-url U] [--paths extract,inline]
"""
import argparse
import json
import sys
import time
from copy import deepcopy
from pathlib import Path

from engine.state import StateUnavailable, apply_state
from engine.turn_protocol import DeltaStream, check_delta_types

from eval.corpus import SCENARIOS, get_path, scenario_state, scenarios_from_journal
from eval.providers import SCRIPTED_ARCHETYPES, OpenAIProvider, make_scripted

# Mirrors app._fetch_state_delta: two attempts, first at 3200 completion tokens.
EXTRACT_LIMITS = (3200, 6400)
CHUNK = 37  # feed the narrator stream in small pieces to exercise marker boundaries


def parse_json_payload(text):
    """Same tolerance as app.clean_json: strip fences, take the outermost {...}."""
    import re
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Нет JSON")
    return json.loads(text[start:end + 1])


def _record(scenario, path, label):
    return {"scenario": scenario.id, "label": scenario.label, "path": path, "provider": label,
            "protocol_ok": False, "applied_ok": False, "silent": False, "error": None,
            "attempts": 0, "finish_reasons": [], "latency_ms": 0.0,
            "prompt_tokens": None, "completion_tokens": None, "mismatch": {}}


def _compare(before, after, scenario):
    """Exact expectations where we know the answer, effect expectations where we do not."""
    bad = {}
    for path, want in scenario.expect.items():
        got = get_path(after, path)
        if got != want:
            bad[path] = {"want": want, "got": got}
    if scenario.expect_changed:
        moved = [key for key in scenario.expect_changed if before.get(key) != after.get(key)]
        if not moved:
            bad["effect"] = {"want": sorted(scenario.expect_changed), "got": []}
    return bad


def measure_extract(scenario, provider, label):
    """Solo path: apply_state calls our fetch, exactly as it calls the real one."""
    rec = _record(scenario, "extract", label)
    calls = []

    def fetch(turn_id, state_messages, is_setup):
        for attempt, limit in enumerate(EXTRACT_LIMITS, start=1):
            rec["attempts"] = attempt
            reply = provider.complete(state_messages, limit, "extract")
            calls.append(reply)
            rec["finish_reasons"].append(reply.finish_reason)
            rec["latency_ms"] += reply.latency_ms
            if reply.measured:
                rec["prompt_tokens"] = (rec["prompt_tokens"] or 0) + (reply.prompt_tokens or 0)
                rec["completion_tokens"] = (rec["completion_tokens"] or 0) + (reply.completion_tokens or 0)
            try:
                # Production treats a length-truncated answer as a failed attempt.
                if reply.finish_reason == "length":
                    raise ValueError("обрезано по лимиту")
                data = parse_json_payload(reply.text)
                if not isinstance(data, dict):
                    raise ValueError("не объект")
                # Mirror production: wrong types on known keys are retried, not applied.
                problems = check_delta_types(data)
                if problems:
                    raise ValueError("типы: " + "; ".join(problems[:2]))
                rec["protocol_ok"] = True
                return data
            except (ValueError, json.JSONDecodeError) as exc:
                rec["error"] = f"{type(exc).__name__}: {exc}"
                if attempt == len(EXTRACT_LIMITS):
                    raise StateUnavailable("изменения листа не удалось прочитать") from exc

    messages = [{"role": "user", "content": scenario.action},
                {"role": "assistant", "content": scenario.reply}]
    start = scenario_state(scenario)
    try:
        state = apply_state(messages, deepcopy(start), "eval", None, fetch_delta=fetch)
    except StateUnavailable as exc:
        rec["error"] = rec["error"] or str(exc)
        return rec
    except Exception as exc:                      # noqa: BLE001 - a crash is a finding
        rec["error"] = f"{type(exc).__name__}: {exc}"
        return rec
    rec["mismatch"] = _compare(start, state, scenario)
    rec["applied_ok"] = not rec["mismatch"]
    rec["silent"] = rec["protocol_ok"] and not rec["applied_ok"]
    return rec


def build_narration_messages(scenario):
    """Production only enables the inline block for co-op turns, so ask for a party turn."""
    from engine.turns import prepare_narration
    state = scenario_state(scenario)
    messages, inline = prepare_narration(
        [{"role": "user", "content": scenario.action}], state,
        {"content": scenario.action}, None, None,
        setup_turn=False, party={"id": "eval", "revision": 1}, inline_state_enabled=True,
    )
    return messages, state, inline


def measure_inline(scenario, provider, label):
    """Co-op path: the delta has to survive a streamed narration with markers."""
    rec = _record(scenario, "inline", label)
    try:
        messages, _state, inline = build_narration_messages(scenario)
    except Exception as exc:                      # noqa: BLE001
        rec["error"] = f"prompt build failed: {type(exc).__name__}: {exc}"
        return rec
    if not inline:
        rec["error"] = "production не включает inline-блок для этого хода"
        return rec

    rec["attempts"] = 1
    reply = provider.complete(messages, 2300, "narrate")
    rec["finish_reasons"].append(reply.finish_reason)
    rec["latency_ms"] += reply.latency_ms
    if reply.measured:
        rec["prompt_tokens"] = reply.prompt_tokens
        rec["completion_tokens"] = reply.completion_tokens

    stream = DeltaStream()
    for index in range(0, len(reply.text), CHUNK):
        stream.feed(reply.text[index:index + CHUNK])
    found = stream.in_delta
    delta = stream.finish() if reply.finish_reason != "length" else None
    rec["protocol_ok"] = delta is not None
    rec["block_found"] = found
    if not found:
        rec["error"] = "блок [[STATE_DELTA]] отсутствует"
    elif delta is None:
        rec["error"] = "блок есть, но отклонён (JSON или validate_delta)"
    if delta is None:
        # Production falls back to a second extraction call here, so the turn still
        # completes — at the price of an extra model call. Record that, do not fake a pass.
        rec["fallback_to_extract"] = True
        return rec

    start = scenario_state(scenario)
    try:
        state = apply_state(
            [{"role": "user", "content": scenario.action},
             {"role": "assistant", "content": reply.text}],
            deepcopy(start), "eval", None, inline_delta=delta,
            fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("fetch не должен вызываться")),
        )
    except StateUnavailable as exc:
        rec["error"] = rec["error"] or str(exc)
        return rec
    except Exception as exc:                      # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {exc}"
        return rec
    rec["mismatch"] = _compare(start, state, scenario)
    rec["applied_ok"] = not rec["mismatch"]
    rec["silent"] = rec["protocol_ok"] and not rec["applied_ok"]
    return rec


def run(scenarios, provider_factory, label, paths, only=None):
    rows = []
    for scenario in scenarios:
        if only and scenario.id not in only:
            continue
        for path in paths:
            provider = provider_factory(scenario)
            run_one = measure_extract if path == "extract" else measure_inline
            started = time.perf_counter()
            rec = run_one(scenario, provider, label)
            rec["wall_ms"] = (time.perf_counter() - started) * 1000
            rows.append(rec)
    return rows


def summarise(rows, paths):
    out = {}
    for path in paths:
        subset = [r for r in rows if r["path"] == path]
        if not subset:
            continue
        out[path] = {
            "turns": len(subset),
            "protocol_ok": sum(r["protocol_ok"] for r in subset),
            "applied_ok": sum(r["applied_ok"] for r in subset),
            "silent": sum(r["silent"] for r in subset),
            "failed": sum(not r["applied_ok"] for r in subset),
            "fallback": sum(bool(r.get("fallback_to_extract")) for r in subset),
            "extract_calls": sum(r["attempts"] for r in subset),
        }
    return out


def render(rows, summary, title, note):
    lines = [f"# {title}", "", note, ""]
    lines += ["## Сводка", "",
              "| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | провал | fallback | вызовов модели |",
              "|---|---|---|---|---|---|---|---|"]
    for path, s in summary.items():
        lines.append(f"| {path} | {s['turns']} | {s['protocol_ok']}/{s['turns']} | "
                     f"{s['applied_ok']}/{s['turns']} | {s['silent']} | {s['failed']} | "
                     f"{s['fallback']} | {s['extract_calls']} |")
    lines += ["", "## По ходам", "",
              "| ход | путь | протокол | применилось | вызовов | finish | ошибка |",
              "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['scenario']} | {r['path']} | {'да' if r['protocol_ok'] else 'нет'} | "
                     f"{'да' if r['applied_ok'] else 'нет'} | {r['attempts']} | "
                     f"{','.join(r['finish_reasons']) or '—'} | {(r['error'] or '')[:60]} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Narrator model eval")
    ap.add_argument("--provider", choices=["scripted", "openai"], default="scripted")
    ap.add_argument("--model")
    ap.add_argument("--api-key")
    ap.add_argument("--base-url")
    ap.add_argument("--paths", default="extract,inline")
    ap.add_argument("--only", default="")
    ap.add_argument("--archetypes", default=",".join(SCRIPTED_ARCHETYPES))
    ap.add_argument("--out", default="")
    ap.add_argument("--from-log", default="",
                    help="брать ходы из журнала реальной игры (saves/turns.jsonl)")
    ap.add_argument("--log-limit", type=int, default=200)
    args = ap.parse_args(argv)

    paths = [p.strip() for p in args.paths.split(",") if p.strip()]
    only = {s.strip() for s in args.only.split(",") if s.strip()} or None

    scenarios = SCENARIOS
    if args.from_log:
        # The usual mistake is a wrong path (file still in Downloads), not a bad journal.
        # Say which of the two it is instead of blaming the contents.
        from pathlib import Path as _Path
        if not _Path(args.from_log).is_file():
            ap.error(f"файл журнала не найден: {args.from_log}\n"
                     f"  Укажите путь к turns.jsonl. Если скачали через браузер, файл лежит "
                     f"в папке загрузок — перенесите его в папку проекта.")
        scenarios = scenarios_from_journal(args.from_log, limit=args.log_limit)
        if not scenarios:
            ap.error(f"в журнале {args.from_log!r} нет пригодных ходов "
                     f"(нужны действие, ответ мастера и непустой эффект дельты)")
        print(f"# ходов из журнала: {len(scenarios)}\n")

    if args.provider == "scripted":
        note = ("Офлайн-прогон на scripted-провайдере: проверяет сам харнесс и показывает, "
                "как выглядит каждая поломка. Цифры НЕ описывают ни одну реальную модель."
                + (" Ходы взяты из журнала реальной игры." if args.from_log else ""))
        blocks, all_rows, all_summary = [], [], {}
        for archetype in [a.strip() for a in args.archetypes.split(",") if a.strip()]:
            rows = run(scenarios, lambda sc, a=archetype: make_scripted(a, sc), archetype, paths, only)
            summary = summarise(rows, paths)
            blocks.append(render(rows, summary, f"alpha — архетип `{archetype}`",
                                 f"{SCRIPTED_ARCHETYPES.get(archetype, '')}\n\n{note}"))
            all_rows.extend(rows)
            all_summary[archetype] = summary
        text = "\n".join(blocks)
        payload = {"provider": "scripted", "paths": paths,
                   "archetypes": SCRIPTED_ARCHETYPES, "summary": all_summary, "rows": all_rows}
    else:
        if not (args.model and args.api_key):
            ap.error("для --provider openai нужны --model и --api-key")
        note = (f"Реальный прогон: модель `{args.model}`"
                f"{', endpoint ' + args.base_url if args.base_url else ''}. "
                "Токены и задержки измерены по факту."
                + (" Ходы взяты из реальной игры: ожидается эффект дельты, а не точные значения."
                   if args.from_log else ""))
        rows = run(scenarios, lambda sc: OpenAIProvider(args.model, args.api_key, args.base_url),
                   args.model, paths, only)
        text = render(rows, summarise(rows, paths), f"eval — {args.model}", note)
        payload = {"provider": "openai", "model": args.model, "rows": rows}

    print(text)
    if args.out:
        out = Path(args.out)
        out.with_suffix(".md").write_text(text, encoding="utf-8")
        out.with_suffix(".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"отчёты: {out.with_suffix('.md')}, {out.with_suffix('.json')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
