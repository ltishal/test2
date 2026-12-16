"""Оркестратор: собрать факты тремя скриптами, отдать один отчёт.

    python -m tools.agent.run --diff patch.diff
    python -m tools.agent.run --diff patch.diff --tests tests/test_alpha600_entity_death.py
    python -m tools.agent.run --diff patch.diff --journal saves/turns.jsonl --repro-base ../old

Без ANTHROPIC_API_KEY отчёт всё равно собирается — детерминированная часть работает всегда.
LLM-разбор добавляется флагом --llm (или сам, если ключ есть и не передан --no-llm).

Код возврата: 0 — чисто, 1 — есть подтверждённые находки, 2 — сломалось что-то у самого агента.
"""
import argparse
import json
import sys
from pathlib import Path

from tools.agent import invariants, mutate, repro as repro_mod, reviewer


def collect(diff_path, *, root=".", tests=None, journal=None, repro_base=None,
            state=None, limit=200):
    diff_text = Path(diff_path).read_text(encoding="utf-8")

    findings = [item.__dict__ for item in invariants.scan(diff_text, root)]

    mutations = []
    for path, token in mutate.candidates(diff_text):
        verdict, reason = mutate.run_mutant(root, path, token, tests or ["tests"], 600)
        mutations.append({"file": path, "token": token, "verdict": verdict, "reason": reason})

    divergences = []
    if journal and repro_base:
        old = repro_mod._run_in(repro_base, journal, limit, state)
        new = repro_mod._run_in(root, journal, limit, state)
        divergences = repro_mod.compare(old, new)

    files = {}
    for path, part in invariants.parse_diff(diff_text).items():
        files[path] = {"added": len(part["added"]), "removed": len(part["removed"])}

    return {
        "diff_summary": {"files": files,
                         "added": sum(v["added"] for v in files.values()),
                         "removed": sum(v["removed"] for v in files.values())},
        "findings": findings,
        "mutations": mutations,
        "repro": divergences,
        "invariants": [{"id": item["id"], "title": item["title"]} for item in invariants.INVARIANTS],
    }


def markdown(bundle):
    lines = ["## Агент: разбор патча", ""]
    summary = bundle["diff_summary"]
    lines.append(f"Файлов: {len(summary['files'])} · +{summary['added']} / −{summary['removed']}")
    lines.append("")
    findings = bundle["findings"]
    lines.append(f"**Сканер инвариантов:** {'чисто' if not findings else str(len(findings)) + ' находок'}")
    for item in findings:
        lines.append(f"- `{item['invariant']}` {item['file']}:{item['line']} — {item['message']}")
    mutations = bundle["mutations"]
    if mutations:
        lines.append("")
        lines.append("**Мутационная проверка:**")
        for item in mutations:
            lines.append(f"- {item['verdict']} — {item['file']} · {item['token']}")
    divergences = bundle.get("repro") or []
    if divergences:
        lines.append("")
        lines.append(f"**Реплей журнала: расхождений {len(divergences)}**")
        for item in divergences[:5]:
            for key, change in item.get("changed", {}).items():
                lines.append(f"- ход {item['index']} · {key}: {change['old']!r} → {change['new']!r}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Один отчёт по патчу: инварианты + мутации + реплей")
    ap.add_argument("--diff", required=True)
    ap.add_argument("--root", default=".")
    ap.add_argument("--tests", nargs="*", default=None,
                    help="тесты для мутационной проверки (по умолчанию не запускается)")
    ap.add_argument("--journal", default=None)
    ap.add_argument("--repro-base", default=None, help="дерево старого кода для реплея")
    ap.add_argument("--state", default=None, help="json фикстуры с полным state для реплея")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--out", default="report.json")
    ap.add_argument("--llm", action="store_true", help="позвать модель, даже если ключа нет в явном виде")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args(argv)

    try:
        bundle = collect(args.diff, root=args.root, tests=args.tests,
                         journal=args.journal, repro_base=args.repro_base,
                         state=args.state, limit=args.limit)
    except Exception as exc:                      # noqa: BLE001
        print(f"агент сломался: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    Path(args.out).write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    print(markdown(bundle))

    import os
    use_llm = args.llm or (bool(os.environ.get("ANTHROPIC_API_KEY")) and not args.no_llm)
    if use_llm:
        try:
            verdict = reviewer.review(bundle)
            bundle["reviewer"] = verdict
            Path(args.out).write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
            print("\n## Ревьюер")
            print(json.dumps(verdict, ensure_ascii=False, indent=2))
        except Exception as exc:                  # noqa: BLE001
            print(f"ревьюер недоступен: {exc}", file=sys.stderr)
            return 2

    blocking = any(item.get("severity") == "error" for item in bundle["findings"])
    blocking = blocking or any(item["verdict"] == "SURVIVED" for item in bundle["mutations"])
    blocking = blocking or bool(bundle.get("repro"))
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
