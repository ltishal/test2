# -*- coding: utf-8 -*-
"""RPG ИИ-Мастер — серверная часть.

Локально:  python app.py
Railway:   gunicorn app:app -w 1 --threads 8 --timeout 300 --bind 0.0.0.0:$PORT
"""
import os
import re
import unicodedata
import json
import random
import secrets
import sqlite3
import hashlib
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from flask import Flask, request, jsonify, Response, render_template, stream_with_context
from itsdangerous import BadSignature, URLSafeSerializer
from openai import OpenAI

from campaign import CANCEL_CHECK_COMMAND, CANCEL_CHECK_REPLY, active_check, formula_key, roll_result
from engine.api_budget import ApiBudget, BudgetExceeded, estimated_units
from engine.brief import turn_brief
from engine.combat import adjust_damage, profile
from engine.death import (choice_catalog, death_mode_catalog, normalize_choice,
                          normalize_death_mode)
from engine.story_mode import (SKIP_CHECK_COMMAND, SKIP_CHECK_ERROR, is_free,
                               normalize_story_mode, skippable_check, story_mode_catalog)
from engine.content_mode import (CONSENT_REQUIRED, CONSENT_VERSION, DISCLAIMER_TEXT, MATURE,
                                 content_mode_catalog, normalize_content_fields,
                                 normalize_content_mode)
from engine.effects import control_restriction
from engine.equipment import require_ammo
from engine import repair
from engine.memory import fold as fold_memory
from engine.rejections import Rejections
from engine.turn_protocol import check_delta_types, payload_json
from engine.provider import ProviderConfigError, resolve_provider
from copy import deepcopy

from engine.journal import inert_fields, journal_from_env, meaningful_changes, refused_fields
from journal_admin import journal_view
from engine.state import (
    DEFAULT_STATE, STATE_NOTE, STATE_NOTE_SETUP, StateUnavailable, _budgeted_dialogue,
    apply_state, message_event_id,
)
from engine.turns import (
    TURN_COMPLETE, NarrationOptions, UnsignedRoll, _engine_command, commit_party_turn,
    refuse_if_closed,
    narration_budget, prepare_narration, stage_narration, stream_narration, with_combat_header,
)

from party_store import PartyConflict, PartyMissing, PartyStore
from token_usage import TokenUsage, state_turn_id

BASE_DIR = Path(__file__).resolve().parent
# Версия сборки, а не дата сборки. Рукописная дата здесь один раз уже соврала: код 5.9.8
# полгода носил метку 5.9.2, и в логе запуска, в smoke.py и в /api-ответе ревизия была
# неверной - при этом ничего не падало, потому что метку никто не сверяет. Номер версии
# меняется вместе с кодом, дата - нет, поэтому дата убрана.
APP_REVISION = "world-alpha7.0.2"
QWEN_SUMMARY_LIMIT = 480
QWEN_STATE_LIMIT = 1100
QWEN_STATE_SETUP_LIMIT = 2200


# ─── Конфигурация ─────────────────────────────────────────────────────────
# .env нужен только локально. На Railway переменные задаются в панели проекта,
# файла на диске нет — и это нормально, приложение не должно падать.
def _load_env():
    try:
        from dotenv import load_dotenv
    except ImportError:
        print("[boot] python-dotenv не установлен — читаю только окружение", flush=True)
        return None
    for name in (".env", "_.env", "env", "env.txt"):
        path = BASE_DIR / name
        if path.is_file():
            load_dotenv(path, override=False)
            return path
    load_dotenv(override=False)
    return None


_ENV_FILE = _load_env()

app = Flask(__name__)
if hasattr(app,"config"):
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "300"))
try:
    PROVIDER_CONFIG = resolve_provider(os.environ)
except ProviderConfigError as exc:
    raise SystemExit(str(exc)) from exc

USE_YANDEX = PROVIDER_CONFIG.uses_yandex
YANDEX_FOLDER_ID = PROVIDER_CONFIG.folder_id
BASE_URL = PROVIDER_CONFIG.base_url
API_KEY = PROVIDER_CONFIG.api_key
MODEL = PROVIDER_CONFIG.model
PROVIDER = PROVIDER_CONFIG.label
KEY_VARIABLE = PROVIDER_CONFIG.key_variable
MODEL_VARIABLE = PROVIDER_CONFIG.model_variable


def _model_id(value):
    if USE_YANDEX and not value.startswith("gpt://"):
        return f"gpt://{YANDEX_FOLDER_ID}/{value}"
    return value


client_options = {"timeout": LLM_TIMEOUT, "max_retries": 0}
if USE_YANDEX:
    client_options["project"] = YANDEX_FOLDER_ID

if PROVIDER_CONFIG.note:
    print(f"[provider] {PROVIDER_CONFIG.note}", flush=True)

client = OpenAI(api_key=API_KEY, base_url=BASE_URL, **client_options)
ROLL_SIGNER = URLSafeSerializer(os.getenv("ROLL_SIGNING_KEY") or API_KEY, salt="rpg-dice-v1")

# Без отдельных настроек служебные запросы используют основную модель.
EXTRACT_MODEL = _model_id((os.getenv("EXTRACT_MODEL") or "").strip() or MODEL)
SUMMARY_MODEL = _model_id((os.getenv("SUMMARY_MODEL") or "").strip() or MODEL)

# ─── Длина ответа мастера и бюджет хода ───────────────────────────────────
# Эти константы объявлены до первого print(): модуль выполняется сверху вниз,
# и обращение к ним выше определения роняло воркер с NameError.
# Ориентир: ~7000 токенов на обычный ход (ответ мастера + лист + свёртка).
# presence_penalty снят: он подталкивал модель к раннему завершению ответа.
FREQ_PENALTY = float(os.getenv("OPENAI_FREQ_PENALTY", "0.15"))
PRES_PENALTY = float(os.getenv("OPENAI_PRES_PENALTY", "0.0"))
NARRATION_MAX_TOKENS = max(256, int(os.getenv("NARRATION_MAX_TOKENS", "2300")))
INLINE_STATE_ENABLED = os.getenv("INLINE_STATE_ENABLED", "1").strip().lower() in {"1", "true", "yes"}
# 7.0.0: сводка хода. Движок сам читает рассказ и считает время, урон и монеты
# (engine/brief.py); рассказчик дельту не приносит, отдельного вызова модели нет.
# По умолчанию выключено: старые тесты и eval меряют прежний путь, и включать
# его надо осознанно, одной переменной.
ENGINE_BRIEF = os.getenv("ENGINE_BRIEF", "0").strip().lower() in {"1", "true", "yes"}
INLINE_STATE_EXTRA_TOKENS = max(256, int(os.getenv("INLINE_STATE_EXTRA_TOKENS", "700")))
# Создание героя длиннее: блок листа плюс открывающая сцена. 2200, потому что
# обрыв на середине листа стоит целого хода.
NARRATION_SETUP_TOKENS = max(256, int(os.getenv("NARRATION_SETUP_TOKENS", "2200")))
# Повтор при пустом или оборванном ответе: лимит выше, рассуждения выключены.
NARRATION_RETRY_TOKENS = max(NARRATION_SETUP_TOKENS, NARRATION_MAX_TOKENS,
                             int(os.getenv("NARRATION_RETRY_TOKENS", "2600")))
NARRATION_RETRY_EFFORT = (os.getenv("NARRATION_RETRY_EFFORT") or "none").strip()
# Необязательно: "none", "minimal" или "low" — если модель тратит вывод на рассуждения.
CHAT_REASONING_EFFORT = (os.getenv("CHAT_REASONING_EFFORT") or "").strip()

# Что выяснилось про параметр рассуждений у текущей модели (память процесса):
#   None — ещё не проверяли, "" — провайдер параметр не принимает,
#   иначе — режим, который сработал. Так повтор не оплачивается каждый ход.
_REASONING_STATE = {"fix": None}

print(
    f"[boot] app_revision={APP_REVISION} | env={_ENV_FILE.name if _ENV_FILE else 'нет (только переменные окружения)'} | "
    f"provider={PROVIDER} | model={MODEL} | base_url={BASE_URL or 'https://api.openai.com/v1'} | "
    f"timeout={LLM_TIMEOUT:g}s | narration_max_tokens={NARRATION_MAX_TOKENS} | "
    f"narration_setup_tokens={NARRATION_SETUP_TOKENS}",
    flush=True,
)
if BASE_URL and ("127.0.0.1" in BASE_URL or "localhost" in BASE_URL):
    print(
        "[boot] ВНИМАНИЕ: base_url указывает на localhost. Это работает только если "
        "Ollama запущена на ТОЙ ЖЕ машине, что и этот процесс. На Railway так нельзя.",
        flush=True,
    )


def _saves_dir():
    """Папка сохранений. На Railway монтируйте Volume и задайте SAVES_DIR=/data."""
    raw = (os.getenv("SAVES_DIR") or "").strip()
    path = Path(raw) if raw else (BASE_DIR / "saves")
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        print(
            f"[boot] ВНИМАНИЕ: {path} недоступен для записи ({exc}). "
            "Сохранения работать не будут — подключите Volume и задайте SAVES_DIR.",
            flush=True,
        )
    return path


