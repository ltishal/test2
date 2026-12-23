"""Каталог инвариантов и статический скан диффа.

Зачем это отдельным скриптом. Почти каждый баг, который мы разбирали, был одним и тем же:
правило соблюдается в трёх местах и нарушено в четвёртом. Глазами такое не ловится — патч
выглядит аккуратно, тесты зелёные, а смерть существа тихо переписывается на «побеждён».
Поэтому правила лежат в файле, а не в голове проверяющего, и проверяются до того, как в
дело вступит модель.

Скрипт ничего не чинит и не судит: он находит места, где изменённая функция пишет
состояние без охраны, и отдаёт список. Решает человек или reviewer.py.

    python -m tools.agent.invariants --list
    python -m tools.agent.invariants --diff alpha600-entity-death.patch
    python -m tools.agent.invariants --diff x.patch --json
"""
import argparse
import ast
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

# --------------------------------------------------------------------------------------
# Каталог. ID стабильный: на него ссылаются отчёты и тесты, поэтому не перенумеровывать.
# --------------------------------------------------------------------------------------

INVARIANTS = [
    {
        "id": "INV-1",
        "title": "Нулевое состояние одностороннее",
        "rule": "Никто не понижает dead/destroyed до defeated. Обнуление хитов пишет "
                "смерть, если она уже объявлена, и победу — только если её не было.",
        "anchor": "engine/death.py: TERMINAL_LIFE, entity_terminal(); engine/world.py: apply_npc_damage",
        "tokens": ("entity_terminal", "TERMINAL_LIFE"),
    },
    {
        "id": "INV-2",
        "title": "Писателей нулевого состояния — один",
        "rule": "life_state='dead'|'destroyed'|'defeated' выставляется только там, где рядом "
                "проверяется entity_terminal/TERMINAL_LIFE. Иначе это второе мнение о смерти.",
        "anchor": "engine/death.py, engine/world.py, engine/effects.py",
        "tokens": ("TERMINAL_LIFE", "entity_terminal"),
    },
    {
        "id": "INV-3",
        "title": "Смерть назначает мастер и бросок, не ноль хитов",
        "rule": "Ноль хитов сам по себе — «побеждён». Смерть приходит через DEAD_STATES "
                "в статусе или через lethal.",
        "anchor": "engine/world.py: DEAD_STATES; engine/state.py: lethal",
        "tokens": ("DEAD_STATES",),
    },
    {
        "id": "INV-4",
        "title": "Имя погибшего не наследуется",
        "rule": "Патч о живом человеке не переписывает запись мёртвого и не перевозит "
                "его биографию на нового NPC.",
        "anchor": "engine/world.py: name_of_the_dead()",
    },
    {
        "id": "INV-5",
        "title": "Труп вне контекста, пока о нём не спросили",
        "rule": "world_context не отдаёт рассказу погибших без явного упоминания.",
        "anchor": "engine/world.py: world_context()",
    },
    {
        "id": "INV-6",
        "title": "Патч без цитаты не применяется",
        "rule": "evidence_ok вызывается до любого изменения сущности.",
        "anchor": "engine/world.py: merge_entities(); engine/constructor.py: apply_blueprints()",
        "tokens": ("evidence_ok",),
    },
]

GUARD_TOKENS = ("entity_terminal", "TERMINAL_LIFE", "DEAD_STATES", "DOWN_STATES")
ZERO_STATES = {"dead", "destroyed", "defeated", "unconscious"}
DUPLICATE_TUPLE = re.compile(r"\(\s*['\"]dead['\"]\s*,\s*['\"]destroyed['\"]\s*\)")
DUP_STATUS_TEXT = re.compile(r"['\"]побеждён \(0 HP\)['\"]")


@dataclass
class Finding:
    invariant: str
    file: str
    line: int
    function: str
    message: str
    severity: str = "warn"


def parse_diff(text):
    """{path: {"added": [(номер в новой версии, текст)], "removed": [текст]}}.

    Смотрим только на добавленные строки и на то, откуда ушли охранные токены: строка,
    которая просто лежала рядом, не наша забота — иначе отчёт утонет в старом коде.
    """
    files, current, new_line = {}, None, 0
    for raw in text.splitlines():
        if raw.startswith("+++ "):
            # GNU diff добавляет после имени табуляцию с датой, а вместо b/ — путь каталога.
            path = raw[4:].strip().split("\t")[0].strip('"')
            path = path[2:] if path.startswith(("a/", "b/")) else path
            current = path if path != "/dev/null" else None
            if current:
                files.setdefault(current, {"added": [], "removed": []})
            continue
        if raw.startswith("--- "):
            continue
        header = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if header:
            new_line = int(header.group(1))
            continue
        if current is None:
            continue
        if raw.startswith("+"):
            files[current]["added"].append((new_line, raw[1:]))
            new_line += 1
        elif raw.startswith("-"):
            files[current]["removed"].append(raw[1:])
        elif raw.startswith(" "):
            new_line += 1
    return {path: part for path, part in files.items() if path}


def _functions(tree):
    """Все функции файла вместе с диапазоном строк: по нему ищем, кого тронули."""
    nodes = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = getattr(node, "end_lineno", None) or node.lineno
            nodes.append((node.lineno, end, node))
    nodes.sort(key=lambda item: (item[0], -item[1]))
    return nodes


def _function_at(nodes, line):
    """Самая внутренняя функция, которая накрывает строку."""
    best = None
    for start, end, node in nodes:
        if start <= line <= end:
            if best is None or (start, -end) >= (best[0], -best[1]):
                best = (start, end, node)
    return best[2] if best else None


