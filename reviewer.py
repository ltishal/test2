"""LLM-звено: читает факты трёх детерминированных скриптов и отсеивает шум.

Модель здесь не пишет код и не трогает файлы. Она получает уже собранные находки
и говорит, какие из них подтверждаются. Это управляемо: у неё нет ни shell, ни
доступа к репозиторию, только текст с фактами.

Ключ берётся из окружения и в файлы не пишется: ANTHROPIC_API_KEY.
Модель можно переопределить: AGENT_MODEL (по умолчанию claude-sonnet-4-5).

    python -m tools.agent.reviewer --bundle report.json
    python -m tools.agent.reviewer --bundle report.json --dry-run
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-sonnet-4-5"
PROMPT_FILE = Path(__file__).with_name("prompts") / "reviewer.md"
MAX_BUNDLE_CHARS = 40000        # больше в один запрос не кладём — это отчёт, а не repo


def load_system_prompt():
    return PROMPT_FILE.read_text(encoding="utf-8")


def build_user_message(bundle):
    """Факты -> текст. Обрезаем по лимиту, чтобы разросшийся отчёт не стоил как книга."""
    payload = json.dumps(bundle, ensure_ascii=False, indent=2)
    if len(payload) > MAX_BUNDLE_CHARS:
        payload = payload[:MAX_BUNDLE_CHARS] + "\n… (отчёт обрезан по лимиту)"
    return "Вот факты по патчу:\n\n" + payload


def parse_json(text):
    """Достаём JSON из ответа модели, даже если она обернула его в ```json."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("в ответе модели нет JSON")
    return json.loads(text[start:end + 1])


def call_api(system, user, *, api_key, model, max_tokens=2000):
    body = json.dumps({
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }).encode("utf-8")
    request = urllib.request.Request(API_URL, data=body, headers={
        "content-type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    })
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.loads(response.read().decode("utf-8"))
    return "".join(block.get("text", "") for block in data.get("content", [])
                   if block.get("type") == "text")


def review(bundle, *, api_key=None, model=None, dry_run=False):
    api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
    model = model or os.environ.get("AGENT_MODEL", DEFAULT_MODEL)
    system = load_system_prompt()
    user = build_user_message(bundle)
    if dry_run:
        return {"dry_run": True, "model": model, "system_chars": len(system),
                "user_chars": len(user), "user_message": user}
    if not api_key:
        raise RuntimeError("нет ANTHROPIC_API_KEY — агент не может позвать модель")
    try:
        text = call_api(system, user, api_key=api_key, model=model)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"API вернул {exc.code}: {detail}") from exc
    verdict = parse_json(text)
    verdict["_model"] = model
    return verdict


def main(argv=None):
    ap = argparse.ArgumentParser(description="LLM-разбор находок агента")
    ap.add_argument("--bundle", help="json-отчёт от tools.agent.run; '-' читает stdin")
    ap.add_argument("--dry-run", action="store_true", help="показать запрос, не звать модель")
    ap.add_argument("--model", default=None)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    if not args.bundle:
        ap.error("нужен --bundle (json-отчёт tools.agent.run)")
    raw = sys.stdin.read() if args.bundle == "-" else Path(args.bundle).read_text(encoding="utf-8")
    bundle = json.loads(raw)
    result = review(bundle, model=args.model, dry_run=args.dry_run)

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
