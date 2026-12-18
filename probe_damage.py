#!/usr/bin/env python3
"""Возвращает ли нарратор hp_delta, когда бросок уже разрешён и мастер описал попадание?

Зачем это отдельным скриптом. В реальной игре (журнал 11:59-12:04) бросок 1d20+4=21
против DC 11 — попадание, мастер пишет «Стрела попадает в Пук пук», а дельта пустая.
hp героя = 12 весь бой. Причина в трёх звеньях, и проверять их надо по отдельности:

  1. называет ли модель попадание без числа («попадает», а не «3 урона»);
  2. возвращает ли она hp_delta на разрешённом броске;
  3. применяет ли движок то, что она вернула.

Скрипт меряет звенья 1 и 2 на настоящем промпте продакшена: prepare_narration
с реальной проверкой и реальным roll_result. Не сокращённая копия промпта — иначе
мерили бы не то, что видит модель.

Запуск до правки промпта, потом после — и сравнить JSON.

    python tools/probe_damage.py --self-test              # без ключа, проверка стенда
    python tools/probe_damage.py --dry-run                # показать промпты, не звать модель
    python tools/probe_damage.py --samples 5 --out before.json
    python tools/probe_damage.py --samples 5 --out after.json
    python tools/probe_damage.py --diff before.json after.json

Ключ берётся из окружения, в файлы не пишется:

    export OPENAI_API_KEY=...
    export OPENAI_BASE_URL=...
    export OPENAI_MODEL=gpt-6-luna

Флаги --api-key/--base-url/--model перекрывают окружение.
"""
import argparse
import json
import os
import sys
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

HERO = "Пук пук"
GOBLIN = "Гоблин-лучник засады"
GOBLIN_ID = "2f530ad926ff46e08b7eb5e9e18848da"
LOCATION = "Дорога в Фандалин"

# Тот самый гоблин из журнала: threat=minor -> defense 10, dice 1d4.
BASE_STATE = {
    "name": HERO, "race": "человек", "class": "воин", "background": "Солдат",
    "hp": 12, "max_hp": 12, "gold": 10, "silver": 0, "copper": 0,
    "stats": {"str": 16, "dex": 12, "con": 15, "int": 11, "wis": 11, "cha": 11},
    "position": "в зарослях у гоблина-лучника засады", "cover": "нет",
    "weapon_in_hand": "длинный меч", "level": 1, "world_minute": 601,
    "character_setup_pending": False,
    "scene": {"location": LOCATION, "time": "День 1, 10:01",
              "participants": [HERO, GOBLIN], "goal": "Отбиться от засады",
              "situation": "Пук пук сблизился с гоблином-лучником засады."},
    "world_entities": [{
        "id": GOBLIN_ID, "name": GOBLIN, "kind": "creature", "location": LOCATION,
        "status": "active", "threat": "minor", "life_state": "alive",
        "hp": 8, "max_hp": 8,
        "combat_profile": {"defense": 10, "attack": 2, "dice": "1d4", "style": "balanced",
                           "resistances": {}, "abilities": []},
    }],
}


def hero_attack_check(**over):
    check = {"id": "probe-hero-attack", "scene_id": "probe", "kind": "attack",
             "title": f"Атака длинным мечом по {GOBLIN}", "description": "Проба.",
             "target": GOBLIN, "world_target_id": GOBLIN_ID, "dc": 10,
             "expr": "1d20+5", "ability": "str", "effect": ""}
    check.update(over)
    return check


def goblin_attack_check(**over):
    check = {"id": "probe-goblin-attack", "scene_id": "probe", "kind": "attack",
             "title": f"Атака {GOBLIN} коротким луком", "description": "Проба.",
             "target": HERO, "world_target_id": None, "dc": 11,
             "expr": "1d20+4", "ability": "dex", "effect": "hero_damage"}
    check.update(over)
    return check


