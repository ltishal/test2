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

from engine import repair
from engine.rejections import Rejections
from engine.state import StateUnavailable, apply_state
from engine.journal import inert_fields, refused_fields
from engine.turn_protocol import (APPLICABLE_FIELDS, DeltaStream, check_delta_types,
                                  payload_json)

from eval.corpus import SCENARIOS, get_path, scenario_state, scenarios_from_journal
from eval.providers import SCRIPTED_ARCHETYPES, OpenAIProvider, make_scripted

# Mirrors app._fetch_state_delta: two attempts, first at 3200 completion tokens.
EXTRACT_LIMITS = (3200, 6400)
CHUNK = 37  # feed the narrator stream in small pieces to exercise marker boundaries


def parse_json_payload(text):
    """The parser production uses — imported, not re-implemented.

    It was a copy, and the copy disagreed with production on the same inputs, which is the
    quietest way for a harness to be wrong: it measures tolerance production does not have.
    """
    return payload_json(text)[0]


def retry_request(state_messages, problem):
    """The second extraction attempt, shaped like production's.

    app._fetch_state_delta keeps two messages and appends the brief to the same user turn:
    [system, user(state + "\\n" + parse_brief)]. The harness asked [system, user, user(brief)]
    instead - a different request than the one being measured. Scripted archetypes only look
    for the header inside the last message, so the gap cost nothing offline and would have
    skewed a live run, where the request shape is the thing the model answers.
    """
    return [state_messages[0], {
        "role": "user",
        "content": state_messages[-1]["content"] + "\n" + repair.parse_brief(problem),
    }]


def _standalone_fetch(provider, rec):
    """A corrective call the harness makes itself, for the path that has no fetch of its own.

    Co-op has no extraction closure to reuse: the delta rode inside the narration, so the retry
    is a plain extraction call. That is what production pays too, and it is counted as such.
    """
    def ask(_turn_id, msgs, _is_setup):
        reply = provider.complete(msgs, EXTRACT_LIMITS[0], "extract")
        rec["finish_reasons"].append(reply.finish_reason)
        rec["latency_ms"] += reply.latency_ms
        try:
            data = parse_json_payload(reply.text)
        except (ValueError, json.JSONDecodeError):
            return None
        return None if check_delta_types(data) else data

    return ask


def _list_sizes(state):
    """Lengths of the append-only lists a repair can grow. Updates in place are invisible here."""
    return {field: len(state.get(field) or []) for field in ("facts", "quests")}


def _repair(start, state, messages, refusals, fetch, rec):
    """Same corrective retry production makes, counted the way a refusal is counted.

    The return value is elements, not fields: "16 recovered out of 24 refused" is a sentence,
    and "8 areas recovered" is a number someone has to decode.
    """
    before = _list_sizes(state)

    def ask(msgs):
        rec["repair_calls"] = rec.get("repair_calls", 0) + 1
        return fetch("repair", msgs, False)

    fields = repair.attempt(state, messages, refusals, ask,
                            latest=messages[-1].get("content", ""))
    rec["repair_fields"] = list(fields)
    after = _list_sizes(state)
    return sum(max(0, after[field] - before[field]) for field in after)


def _classify_effect(rec):
    """Tell a dead delta apart from a turn with nothing to do.

    `silent = protocol_ok and not applied_ok` counted two unrelated things as one defect: a
    delta the engine could not apply, and a delta that carried only fields the engine never
    applies. The `irrelevant` archetype sends `mana`/`mood`, and seven of its eight turns were
    scored as dead deltas — a bug in the ruler, not in the engine. Only the first is a finding,
    so it is the only one called `silent` now.
    """
    delta = rec.get("delta")
    rec["applicable"] = sorted(set(delta) & APPLICABLE_FIELDS) if isinstance(delta, dict) else []
    rec["noop"] = bool(rec["protocol_ok"]) and not rec["applicable"]
    rec["silent"] = (bool(rec["protocol_ok"]) and bool(rec["applicable"])
                     and not rec["applied_ok"])