SAVES_DIR = _saves_dir()
TOKEN_USAGE = TokenUsage(SAVES_DIR / "token_usage.sqlite3")
PARTIES = PartyStore(SAVES_DIR / "parties.sqlite3")
JOURNAL = journal_from_env(SAVES_DIR)
PARTIES.initialize()
API_BUDGET = ApiBudget(SAVES_DIR / 'api_budget.sqlite3',
    global_calls=max(1,int(os.getenv('API_DAILY_CALLS','3000'))),
    owner_calls=max(1,int(os.getenv('API_OWNER_DAILY_CALLS','150'))),
    global_units=max(1,int(os.getenv('API_DAILY_UNITS','30000000'))))
ALLOW_LEGACY_LLM = os.getenv('ALLOW_LEGACY_LLM','0') == '1'

def _paid_completion(**options):
    if os.getenv('API_ENABLED','1') != '1': raise BudgetExceeded('Генерация временно отключена администратором.')
    try:
        owner = _owner()
    except (RuntimeError,AttributeError):
        owner = ''  # Background memory jobs still use the global ceiling.
    API_BUDGET.reserve(owner, estimated_units(options))
    return client.chat.completions.create(**options)

app.add_url_rule("/admin/tokens", view_func=TOKEN_USAGE.dashboard)
# Turns have to be able to leave the server, or the eval corpus stays a theory forever.
app.add_url_rule("/admin/journal", view_func=journal_view(JOURNAL))

# ─── Лимит параллельных обращений к модели ────────────────────────────────
# Живёт в памяти процесса: держите РОВНО ОДИН воркер gunicorn,
# иначе лимит умножится на число воркеров.
LLM_MAX_CONCURRENT = max(1, int(os.getenv("LLM_MAX_CONCURRENT", "2")))
LLM_QUEUE_TIMEOUT = float(os.getenv("LLM_QUEUE_TIMEOUT", "120"))
LLM_SEM = threading.BoundedSemaphore(LLM_MAX_CONCURRENT)


@contextmanager
def llm_slot(timeout=None):
    """Контекст, дающий слот на обращение к модели.

    yield True  — слот получен;
    yield False — очередь переполнена, обращаться не надо.
    """
    ok = LLM_SEM.acquire(timeout=LLM_QUEUE_TIMEOUT if timeout is None else timeout)
    try:
        yield ok
    finally:
        if ok:
            LLM_SEM.release()


PENALTY_REJECT = (
    "frequency_penalty", "presence_penalty", "unrecognized", "unsupported",
    "unknown field", "unknown parameter", "extra fields", "additional properties",
    "unexpected keyword", "not permitted", "invalid_request",
)


def _short_error(exc):
    """Короткий, но конкретный текст ошибки провайдера."""
    if isinstance(exc,BudgetExceeded): return str(exc)
    text = " ".join(str(exc).split())[:400]
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    if body:
        try:
            text += " " + json.dumps(body, ensure_ascii=False)[:300]
        except (TypeError, ValueError):
            pass
    if API_KEY: text=text.replace(API_KEY,"[redacted]")
    return f"{type(exc).__name__}{' ' + str(status) if status else ''}: {text}"


def _error_hint(exc):
    """Что игроку делать с этой ошибкой. Пустая строка — подсказки нет."""
    low = str(exc).lower()
    status = getattr(exc, "status_code", None)
    if status == 401 or "unauthorized" in low or "invalid api key" in low:
        return f"Ключ не принят. Проверьте {KEY_VARIABLE} в Railway Variables."
    if status == 403 and USE_YANDEX:
        return "Доступ запрещён. Проверьте YANDEX_FOLDER_ID и права ключа Yandex AI Studio."
    if status == 402 or "insufficient" in low or "credit" in low or "quota" in low:
        return "У провайдера закончились средства. Пополните счёт или смените модель."
    if status == 429 or "rate limit" in low:
        return "Провайдер ограничивает частоту. Подождите минуту или смените модель."
    if status == 404 or ("model" in low and "not found" in low):
        return f"Модель не найдена. Проверьте {MODEL_VARIABLE} в Railway Variables."
    if ("connection" in low or "refused" in low or "timed out" in low
            or "name or service" in low):
        if USE_YANDEX:
            return "Нет связи с Yandex AI Studio. Проверьте соединение и логи Railway."
        return ("Нет связи с моделью. Проверьте OPENAI_BASE_URL: на Railway "
                "адрес 127.0.0.1 указывает на сам контейнер, где Ollama нет.")
    if "context" in low and ("length" in low or "token" in low):
        return "Слишком длинный контекст. Начните новую партию или уменьшите историю."
    return ""


def _is_yandex_qwen(model):
    host = urlsplit(BASE_URL or "").hostname
    yandex_endpoint = host in {
        "ai.api.cloud.yandex.net", "apps.ai.api.cloud.yandex.net", "llm.api.cloud.yandex.net",
    }
    return (USE_YANDEX or yandex_endpoint) and "qwen3.6-35b-a3b" in model.lower().split("/")


def _qwen_service_options(model, limit):
    if not _is_yandex_qwen(model):
        return {}
    # extra_body also works with versions of the OpenAI SDK that predate this limit.
    return {"extra_body": {"reasoning_effort": "none", "max_completion_tokens": limit}}


def _narration_options(messages, limit, stream, reasoning_effort):
    """Общие параметры рассказа: и для потока, и для готового ответа."""
    options = dict(model=MODEL, messages=messages, max_tokens=limit)
    if stream:
        options.update(stream=True, stream_options={"include_usage": True})
    if _is_yandex_qwen(MODEL):
        # Use Qwen's non-thinking sampling profile for narration.
        options.pop("max_tokens", None)
        options.update(temperature=0.7, top_p=0.8,
                       extra_body={"reasoning_effort": "none", "max_completion_tokens": limit})
    else:
        options.update(temperature=0.8, frequency_penalty=FREQ_PENALTY,
                       presence_penalty=PRES_PENALTY)
        if reasoning_effort:
            options["extra_body"] = {"reasoning_effort": reasoning_effort}
    return options


def _create_with_fallback(options, diag=None):
    """Запрос к модели с откатом по параметрам, которые провайдер не принял."""
    while True:
        try:
            return _paid_completion(**options)
        except Exception as exc:
            detail = str(exc).lower()
            status = getattr(exc, "status_code", None)
            if ("stream_options" in options
                    and status in (400, 422, 501)
                    and any(word in detail for word in ("stream_options", "include_usage"))):
                del options["stream_options"]
            elif "max_tokens" in options and "max_tokens" in detail:
                # Новые модели OpenAI принимают только max_completion_tokens.
                options["max_completion_tokens"] = options.pop("max_tokens")
            elif "extra_body" in options and any(
                    word in detail for word in ("reasoning_effort", "extra_body")):
                del options["extra_body"]
                if diag is not None:
                    diag["reasoning_rejected"] = True
            elif "frequency_penalty" in options and any(word in detail for word in PENALTY_REJECT):
                del options["frequency_penalty"]
                del options["presence_penalty"]
            else:
                raise


def _start_stream(messages, *, max_tokens=None, reasoning_effort=None, diag=None):
    limit = NARRATION_MAX_TOKENS if max_tokens is None else max_tokens
    effort = CHAT_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
    return _create_with_fallback(_narration_options(messages, limit, True, effort), diag)


def _start_completion(messages, *, max_tokens=None, reasoning_effort=None, diag=None):
    """Ответ целиком, без потока: нужен там, где обрыв на середине недопустим."""
    limit = NARRATION_SETUP_TOKENS if max_tokens is None else max_tokens
    effort = CHAT_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
    return _create_with_fallback(_narration_options(messages, limit, False, effort), diag)


def _measured_completion(turn_id, stage, **options):
    response = None
    started = perf_counter()
    try:
        response = _paid_completion(**options)
        return response
    finally:
        latency_ms = round((perf_counter() - started) * 1000) if response is not None else None
        usage = getattr(response, "usage", None)
        extra = options.get("extra_body") or {}
        limit = extra.get("max_completion_tokens") or options.get("max_tokens")
        completion_tokens = getattr(usage, "completion_tokens", None)
        if limit is not None and isinstance(completion_tokens, int) and completion_tokens > limit:
            reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None)
            app.logger.warning("Completion over limit: app_revision=%s stage=%s model=%s tokens=%d limit=%d reasoning=%s",
                               APP_REVISION, stage, options["model"], completion_tokens, limit, reasoning)
        if turn_id:
            model = getattr(response, "model", None) or options["model"]
            TOKEN_USAGE.record(turn_id, stage, model, usage, latency_ms=latency_ms)


def _header_token(name, limit):
    """Безопасное значение заголовка: только буквы, цифры, дефис и подчёркивание."""
    return re.sub(r"[^a-zA-Z0-9_-]", "", request.headers.get(name, ""))[:limit]