def _writes_zero_literals(func):
    """Значения-строки, которые функция пишет в entity['life_state']."""
    values = set()
    for node in ast.walk(func):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (isinstance(target, ast.Subscript)
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "life_state"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                values.add(node.value.value)
    return values


def _guard_names(func):
    names = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def _resolve(root, path):
    """Путь из шапки диффа -> (реальный файл, короткое имя для отчёта).

    `git diff` пишет b/engine/world.py, `diff -ru` — old600/engine/world.py: оба указывают
    на engine/world.py относительно корня. Пробуем отрезать ведущие каталоги, пока файл
    не найдётся; отчёт всё равно показывает короткое имя.
    """
    parts = Path(path).parts
    for index in range(len(parts)):
        short = Path(*parts[index:])
        candidate = root / short
        if candidate.exists():
            return candidate, str(short)
    return None, path


def scan(diff_text, root="."):
    """Возвращает список Finding по диффу. Пустой список — не доказательство, а отсутствие зацепок."""
    root = Path(root)
    findings = []
    files = parse_diff(diff_text)

    for path, part in files.items():
        if not path.endswith(".py"):
            continue
        absolute, path = _resolve(root, path)
        if absolute is None:
            continue
        source = absolute.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            findings.append(Finding("INV-0", path, 0, "", "файл не разбирается парсером", "error"))
            continue
        nodes = _functions(tree)
        touched = {}
        for line, _text in part["added"]:
            func = _function_at(nodes, line)
            if func is not None and path not in ("", None):
                touched[id(func)] = func

        # INV-1 / INV-2: изменённая функция пишет нулевое состояние без охраны.
        for func in touched.values():
            literals = _writes_zero_literals(func) & ZERO_STATES
            if not literals:
                continue
            if _guard_names(func) & set(GUARD_TOKENS):
                continue
            findings.append(Finding(
                "INV-1", path, func.lineno, func.name,
                "пишет life_state в %s без проверки entity_terminal/TERMINAL_LIFE — "
                "это второе мнение о смерти, старое затрётся" % ", ".join(sorted(literals)),
            ))

        # INV-2: добавленная строка повторяет константы из death.py вручную.
        for line, text in part["added"]:
            if "TERMINAL_LIFE" in text or "ENTITY_DOWN_TEXT" in text or "ENTITY_DEAD_TEXT" in text:
                continue
            if DUPLICATE_TUPLE.search(text) and path != "engine/death.py":
                findings.append(Finding(
                    "INV-2", path, line, "",
                    "кортеж ('dead','destroyed') повторён вручную вместо TERMINAL_LIFE",
                ))
            if DUP_STATUS_TEXT.search(text) and path != "engine/death.py":
                findings.append(Finding(
                    "INV-2", path, line, "",
                    "текст «побеждён (0 HP)» повторён вручную вместо ENTITY_DOWN_TEXT",
                ))

        # Охрана, которую выкинули из файла целиком.
        present = source
        for token in GUARD_TOKENS:
            removed_here = any(token in line for line in part["removed"])
            if removed_here and token not in present:
                findings.append(Finding(
                    "INV-1", path, 0, "",
                    "из файла убрана охрана %s — переход в смерть больше не односторонний" % token,
                    "error",
                ))

    return findings


def describe():
    lines = ["Инварианты проекта:", ""]
    for item in INVARIANTS:
        lines += [f"  {item['id']}  {item['title']}", f"       {item['rule']}",
                  f"       якорь: {item['anchor']}", ""]
    return "\n".join(lines).rstrip()


def audit_diff(root, targets):
    """Синтетический дифф из целых файлов: сплошной аудит, а не только новых строк.

    `--diff` смотрит лишь добавленные строки — это верно для проверки правки, но не
    отвечает на вопрос «где это правило уже нарушено». Тот же сканер получает дифф,
    в котором «добавлен» весь файл, и проверяет каждую функцию.
    """
    root = Path(root)
    files = []
    for target in targets:
        path = Path(target)
        if not path.is_absolute():
            path = root / path
        if path.is_dir():
            files.extend(sorted(p for p in path.rglob("*.py") if "__pycache__" not in p.parts))
        elif path.exists() and path.suffix == ".py":
            files.append(path)
    chunks = []
    for path in files:
        try:
            rel = path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = path.name
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        chunks.append(f"--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@")
        chunks.extend("+" + line for line in lines)
    return "\n".join(chunks)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Статический скан диффа против каталога инвариантов")
    ap.add_argument("--diff", help="файл с унифицированным диффом; '-' читает stdin")
    ap.add_argument("--paths", nargs="+",
                    help="файлы и/или каталоги для сплошного аудита всего кода (вместо --diff)")
    ap.add_argument("--root", default=".", help="корень репозитория")
    ap.add_argument("--json", action="store_true", help="машинный вывод")
    ap.add_argument("--list", action="store_true", help="показать каталог инвариантов")
    args = ap.parse_args(argv)

    if args.list or (not args.diff and not args.paths):
        print(describe())
        return 0

    if args.paths:
        findings = scan(audit_diff(args.root, args.paths), args.root)
    else:
        text = sys.stdin.read() if args.diff == "-" else Path(args.diff).read_text(encoding="utf-8")
        findings = scan(text, args.root)
    if args.json:
        print(json.dumps([asdict(item) for item in findings], ensure_ascii=False, indent=2))
    else:
        if not findings:
            print("Зацепок нет: изменённые функции пишут состояние через охрану.")
        for item in findings:
            where = f"{item.file}:{item.line}" if item.line else item.file
            print(f"[{item.invariant}] {where} {item.function}: {item.message}")
    return 1 if any(item.severity == "error" for item in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