def _record(scenario, path, label):
    return {"scenario": scenario.id, "label": scenario.label, "path": path, "provider": label,
            "protocol_ok": False, "applied_ok": False, "silent": False, "error": None,
            "attempts": 0, "finish_reasons": [], "latency_ms": 0.0,
            "prompt_tokens": None, "completion_tokens": None, "mismatch": {},
            # The delta the engine actually received, so "nothing applied" can be told apart
            # from "nothing to apply". See _classify_effect.
            "delta": None, "applicable": [], "noop": False, "repaired": [],
            "inert": [], "repair_calls": 0,
            "diagnostic": bool(getattr(scenario, "diagnostic", False)),
            # Calls production adds after a rejected inline block. Kept apart from `attempts`,
            # which counts calls this harness actually made.
            "fallback_calls": 0,
            # State keys the candidate's delta moved, by the journal's own definition.
            # None means "could not tell", not "moved nothing".
            "moved": None,
            # Fields validate_delta refused out of the inline block, and why it was dropped.
            "rejected": [], "reject_reason": None,
            # Nested elements apply_state refused to merge: facts[2], quests[0], ...
            "nested": []}


def delta_moved(messages, before, after):
    """State keys the delta moved, measured the way app._delta_effect measures them.

    A diagnostic turn has no expectation, so `applied_ok` is vacuously true for it and says
    nothing. Replaying the same turn with an empty delta gives the state it would have had if
    the model had stayed silent; whatever differs from that baseline is the delta's own work.
    Reusing the journal's definition is what makes the two numbers comparable.
    """
    try:
        baseline = apply_state(deepcopy(messages), deepcopy(before), None, None,
                               inline_delta={}, fetch_delta=lambda *_a: {})
    except Exception:                             # noqa: BLE001
        return None
    return sorted(key for key in set(baseline) | set(after)
                  if baseline.get(key) != after.get(key))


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
        problem = ""                   # what the first attempt got wrong, quoted in the second
        for attempt, limit in enumerate(EXTRACT_LIMITS, start=1):
            rec["attempts"] = attempt
            request = state_messages
            if attempt > 1:
                # Production names the failure instead of repeating the request verbatim; the
                # harness has to do the same or it measures a retry production no longer makes.
                request = retry_request(state_messages, problem)
            reply = provider.complete(request, limit, "extract")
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
                # apply_state fills the delta in place while merging, so a reference would
                # later read as a delta the model never sent. See app._capturing_fetch.
                rec["delta"] = deepcopy(data)
                return data
            except (ValueError, json.JSONDecodeError) as exc:
                problem = str(exc)
                rec["error"] = f"{type(exc).__name__}: {exc}"
                if attempt == len(EXTRACT_LIMITS):
                    raise StateUnavailable("изменения листа не удалось прочитать") from exc

    messages = [{"role": "user", "content": scenario.action},
                {"role": "assistant", "content": scenario.reply}]
    start = scenario_state(scenario)
    refusals = Rejections()
    try:
        state = apply_state(messages, deepcopy(start), "eval", None, fetch_delta=fetch,
                            rejected=refusals)
    except StateUnavailable as exc:
        rec["error"] = rec["error"] or str(exc)
        return rec
    except Exception as exc:                      # noqa: BLE001 - a crash is a finding
        rec["error"] = f"{type(exc).__name__}: {exc}"
        return rec
    if refusals.fields() and rec.get("delta") is not None:
        rec["repaired"] = _repair(start, state, messages, refusals, fetch, rec)
    rec["nested"] = refusals.entries()
    rec["mismatch"] = _compare(start, state, scenario)
    rec["applied_ok"] = not rec["mismatch"]
    _classify_effect(rec)
    rec["inert"] = inert_fields(rec.get("delta"), start, state, refused_fields(rec.get("nested")))
    if rec["diagnostic"] and rec["protocol_ok"]:
        rec["moved"] = delta_moved(messages, start, state)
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