PRESENCE_COOKIE = "rpg_visitor"
OWNER_COOKIE = "rpg_party_owner"
PRESENCE_LIMIT = max(1, int(os.getenv("PRESENCE_LIMIT", "10")))
PRESENCE_TIMEOUT = 90
# ── Закрытый контур доступа ─────────────────────────────────────────────────────
# Коды приглашения: ACCESS_CODES="код1,код2". Пусто — контур открыт (как раньше).
# Код приносится ссылкой /?code=..., сервер отвечает подписанной cookie и убирает
# код из адреса. Cookie — хеш кода: смена списка кодов отзывает все прежние.
ACCESS_CODES = frozenset(code.strip() for code in os.getenv("ACCESS_CODES", "").split(",") if code.strip())
ACCESS_COOKIE = "rpg_access"
ACCESS_OPEN_PATHS = ("/robots.txt", "/api/health")
MAX_PARTIES_PER_OWNER = max(1, int(os.getenv("MAX_PARTIES_PER_OWNER", "6")))
MAX_SAVES_PER_OWNER = max(1, int(os.getenv("MAX_SAVES_PER_OWNER", "20")))


def _access_token(code):
    return hashlib.sha256(("rpg-access:" + code).encode("utf-8")).hexdigest()


def _access_granted():
    if not ACCESS_CODES:
        return True
    token = request.cookies.get(ACCESS_COOKIE, "")
    return bool(token) and any(secrets.compare_digest(token, _access_token(code))
                               for code in ACCESS_CODES)


CONVERSATION_WINDOW = 180
_GAME_ENDPOINTS = {
    "api_chat", "api_state", "api_roll", "api_saves_list", "api_save",
    "api_save_rename", "api_save_delete", "api_load",
    "api_parties", "api_party", "api_party_delete", "api_party_discard", "api_party_note",
}


@dataclass
class _Visitor:
    last_seen: float
    last_chat: float | None = None
    active_chats: int = 0


_visitors = {}
_presence_lock = threading.Lock()


def _check_presence(visitor_id, *, admit=False, start_chat=False):
    now = monotonic()
    with _presence_lock:
        expired = [key for key, visitor in _visitors.items()
                   if not visitor.active_chats and now - visitor.last_seen >= PRESENCE_TIMEOUT]
        for key in expired:
            del _visitors[key]

        visitor = _visitors.get(visitor_id)
        if visitor is None and admit and len(_visitors) < PRESENCE_LIMIT:
            visitor = _visitors[visitor_id] = _Visitor(now)
        if visitor is not None:
            visitor.last_seen = now
            if start_chat:
                visitor.active_chats += 1
                visitor.last_chat = now
        return {
            "admitted": visitor is not None,
            "online": len(_visitors),
            "limit": PRESENCE_LIMIT,
            "playing": sum(bool(item.active_chats) or
                           (item.last_chat is not None and now - item.last_chat < CONVERSATION_WINDOW)
                           for item in _visitors.values()),
        }


def _finish_chat_presence(visitor_id):
    with _presence_lock:
        visitor = _visitors.get(visitor_id)
        if visitor is not None and visitor.active_chats:
            visitor.active_chats -= 1
            visitor.last_seen = visitor.last_chat = monotonic()


def _admit_visitor():
    visitor_id = request.cookies.get(PRESENCE_COOKIE, "")
    if not re.fullmatch(r"[0-9a-f]{32}", visitor_id):
        visitor_id = uuid4().hex
    return visitor_id, _check_presence(visitor_id, admit=True)


def _owner_token():
    token = request.cookies.get(OWNER_COOKIE, "")
    return token if re.fullmatch(r"[A-Za-z0-9_-]{43}", token) else ""


def _owner(token=None):
    token = token or _owner_token()
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


def _set_owner_cookie(response, token):
    response.set_cookie(OWNER_COOKIE, token, max_age=365 * 24 * 60 * 60,
                        httponly=True, samesite="Lax",
                        secure=request.is_secure or request.headers.get("X-Forwarded-Proto") == "https")


def _presence_response(body, visitor_id, status=200):
    response = app.make_response((body, status))
    response.headers["Cache-Control"] = "no-store"
    if request.cookies.get(PRESENCE_COOKIE) != visitor_id:
        response.set_cookie(PRESENCE_COOKIE, visitor_id, httponly=True, samesite="Lax",
                            secure=request.is_secure or request.headers.get("X-Forwarded-Proto") == "https")
    if not _owner_token() and status == 200:
        _set_owner_cookie(response, secrets.token_urlsafe(32))
    return response


@app.before_request
def _require_access():
    """Закрытый контур: без кода приглашения не отдаём ни игру, ни её API."""
    if _access_granted():
        return None
    if request.path in ACCESS_OPEN_PATHS or request.path.startswith("/admin/") or request.path == "/api/diag":
        return None                      # у административных маршрутов своя проверка
    supplied = (request.args.get("code") or "").strip()
    if request.method == "GET" and supplied and any(
            secrets.compare_digest(supplied, code) for code in ACCESS_CODES):
        response = Response(status=302)
        response.headers["Location"] = request.path or "/"
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(ACCESS_COOKIE, _access_token(supplied),
                            max_age=365 * 24 * 60 * 60, httponly=True, samesite="Lax",
                            secure=request.is_secure or request.headers.get("X-Forwarded-Proto") == "https")
        return response
    if request.path.startswith("/api/"):
        return jsonify({"error": "Нужен код приглашения. Откройте ссылку с кодом ещё раз."}), 403
    return Response(render_template("access.html"), 403, {"Content-Type": "text/html; charset=utf-8"})


@app.after_request
def _no_index(response):
    """Служебная игра не для поисковиков — даже если контур открыт."""
    response.headers.setdefault("X-Robots-Tag", "noindex, nofollow, noarchive")
    return response


@app.route("/robots.txt")
def robots_txt():
    return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")


@app.before_request
def _require_game_presence():
    if request.endpoint not in _GAME_ENDPOINTS:
        return None
    visitor_id = request.cookies.get(PRESENCE_COOKIE, "")
    if not _check_presence(visitor_id)["admitted"]:
        return jsonify({"error": "Место в игре пока недоступно. Дождись свободного места."}), 503


def _client_id():
    """Идентификатор устройства игрока. Разделяет сохранения между людьми."""
    return _header_token("X-Client-Id", 32) or "shared"


SUMMARY_PROMPT = """
Храни итоги движка как подтверждённые события. Намерения игрока и отклонённые покупки не являются свершившимися действиями.
Обнови краткую память кампании по прежнему резюме и новым событиям. Сохрани имена и принадлежность NPC, решения, обещания, условия и награды открытых квестов, важные предметы и зацепки. Привязывай события к месту и квесту, отмечай уже закрытые задачи и выданные награды. Укажи последнее место и открытую угрозу. Замени устаревшее, объедини дубли. Не сочиняй нового. До 10 коротких пунктов, без пересказа реплик, описаний внешности, бросков и текущих чисел листа.
"""

DICE_RE = re.compile(r"^\s*(\d*)d(\d+)(?:(kh|kl)(\d+))?([+-]\d+)?\s*$", re.IGNORECASE)

KEEP_RECENT = 6
SUMMARY_BATCH_MESSAGES = 4
SUMMARY_MAX_BATCH_MESSAGES = 32
RECENT_HISTORY_CHARS = max(800, int(os.getenv("RECENT_HISTORY_CHARS", "2400")))
SUMMARY_INPUT_CHARS = max(600, int(os.getenv("SUMMARY_INPUT_CHARS", "1800")))
SUMMARY_MAX_TOKENS = max(128, int(os.getenv("SUMMARY_MAX_TOKENS", "400")))
SUMMARY_MAX_SESSIONS = int(os.getenv("SUMMARY_MAX_SESSIONS", "128"))
# Как ведётся память прошлого: local — движок сводит сам (engine/memory.py, ноль вызовов
# модели), llm — отдельный вызов модели (как до 6.1), off — выжимку не вести.
SUMMARY_MODE = (os.getenv("SUMMARY_MODE") or "local").strip().lower()
SUMMARY_MAX_CHARS = max(400, int(os.getenv("SUMMARY_MAX_CHARS", "1600")))

# Резюме прошлого живёт на сервере, по session_id. Клиент его не хранит
# и не присылает — иначе оно пересчитывалось бы каждый ход.
_SUMMARY_STATE = {}
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rpg-summary")
_SUMMARY_JOB = threading.BoundedSemaphore(1)


def _summary_get(sid):
    with _SUMMARY_LOCK:
        st = _SUMMARY_STATE.get(sid)
        return dict(st) if st else {"text": "", "folded": 0}


def _summary_put(sid, text, folded):
    with _SUMMARY_LOCK:
        if sid not in _SUMMARY_STATE and len(_SUMMARY_STATE) >= SUMMARY_MAX_SESSIONS:
            _SUMMARY_STATE.pop(next(iter(_SUMMARY_STATE)))
        _SUMMARY_STATE[sid] = {"text": text, "folded": folded}


