"""Режим содержания: насколько жёстко рассказчик описывает сцены.

    standard — обычный. Прежняя подача без изменений: жестокость и интим — намёком.
    mature   — 18+ (взрослый). Осознанный выбор игрока: кровь, ранения, пытки, казни и брань
               описываются без смягчений; интимные сцены — романтика и накал чувств, без
               откровенных описаний (сцена закрывается на многоточии).

Это настройка рассказчика, а не правило мира, и ось отдельная от story_mode (кубиков):
«свободный + 18+» сочетаются. Числа, Защита, урон, проверки, цены и смерть от выбора не
меняются.

18+ включается только по согласию: в листе лежит content_consent с номером редакции
дисклеймера (CONSENT_VERSION). Согласие на старую редакцию не действует — при смене
версии режим возвращается к обычному, пока игрок не подтвердит заново. Поля content_mode
и content_consent принадлежат серверу: мастер не меняет их своей дельтой.

Два запрета действуют в любом режиме и согласием не снимаются: секс с несовершеннолетними
и сексуальное насилие.
"""
from datetime import datetime, timezone

STANDARD = "standard"
MATURE = "mature"
ORDER = (STANDARD, MATURE)

# Редакция текста дисклеймера. Меняется вместе с текстом: согласие на старую редакцию
# перестаёт действовать, и игрок подтверждает заново.
CONSENT_VERSION = 1

MODE_ALIASES = {
    "обычный": STANDARD, "standard": STANDARD, "16+": STANDARD,
    "18+": MATURE, "18": MATURE, "взрослый": MATURE, "mature": MATURE, "adult": MATURE,
}

# Текст дисклеймера — один источник и для интерфейса, и для API (/api/content-modes).
DISCLAIMER_TEXT = (
    "Режим 18+ делает сцены жёстче: жестокость и насилие — кровь, ранения, пытки, казни, брань; "
    "интимные сцены — романтика и накал чувств, без откровенных описаний: сцена закрывается на "
    "многоточии. Числа и правила мира не меняются. Секс с несовершеннолетними и сексуальное "
    "насилие не описываются ни в каком режиме. Включается только по согласию, выключается в "
    "любой момент в настройках партии."
)

CONSENT_REQUIRED = ("Режим 18+ включается только по согласию: подтвердите, что вам 18+ и вы "
                    "понимаете, что будут жестокие и интимные сцены.")

MODES = {
    STANDARD: {
        "label": "Обычный",
        "summary": "Сцены без смакования: жестокость и интим — намёком.",
    },
    MATURE: {
        "label": "18+",
        "summary": "Жёстче: кровь, пытки, казни, брань; интим — романтика и накал чувств без откровенных описаний.",
    },
}

MATURE_PROMPT = """
РЕЖИМ СОДЕРЖАНИЯ: 18+ (взрослый). Игрок осознанно согласился на более жёсткие сцены.
Жестокость описывай без смягчений: кровь, ранения, пытки, казни, брань — если это уместно в сцене.
Интимные сцены веди как романтику и накал чувств: поцелуи, объятия, раздевание, уход — и сцена закрывается на многоточии; откровенных описаний нет.
Правила и числа мира не меняются: урон, HP, проверки, спасброски, цены и смерть считаются как обычно.
В любом режиме, включая этот, НЕ описываются: секс с несовершеннолетними и сексуальное насилие — ни сценой, ни намёком.
"""


def normalize_content_mode(value):
    """Принимает код режима или русское слово. Неизвестное — обычный."""
    if not isinstance(value, str):
        return STANDARD
    mode = value.strip().casefold()
    if mode in MODES:
        return mode
    return MODE_ALIASES.get(mode, STANDARD)


def content_mode_of(value):
    """Код режима из листа, кода или слова."""
    if isinstance(value, dict):
        return normalize_content_mode(value.get("content_mode"))
    return normalize_content_mode(value)


def is_mature(value):
    return content_mode_of(value) == MATURE


def content_mode_catalog():
    """Полный список для выбора. Один и тот же порядок в интерфейсе и в листе."""
    return [{"mode": mode, **MODES[mode]} for mode in ORDER]


def content_prompt(value):
    """Правила режима для рассказчика. Обычный режим ничего не добавляет."""
    return MATURE_PROMPT if is_mature(value) else ""


def consent_record(now=None):
    """Запись согласия: что подтверждено, по какой редакции и когда."""
    at = now if isinstance(now, str) and now else datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {"accepted": True, "version": CONSENT_VERSION, "at": at}


def consent_valid(value):
    """Годится ли записанное согласие: подтверждено и совпадает с текущей редакцией."""
    return (isinstance(value, dict) and value.get("accepted") is True
            and value.get("version") == CONSENT_VERSION)


def normalize_content_fields(state, *, accepted=False):
    """Привести поля content_mode и content_consent к согласованному виду.

    accepted — согласие, данное прямо сейчас (отмеченная галочка): включает 18+ и пишет
    согласие с текущей редакцией. Без него 18+ держится только на ранее записанном согласии
    той же редакции; иначе режим становится обычным, а согласие сбрасывается. В обычном
    режиме согласия нет.
    """
    state = state if isinstance(state, dict) else {}
    mode = normalize_content_mode(state.get("content_mode"))
    consent = state.get("content_consent")
    if mode == MATURE:
        if accepted:
            consent = consent_record()
        elif not consent_valid(consent):
            return {"content_mode": STANDARD, "content_consent": None}
    else:
        consent = None
    return {"content_mode": mode, "content_consent": consent}