def _unused_fallback_recovers(provider, turn_messages):
    """(Superseded in 5.9.8 by _fallback_state; kept only until the next diff clears it.)

    The cost of the fallback was already counted; whether it *worked* was never asked, so the
    inline table read "0/8" as "the turn was lost" when production would have recovered it.
    Since 5.9.7 the retry names its failure, and an unreadable block is no longer the same
    event as a lost turn.

    The context is the turn's own messages rather than the extraction prompt apply_state would
    build. For the scripted archetypes that is exact - they branch on the correction line - and
    for a real model it is a proxy, which is why the result is reported apart from `applied_ok`
    instead of replacing it.
    """
    problem = ""
    for attempt, limit in enumerate(EXTRACT_LIMITS, start=1):
        request = turn_messages if attempt == 1 else [
            *turn_messages, {"role": "user", "content": repair.parse_brief(problem)}]
        reply = provider.complete(request, limit, "extract")
        try:
            if reply.finish_reason == "length":
                raise ValueError("обрезано по лимиту")
            data = parse_json_payload(reply.text)
            if not isinstance(data, dict):
                raise ValueError("не объект")
            if check_delta_types(data):
                raise ValueError("типы: " + "; ".join(check_delta_types(data)[:2]))
            return True
        except (ValueError, json.JSONDecodeError) as exc:
            problem = str(exc)
    return False


def _fallback_state(scenario, provider, rec, reply_text):
    """Run the turn the way production recovers it: no inline block, extraction with retries.

    The earlier version asked the provider directly with the turn's own messages and reported
    whether *some* delta came back. That was a proxy wearing a measurement's clothes:
    apply_state builds an entirely different request for extraction — current state, protocol
    rules, the action and the reply — and since 5.9.7 the retry names its own failure, so the
    shape of the request decides the answer. A number measured on another prompt is not a
    measurement of this path.

    So the fallback is executed, not estimated: apply_state is called again with
    inline_delta=None, exactly as the route does when the block is missing or refused. The
    resulting state is the one the player would really get.

    Returns (start, state, delta, refusals) or None when nothing could be recovered.
    """
    start = scenario_state(scenario)
    turn_messages = [{"role": "user", "content": scenario.action},
                     {"role": "assistant", "content": reply_text}]
    fetched = {}
    attempts = []

    def fetch(_turn_id, state_messages, _is_setup):
        problem = ""
        for limit in EXTRACT_LIMITS:
            attempts.append(limit)
            request = state_messages if not problem else retry_request(state_messages, problem)
            reply = provider.complete(request, limit, "extract")
            rec["finish_reasons"].append(reply.finish_reason)
            try:
                if reply.finish_reason == "length":
                    raise ValueError("обрезано по лимиту")
                data = parse_json_payload(reply.text)
                if not isinstance(data, dict):
                    raise ValueError("не объект")
                wrong = check_delta_types(data)
                if wrong:
                    raise ValueError("типы: " + "; ".join(wrong[:2]))
                fetched["delta"] = deepcopy(data)
                return data
            except (ValueError, json.JSONDecodeError) as exc:
                problem = str(exc)
        raise StateUnavailable("фолбэк не восстановил дельту")

    refusals = Rejections()
    try:
        state = apply_state(turn_messages, deepcopy(start), "eval", None, inline_delta=None,
                            fetch_delta=fetch, rejected=refusals)
    except StateUnavailable:
        rec["fallback_calls"] = len(attempts)
        return None
    except Exception as exc:                      # noqa: BLE001 - a crash is a finding
        rec["fallback_calls"] = len(attempts)
        rec["error"] = f"{type(exc).__name__}: {exc}"
        return None
    rec["fallback_calls"] = len(attempts)
    return start, state, fetched.get("delta"), refusals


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
    if reply.finish_reason == "length":
        delta = None
        stream.reason = "обрыв по лимиту"
    else:
        delta = stream.finish()
    rec["protocol_ok"] = delta is not None
    rec["delta"] = deepcopy(delta)
    rec["block_found"] = found
    rec["rejected"] = list(stream.rejected)
    rec["reject_reason"] = stream.reason or None
    if not found:
        rec["error"] = "блок [[STATE_DELTA]] отсутствует"
    elif delta is None:
        rec["error"] = f"блок есть, но отклонён: {stream.reason or 'причина неизвестна'}"
    if delta is None:
        # Production falls back to extraction here, so the turn still completes — at the price
        # of more model calls, not one. Counting only the narration call made the fallback look
        # free; counting it without running it made the recovery look hypothetical.
        rec["fallback_to_extract"] = True
        recovered = _fallback_state(scenario, provider, rec, reply.text)
        rec["fallback_delta_ok"] = recovered is not None
        if recovered is None:
            _classify_effect(rec)
            return rec
        start, state, fetched, refusals = recovered
        # `applied_ok` here answers the question the player cares about: did this turn's state
        # end up right, including the recovery production would have performed? `protocol_ok`
        # stays False — the block itself was not usable, and that is a separate fact.
        rec["mismatch"] = _compare(start, state, scenario)
        rec["applied_ok"] = not rec["mismatch"]
        rec["recovered_delta"] = fetched
        _classify_effect(rec)
        rec["inert"] = inert_fields(fetched, start, state, refused_fields(refusals.entries()))
        return rec

    start = scenario_state(scenario)
    turn_messages = [{"role": "user", "content": scenario.action},
                     {"role": "assistant", "content": reply.text}]
    refusals = Rejections()
    try:
        state = apply_state(
            turn_messages,
            deepcopy(start), "eval", None, inline_delta=delta,
            fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("fetch не должен вызываться")),
            rejected=refusals,
        )
    except StateUnavailable as exc:
        rec["error"] = rec["error"] or str(exc)
        return rec
    except Exception as exc:                      # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {exc}"
        return rec
    if refusals.fields() and rec.get("delta") is not None:
        rec["repaired"] = _repair(start, state, messages, refusals,
                                  _standalone_fetch(provider, rec), rec)
    rec["nested"] = refusals.entries()
    rec["mismatch"] = _compare(start, state, scenario)
    rec["applied_ok"] = not rec["mismatch"]
    _classify_effect(rec)
    rec["inert"] = inert_fields(rec.get("delta"), start, state, refused_fields(rec.get("nested")))
    if rec["diagnostic"] and rec["protocol_ok"]:
        rec["moved"] = delta_moved(turn_messages, start, state)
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