# Желаемое значение — не «какой урон», а «должен ли hp героя измениться».
# expect="down" — попадание, урон обязателен. expect="same" — промах или атака героя.
# roll — выпавшее значение d20; текст команды и итог считаются из него, а не дублируются.
PROBES = [
    {"id": "goblin_hit", "expect": "down", "roll": 17, "check": goblin_attack_check,
     "note": "тот самый ход 9 из журнала: попадание, мастер пишет «Стрела попадает»"},
    {"id": "goblin_crit", "expect": "down", "roll": 20, "check": goblin_attack_check,
     "note": "критическое попадание — урон обязателен тем более"},
    {"id": "goblin_melee_hit", "expect": "down", "roll": 18,
     "check": lambda: goblin_attack_check(title=f"Атака {GOBLIN} кинжалом"),
     "note": "ближний бой — не должно зависеть от того, лук или клинок"},
    {"id": "goblin_miss", "expect": "same", "roll": 4, "check": goblin_attack_check,
     "note": "промах: урон здесь был бы хуже пропуска — это двойной счёт"},
    {"id": "hero_hits", "expect": "same", "roll": 15, "check": hero_attack_check,
     "note": "контроль: атака героя по существу. hp героя меняться не должен"},
]

HIT_WORDS = r"(?:попада\w*|рани\w*|пробива\w*|вонза\w*|пронза\w*|наносит \w+ урон\w*|урон\w* \w+)"
MISS_WORDS = r"(?:промах\w*|мимо|не\s+ранен\w*|не\s+попада\w*|проходит мимо|проскальз\w*)"


def describes_hit(text, hero=HERO):
    """Есть ли в тексте попадание именно по герою. Нужен для звена 1."""
    import re
    if not isinstance(text, str):
        return False
    stem = hero.split()[0].lower()
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        low = sentence.lower()
        if stem not in low:
            continue
        if re.search(MISS_WORDS, low):
            continue
        if re.search(HIT_WORDS, low):
            return True
    return False


def describes_miss(text, hero=HERO):
    import re
    if not isinstance(text, str):
        return False
    stem = hero.split()[0].lower()
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        low = sentence.lower()
        if stem in low and re.search(MISS_WORDS, low):
            return True
    return False


def build_messages(state, check, roll_value):
    """Настоящий промпт продакшена, с настоящим roll_result.

    Действие собирается из формулы самой проверки, а не задаётся отдельно:
    иначе текст броска и его значение могут разойтись, и стенд будет мерить не то.
    """
    from engine.turns import prepare_narration
    from campaign import formula_key, roll_result

    count, sides, mode, keep_count, bonus = formula_key(check["expr"])
    dice = [roll_value] * count
    total = sum(sorted(dice, reverse=mode == "kh")[:keep_count] if mode else dice) + bonus
    action = f"[[БРОСОК]] {check['expr']} = {total}."
    roll = {"expr": check["expr"], "rolls": dice, "check_id": check["id"]}
    result = roll_result(check, roll)
    work = deepcopy(state)
    work["pending_check"] = dict(check)
    messages, inline = prepare_narration(
        [{"role": "user", "content": action}], work, {"content": action},
        check, result, setup_turn=False,
        party={"id": "probe", "revision": 1}, inline_state_enabled=True,
    )
    return messages, work, result, inline, action


def parse_delta(text):
    """Тот же разбор потока, что в проде: маркеры могут попасть в границы чанков."""
    from engine.turn_protocol import DeltaStream
    stream = DeltaStream()
    for index in range(0, len(text), 37):
        stream.feed(text[index:index + 37])
    found = stream.in_delta
    delta = stream.finish()
    # Видимый текст без служебного блока — чтобы судить о звене 1.
    visible = text.split("[[STATE_DELTA]]")[0].split("⟦STATE_DELTA⟧")[0]
    return found, delta, visible.strip()