def _dialogue_messages(messages):
    dialogue = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant") or not isinstance(message.get("content"), str):
            continue
        role, content = message["role"], message["content"]
        resolution = message.get("resolution")
        if role == "assistant" and isinstance(resolution, str) and resolution:
            content += "\n[Итог движка] " + resolution[:550]
        dialogue.append({"role": role, "content": content})
    return dialogue


def _recent_dialogue(dialogue):
    """Приоритет у непрерывного хвоста: действие, последняя проверка и ответ."""
    remaining = RECENT_HISTORY_CHARS
    tail = []
    for message in reversed(dialogue):
        content = message.get("content", "")
        if len(content) > remaining:
            if len(tail) < 3 and remaining >= 160:
                head = remaining // 2
                end = remaining - head - len(" […] ")
                tail.append({**message, "content": content[:head] + " […] " + content[-end:]})
            break
        tail.append(message)
        remaining -= len(content)
    return list(reversed(tail))


def _with_state_note(tail, state_notes):
    """Лист состояния — последним перед действием игрока.

    Тот же порядок, что и в engine.turns.prepare_narration: мастер читает актуальные
    числа непосредственно перед ответом, а не в системном блоке наверху.
    """
    if not state_notes:
        return tail
    note = {"role": "system", "content": "\n\n".join(state_notes)}
    return tail[:-1] + [note] + tail[-1:] if tail else [note]


def _messages_with_memory(messages, session_id, *, character_setup=False, party_id=None):
    summary = PARTIES.summary(party_id) if party_id else _summary_get(session_id)
    dialogue = _dialogue_messages(messages)
    parts = [message["content"] for message in messages
             if message.get("role") == "system"
             and not message["content"].startswith(
                 ("[РЕЗЮМЕ ПРОШЛОГО]", STATE_NOTE, STATE_NOTE_SETUP))]
    if summary["text"]:
        parts.append(f"[РЕЗЮМЕ ПРОШЛОГО]\n{summary['text']}")
    # Лист состояния не растворяется в системном блоке: он остаётся последним сообщением
    # перед действием игрока — см. _with_state_note.
    state_notes = [message["content"] for message in messages
                   if message.get("role") == "system"
                   and message["content"].startswith((STATE_NOTE, STATE_NOTE_SETUP))]
    system = [{"role": "system", "content": "\n\n".join(parts)}] if parts else []
    if character_setup:
        return system + _with_state_note(dialogue[-1:], state_notes)
    # Даже для старого сохранения без резюме ближайшая проверка остаётся целиком.
    tail = _recent_dialogue(dialogue[max(0, min(summary["folded"], len(dialogue) - 3)):])
    return system + _with_state_note(tail, state_notes)


def _store_summary(party_id, session_id, text, folded):
    if party_id:
        PARTIES.save_summary(party_id, text, folded)
    else:
        _summary_put(session_id, text, folded)


def _refresh_summary(dialogue, session_id, turn_id, party_id=None):
    summary = PARTIES.summary(party_id) if party_id else _summary_get(session_id)
    folded = summary["folded"]
    target = min(len(dialogue) - KEEP_RECENT, folded + SUMMARY_MAX_BATCH_MESSAGES)
    if target - folded < SUMMARY_BATCH_MESSAGES:
        return
    recent = _budgeted_dialogue(dialogue[folded:target], SUMMARY_INPUT_CHARS)
    new_text = "\n".join(f"{message['role']}: {message['content']}" for message in recent if message.get("content"))
    if not new_text:
        return

    if SUMMARY_MODE == "off":
        _store_summary(party_id, session_id, summary["text"], target)
        return
    if SUMMARY_MODE != "llm":
        # Движок сводит память сам: те же реплики, ноль запросов к модели.
        text = fold_memory(summary["text"], recent, max_chars=SUMMARY_MAX_CHARS)
        if text:
            _store_summary(party_id, session_id, text, target)
        return

    previous = summary["text"]
    archive = f"{previous}\n\nНОВЫЕ СОБЫТИЯ:\n{new_text}" if previous else new_text
    try:
        with llm_slot(timeout=0) as ok:
            if not ok:
                return
            limit_options = (_qwen_service_options(SUMMARY_MODEL, QWEN_SUMMARY_LIMIT)
                             or {"max_tokens": SUMMARY_MAX_TOKENS})
            resp = _measured_completion(
                turn_id, "summary",
                model=SUMMARY_MODEL,
                messages=[{"role": "system", "content": SUMMARY_PROMPT},
                          {"role": "user", "content": archive}],
                temperature=0.2,
                timeout=min(LLM_TIMEOUT, 20),
                **limit_options,
            )
        choice = resp.choices[0]
        summary_text = (choice.message.content or "").strip()
        if summary_text and getattr(choice, "finish_reason", None) != "length":
            _store_summary(party_id, session_id, summary_text, target)
    except Exception as exc:
        app.logger.warning("Не удалось обновить резюме: %s", type(exc).__name__)


def _run_summary_job(dialogue, session_id, turn_id, party_id=None):
    try:
        with app.app_context():
            _refresh_summary(dialogue, session_id, turn_id, party_id)
    finally:
        _SUMMARY_JOB.release()


def _schedule_summary(messages, session_id, turn_id, party_id=None):
    if not session_id and not party_id:
        return
    dialogue = _dialogue_messages(messages)
    summary = PARTIES.summary(party_id) if party_id else _summary_get(session_id)
    if len(dialogue) - summary["folded"] < KEEP_RECENT + SUMMARY_BATCH_MESSAGES:
        return
    # No backlog: busy chat traffic can delay a refresh until a following turn.
    if not _SUMMARY_JOB.acquire(blocking=False):
        return
    try:
        _SUMMARY_EXECUTOR.submit(_run_summary_job, dialogue, session_id, turn_id, party_id)
    except RuntimeError:
        _SUMMARY_JOB.release()



def roll_dice(expr):
    key = formula_key(expr)
    if key is None:
        raise ValueError("Формат: 1d20+3, 2d6, d100-1, 2d20kh1+1, 2d20kl1+1 или сумма вроде 1d6+2+1d4")
    if isinstance(key, tuple) and key and key[0] == "sum":
        # Сумма кубиков: кубик оружия и кубик чара бросаются одним запросом.
        rolls, kept, total = [], [], 0
        for sign, count, sides, keep, keep_count in key[1]:
            if count:
                chunk = [random.randint(1, sides) for _ in range(count)]
                rolls.extend(chunk)
                chosen = sorted(chunk, reverse=keep == "kh")[:keep_count] if keep else chunk
                kept.extend(chosen)
                total += sign * sum(chosen)
            else:
                total += sign * keep_count
        return {"expr": expr, "rolls": rolls, "kept": kept, "mod": total - sum(kept), "total": total}
    m = DICE_RE.match(expr or "")
    if not m:
        raise ValueError("Формат: 1d20+3, 2d6, d100-1, 2d20kh1+1 или 2d20kl1+1")
    count = int(m.group(1) or "1")
    sides = int(m.group(2))
    keep_mode, keep_count_text, modifier = m.groups()[2:]
    mod = int(modifier or "0")
    if not (1 <= count <= 100):
        raise ValueError("Кубиков 1..100")
    if not (2 <= sides <= 1000):
        raise ValueError("Сторон 2..1000")
    keep_count = int(keep_count_text) if keep_mode else count
    if not 1 <= keep_count <= count:
        raise ValueError("Число учитываемых кубиков должно быть от 1 до числа бросков")
    rolls = [random.randint(1, sides) for _ in range(count)]
    kept = sorted(rolls, reverse=keep_mode.lower() == "kh")[:keep_count] if keep_mode else rolls
    result = {"expr": expr, "rolls": rolls, "mod": mod, "total": sum(kept) + mod}
    if keep_mode:
        result["kept"] = kept
    return result


def clean_json(text):
    """Solo's reader for the extraction answer — a wrapper, not a second parser.

    It used to be its own regex-and-slice. That is how the two paths ended up disagreeing about
    a trailing comma: neither accepted it, and neither could tell, because each was only ever
    measured on its own. One implementation means a fix lands on both or on neither.
    """
    return payload_json(text)[0]


def _signed_roll(message, state, history, *, party=None):
    if not message or not isinstance(message.get("roll_receipt"), str):
        return None
    try:
        roll = ROLL_SIGNER.loads(message["roll_receipt"])
    except BadSignature as exc:
        raise ValueError("Бросок не удалось подтвердить. Обновите ход и повторите бросок.") from exc
    if party and (roll.get("party_id"), roll.get("revision")) != (party["id"], party["revision"]):
        raise ValueError("Этот бросок сделан в другой версии партии. Бросьте кубик снова.")
    return roll_result(active_check(state, history), roll)