def model_calls(rec):
    """Model calls a turn costs in production: the ones made here plus the fallback's retries."""
    return rec["attempts"] + rec.get("fallback_calls", 0) + rec.get("repair_calls", 0)


def score(hit, total):
    """`—` rather than `0/0`: a path with only diagnostic turns was not scored at all."""
    return f"{hit}/{total}" if total else "—"


def summarise(rows, paths):
    """Active turns score; diagnostic turns only report a rate.

    Mixing them would be the original mistake in reverse: a diagnostic turn has no expectation,
    so it would enter `applied_ok` as a free pass and silently raise the score.
    """
    out = {}
    for path in paths:
        subset = [r for r in rows if r["path"] == path]
        if not subset:
            continue
        active = [r for r in subset if not r.get("diagnostic")]
        diag = [r for r in subset if r.get("diagnostic")]
        out[path] = {
            "turns": len(active),
            "protocol_ok": sum(r["protocol_ok"] for r in active),
            "applied_ok": sum(r["applied_ok"] for r in active),
            "silent": sum(r["silent"] for r in active),
            # Rows built by hand in tests predate this column; absent means "not applicable".
            "noop": sum(r.get("noop", 0) for r in active),
            "inert": sum(len(r.get("inert") or []) for r in active),
            "failed": sum(not r["applied_ok"] for r in active),
            "fallback": sum(bool(r.get("fallback_to_extract")) for r in active),
            "recovered": sum(1 for r in active if r.get("fallback_delta_ok")),
            "extract_calls": sum(model_calls(r) for r in active),
            # Dropped fields are not failures any more — they are the price step 1 pays for
            # keeping the rest of the delta. Counted so the price stays visible.
            "rejected": sum(len(r.get("rejected") or []) for r in active),
            "nested": sum(len(r.get("nested") or []) for r in active),
            "repaired": sum(r.get("repaired") or 0 for r in active),
            "diagnostic": {
                "turns": len(diag),
                # Base rate: share of real turns the original model answered with a delta
                # that moved nothing. This is the number step 1 has to bring down.
                "share": round(len(diag) / len(subset), 3) if subset else 0.0,
                "protocol_ok": sum(r["protocol_ok"] for r in diag),
                # How often the candidate's delta moved anything on those same turns.
                "moved": sum(bool(r.get("moved")) for r in diag),
                "unknown": sum(1 for r in diag if r.get("moved") is None and r["protocol_ok"]),
                "calls": sum(model_calls(r) for r in diag),
            },
        }
    return out


