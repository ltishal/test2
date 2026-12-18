#!/usr/bin/env python3
"""Сколько запросов к модели стоит один ход и на что они уходят.

Зачем. Цель — чтобы основную работу делал движок, а модель звали только туда,
где она незаменима. Для этого нужно мерить: сколько вызовов приходится на ход
и какая стадия их потратила. Стадии те же, что пишет app.py в model_usage:

  chat    — рассказ мастера (встроенная дельта состояния идёт тем же вызовом);
  state   — извлечение состояния, когда дельты нет, и повтор отклонённого;
  summary — резюме прошлого (с alpha 6.1 по умолчанию без модели).

    python tools/call_report.py
    python tools/call_report.py --days 7
    python tools/call_report.py --json
"""
import argparse
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[1] / "saves" / "token_usage.sqlite3"


def load_rows(path, days=None):
    """Строки model_usage: [{turn_id, stage, recorded_at, total_tokens}, ...]."""
    path = Path(path)
    if not path.exists():
        return []
    cutoff = None
    if days:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with closing(sqlite3.connect(str(path))) as db:
        db.row_factory = sqlite3.Row
        try:
            rows = db.execute(
                "SELECT turn_id, stage, recorded_at, total_tokens FROM model_usage ORDER BY id"
            ).fetchall()
        except sqlite3.Error:
            return []
    out = []
    for row in rows:
        if cutoff and (row["recorded_at"] or "") < cutoff:
            continue
        out.append({"turn_id": row["turn_id"], "stage": row["stage"],
                    "recorded_at": row["recorded_at"], "total_tokens": row["total_tokens"]})
    return out


def summarise(rows):
    per_turn = Counter(row["turn_id"] for row in rows)
    stages = Counter(row["stage"] for row in rows)
    turns = len(per_turn)
    total = len(rows)

    def bucket(n):
        return "1" if n == 1 else "2" if n == 2 else "3+"

    dist = Counter(bucket(n) for n in per_turn.values())
    return {
        "turns": turns,
        "calls": total,
        "calls_per_turn": round(total / turns, 2) if turns else 0.0,
        "one_call_share": round(dist.get("1", 0) / turns, 3) if turns else 0.0,
        "stages": {stage: {"calls": count, "share": round(count / total, 3) if total else 0.0}
                   for stage, count in sorted(stages.items(), key=lambda kv: (-kv[1], kv[0]))},
        "distribution": {key: dist.get(key, 0) for key in ("1", "2", "3+")},
    }


def render(summary):
    lines = [f"Ходов: {summary['turns']} · вызовов модели: {summary['calls']} · "
             f"в среднем на ход: {summary['calls_per_turn']}"]
    if summary["turns"]:
        dist = summary["distribution"]
        lines.append(f"Ходов в один вызов: {summary['one_call_share']:.0%} "
                     f"(1: {dist['1']}, 2: {dist['2']}, 3+: {dist['3+']})")
        lines.append("Стадии:")
        for stage, info in summary["stages"].items():
            lines.append(f"  {stage:8} {info['calls']:6}  {info['share']:.0%}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Отчёт: вызовы модели на ход и по стадиям")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="путь к token_usage.sqlite3")
    ap.add_argument("--days", type=int, default=0, help="только за последние N дней (0 = всё)")
    ap.add_argument("--json", action="store_true", help="машинный вывод")
    args = ap.parse_args(argv)

    rows = load_rows(args.db, days=args.days or None)
    if not rows:
        print(f"Записей нет: {args.db}. Сыграйте несколько ходов или проверьте путь.", file=sys.stderr)
        return 1
    summary = summarise(rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json else render(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