def _fetch_state_delta(turn_id, state_messages, is_setup):
    state_limit = QWEN_STATE_SETUP_LIMIT if is_setup else QWEN_STATE_LIMIT
    qwen_state = _is_yandex_qwen(EXTRACT_MODEL)
    # Reasoning providers may count internal tokens against the same completion limit.
    state_limits = (state_limit, min(4400, state_limit * 2)) if qwen_state else (3200, 6400)
    problem = ""                      # what the first attempt got wrong, quoted in the second
    for attempt, limit in enumerate(state_limits, start=1):
        state_options = _qwen_service_options(EXTRACT_MODEL, limit) or {"max_tokens": limit}
        request_messages = state_messages
        if attempt == 2:
            # The reason, not just "try again": a model that was cut off by max_tokens or wrote
            # "-3" as a string has no reason to behave differently unless told what went wrong.
            request_messages = [state_messages[0], {
                "role": "user",
                "content": state_messages[-1]["content"] + "\n" + repair.parse_brief(problem),
            }]
        try:
            with llm_slot() as ok:
                if not ok:
                    raise RuntimeError("нет свободного слота модели")
                resp = _measured_completion(turn_id, "state", model=EXTRACT_MODEL,
                                            messages=request_messages, temperature=0.1, **state_options)
            state_choice = resp.choices[0]
            if getattr(state_choice, "finish_reason", None) == "length":
                raise ValueError("обновление листа обрезано по лимиту")
            new_state = clean_json(state_choice.message.content or "")
            if not isinstance(new_state, dict):
                raise ValueError("ожидался JSON-объект изменений")
            # Solo used to return anything json.loads accepted. A wrong type
            # ({"hp_delta": "-3"}) then failed apply_state's `type(...) is int` check and
            # changed nothing while the turn reported success. Reject wrong types on known
            # keys so the retry prompt gets a chance; leave unknown keys alone, because
            # apply_state already ignores those per field and always has.
            problems = check_delta_types(new_state)
            if problems:
                raise ValueError("дельта: " + "; ".join(problems[:3]))
            return new_state
        except ValueError as exc:
            problem = str(exc) or type(exc).__name__
            app.logger.warning("Извлечение состояния: ход=%s попытка=%s причина=%s",
                               turn_id, attempt, problem[:120])
            if attempt == 2:
                raise StateUnavailable("Мастер ответил, но изменения листа не удалось прочитать. "
                                       "Повторите сохранение.") from exc
        except BudgetExceeded as exc:
            raise StateUnavailable(str(exc)) from exc
        except Exception as exc:
            app.logger.warning("Извлечение состояния: ход=%s причина=%s", turn_id, type(exc).__name__)
            raise StateUnavailable("Лист не обновился. Можно повторить сохранение этого хода.") from exc


def extract_state(messages, current_state, turn_id=None, result=None, *, inline_delta=None,
                  rejected=None, reject_reason=None, mode=None, party_id=None):
    """Apply one turn, recording both halves of what was refused.

    Two kinds of refusal meet here and share one journal field. The protocol layer refuses
    whole fields (`world_second: неизвестное поле`); apply_state refuses individual nested
    elements (`facts[2]: нет subject`). A player sees neither, and before this both were
    equally invisible — a turn that changed nothing looked like a model with nothing to say.
    """
    captured = {}
    refusals = Rejections()
    refusals.extend(rejected)
    if inline_delta is None and ENGINE_BRIEF and not current_state.get("character_setup_pending"):
        # 7.0.0: рассказчик больше не приносит дельту. Что видно из его же прозы —
        # время, урон герою, монеты — считает движок (engine/brief.py), и дальше идёт
        # тот же apply_state с теми же проверками улик. Пустая сводка — не ошибка:
        # ход просто ничего не меняет, и второго вызова модели тоже нет.
        reply_text = messages[-1].get("content", "") if messages else ""
        action_text = messages[-2].get("content", "") if len(messages) > 1 else ""
        inline_delta = turn_brief(current_state, action_text, reply_text, result=result)

    def _capturing_fetch(state_turn_id, state_messages, is_setup):
        delta = _fetch_state_delta(state_turn_id, state_messages, is_setup)
        # A copy, not the object: apply_state fills the delta in place as it merges, so holding
        # a reference meant the journal recorded a delta the model never sent - complete with
        # default scene and world_minute. Anything measuring what arrived has to snapshot here.
        captured["delta"] = deepcopy(delta) if isinstance(delta, dict) else delta
        return delta

    inline_snapshot = deepcopy(inline_delta) if isinstance(inline_delta, dict) else inline_delta
    updated = apply_state(messages, current_state, turn_id, result, inline_delta=inline_delta,
                          fetch_delta=_capturing_fetch, rejected=refusals)
    repaired = _repair_refused(updated, messages, refusals, turn_id)
    _journal_turn(messages, current_state, updated, turn_id,
                  inline_snapshot if inline_delta is not None else captured.get("delta"),
                  inline_mode=inline_delta is not None, mode=mode, party_id=party_id,
                  rejected=refusals.entries(), reject_reason=reject_reason,
                  repaired=repaired)
    return updated


def _repair_refused(updated, messages, refusals, turn_id):
    """Ask once for elements refused over their shape. Returns the fields that then landed.

    The engine will not invent a fact and will not accept one it cannot ground; what it can do
    is tell the model that `facts[2]` had no id instead of dropping it in silence. Only shape
    refusals qualify — see engine/repair.py for why evidence is left alone.
    """
    if not refusals.fields():
        return []
    try:
        return repair.attempt(
            updated, messages, refusals,
            lambda msgs: _fetch_state_delta(turn_id, msgs, False),
            latest=messages[-1].get("content", "") if messages else "",
        )
    except BudgetExceeded:
        # The guard is the same one the main turn uses, and it fires before the request is sent,
        # so a repair never overspends - it only declines. Logged apart from a failure because
        # an operator needs to tell "we ran out of budget" from "the repair itself went wrong".
        app.logger.info("Повтор отклонённых элементов пропущен: дневной лимит обращений")
        return []
    except Exception:                    # noqa: BLE001 - a failed repair must not lose the turn
        app.logger.exception("Повтор отклонённых элементов: не удалось")
        return []


def _delta_effect(messages, before, after, delta):
    """(state keys the delta actually moved, whether it moved nothing).

    apply_state is deterministic, so replaying the same turn with an empty delta yields the
    state this turn would have had if the model had said nothing. Whatever differs from that
    baseline is the delta's real effect; anything identical means the output was wasted.
    On any doubt we claim nothing.
    """
    if not delta:
        return [], False
    try:
        baseline = apply_state(deepcopy(messages), deepcopy(before), None, None,
                               inline_delta={}, fetch_delta=lambda *_a: {})
    except Exception:                    # noqa: BLE001
        return [], False
    if baseline == after:
        return [], True
    return sorted(key for key in set(after) | set(baseline)
                  if after.get(key) != baseline.get(key)), False


def _journal_turn(messages, before, after, turn_id, delta, inline_mode=False,
                  rejected=None, reject_reason=None, repaired=None, mode=None, party_id=None):
    """Record the real turn for the eval. Never raises: the player's turn matters more."""
    if JOURNAL is None:
        return
    try:
        action = messages[-2].get("content", "") if len(messages) > 1 else ""
        reply = messages[-1].get("content", "") if messages else ""
        effect, silent = _delta_effect(messages, before, after, delta)
        # The fourth outcome: fields that were accepted, merged, and moved nothing.
        refused = refused_fields(rejected)
        JOURNAL.record(
            turn_id=turn_id or "",
            mode=mode or ("inline" if inline_mode else "extract"),
            action=action, reply=reply, delta=delta,
            changed=meaningful_changes(before, after),
            effect=effect, silent=silent, state_before=before,
            model=MODEL, provider=PROVIDER, party_id=party_id,
            rejected=rejected, reject_reason=reject_reason,
            inert=inert_fields(delta, before, after, refused), repaired=repaired,
        )
    except Exception:                    # noqa: BLE001 - logging must not break the turn
        app.logger.exception("Журнал ходов: не удалось записать ход")


# ─── Сохранения ────────────────────────────────────────────────────────────
def _safe_name(raw):
    if not isinstance(raw, str):
        return ""
    normalized = re.sub(r"(?<!\d)\.|\.(?!\d)", "", unicodedata.normalize("NFC", raw))
    name = " ".join("".join(char for char in normalized if char.isalnum() or char in " _-.—–").split())
    name = name.encode("utf-8")[:128].decode("utf-8", errors="ignore").strip().rstrip(".")
    return name if any(char.isalnum() for char in name) else ""


def _save_path(cid, name):
    """Файл сохранения конкретного игрока: <clientId>~<имя>.json"""
    return SAVES_DIR / f"{cid}~{name}.json"


def _save_backup(path):
    return path.with_name(path.stem + ".bak.json")


def _save_candidates(cid, name):
    """Сначала своё сохранение, потом общее (старые файлы без префикса)."""
    owner = _owner()
    private = [_save_path(owner, name)] if owner else []
    return private + [_save_path(cid, name), SAVES_DIR / f"{name}.json"]


def _collect_saves(cid, *, shared_saves=True):
    """Имя → путь. Свои сохранения перекрывают одноимённые общие."""
    prefix = f"{cid}~"
    own, shared = {}, {}
    for p in SAVES_DIR.glob("*.json"):
        if p.name.endswith(".bak.json"):
            continue
        stem = p.stem
        if stem.startswith(prefix):
            own[stem[len(prefix):]] = p
        elif shared_saves and "~" not in stem:
            shared[stem] = p
    merged = dict(shared)
    merged.update(own)
    return merged


