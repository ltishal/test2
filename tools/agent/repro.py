"""Реплей ходов журнала на двух деревьях кода и первое расхождение.

Зачем. Каждый раз, когда что-то чинили, приходилось поднимать старый код, прогнать на нём
те же ходы, что были в игре, и глазами сравнить результат. Скрипт делает это за секунды
и, главное, делает каждый раз, а не когда есть настроение.

Как. Берём запись из `saves/turns.jsonl` (там action, reply, delta и state_before),
пропускаем её через engine.state.apply_state на старом дереве и на новом. Сравниваем не
сырой JSON, а отпечаток: хиты, down, life_state и статусы существ, pending_check, место.

    python -m tools.agent.repro --journal saves/turns.jsonl --base ../old-tree --head .
    python -m tools.agent.repro --journal saves/turns.jsonl --base ../old-tree --json

Ограничение, которое надо знать. `state_before` в журнале — снимок из SNAPSHOT_KEYS, там
нет world_entities. Значит, ход, чей эффект живёт только в существах (та история с
Йореном), сам по себе не воспроизведётся. Для неё есть `--state fixture.json` с полным
state, и есть `--base` в виде дерева до правки — оба дают то, чего не хватает.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

FINGERPRINT_KEYS = ("hp", "max_hp", "down", "death_mode", "revived", "pending_check", "scene")


def _apply(entry, state_extra):
    """Один ход через ваш apply_state. Возвращает (after, error)."""
    from engine.state import apply_state

    action = entry.get("action") or ""
    reply = entry.get("reply") or ""
    delta = entry.get("delta")
    if not action or not isinstance(delta, dict):
        return None, "пустое действие или дельта"
    state = dict(entry.get("state_before") or {})
    if state_extra:
        state.update(state_extra)
    # Итог броска (result) в журнал не пишется: его даёт сервер в момент хода. Фикстура
    # кладёт его в state под служебным ключом, чтобы ход с обнулением хитов тоже
    # воспроизводился, а не только текстовые патчи.
    result = state.pop("__result__", None)
    # apply_state считает ход созданием персонажа, пока нет расы и класса: тогда
    # inline-путь не исполняется вовсе. Ровно как eval.corpus поправляет это.
    if state.get("race") and state.get("class"):
        state.setdefault("character_setup_pending", False)
    messages = [{"role": "user", "content": action},
                {"role": "assistant", "content": reply}]
    try:
        after = apply_state(deepcopy(messages), deepcopy(state), None, result,
                            inline_delta=deepcopy(delta), fetch_delta=lambda *_a: {})
    except Exception as exc:                      # noqa: BLE001 — ход может упасть, это факт
        return None, f"{type(exc).__name__}: {exc}"
    return after, None


def fingerprint(after):
    """То, что сравниваем. Маленький и честный: только то, о чём спорят."""
    entities = []
    for entity in after.get("world_entities") or []:
        if isinstance(entity, dict):
            entities.append([str(entity.get("name")), entity.get("life_state"),
                             entity.get("hp"), entity.get("status")])
    check = after.get("pending_check")
    return {
        "hp": after.get("hp"),
        "max_hp": after.get("max_hp"),
        "down": after.get("down"),
        "death_mode": after.get("death_mode"),
        "revived": after.get("revived"),
        "pending_check": check.get("kind") if isinstance(check, dict) else None,
        "scene": (after.get("scene") or {}).get("location"),
        "entities": sorted(entities),
    }


def replay(journal, limit=None, state_extra=None):
    """Все пригодные ходы журнала -> отпечаток после каждого."""
    from engine.journal import read_entries

    entries = read_entries(journal)
    if limit:
        entries = entries[-limit:]
    out = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        after, error = _apply(entry, state_extra)
        out.append({
            "index": index,
            "turn_id": entry.get("turn_id"),
            "action": (entry.get("action") or "")[:70],
            "error": error,
            "fingerprint": fingerprint(after) if after is not None else None,
            "stale_schema": "schema" not in entry,
        })
    return out


def _run_in(tree, journal, limit, state_extra):
    """Реплей в отдельном процессе: два дерева не должны делить один импорт engine."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as handle:
        out_path = handle.name
    command = [sys.executable, str(Path(__file__).resolve()), "--replay",
               "--journal", str(Path(journal).resolve()), "--out", out_path]
    if limit:
        command += ["--limit", str(limit)]
    if state_extra:
        command += ["--state", str(Path(state_extra).resolve())]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(tree).resolve()) + os.pathsep + env.get("PYTHONPATH", "")
    done = subprocess.run(command, cwd=str(Path(tree).resolve()), env=env,
                          capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        raise SystemExit(f"реплей в {tree} упал:\n{done.stderr[-2000:]}")
    return json.loads(Path(out_path).read_text(encoding="utf-8"))


def compare(old, new):
    """Первое расхождение и все прочие. Сравниваем по index, а не по позиции в списке."""
    by_old = {row["index"]: row for row in old}
    divergences = []
    for row in new:
        before = by_old.get(row["index"])
        if not before:
            continue
        left, right = before.get("fingerprint"), row.get("fingerprint")
        if left is None or right is None:
            if before.get("error") != row.get("error"):
                divergences.append({"index": row["index"], "turn_id": row["turn_id"],
                                    "action": row["action"], "changed": ["error"],
                                    "old": before.get("error"), "new": row.get("error")})
            continue
        changed = {}
        for key in sorted(set(left) | set(right)):
            if left.get(key) != right.get(key):
                changed[key] = {"old": left.get(key), "new": right.get(key)}
        if changed:
            divergences.append({"index": row["index"], "turn_id": row["turn_id"],
                                "action": row["action"], "changed": changed})
    return divergences


def main(argv=None):
    ap = argparse.ArgumentParser(description="Реплей журнала на старом и новом дереве")
    ap.add_argument("--journal", help="путь к turns.jsonl")
    ap.add_argument("--base", help="дерево СТАРОГО кода (до правки)")
    ap.add_argument("--head", default=".", help="дерево нового кода (по умолчанию текущее)")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--state", help="json-файл с полным state для подмешивания в state_before")
    ap.add_argument("--json", action="store_true")
    # внутреннее: реплей одного дерева в подпроцессе
    ap.add_argument("--replay", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--out", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.replay:
        extra = json.loads(Path(args.state).read_text(encoding="utf-8")) if args.state else None
        rows = replay(args.journal, args.limit, extra)
        payload = json.dumps(rows, ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(payload, encoding="utf-8")
        else:
            print(payload)
        return 0

    if not args.journal or not args.base:
        ap.error("нужны --journal и --base (дерево старого кода)")

    old = _run_in(args.base, args.journal, args.limit, args.state)
    new = _run_in(args.head, args.journal, args.limit, args.state)
    divergences = compare(old, new)
    stale = sum(1 for row in new if row.get("stale_schema"))

    if args.json:
        print(json.dumps({"compared": len(new), "stale": stale,
                          "divergences": divergences}, ensure_ascii=False, indent=2))
    else:
        print(f"Сравнено ходов: {len(new)}" + (f" (из них {stale} без schema)" if stale else ""))
        if not divergences:
            print("Расхождений нет: оба дерева дают одинаковый отпечаток на каждом ходу.")
        for item in divergences[:10]:
            print(f"\nход {item['index']} ({item['turn_id']}) — {item['action']}")
            for key, change in item["changed"].items():
                print(f"  {key}: старый={change['old']!r}  новый={change['new']!r}")
        if len(divergences) > 10:
            print(f"\n… и ещё {len(divergences) - 10}")
    return 1 if divergences else 0


if __name__ == "__main__":
    sys.exit(main())