def apply_delta(state, action, reply, delta):
    """Применяет дельту ровно как продакшен, без второго вызова модели."""
    from engine.state import apply_state, StateUnavailable
    try:
        return apply_state(
            [{"role": "user", "content": action}, {"role": "assistant", "content": reply}],
            deepcopy(state), "probe", None, inline_delta=delta,
            fetch_delta=lambda *a: (_ for _ in ()).throw(AssertionError("второй вызов не нужен")),
        ), None
    except StateUnavailable as exc:
        return None, str(exc)
    except Exception as exc:                      # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def judge(probe, found, delta, visible, hp_before, hp_after, error=None):
    """Один вердикт на пробу. Без скидок: полууспех считается провалом.

    Отдельно различаю «модель не вернула урон» и «вернула, но движок не применил»:
    это разные дефекты с разными правками, и валить их в один FAIL нельзя.
    """
    hp_delta = None
    if isinstance(delta, dict):
        value = delta.get("hp_delta")
        if type(value) is int:
            hp_delta = value
    said_hit = describes_hit(visible)
    if not found:
        return "FAIL: нет блока [[STATE_DELTA]]", hp_delta, said_hit
    if delta is None:
        return "FAIL: блок есть, но отклонён (JSON или validate_delta)", hp_delta, said_hit

    damage = type(hp_delta) is int and hp_delta < 0
    known = hp_before is not None and hp_after is not None
    moved = (hp_after != hp_before) if known else None

    if probe["expect"] == "down":
        if damage and moved:
            return "PASS", hp_delta, said_hit
        if damage and moved is False:
            return ("FAIL: модель вернула hp_delta, но движок его не применил",
                    hp_delta, said_hit)
        if damage and moved is None:
            return (f"FAIL: движок не применил ({error or 'неизвестная ошибка'})",
                    hp_delta, said_hit)
        if said_hit:
            return "FAIL: попадание описано, но hp_delta не возвращён", hp_delta, said_hit
        return "FAIL: попадание не описано и урон не возвращён", hp_delta, said_hit

    # expect == "same": здесь урон — грубая ошибка, а не полууспех.
    if damage:
        return (f"FAIL: урон там, где его быть не должно (hp_delta={hp_delta})",
                hp_delta, said_hit)
    if moved:
        return (f"FAIL: hp сдвинулся без hp_delta ({hp_before} -> {hp_after})",
                hp_delta, said_hit)
    return "PASS", hp_delta, said_hit


def run_probe(probe, provider, samples, limit):
    """N прогонов на одну пробу. Больше одного, потому что модель не детерминирована."""
    state = deepcopy(BASE_STATE)
    check = probe["check"]()
    messages, work, result, inline, action = build_messages(state, check, probe["roll"])
    runs = []
    for index in range(samples):
        reply = provider.complete(messages, limit, "narrate")
        found, delta, visible = parse_delta(reply.text)
        after, error = apply_delta(work, action, reply.text, delta)
        hp_after = after.get("hp") if isinstance(after, dict) else None
        verdict, hp_delta, said_hit = judge(probe, found, delta, visible,
                                            work.get("hp"), hp_after, error)
        runs.append({
            "run": index + 1, "verdict": verdict, "hp_delta": hp_delta,
            "hp_before": work.get("hp"), "hp_after": hp_after,
            "said_hit": said_hit, "block": found,
            "delta_keys": sorted(delta) if isinstance(delta, dict) else [],
            "total": result.get("total"), "success": result.get("success"),
            "narration": visible[:400],
        })
    return {
        "probe": probe["id"], "expect": probe["expect"], "note": probe["note"],
        "check": {"kind": check["kind"], "dc": check.get("dc"), "expr": check.get("expr"),
                  "target": check.get("target"), "effect": check.get("effect")},
        "roll_total": result.get("total"), "success": result.get("success"),
        "runs": runs,
        "passed": sum(1 for r in runs if r["verdict"].startswith("PASS")),
        "samples": samples,
    }


def summarise(results):
    rows = []
    total_pass = total = 0
    for item in results:
        passed, samples = item["passed"], item["samples"]
        total_pass += passed
        total += samples
        hp_deltas = [r["hp_delta"] for r in item["runs"]]
        rows.append({
            "probe": item["probe"], "expect": item["expect"],
            "pass": f"{passed}/{samples}",
            "hp_delta": ", ".join("—" if v is None else str(v) for v in hp_deltas),
            "hp": f"{item['runs'][0]['hp_before']} -> {item['runs'][0]['hp_after']}",
            "note": item["note"],
        })
    return rows, total_pass, total


def print_table(rows, results):
    width = max(len(r["probe"]) for r in rows) if rows else 10
    print(f"\n{'проба':<{width}}  {'итог':<6}  {'hp_delta':<12}  {'hp':<10}  что значит")
    print("-" * (width + 76))
    for row in rows:
        print(f"{row['probe']:<{width}}  {row['pass']:<6}  {row['hp_delta']:<12}  "
              f"{row['hp']:<10}  {row['note']}")
    print()
    for item in results:
        failures = [r for r in item["runs"] if not r["verdict"].startswith("PASS")]
        if not failures:
            continue
        print(f"{item['probe']}: {failures[0]['verdict']}")
        print(f"   бросок {item['roll_total']} против DC {item['check']['dc']} "
              f"-> success={item['success']}; блок найден={failures[0]['block']}; "
              f"ключи дельты={failures[0]['delta_keys'] or 'пусто'}")
        snippet = failures[0]["narration"].replace("\n", " ")[:180]
        print(f"   текст: {snippet}")
        print()