def _save_info(name, path):
    """Имя, время последней записи (когда сохранили) и размер файла."""
    try:
        st = path.stat()
        return {"name": name, "saved_at": st.st_mtime, "size": st.st_size}
    except OSError:
        return {"name": name, "saved_at": 0, "size": 0}


@app.route("/api/health")
def api_health():
    return jsonify({
        "ok": True,
        "app_revision": APP_REVISION,
        "qwen_output_limits": {
            "summary": QWEN_SUMMARY_LIMIT if _is_yandex_qwen(SUMMARY_MODEL) else None,
            "state": QWEN_STATE_LIMIT if _is_yandex_qwen(EXTRACT_MODEL) else None,
            "state_setup": QWEN_STATE_SETUP_LIMIT if _is_yandex_qwen(EXTRACT_MODEL) else None,
        },
        "narration_max_tokens": NARRATION_MAX_TOKENS,
        "inline_state_enabled": INLINE_STATE_ENABLED,
        "engine_brief": ENGINE_BRIEF,
        "inline_state_extra_tokens": INLINE_STATE_EXTRA_TOKENS,
        "presence_limit": PRESENCE_LIMIT,
        "access_required": bool(ACCESS_CODES),
        "max_parties_per_owner": MAX_PARTIES_PER_OWNER,
        "max_saves_per_owner": MAX_SAVES_PER_OWNER,
        "narration_setup_tokens": NARRATION_SETUP_TOKENS,
        "narration_retry_tokens": NARRATION_RETRY_TOKENS,
        "recent_history_chars": RECENT_HISTORY_CHARS,
        "summary_mode": SUMMARY_MODE,
        "summary_max_chars": SUMMARY_MAX_CHARS,
        "summary_input_chars": SUMMARY_INPUT_CHARS,
        "summary_max_tokens": SUMMARY_MAX_TOKENS,
        "frequency_penalty": FREQ_PENALTY,
        "presence_penalty": PRES_PENALTY,
        "provider": PROVIDER,
        "model": MODEL,
        "provider_selected_by": PROVIDER_CONFIG.source,
        "provider_note": PROVIDER_CONFIG.note or None,
        "extract_model": EXTRACT_MODEL,
        "summary_model": SUMMARY_MODEL,
        "base_url_configured": bool(BASE_URL),
        "llm_max_concurrent": LLM_MAX_CONCURRENT,
        "llm_queue_timeout": LLM_QUEUE_TIMEOUT,
        "llm_timeout": LLM_TIMEOUT,
        "saves_dir": str(SAVES_DIR),
        "sessions_cached": len(_SUMMARY_STATE),
    })


@app.route("/api/diag", methods=["GET", "POST"])
def api_diag():
    """Диагностика: только администратор, платный ping по явному POST."""
    password = os.getenv('TOKEN_ADMIN_PASSWORD','')
    if not password: return Response('Not found',404)
    auth=request.authorization
    if not auth or auth.type!='basic' or auth.username!='admin' or not secrets.compare_digest((auth.password or '').encode(),password.encode()):
        return Response('Authentication required',401,{'WWW-Authenticate':'Basic realm="Diagnostics"'})
    result = {
        "provider": PROVIDER,
        "model": MODEL,
        "provider_selected_by": PROVIDER_CONFIG.source,
        "provider_note": PROVIDER_CONFIG.note or None,
        "extract_model": EXTRACT_MODEL,
        "summary_model": SUMMARY_MODEL,
        "narration_reasoning": _REASONING_STATE["fix"] if _REASONING_STATE["fix"] is not None else CHAT_REASONING_EFFORT,
        "base_url": BASE_URL or "https://api.openai.com/v1",
        "key_set": bool(API_KEY),
        "env_file": _ENV_FILE.name if _ENV_FILE else None,
        "llm_timeout": LLM_TIMEOUT,
        "saves_dir": str(SAVES_DIR),
    }
    if BASE_URL and ("127.0.0.1" in BASE_URL or "localhost" in BASE_URL):
        result["hint"] = ("base_url указывает на localhost — Ollama видна только с той же "
                          "машины. На Railway так не работает: нужен облачный провайдер "
                          "(например https://openrouter.ai/api/v1).")
    if request.method != "POST": return jsonify(result)
    try:
        result["models"] = [m.id for m in client.models.list().data][:60]
        result["model_present"] = MODEL in result["models"]
    except Exception as exc:
        result["models_error"] = _short_error(exc)
    try:
        with llm_slot(20) as ok:
            if not ok:
                raise RuntimeError("нет свободного слота модели")
            resp = _paid_completion(
                model=MODEL, temperature=0, max_tokens=256 if USE_YANDEX else 8,
                messages=[{"role": "user", "content": "Ответь одним словом: ок"}])
        result["ping"] = (resp.choices[0].message.content or "").strip()
        result["ping_ok"] = bool(result["ping"])
        if not result["ping_ok"]:
            result["ping_error"] = "Модель вернула пустой ответ."
    except Exception as exc:
        result["ping_ok"] = False
        result["ping_error"] = _short_error(exc)
        hint = _error_hint(exc)
        if hint:
            result["ping_hint"] = hint
    return jsonify(result)


@app.route("/")
def index():
    visitor_id, presence = _admit_visitor()
    if not presence["admitted"]:
        return _presence_response(render_template("waiting.html", presence=presence), visitor_id, 503)
    return _presence_response(render_template("index.html", presence=presence), visitor_id)


@app.route("/api/presence", methods=["POST"])
def api_presence():
    visitor_id, presence = _admit_visitor()
    return _presence_response(jsonify(presence), visitor_id)


def _request_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("Неверный номер партии или хода.")
    return value


def _revision(data):
    revision = data.get("revision")
    if type(revision) is not int or revision < 0:
        raise ValueError("Неверная версия партии.")
    return revision


def _snapshot_response(snapshot):
    if isinstance(snapshot, dict) and isinstance(snapshot.get("draft"), dict):
        draft = snapshot["draft"]
        snapshot = {**snapshot, "draft": {**draft, "reply": {k: v for k, v in draft["reply"].items()
                                                            if k not in {"_state_delta", "_state_delta_rejected",
                                                                         "_state_delta_reason", "_engine_state"}}}}
    response = jsonify(snapshot)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(PartyMissing)
def _party_missing(exc):
    return jsonify({"error": str(exc), "code": "party_missing"}), 404


@app.errorhandler(PartyConflict)
def _party_conflict(exc):
    return jsonify({"error": str(exc), "code": "party_conflict"}), 409


@app.errorhandler(sqlite3.Error)
def _party_storage_failure(exc):
    app.logger.error("Ошибка записи партии: %s", type(exc).__name__)
    return jsonify({"error": "Сохранение временно недоступно. Попробуйте ещё раз."}), 503


@app.route("/api/parties", methods=["GET", "POST"])
def api_parties():
    if request.method == "GET":
        return _snapshot_response(PARTIES.list(_owner()))
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Партия не прочитана."}), 400
    try:
        party_id = _request_id(data.get("id"))
        source = data.get("snapshot")
        if not isinstance(source, dict):
            raise ValueError("Партия не прочитана.")
        state, history = source.get("state"), source.get("messages")
        if (not isinstance(state, dict) or not isinstance(history, list)
                or any(not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "system")
                       or not isinstance(m.get("content"), str) for m in history)):
            raise ValueError("Сохранение содержит недопустимые данные.")
        # Режим истории — поле сервера: даже в снимке при создании партии значение
        # приводится к известному (как в apply_state), а не сохраняется как прислано.
        # Режим содержания: 18+ в снимке засчитывается только с согласием — записью согласия
        # (пересохранение) или галочкой из диалога создания (литерал true). Без согласия — обычный.
        state = {**state, "story_mode": normalize_story_mode(state.get("story_mode")),
                 **normalize_content_fields(state, accepted=state.get("content_consent") is True)}
        token = _owner_token() or secrets.token_urlsafe(32)
        owner = _owner(token)
        known = {item["id"] for item in PARTIES.list(owner)}
        if party_id not in known and len(known) >= MAX_PARTIES_PER_OWNER:
            return jsonify({"error": f"У этого аккаунта уже {MAX_PARTIES_PER_OWNER} партий — "
                                     f"это предел. Удалите ненужную и повторите."}), 409
        response = _snapshot_response(PARTIES.create(owner, party_id, state, history, source.get("memory")))
        if not _owner_token():
            _set_owner_cookie(response, token)
        return response
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/parties/<party_id>")
def api_party(party_id):
    return _snapshot_response(PARTIES.get(_owner(), party_id))


@app.route("/api/parties/<party_id>", methods=["DELETE"])
def api_party_delete(party_id):
    """Удалить партию игрока. Ревизия не нужна: удаление не зависит от того, на каком ходу вкладка."""
    return jsonify(PARTIES.delete(_owner(), party_id))


