"""Мутационная проверка: держат ли тесты охрану инварианта.

Зачем. Тест может быть зелёным и ничего не защищать. Способ проверить дёшево — сломать
сам инвариант в копии дерева и посмотреть, упадёт ли тест. Если не упал, значит охрану
никто не сторожит, и однажды её снимут молча.

Что мутируем. Только то, что патч добавил: вызовы entity_terminal и упоминания
TERMINAL_LIFE в добавленных строках. Это не «вообще мутационный анализ», а точечная
проверка конкретных обещаний патча: entity_terminal/TERMINAL_LIFE (INV-1/INV-2)
и evidence_ok (INV-6; --invariant INV-6 — только он).

    python -m tools.agent.mutate --diff alpha600-entity-death.patch \
        --tests tests/test_alpha600_entity_death.py

Исход:
    KILLED    — тест упал, охрана под наблюдением;
    SURVIVED  — тест прошёл, инвариант не защищён;
    ИСКЛЮЧЁН  — мутант не собрался (эквивалентный или сломал синтаксис).
"""
import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.agent.invariants import INVARIANTS, parse_diff

TOKENS = ("entity_terminal", "TERMINAL_LIFE", "evidence_ok")
SKIP_PREFIXES = ("from ", "import ", "def ", "async def ", "class ", "@")


def invariant_tokens(invariant_id):
    """Какие токены ломают инвариант — из каталога, а не из головы.

    Раньше мутатор знал только про INV-1/INV-2 (нулевое состояние) и молча
    пропускал патчи, которые трогают INV-6: `evidence_ok(...)` в условии
    оставался единственной охранной строкой, и её снятие тесты не замечали.
    Каталог теперь несёт это рядом с правилом.
    """
    for item in INVARIANTS:
        if item["id"] == invariant_id:
            return tuple(item.get("tokens", ()))
    return ()


def _mutate_line(line, token):
    stripped = line.lstrip()
    if stripped.startswith(SKIP_PREFIXES):
        return line, False
    if token == "TERMINAL_LIFE":
        if stripped.startswith("TERMINAL_LIFE"):        # само определение не трогаем
            return line, False
        new = re.sub(r"\bTERMINAL_LIFE\b", "()", line)
    elif token == "evidence_ok":
        # «патч без цитаты не применяется» -> «применяется всегда»
        new = re.sub(r"\bevidence_ok\s*\(", "(lambda *_a, **_k: True)(", line)
    else:
        new = re.sub(r"\bentity_terminal\s*\(", "(lambda *_a, **_k: False)(", line)
    return new, new != line


def mutate_source(source, token):
    """Строки, где токен заменён на «инвариант не срабатывает». Возвращает (текст, сколько правок)."""
    out, count = [], 0
    for line in source.splitlines(keepends=True):
        replaced, did = _mutate_line(line, token)
        out.append(replaced)
        count += bool(did)
    return "".join(out), count


def candidates(diff_text):
    """(файл, токен) для добавленных строк, где токен реально участвует в коде."""
    found, seen = [], set()
    for path, part in parse_diff(diff_text).items():
        if not path.endswith(".py"):
            continue
        for _line, text in part["added"]:
            stripped = text.strip()
            if stripped.startswith(SKIP_PREFIXES):
                continue
            for token in TOKENS:
                if token not in text:
                    continue
                if token == "TERMINAL_LIFE" and stripped.startswith("TERMINAL_LIFE"):
                    continue
                key = (path, token)
                if key not in seen:
                    seen.add(key)
                    found.append(key)
    return found


def _test_runner(tests):
    """Команда запуска тестов: pytest, если он есть, иначе unittest — проект на нём.

    Раньше здесь был жёсткий pytest. На машине без pytest команда падала бы с кодом 1,
    и это выглядело бы как «тест упал» — то есть КАЖДЫЙ мутант считался бы убитым.
    Проверяем явно, а не по коду возврата.
    """
    pytest_ok = (os.environ.get("AGENT_TEST_RUNNER") != "unittest"
                 and subprocess.run([sys.executable, "-m", "pytest", "--version"],
                                    capture_output=True).returncode == 0)
    if pytest_ok:
        return [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", *tests]
    modules = []
    for item in tests:
        path = Path(item)
        if path.is_dir():
            return [sys.executable, "-m", "unittest", "discover", "-s", str(path), "-q"]
        modules.append(".".join(path.with_suffix("").parts))
    return [sys.executable, "-m", "unittest", "-q", *modules]


def _copy_tree(root, target):
    ignore = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "saves", "*.zip")
    shutil.copytree(root, target, ignore=ignore, dirs_exist_ok=True)


def run_mutant(root, path, token, tests, timeout):
    """Один мутант в отдельной копии. Возвращает KILLED / SURVIVED / ИСКЛЮЧЁН."""
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "tree"
        _copy_tree(root, tree)
        target = tree / path
        if not target.exists():
            return "ИСКЛЮЧЁН", "файла нет в копии"
        source = target.read_text(encoding="utf-8")
        mutated, count = mutate_source(source, token)
        if not count:
            return "ИСКЛЮЧЁН", "токен не найден в теле файла"
        try:
            ast.parse(mutated)
        except SyntaxError as exc:
            return "ИСКЛЮЧЁН", f"мутант не собирается: {exc}"
        target.write_text(mutated, encoding="utf-8")
        command = _test_runner(tests)
        try:
            done = subprocess.run(command, cwd=str(tree), capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return "ИСКЛЮЧЁН", f"тесты не уложились в {timeout} c"
        if done.returncode == 0:
            return "SURVIVED", (done.stdout or "").strip().splitlines()[-1] if done.stdout else ""
        tail = (done.stdout or done.stderr or "").strip().splitlines()
        reason = next((line for line in tail if "FAILED" in line), tail[-1] if tail else "")
        return "KILLED", reason[:200]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Мутационная проверка охраны инвариантов")
    ap.add_argument("--diff", required=True)
    ap.add_argument("--root", default=".")
    ap.add_argument("--tests", nargs="*", default=["tests"],
                    help="какие тесты гонять на мутанте (по умолчанию весь tests/)")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--invariant", default="",
                    help="мутировать только токены этого инварианта (INV-1, INV-6, ...)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    diff_text = Path(args.diff).read_text(encoding="utf-8")
    found = candidates(diff_text)
    if args.invariant:
        allowed = invariant_tokens(args.invariant)
        if not allowed:
            ap.error(f"у инварианта {args.invariant} нет токенов для мутации (каталог: python -m tools.agent.invariants --list)")
        found = [(path, token) for path, token in found if token in allowed]
    results = []
    for path, token in found:
        verdict, reason = run_mutant(args.root, path, token, args.tests, args.timeout)
        results.append({"file": path, "token": token, "verdict": verdict, "reason": reason})

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        if not results:
            print("В патче нет добавленной охраны entity_terminal/TERMINAL_LIFE/evidence_ok — мутировать нечего.")
        for item in results:
            mark = {"KILLED": "✓ тест упал", "SURVIVED": "✗ ТЕСТ ПРОШЁЛ",
                    "ИСКЛЮЧЁН": "— исключён"}[item["verdict"]]
            print(f"{mark}: {item['file']} · {item['token']}  {item['reason']}")
        survivors = [item for item in results if item["verdict"] == "SURVIVED"]
        if survivors:
            print(f"\nНе защищено: {len(survivors)}. Тесты зелёные при сломанном инварианте.")
    survivors = [item for item in results if item["verdict"] == "SURVIVED"]
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