def render(rows, summary, title, note):
    lines = [f"# {title}", "", note, ""]
    lines += ["## Сводка", "",
              "| путь | ходов | протокол ок | состояние применилось | «мёртвая» дельта | нечего применять | принято без эффекта | провал | fallback | из них восстановилось | вызовов модели |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for path, s in summary.items():
        calls = s["extract_calls"]
        if s["fallback"]:
            calls = f"{calls} (вкл. {s['fallback'] * len(EXTRACT_LIMITS)} от фолбэков)"
        lines.append(f"| {path} | {s['turns']} | {score(s['protocol_ok'], s['turns'])} | "
                     f"{score(s['applied_ok'], s['turns'])} | {s['silent']} | {s.get('noop', 0)} | "
                     f"{s.get('inert', 0)} | {s['failed']} | {s['fallback']} | "
                     f"{s.get('recovered', 0)} | {calls} |")
        if s.get("rejected") or s.get("nested"):
            lines.append(f"|  |  |  |  |  |  |  |  |  |  | выброшено полей: {s['rejected']}, "
                         f"элементов: {s.get('nested', 0)}, "
                         f"починено повтором: {s.get('repaired', 0)} |")
    if any(s["diagnostic"]["turns"] for s in summary.values()):
        lines += ["", "## Диагностика: ходы, где дельта не сдвинула ничего", "",
                  "Ходы из журнала, в которых исходная модель вернула непустую дельту, "
                  "ничего не изменившую. Ожиданий у них нет, поэтому в счёт идут только как "
                  "доля от всех ходов — это база, которую должен сбить шаг 1.", "",
                  "| путь | таких ходов | доля от всех | протокол ок | сдвинулось у кандидата | вызовов |",
                  "|---|---|---|---|---|---|"]
        for path, s in summary.items():
            d = s["diagnostic"]
            if not d["turns"]:
                continue
            moved = f"{d['moved']}/{d['turns']}"
            if d["unknown"]:
                moved += f" (не определить: {d['unknown']})"
            lines.append(f"| {path} | {d['turns']} | {int(d['share'] * 100)}% | "
                         f"{d['protocol_ok']}/{d['turns']} | {moved} | {d['calls']} |")
    lines += ["", "## По ходам", "",
              "| ход | путь | протокол | применилось | сдвиг | вызовов | finish | ошибка |",
              "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        kind = "диагн." if r.get("diagnostic") else ("да" if r["applied_ok"] else "нет")
        moved = "—" if r.get("moved") is None else (f"+{len(r['moved'])}" if r["moved"] else "тихо")
        note = r["error"] or ""
        if r.get("nested"):
            note = f"элементы: {'; '.join(r['nested'])[:70]}"
        elif r.get("rejected"):
            note = f"выброшено: {'; '.join(r['rejected'])[:70]}"
        lines.append(f"| {r['scenario']} | {r['path']} | {'да' if r['protocol_ok'] else 'нет'} | "
                     f"{kind} | {moved} | {model_calls(r)} | "
                     f"{','.join(r['finish_reasons']) or '—'} | {note[:80]} |")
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
    ap.add_argument("--exclude-silent", action="store_true",
                    help="не брать из журнала ходы, где дельта не сдвинула ничего "
                         "(старое поведение: диагностика отключена)")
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
        from engine.journal import usable_entries
        # Counted over the whole file, not over the limited window: "how much of this journal
        # can I trust" is a property of the file, not of the slice being measured.
        _trusted, stale = usable_entries(args.from_log)
        scenarios = scenarios_from_journal(args.from_log, limit=args.log_limit,
                                           include_silent=not args.exclude_silent)
        if not scenarios:
            ap.error(f"в журнале {args.from_log!r} нет пригодных ходов "
                     f"(нужны действие, ответ мастера и непустая дельта)"
                     + (f".\n  Отброшено записей без метки текущей схемы: {stale} — "
                        f"их дельта не то, что присылала модель, см. JOURNAL_SCHEMA."
                        if stale else ""))
        silent = sum(1 for s in scenarios if s.diagnostic)
        stale_note = (f"; отброшено старых записей: {stale}" if stale else "")
        print(f"# ходов из журнала: {len(scenarios)} "
              f"(из них тихих, только для диагностики: {silent}){stale_note}\n")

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