@app.route("/api/parties/<party_id>/discard", methods=["POST"])
def api_party_discard(party_id):
    data = request.get_json(silent=True) or {}
    try:
        return _snapshot_response(PARTIES.discard(
            _owner(), party_id, _revision(data), _request_id(data.get("request_id")),
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/parties/<party_id>/notes", methods=["POST"])
def api_party_note(party_id):
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("id"), str) or data.get("action") not in ("read", "delete"):
        return jsonify({"error": "Не удалось прочитать изменение заметки."}), 400
    try:
        return _snapshot_response(PARTIES.note(
            _owner(), party_id, _revision(data), data["id"], data["action"] == "delete",
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/parties/<party_id>/death-mode", methods=["POST"])
def api_party_death_mode(party_id):
    data = request.get_json(silent=True) or {}
    mode = normalize_death_mode(data.get("mode"))
    if not isinstance(data.get("mode"), str):
        return jsonify({"error": "Не указан режим смерти."}), 400
    if mode != data.get("mode"):
        # Принимаем и русское слово, но отвечаем кодом, чтобы клиент не гадал.
        pass
    try:
        return _snapshot_response(PARTIES.death_mode(_owner(), party_id, _revision(data), mode))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/parties/<party_id>/story-mode", methods=["POST"])
def api_party_story_mode(party_id):
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("mode"), str):
        return jsonify({"error": "Не указан режим истории."}), 400
    mode = normalize_story_mode(data.get("mode"))
    try:
        return _snapshot_response(PARTIES.story_mode(_owner(), party_id, _revision(data), mode))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/story-modes")
def api_story_modes():
    return jsonify({"modes": story_mode_catalog(), "current": "standard"})


@app.route("/api/parties/<party_id>/content-mode", methods=["POST"])
def api_party_content_mode(party_id):
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("mode"), str):
        return jsonify({"error": "Не указан режим содержания."}), 400
    mode = normalize_content_mode(data.get("mode"))
    consent = data.get("consent") is True
    if mode == MATURE and not consent:
        return jsonify({"error": CONSENT_REQUIRED, "code": "consent_required"}), 400
    try:
        return _snapshot_response(PARTIES.content_mode(_owner(), party_id, _revision(data), mode, consent))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/content-modes")
def api_content_modes():
    return jsonify({"modes": content_mode_catalog(), "disclaimer": DISCLAIMER_TEXT,
                    "consent_version": CONSENT_VERSION, "current": "standard"})


@app.route("/api/parties/<party_id>/death-choice", methods=["POST"])
def api_party_death_choice(party_id):
    data = request.get_json(silent=True) or {}
    choice = normalize_choice(data.get("choice"))
    if choice is None:
        return jsonify({"error": "Не указан исход: новая жизнь, откат или конец истории."}), 400
    try:
        return _snapshot_response(PARTIES.death_choice(
            _owner(), party_id, _revision(data), choice,
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/death-choices")
def api_death_choices():
    return jsonify({"choices": choice_catalog()})


@app.route("/api/death-modes")
def api_death_modes():
    return jsonify({"modes": death_mode_catalog(), "current": "standard"})


@app.route("/api/roll", methods=["POST"])
def api_roll():
    data = request.get_json(silent=True) or {}
    try:
        party = None
        if not isinstance(data,dict): return jsonify({"error":"Ожидается JSON-объект."}),400
        if "party_id" in data:
            party = PARTIES.get(_owner(), _request_id(data["party_id"]))
            if party["revision"] != _revision(data) or party["draft"]:
                raise PartyConflict("Партия изменилась или ждёт сохранения хода. Откройте её снова.")
        state, messages = ((party["state"], party["messages"]) if party else
                           (data.get("state") or {}, data.get("messages") or []))
        if not isinstance(state, dict) or not isinstance(messages, list):
            raise ValueError("Не удалось прочитать состояние проверки.")
        if is_free(state):
            raise ValueError("В свободном режиме кубики не бросаются: исход решает рассказ.")
        check = active_check(state, messages)
        if check and check.get("kind") != "save":
            restriction = control_restriction(state, "")
            if restriction:
                raise ValueError(restriction)
        expression = data.get("expr") or (check["expr"] if check else "1d20")
        if check and formula_key(expression) != formula_key(check["expr"]):
            raise ValueError(f"Ожидается бросок {check['expr']}. Сначала разрешите проверку.")
        roll = roll_dice(expression)
        roll["check_id"] = check["id"] if check else None
        if party:
            roll.update(party_id=party["id"], revision=party["revision"])
        result = roll_result(check, roll)
        if check and check.get("actor_id") and check.get("kind") == "attack" and result.get("success") and not check.get("practice"):
            attacker = next((record for record in state.get("world_entities", [])
                             if isinstance(record, dict) and record.get("id") == check["actor_id"]), None)
            if attacker:
                roll["npc_attack_damage"] = roll_dice(profile(attacker)["dice"])["total"]
                result = roll_result(check, roll)
        if check and check.get("ammo"):
            require_ammo(state, check["ammo"])
        if check and check.get("ammo") and check.get("world_target_id") and result.get("success"):
            target = next((entry for entry in state.get("world_entities", [])
                           if isinstance(entry, dict) and entry.get("id") == check.get("world_target_id")), None)
            if not target:
                raise ValueError("Цель выстрела больше недоступна.")
            resistances = profile(target)["resistances"]
            damage = adjust_damage(roll_dice(check["ranged_dice"])["total"], check["ranged_element"], resistances)
            if check.get("ranged_enchant_dice"):
                damage += adjust_damage(roll_dice(check["ranged_enchant_dice"])["total"],
                                        check.get("ranged_enchant_element") or "physical", resistances)
            roll["ranged_damage"] = damage
            result = roll_result(check, roll)
        result["receipt"] = ROLL_SIGNER.dumps(roll)
        return jsonify(result)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/chat", methods=["POST"])
def api_chat():
    started_at = perf_counter()
    data = request.get_json(silent=True) or {}
    party = None
    request_id = None
    owner = _owner()
    if not isinstance(data,dict): return jsonify({"error":"Ожидается JSON-объект."}),400
    if "party_id" in data:
        try:
            request_id = _request_id(data.get("request_id"))
            party, staged = PARTIES.turn(owner, _request_id(data["party_id"]), _revision(data), request_id)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if staged:
            return Response(staged["reply"]["content"] + TURN_COMPLETE,
                            mimetype="text/plain; charset=utf-8",
                            headers={"Cache-Control": "no-store", "X-Turn-Id": request_id})
        move = data.get("action")
        if (not isinstance(move, dict) or not isinstance(move.get("content"), str)
                or not move["content"].strip()):
            return jsonify({"error": "Действие игрока отсутствует."}), 400
        action = {"role": "user", "content": move["content"]}
        if isinstance(move.get("roll_receipt"), str):
            action["roll_receipt"] = move["roll_receipt"]
        messages = party["messages"] + [action]
        game_state = party["state"]
        refuse_if_closed(game_state)
    else:
        if not ALLOW_LEGACY_LLM: return jsonify({"error":"Импортируйте сохранение в приключение перед игрой."}), 403
        messages = data.get("messages") or []
        game_state = data.get("state") or DEFAULT_STATE
    if not isinstance(messages, list) or not messages or any(
        not isinstance(message, dict) or not isinstance(message.get("content"), str) for message in messages
    ):
        return jsonify({"error": "История хода повреждена."}), 400
    if not isinstance(game_state, dict):
        game_state = DEFAULT_STATE
    setup_turn = bool(game_state.get("character_setup_pending")
                      or not (game_state.get("race") and game_state.get("class")))
    action = messages[-1]
    if len(action.get("content", "")) > 8000: return jsonify({"error":"Действие слишком длинное (макс. 8000 символов)."}),400
    history = messages[:-1]
    check = active_check(game_state, history)
    if party and not action.get("roll_receipt"):
        try:
            direct = _engine_command(game_state, action.get("content", ""), check)
            if direct:
                updated, narration = direct
                staged = PARTIES.stage(owner, party["id"], party["revision"], request_id, action,
                                       {"role": "assistant", "content": narration, "_engine_state": updated})
                return Response(staged["reply"]["content"] + TURN_COMPLETE,
                                mimetype="text/plain; charset=utf-8",
                                headers={"Cache-Control": "no-store", "X-Turn-Id": request_id})
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": "action_invalid"}), 400
    if action.get("content") == CANCEL_CHECK_COMMAND:
        if not check or check.get("kind") != "check":
            return jsonify({"error": "Нет необязательной проверки для отмены.", "code": "action_invalid"}), 400
        if party:
            try:
                PARTIES.stage(owner, party["id"], party["revision"], request_id, action,
                              {"role": "assistant", "content": CANCEL_CHECK_REPLY})
            except PartyConflict as exc:
                return _party_conflict(exc)
            except sqlite3.Error as exc:
                return _party_storage_failure(exc)
        return Response(CANCEL_CHECK_REPLY + TURN_COMPLETE, mimetype="text/plain; charset=utf-8",
                        headers={"Cache-Control": "no-store", "X-Turn-Id": request_id or uuid4().hex})
    if action.get("content", "").strip() == SKIP_CHECK_COMMAND:
        if not skippable_check(check, game_state):
            return jsonify({"error": SKIP_CHECK_ERROR, "code": "action_invalid"}), 400
        # Проверка пропущена без броска: карточку снимаем, исход решит рассказ.
        check = None
        game_state = {**game_state, "pending_check": None}
    try:
        result = _signed_roll(action, game_state, history, party=party)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    if party and result:
        action["roll"] = result
        action["content"] = f"[[БРОСОК]] {result['expr']} = {result['total']}."
        action.pop("roll_receipt", None)
    try:
        messages, inline_enabled = prepare_narration(
            messages, game_state, action, check, result, setup_turn=setup_turn,
            party=party, inline_state_enabled=INLINE_STATE_ENABLED and not ENGINE_BRIEF,
        )
    except UnsignedRoll as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "action_invalid"}), 400
    turn_id = request_id or uuid4().hex
    messages = _messages_with_memory(
        messages, _header_token("X-Session-Id", 64), character_setup=setup_turn,
        party_id=party["id"] if party else None,
    )

    if inline_enabled:
        messages[0]["content"] += "\nПосле обычного видимого ответа обязательно добавь блок [[STATE_DELTA]]…[[/STATE_DELTA]] согласно протоколу. Это не часть видимой карточки. Не превышай обычную длину повествования; оставь место для JSON."
    visitor_id = request.cookies.get(PRESENCE_COOKIE, "")
    narration_limit = NARRATION_SETUP_TOKENS if setup_turn else narration_budget(str(action.get("content", "")), NARRATION_MAX_TOKENS)
    if inline_enabled:
        narration_limit += INLINE_STATE_EXTRA_TOKENS
    inline_data = {"delta": None}

    options = NarrationOptions(
        model=MODEL, setup_tokens=NARRATION_SETUP_TOKENS, retry_tokens=NARRATION_RETRY_TOKENS,
        inline_extra_tokens=INLINE_STATE_EXTRA_TOKENS, reasoning_effort=CHAT_REASONING_EFFORT,
        retry_effort=NARRATION_RETRY_EFFORT, queue_timeout=LLM_QUEUE_TIMEOUT,
    )
    chunks = stream_narration(
        messages, started_at=started_at, turn_id=turn_id, visitor_id=visitor_id, setup_turn=setup_turn,
        server_party=bool(party), inline_enabled=inline_enabled, narration_limit=narration_limit,
        inline_data=inline_data, options=options, semaphore=LLM_SEM, check_presence=_check_presence,
        finish_presence=_finish_chat_presence, start_completion=_start_completion, start_stream=_start_stream,
        record_usage=TOKEN_USAGE.record, reasoning_state=_REASONING_STATE, logger=app.logger,
        error_hint=_error_hint, short_error=_short_error,
    )
    chunks = with_combat_header(chunks, game_state)
    staged = stage_narration(
        chunks, party=party, parties=PARTIES, owner=owner, request_id=request_id, action=action,
        inline_data=inline_data, logger=app.logger,
    )
    return Response(
        stream_with_context(staged),
        mimetype="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Turn-Id": turn_id},
    )