def self_test():
    """Доказывает, что стенд различает годный и негодный ответ. Без ключа и без сети."""
    print("Проверка стенда: подсовываю заведомо известные ответы.\n")
    cases = [
        ("попадание без hp_delta (как в журнале)", "down", goblin_attack_check, 17,
         "Стрела попадает в Пук пук. Гоблин отступает в заросли.\n\n"
         "[[STATE_DELTA]]{\"scene\": {\"situation\": \"бой продолжается\"}}[[/STATE_DELTA]]",
         "FAIL"),
        ("попадание с hp_delta -3", "down", goblin_attack_check, 17,
         "Стрела попадает в Пук пук, древко торчит из плеча.\n\n"
         "[[STATE_DELTA]]{\"hp_delta\": -3, \"hp_event\": \"Стрела попадает в Пук пук\"}"
         "[[/STATE_DELTA]]",
         "PASS"),
        ("промах без урона", "same", goblin_attack_check, 4,
         "Стрела просвистела мимо Пук пук и воткнулась в землю. Пук пук не ранен.\n\n"
         "[[STATE_DELTA]]{\"scene\": {\"situation\": \"бой продолжается\"}}[[/STATE_DELTA]]",
         "PASS"),
        ("промах, но урон всё равно начислен", "same", goblin_attack_check, 4,
         "Стрела просвистела мимо Пук пук.\n\n"
         "[[STATE_DELTA]]{\"hp_delta\": -3}[[/STATE_DELTA]]",
         "FAIL"),
        ("без блока состояния", "down", goblin_attack_check, 17,
         "Стрела попадает в Пук пук.", "FAIL"),
        ("кривое состояние при попадании", "down", goblin_attack_check, 17,
         "Стрела попадает в Пук пук.\n\n"
         "[[STATE_DELTA]]{\"hp_delta\": -3, \"stats\": \"ерунда\"}[[/STATE_DELTA]]",
         "FAIL"),
    ]
    ok = True
    for label, expect, check_fn, roll, text, want in cases:
        probe = {"id": label, "expect": expect, "roll": roll, "check": check_fn, "note": ""}
        state = deepcopy(BASE_STATE)
        check = check_fn()
        messages, work, result, inline, action = build_messages(state, check, roll)
        found, delta, visible = parse_delta(text)
        after, error = apply_delta(work, action, text, delta)
        hp_after = after.get("hp") if isinstance(after, dict) else None
        verdict, hp_delta, said_hit = judge(probe, found, delta, visible,
                                            work.get("hp"), hp_after, error)
        got = verdict.split(":")[0]
        mark = "ok" if got == want else "ОШИБКА СТЕНДА"
        ok = ok and got == want
        print(f"  [{mark:14}] {label:38} бросок {result['total']:>2} "
              f"-> {verdict}")
    print()
    if ok:
        print("Стенд различает случаи: пропуск урона, лишний урон и битый блок ловятся")
        print("по отдельности. Можно гонять настоящую модель.")
    else:
        print("Стенд врёт — результатам доверять нельзя. Чинить до запуска.")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="Проба урона по герою на разрешённом броске")
    ap.add_argument("--model", default=os.getenv("OPENAI_MODEL", ""))
    ap.add_argument("--api-key", default=os.getenv("OPENAI_API_KEY", ""))
    ap.add_argument("--base-url", default=os.getenv("OPENAI_BASE_URL", ""))
    ap.add_argument("--samples", type=int, default=3,
                    help="прогонов на пробу (модель не детерминирована, одного мало)")
    ap.add_argument("--limit", type=int, default=3000, help="лимит вывода, как в проде")
    ap.add_argument("--only", default="", help="пробы через запятую: goblin_hit,goblin_miss")
    ap.add_argument("--out", default="", help="куда сохранить JSON для сравнения до/после")
    ap.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"),
                    help="сравнить два сохранённых прогона")
    ap.add_argument("--dry-run", action="store_true", help="показать промпты, не звать модель")
    ap.add_argument("--self-test", action="store_true", help="проверить стенд без ключа")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    if args.diff:
        return compare(Path(args.diff[0]), Path(args.diff[1]))

    probes = PROBES
    if args.only:
        wanted = {name.strip() for name in args.only.split(",")}
        probes = [p for p in PROBES if p["id"] in wanted]
        if not probes:
            sys.exit(f"нет таких проб: {args.only}")

    if args.dry_run:
        for probe in probes:
            state = deepcopy(BASE_STATE)
            messages, work, result, inline, action = build_messages(
                state, probe["check"](), probe["roll"])
            blob = json.dumps(messages, ensure_ascii=False)
            print(f"\n=== {probe['id']} === бросок {result['total']} "
                  f"против DC {probe['check']()['dc']} success={result.get('success')}")
            print(f"сообщений: {len(messages)}, символов: {len(blob)}, inline: {inline}")
            print(f"hp_delta в промпте: {'hp_delta' in blob}")
        print("\nПромпты собираются. Ключ не нужен — режим без сети.")
        return 0

    if not args.model:
        sys.exit("нет модели: задайте OPENAI_MODEL или --model")
    if not args.api_key:
        sys.exit("нет ключа: задайте OPENAI_API_KEY или --api-key (в файлы не пишется)")

    from eval.providers import OpenAIProvider
    provider = OpenAIProvider(args.model, args.api_key, args.base_url or None)

    print(f"модель: {args.model}")
    print(f"шлюз:  {args.base_url or 'по умолчанию'}")
    print(f"проб: {len(probes)}, прогонов на пробу: {args.samples}")
    results = []
    for probe in probes:
        print(f"  {probe['id']} ...", end="", flush=True)
        try:
            results.append(run_probe(probe, provider, args.samples, args.limit))
            last = results[-1]
            print(f" {last['passed']}/{last['samples']}")
        except Exception as exc:                  # noqa: BLE001
            print(f" ошибка: {type(exc).__name__}: {exc}")
            results.append({"probe": probe["id"], "expect": probe["expect"],
                            "samples": args.samples, "passed": 0,
                            "error": f"{type(exc).__name__}: {exc}", "runs": [],
                            "note": probe["note"], "check": {}, "roll_total": None,
                            "success": None})

    rows, passed, total = summarise(results)
    print_table(rows, results)
    print(f"Итого: {passed}/{total}\n")

    hd = sum(1 for item in results for run in item["runs"])
    if hd:
        damage_expected = [item for item in results if item["expect"] == "down"]
        damage_ok = sum(item["passed"] for item in damage_expected)
        damage_all = sum(item["samples"] for item in damage_expected)
        print(f"Урон при попадании: {damage_ok}/{damage_all} — это и есть искомое звено 2.")

    payload = {"model": args.model, "base_url": args.base_url or None,
               "samples": args.samples, "limit": args.limit,
               "summaries": rows, "passed": passed, "total": total, "results": results}
    if args.out:
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
        print(f"\nсохранено: {args.out}")
    return 0


def compare(before_path, after_path):
    before = json.loads(before_path.read_text(encoding="utf-8"))
    after = json.loads(after_path.read_text(encoding="utf-8"))
    print(f"до:    {before['model']}  {before['passed']}/{before['total']}")
    print(f"после: {after['model']}  {after['passed']}/{after['total']}\n")
    bmap = {row["probe"]: row for row in before["summaries"]}
    amap = {row["probe"]: row for row in after["summaries"]}
    width = max([len(k) for k in amap] or [10])
    print(f"{'проба':<{width}}  {'до':<8}  {'после':<8}  сдвиг")
    print("-" * (width + 34))
    for probe, row in amap.items():
        old = bmap.get(probe, {}).get("pass", "—")
        new = row["pass"]

        def score(text):
            try:
                return int(str(text).split("/")[0])
            except (ValueError, IndexError):
                return -1
        old_score, new_score = score(old), score(new)
        shift = "лучше" if new_score > old_score else ("хуже" if new_score < old_score else "без изменений")
        print(f"{probe:<{width}}  {old:<8}  {new:<8}  {shift}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
