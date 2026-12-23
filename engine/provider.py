"""Which LLM provider answers the narrator.

The old rule was a single line in app.py:

    USE_YANDEX = bool(YANDEX_API_KEY)

Any leftover YANDEX_API_KEY silently outranked OPENAI_BASE_URL/OPENAI_MODEL, so pointing
the narrator at another OpenAI-compatible endpoint looked like it worked while Yandex kept
answering. Selection is now explicit, overridable, and reportable via /api/health.
"""
from dataclasses import dataclass
from typing import Mapping

YANDEX_BASE_URL = "https://ai.api.cloud.yandex.net/v1"
YANDEX_DEFAULT_MODEL = "deepseek-v4.1-flash"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"

YANDEX_ALIASES = {"yandex", "yandex-ai-studio", "ya", "studio"}
OPENAI_ALIASES = {"openai", "compatible", "openai-compatible", "openrouter", "custom"}


class ProviderConfigError(RuntimeError):
    """Bad or missing provider configuration. The caller turns this into a startup error."""


@dataclass(frozen=True)
class Provider:
    name: str          # "yandex" | "openai"
    label: str         # human-readable, shown in logs and /api/health
    base_url: str | None
    api_key: str
    model: str
    folder_id: str
    source: str        # "LLM_PROVIDER" when explicit, "auto" when inferred
    note: str          # why this provider was chosen, empty when obvious

    @property
    def uses_yandex(self):
        return self.name == "yandex"

    @property
    def key_variable(self):
        return "YANDEX_API_KEY" if self.uses_yandex else "OPENAI_API_KEY"

    @property
    def model_variable(self):
        return "YANDEX_MODEL" if self.uses_yandex else "OPENAI_MODEL"

    def as_dict(self):
        return {"provider": self.label, "model": self.model,
                "provider_selected_by": self.source,
                "provider_note": self.note or None}


def _model_id(folder_id, value):
    if not value.startswith("gpt://"):
        return f"gpt://{folder_id}/{value}"
    return value


def resolve_provider(env: Mapping[str, str]) -> Provider:
    """Pick a provider. Explicit LLM_PROVIDER always wins; auto never prefers Yandex silently."""
    yandex_key = (env.get("YANDEX_API_KEY") or "").strip()
    folder = (env.get("YANDEX_FOLDER_ID") or "").strip()
    openai_key = (env.get("OPENAI_API_KEY") or "").strip()
    openai_url = (env.get("OPENAI_BASE_URL") or "").strip()
    requested = (env.get("LLM_PROVIDER") or "").strip().lower()

    note = ""
    if requested in YANDEX_ALIASES:
        name, source = "yandex", "LLM_PROVIDER"
    elif requested in OPENAI_ALIASES:
        name, source = "openai", "LLM_PROVIDER"
    elif requested in ("", "auto"):
        source = "auto"
        if yandex_key and (openai_key or openai_url):
            # The regression this module exists for: Yandex used to win here, silently.
            name = "openai"
            note = ("Заданы и YANDEX_API_KEY, и OPENAI_*. Выбран OpenAI-совместимый провайдер: "
                    "автовыбор больше не отдаёт приоритет Yandex. Нужен Yandex — LLM_PROVIDER=yandex.")
        elif yandex_key:
            name = "yandex"
        elif openai_key or openai_url:
            name = "openai"
        else:
            raise ProviderConfigError(
                "Не задан провайдер. В Railway Variables укажите OPENAI_API_KEY (и при необходимости "
                "OPENAI_BASE_URL, OPENAI_MODEL) либо YANDEX_API_KEY и YANDEX_FOLDER_ID. "
                "LLM_PROVIDER=auto по умолчанию."
            )
    else:
        raise ProviderConfigError(
            f"LLM_PROVIDER={requested!r} не распознан. Допустимые значения: auto, yandex, openai."
        )

    if name == "yandex":
        if not yandex_key:
            raise ProviderConfigError("LLM_PROVIDER=yandex, но YANDEX_API_KEY не задан.")
        if not folder:
            raise ProviderConfigError("Для Yandex AI Studio задайте YANDEX_FOLDER_ID в Railway Variables.")
        model = _model_id(folder, (env.get("YANDEX_MODEL") or "").strip() or YANDEX_DEFAULT_MODEL)
        return Provider("yandex", "Yandex AI Studio", YANDEX_BASE_URL, yandex_key,
                        model, folder, source, note)

    base_url = openai_url or None
    api_key = openai_key
    if not api_key and base_url:
        api_key = "ollama"
    if not api_key:
        raise ProviderConfigError(
            "LLM_PROVIDER=openai, но OPENAI_API_KEY не задан "
            "(для локального сервера достаточно OPENAI_BASE_URL)."
        )
    model = (env.get("OPENAI_MODEL") or "").strip() or OPENAI_DEFAULT_MODEL
    return Provider("openai", "OpenAI-compatible", base_url, api_key, model, "", source, note)