def _commit_party_turn(data):
    owner = _owner()
    party_id = _request_id(data["party_id"])
    request_id = _request_id(data.get("request_id"))
    revision = _revision(data)
    saved = commit_party_turn(
        PARTIES, owner, party_id, revision, request_id,
        inline_state_enabled=INLINE_STATE_ENABLED and not ENGINE_BRIEF, extract_state=extract_state,
        schedule_summary=_schedule_summary, logger=app.logger,
    )
    return _snapshot_response(saved)


@app.route("/api/state", methods=["POST"])
def api_state():
    data = request.get_json(silent=True) or {}
    if not isinstance(data,dict): return jsonify({"error":"Ожидается JSON-объект."}),400
    if "party_id" in data:
        try:
            return _commit_party_turn(data)
        except StateUnavailable as exc:
            return jsonify({"error": str(exc)}), 503
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
    if not ALLOW_LEGACY_LLM: return jsonify({"error":"Требуется серверное приключение."}), 403
    messages = data.get("messages") or []
    state = data.get("state") or DEFAULT_STATE
    if (not isinstance(state, dict) or not isinstance(messages, list) or not messages
            or any(not isinstance(message, dict) or not isinstance(message.get("content"), str)
                   for message in messages)):
        return jsonify({"error": "История хода или лист повреждены."}), 400
    turn_id = state_turn_id(request.headers.get("X-Turn-Id"))
    last = messages[-1]
    if not isinstance(last, dict) or last.get("role") != "assistant":
        return jsonify({"error": "У хода отсутствует завершённый ответ мастера."}), 400
    last_id = message_event_id(last, len(messages) - 1)
    if state.get("last_state_event_id") == last_id:
        return jsonify(state)
    try:
        action = messages[-2] if len(messages) > 1 and messages[-2].get("role") == "user" else None
        result = _signed_roll(action, state, messages[:-2])
        updated = extract_state(messages, state, turn_id, result)
    except StateUnavailable as exc:
        return jsonify({"error": str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    _schedule_summary(messages, _header_token("X-Session-Id", 64), turn_id)
    return jsonify(updated)


@app.route("/api/saves")
def api_saves_list():
    """Список сохранений игрока: имя, время записи, размер. Новые сверху."""
    saves = _collect_saves(_client_id())
    if _owner():
        saves.update(_collect_saves(_owner(), shared_saves=False))
    items = [_save_info(name, path) for name, path in saves.items()]
    items.sort(key=lambda x: x["saved_at"], reverse=True)
    return jsonify(items)


@app.route("/api/save", methods=["POST"])
def api_save():
    data = request.get_json(silent=True) or {}
    if not isinstance(data,dict): return jsonify({"error":"Ожидается JSON-объект."}),400
    name = _safe_name(data.get("name")) or "default"
    party = None
    if "party_id" in data:
        try:
            party = PARTIES.get(_owner(), _request_id(data["party_id"]))
            if party["revision"] != _revision(data) or party["draft"]:
                raise PartyConflict("Партия изменилась или ждёт сохранения хода. Откройте её снова.")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    scope = _owner() or _client_id()
    path = _save_path(scope, name)
    if not path.exists() and len(_collect_saves(scope, shared_saves=False)) >= MAX_SAVES_PER_OWNER:
        return jsonify({"error": f"Достигнут предел сохранений ({MAX_SAVES_PER_OWNER}). "
                                 f"Удалите ненужное и повторите."}), 409
    payload = {"schema_version": 3, "messages": data.get("messages") or [],
               "state": data.get("state") or DEFAULT_STATE}
    if party:
        payload.update(messages=party["messages"], state=party["state"], memory=party["memory"])
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    # Backup previous file before replacing; atomic replace avoids partial JSON on crash.
    if path.exists():
        backup = _save_backup(path)
        try:
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=SAVES_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(serialized)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return jsonify({"ok": True, "name": name, "saved_at": path.stat().st_mtime})


@app.route("/api/save/rename", methods=["POST"])
def api_save_rename():
    data = request.get_json(silent=True) or {}
    old = _safe_name(data.get("name"))
    new = _safe_name(data.get("new_name"))
    if not old or not new:
        return jsonify({"ok": False, "error": "нужны name и new_name"}), 400
    if old == new:
        return jsonify({"ok": True, "name": new})

    cid = _client_id()
    src = next((p for p in _save_candidates(cid, old) if p.exists()), None)
    if src is None:
        return jsonify({"ok": False, "error": "сохранение не найдено"}), 404

    dst = _save_path(_owner() or cid, new)
    if dst.exists():
        return jsonify({"ok": False, "error": "сохранение с таким именем уже есть"}), 409
    try:
        os.replace(src, dst)          # время записи при переименовании сохраняется
        src_bak = _save_backup(src)
        if src_bak.exists():
            os.replace(src_bak, _save_backup(dst))
    except OSError as exc:
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500
    return jsonify({"ok": True, "name": new})


@app.route("/api/save/delete", methods=["POST"])
def api_save_delete():
    data = request.get_json(silent=True) or {}
    name = _safe_name(data.get("name"))
    if not name:
        return jsonify({"ok": False, "error": "нужно name"}), 400

    cid = _client_id()
    removed = []
    path = next((candidate for candidate in _save_candidates(cid, name) if candidate.exists()), None)
    if path:
        for f in (path, _save_backup(path)):
            if f.exists():
                try:
                    f.unlink()
                except OSError as exc:
                    return jsonify({"ok": False, "error": str(exc)[:200]}), 500
                removed.append(f.name)
    if not removed:
        return jsonify({"ok": False, "error": "сохранение не найдено"}), 404
    return jsonify({"ok": True, "name": name, "removed": removed})


@app.route("/api/load/<name>")
def api_load(name):
    name = _safe_name(name)
    path = next((p for p in _save_candidates(_client_id(), name) if p.exists()), None)
    if path is None:
        return jsonify({"error": "not found"}), 404
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return jsonify({"error": "save file is corrupted"}), 500
    if isinstance(data, list):
        data = {"messages": data, "state": DEFAULT_STATE}
    return jsonify(data)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
