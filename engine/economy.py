"""Server-owned coin arithmetic and location-scoped trade offers."""
import hashlib
import random
import re
from copy import deepcopy
from uuid import uuid4

from engine.morph import stems, verb, word_stem

COINS = {"gold": ("зм", 100), "silver": ("см", 10), "copper": ("мм", 1)}
LIMIT = 1_000_000
# Числительные во всех формах, что встречаются в прозе: «до пяти пайков»,
# «не больше трёх», «ста серебряных». Таблица одна на весь модуль.
_NUMERALS = {
    1: ("один", "одна", "одно", "одну", "одного", "одной", "одному", "одним", "одном",
        "одни", "одних", "одними"),
    2: ("два", "две", "двух", "двум", "двумя"),
    3: ("три", "трёх", "трех", "трём", "трем", "тремя"),
    4: ("четыре", "четырёх", "четырех", "четырём", "четырем", "четырьмя"),
}
for _value, _base in ((5, "пять"), (6, "шесть"), (7, "семь"), (9, "девять"), (10, "десять")):
    _NUMERALS[_value] = (_base, _base[:-1] + "и", _base[:-1] + "ью")
_NUMERALS[8] = ("восемь", "восьми", "восемью", "восьмью")
for _value, _word in enumerate(("одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
                                "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать",
                                "девятнадцать"), start=11):
    _NUMERALS[_value] = (_word, _word[:-1] + "и")
_NUMERALS[20] = ("двадцать", "двадцати", "двадцатью")
_NUMERALS[100] = ("сто", "ста", "стам", "стами", "стах")
WORDS = {form: value for value, forms in _NUMERALS.items() for form in forms}
COUNT = r"(?:[1-9][0-9]{0,5}|" + "|".join(sorted(WORDS, key=len, reverse=True)) + ")"
COIN_PHRASE = re.compile(
    rf"\b({COUNT})\s+(золот\w*|серебрян\w*|медн\w*|зм|см|мм)\b", re.I
)
EXCHANGE_INTENT = re.compile(
    r"\b(?:размен|обмен)\w*|\b(?:" + "|".join((
        verb("меня", "поменя"), verb("соглаша", "соглаш", "соглас"), r"соглас(?:ен|на|ны)",
    )) + r")\b", re.I
)
PAID_COIN = re.compile(
    r"\b(?:" + "|".join((
        verb("отда", "отдава"), verb("переда", "передава"),
        verb("плат", "плач", "заплат", "заплач"), verb("уплат", "уплач"),
        verb("меня", "поменя", "разменива", "разменя", "обменива", "обменя"),
    )) + r")\b[^.;!?]{0,90}", re.I
)
EXCHANGE_DONE = re.compile(
    r"(?:обмен|размен)\s+(?:состоялся|заверш[её]н|выполнен)|\b" + verb("разменя") + r"\b|"
    r"\b" + verb("принима", "прин") + r"\b.{1,100}\b(?:" + verb("отсчитыва", "выда", "да") + r")\b",
    re.I | re.S,
)


def wallet(state):
    return {coin: value if type(value := state.get(coin)) is int and value >= 0 else 0
            for coin in COINS}


def wallet_text(state):
    return " · ".join(f"{amount} {COINS[coin][0]}" for coin, amount in wallet(state).items())


def amount(value):
    return type(value) is int and 0 < value <= LIMIT


def grounded(proposal, reply):
    evidence = proposal.get("evidence") if isinstance(proposal, dict) else None
    if not isinstance(evidence, str) or len(evidence.strip()) < 5:
        return False
    return proof_text(evidence) in proof_text(reply) and len(proof_text(evidence)) >= 5


def proof_text(value):
    return " ".join(re.sub(r"[*_`]", "", value).split()).strip(" «»“”\"")


def trade_key(name):
    return " ".join(name.casefold().replace("ё", "е").split()) if isinstance(name, str) else ""


def item_key(name):
    return re.sub(rf'^(?:{COUNT})\s+', '', item_words(name))


def item_words(value):
    value = re.sub(r'\b(?:паек|пайк(?:а|у|ом|е|и|ов|ам|ами|ах))\b', 'паек', trade_key(value))
    value = re.sub(r'\bштифт(?:а|у|ом|е|ы|ов|ам|ами|ах)\b', 'штифт', value)
    return re.sub(r'\bразводн(?:ой|ого|ому|ым|ые|ых|ыми) ключ(?:а|у|ом|е|и|ей|ам|ами|ах)?\b',
                  'разводной ключ', value)


def same_item(left, right):
    """Один и тот же предмет в разных формах: «чёрной рукоятью» и «чёрная рукоять»."""
    left_words = [word_stem(word) for word in item_key(left).split()]
    right_words = [word_stem(word) for word in item_key(right).split()]
    return bool(left_words) and left_words == right_words


def trade_matches(entries, name, *, label, identifier):
    """Prefer IDs and exact names before trying common Russian inflections."""
    for matches in (
        [entry for entry in entries if identifier(entry) == name],
        [entry for entry in entries if item_key(label(entry)) == item_key(name)],
        [entry for entry in entries if same_item(label(entry), name)],
    ):
        if matches:
            return matches

    words = [word_stem(word) for word in item_key(name).split()]
    return [entry for entry in entries
            if words and words == [word_stem(word) for word in item_key(label(entry)).split()]]


def mentions_item(name, evidence):
    """Назван ли предмет — в любой форме: «два пайка», «пяти пайков», «овечек»."""
    words = re.findall(r"\w{3,}", item_key(name))
    if not words:
        return False
    text = item_words(evidence)
    if all(re.search(r"\b" + re.escape(word[:max(3, len(word) - 2)]) + r"\w*\b", text)
           for word in words):
        return True
    text_stems = stems(text)
    return all(word_stem(word) in text_stems for word in words)


RECEIVE = re.compile(
    r"\b(?:" + "|".join((
        verb("получа", "получ"),
        # «Берёт» — это уже не тебе: 3-е лицо в экономике не передача.
        r"беру|бер[её]шь|бер[её]м|бер[её]те|бери|берите",
        verb("забира", "забер", "забра"),
        verb("наход", "найд"), verb("награжда", "наград"), r"награда",
        verb("да", "дава"), verb("вруч", "вруча"), verb("протягива", "протян"),
        verb("пода", "подар"), verb("переда", "передава"), verb("отда", "отдава"), verb("отсчитыва"),
        verb("высыпа", "высып"), verb("плат", "плач"), verb("возвраща", "возврат", "верн"),
        verb("преподнос"),
    )) + r")\b", re.I
)
POSSESSION = re.compile(
    r"\b(?:\u0443 \u0442\u0435\u0431\u044f|\u0443 \u0432\u0430\u0441|\u0432 \u0442\u0432\u043e\u0438\u0445 \u0440\u0443\u043a\u0430\u0445|\u0432 \u0442\u0432\u043e\u0435\u0439 \u0440\u0443\u043a\u0435|"
    r"\u0442\u0435\u043f\u0435\u0440\u044c \u0442\u0432\u043e\u0439|\u0442\u0435\u043f\u0435\u0440\u044c \u0442\u0432\u043e\u044f|\u0442\u0435\u043f\u0435\u0440\u044c \u0442\u0432\u043e\u0451|\u0442\u0435\u043f\u0435\u0440\u044c \u0442\u0432\u043e\u0438)\b", re.I)


def clauses(value):
    return [part for part in re.split(r"(?<=[.!?;:])\s+|\n+", value or "") if part.strip()]


def item_handoff(name, reply, evidence=None):
    """Предмет вручён, получен или оказался у героя по тексту.

    Прежде движок требовал от модели отдельное поле resource_events с цитатой.
    Если оно не приходило, награда и подарок молча терялись: в прозе
    предмет есть, а в инвентаре нет. Теперь правило читается по самой реплике,
    но требование остаётся: имя и передача должны быть в тексте.
    """
    if isinstance(evidence, str) and grounded({"evidence": evidence}, reply):
        return True
    if not mentions_item(name, reply):
        return False
    return any(mentions_item(name, clause) and (RECEIVE.search(clause) or POSSESSION.search(clause))
               for clause in clauses(reply))


# Одноразовые предметы: зелья, пайки, факелы, верёвки. Списываются, когда и
# действие игрока, и подтверждённая реплика мастера говорят об использовании.
CONSUMABLE_NAME = re.compile(
    r"\b(?:зель\w*|эликсир\w*|насто\w*|отвар\w*|маз\w*|бинт\w*|па[её]к\w*|пайк\w*|провиан\w*|"
    r"факел\w*|свеч\w*|вер[её]вк\w*|масл\w*|яд\w*|шашк\w*|бомб\w*|трут\w*)\b", re.I
)
USE_INTENT = re.compile(
    r"\b(?:" + "|".join((
        verb("выпива", "выпи", "выпь", "вып", "допива", "допи", "отпива", "отпи", "пь"),
        verb("съеда", "съест", "съе", "поеда"),
        r"использу\w*", r"использов\w*",
        verb("израсходова", "расходова"),
        verb("трат"),
        verb("броса", "брос", "броси", "кида", "кину"),
        verb("разбива", "разби", "разобь"),
        r"сж[её]г\w*", r"сожг\w*", r"сжига\w*",
        r"заж[её]г\w*", r"зажг\w*", r"зажига\w*",
        verb("лома", "слома"),
        verb("применя", "примени"),
        verb("накладыва", "наложи"),
        verb("вылива", "выли"),
    )) + r")\b", re.I
)
NOT_USE = re.compile(
    r"\b(?:если|бы|мог\w*|хотел\w*|собира\w*|попроб\w*|попыт\w*|намерен\w*|готов\w*|"
    r"не|нет|нельзя|возможно|якобы)\b", re.I
)


def _consumable(entry):
    if isinstance(entry, dict):
        if entry.get("consumable") is True:
            return True
        name = entry.get("name")
    else:
        name = entry
    return isinstance(name, str) and bool(CONSUMABLE_NAME.search(trade_key(name)))


def consumed_items(inventory, reply, action=""):
    """Одноразовые предметы, которые проза уже израсходовала.

    «Выпиваю зелье лечения» + «Ты выпиваешь зелье лечения» — предмет
    списывается, даже если модель не прислала inventory_remove. Нужны оба
    подтверждения: действие игрока и реплика мастера; отказ, условие и
    «попробовал» не считаются.
    """
    if not isinstance(reply, str) or not isinstance(action, str):
        return []
    action_clauses = clauses(action)
    reply_clauses = clauses(reply)
    used, seen = [], set()
    for entry in inventory or []:
        name = entry.get("name") if isinstance(entry, dict) else entry
        if not isinstance(name, str) or name in seen or not _consumable(entry):
            continue
        seen.add(name)
        said = any(mentions_item(name, clause) and USE_INTENT.search(clause) and not NOT_USE.search(clause)
                   for clause in action_clauses)
        confirmed = any(mentions_item(name, clause) and USE_INTENT.search(clause) and not NOT_USE.search(clause)
                        for clause in reply_clauses)
        if said and confirmed:
            used.append({"name": name, "quantity": 1})
    return used


def add_buyback_offer(state, offer, quantity):
    """Проданное торговцу возвращается в его витрину: герой может выкупить его обратно.

    После /sell у торговца появляется (или растёт) предложение купить этот же
    предмет по той же цене и от того же продавца — с пометкой buyback.
    """
    if not isinstance(offer, dict) or not amount(quantity):
        return None
    raw = state.get("shop_offers")
    raw = raw if isinstance(raw, list) else []
    location = offer.get("location")
    item = offer.get("item")
    existing = next((saved for saved in raw if isinstance(saved, dict)
                     and saved.get("direction", "buy") == "buy"
                     and trade_key(saved.get("location")) == trade_key(location)
                     and saved.get("seller_id") == offer.get("seller_id")
                     and same_item(saved.get("item"), item)
                     and saved.get("currency") == offer.get("currency")
                     and saved.get("price") == offer.get("price")), None)
    if existing is not None:
        stock = existing.get("stock", 1)
        existing["stock"] = min(99, (stock if type(stock) is int and stock > 0 else 0) + quantity)
        existing["buyback"] = True
        return existing
    saved = {"location": location, "item": item, "currency": offer.get("currency"), "price": offer.get("price"),
             "seller_id": offer.get("seller_id"), "stock": min(99, quantity), "direction": "buy",
             "offer_id": uuid4().hex, "buyback": True}
    state["shop_offers"] = (raw + [saved])[-100:]
    return saved


def coin_change_grounded(coin, before, after, reply, evidence=None):
    """Кошелёк меняется только на сумму, которая названа в тексте.

    Списание принимается по упоминанию суммы: «берёт пять серебряных».
    Поступление — только с глаголом получения: иначе «цена — пять
    серебряных» зачисляло бы деньги на счёт героя.
    """
    if coin not in COINS or type(after) is not int or after < 0:
        return False
    if isinstance(evidence, str) and grounded({"evidence": evidence}, reply):
        return True
    if type(before) is not int:
        return False
    delta = after - before
    if not delta:
        return True
    paid = abs(delta)
    for clause in clauses(reply):
        if (coin, paid) not in coin_mentions(clause):
            continue
        if delta < 0 or RECEIVE.search(clause):
            return True
    return False

TRADE_WORDS = re.compile(
    r"сто[ия]|цен|прода|куп|отда|покупа|предлага|(?:за|по)\s|[—–:]|\b(?:" + "|".join((
        verb("вруч", "вруча"), verb("протягива", "протян"), verb("принима", "прин"),
        verb("получа", "получ"), verb("да", "дава"), verb("переда", "передава"),
    )) + r")\b", re.I
)
TRADE_NEGATION = re.compile(
    r"\bотказ\w*|\bесли\b|\bможе[тш]\w*|\bне\s+(?:" + "|".join((
        verb("прода", "продава"), verb("куп", "купл", "покупа"), verb("отда", "отдава"),
        verb("переда", "передава"), verb("вруч", "вруча"), verb("да", "дава"),
    )) + r")\b", re.I
)
def trade_evidence(proposal, reply, *, quantity=1):
    if not grounded(proposal, reply): return False
    evidence=proposal['evidence'].casefold().replace('ё','е')
    if not mentions_item(proposal.get('item'), evidence): return False
    price = proposal.get('price')
    stated = {n for coin, n in coin_mentions(evidence) if coin == proposal.get('currency')}
    # Цена может быть названа за штуку, а в прозе стоять общие деньги:
    # «берёт десять серебряных» при цене 5 за два кинжала.
    if price not in stated and not (quantity > 1 and price * quantity in stated): return False
    if not TRADE_WORDS.search(evidence): return False
    if TRADE_NEGATION.search(evidence): return False
    if quantity > 1 and quantity not in {stated_stock(evidence),
                                         stated_item_count(evidence, proposal.get('item'))}: return False
    return True


STOCK = re.compile(rf"\b({COUNT})\s*(?:шт\.?|штук\w*|единиц\w*|порци\w*|предмет\w*|пайк\w*)", re.I)
EXPLICIT_QUOTE = re.compile(
    rf"(?:^|[«\"\n]|[:.]\s+(?:[—–]\s+)?)([А-Яа-яЁё0-9][^«»\"\n:.,;—–]{{1,75}}?)\s+"
    rf"(?:(?:ещ[её]\s+)?({COUNT}),\s+стоит\s+|стоит\s+|[—–]\s*(?:по\s+)?)"
    rf"({COUNT})\s+(золот\w*|серебрян\w*|медн\w*|зм|см|мм)\b"
    r"(?:\s+за\s+(?:штук\w*|кажд\w*)\b)?", re.I
)
TRAILING_STOCK = re.compile(rf'(.+?)\s+({COUNT})$', re.I)
UNIT_PRICE_SUFFIX = re.compile(r'\bза\s+(?:штук\w*|кажд\w*)\b$', re.I)
COUNTED_LIST_QUOTE = re.compile(
    rf'(?:^|[«"]|,\s*(?:и\s+)?|\b(?:есть|в наличии)\s+)'
    rf'({COUNT})\s+([а-яё-]+(?:\s+[а-яё-]+){{0,4}}?)\s*[—–]\s*(?:за|по)\s+'
    rf'{COUNT}\s+(?:золот\w*|серебрян\w*|медн\w*|зм|см|мм)\b', re.I,
)
ITEM_STOCK_QUOTE = re.compile(
    rf'(?:^|[«"]|[.!?]\s+)([а-яё-]+(?:\s+[а-яё-]+){{0,4}}?)\s*[—–]\s*'
    rf'({COUNT})(?:\s+(?:в наличии|штук\w*|шт\.?))?\s*,\s*(?:(по)\s+)?'
    rf'{COUNT}\s+(?:золот\w*|серебрян\w*|медн\w*|зм|см|мм)\b'
    r'(\s+за\s+(?:штук\w*|кажд\w*)\b)?', re.I,
)
DISPLAYED_LIST = re.compile(rf'\bпоказыва(?:я|ет)\s+({COUNT}\b[^.!?;]{{4,130}})[.!?]', re.I)
DISPLAYED_COUNT = re.compile(
    rf'(?:^|[,]\s*|\s+и\s+)({COUNT})\s+([а-яё-]+(?:\s+[а-яё-]+){{0,4}}?)'
    rf'(?=\s+и\s+{COUNT}\b|,|$)', re.I
)


STOCK_PREFIX = (
    r'(?:в наличии|у него есть|у не[её] есть|есть|их оказалось|'
    r'остал(?:ся|ось|ись|ась)|оста(?:ётся|ется|ются))'
)
DISPLAYED_STOCK = (
    r'(?:(?:выставил[аи]?|выложил[аи]?)\s+на прилавок|'
    r'(?:на прилавке|у прилавка(?:\s+(?-i:[А-ЯЁ][а-яё-]+))?|перед тобой)\s+лежат)'
)
EMPTY_STOCK = r'(?:0|ноль|нуль|ни\s+одн(?:ого|ой))'
STOCK_COUNT = rf'(?:{COUNT}|оба|обе|{EMPTY_STOCK})'
STOCK_STATEMENT = rf'(?:не\s+остал(?:ся|ось|ись|ась)\s+(?=ни\s)|{STOCK_PREFIX}\s+)'
EXPLICIT_STOCK = re.compile(
    rf'\b(?:{STOCK_STATEMENT}|(?:{DISPLAYED_STOCK}|перед н(?:им|ей)\s+[—–-])\s+)({STOCK_COUNT})\b',
    re.I,
)
STOCKED_QUOTE = re.compile(
    rf'\b{STOCK_PREFIX}\s+({STOCK_COUNT})\s+([а-яё]+(?:\s+[а-яё]+){{0,3}}?)\s+по\s+'
    rf'({COUNT})\s+(золот\w*|серебрян\w*|медн\w*|зм|см|мм)\b', re.I
)
COUNTED_QUOTE = re.compile(
    rf'\bпересчитыва\w*\s+([а-яё]+(?:\s+[а-яё]+){{0,3}}?)(?=[,.;])'
    rf'[^.!?]{{0,100}}[.!?]\s+их оказалось\s+{STOCK_COUNT}\s*;'
    rf'[^.!?]{{0,80}}\bцен(?:а|ой|у)\s*[:—–-]\s*{COUNT}\s+'
    r'(?:золот\w*|серебрян\w*|медн\w*|зм|см|мм)\s+за (?:штук\w*|кажд\w*)\b', re.I
)
HIS_STOCK_QUOTE = re.compile(
    rf'\bперед н(?:им|ей)\s*[—–-]\s*({STOCK_COUNT})\s+'
    rf'([а-яё]+(?:\s+[а-яё]+){{0,3}}?),?\s+по\s+{COUNT}\s+'
    r'(?:золот\w*|серебрян\w*|медн\w*|зм|см|мм)\s+кажд\w*\b', re.I
)

DISPLAYED_ITEM = re.compile(
    rf'\b{DISPLAYED_STOCK}\s+{STOCK_COUNT}\s+([а-яё]+(?:\s+[а-яё]+){{0,3}}?)'
    r'(?=\s+и называет цену|[,.;!?])', re.I
)
UNIT_PRICE = re.compile(
    rf'(?:называет цену|цена|табличка гласит)\s*[:—–-]\s*{COUNT}\s+'
    r'(?:золот\w*|серебрян\w*|медн\w*|зм|см|мм)\s+за кажд\w*\b', re.I
)
ADJACENT_STOCK = re.compile(
    r'^[»" ,;]*(?:[.!?]\s*)?(?:(?:торговец|продавец|он|она)\s+подтверждает,?\s+что\s+)?'
    r'(?:(?:он|она)\s+сверяется с полкой и сообщает:\s*)?'
    r'(?:после продажи[^.!?;]{0,42}?\s+)?(?:у него\s+|у не[её]\s+|на прилавке\s+|в продаже\s+)?'
    rf'{STOCK_STATEMENT}{STOCK_COUNT}\b([^.!?;»"]{{0,45}})', re.I
)

TRADE_CONTEXT = re.compile(r'торгов|продав|лавк|прилав|таблич|прайс|дощечк\w* с (?:меловой )?надписью', re.I)
ASK_PRICE = re.compile(r'\b(?:спрашива\w*|уточня\w*|узна\w*|покажи\w*)\b[^.?!]{0,80}\b(?:цен\w*|стоит)\b', re.I)


def stated_item_count(value, item):
    """Количество, названное через сам предмет: «два кинжала», «три пайка».

    stated_stock() знает только «2 штуки» и «три предмета».
    Живая проза так не говорит, поэтому покупка двух
    предметов упиралась в проверку склада и отклонялась целиком.
    """
    words = [word for word in item_key(item).split() if len(word) >= 3]
    if not words or not isinstance(value, str):
        return None
    stem = word_stem(words[-1])
    # Беглый гласный и мягкий знак гуляют по корню: «паёк» -> «пак», а в прозе
    # «пайком»; «медальон» -> «медалон», а в прозе «медальонов». Поэтому перед
    # последней согласной — [еёйо]?, а между любыми буквами основы — необязательный «ь».
    letters = [re.escape(ch) for ch in stem]
    letters[-1] = r"[еёйо]?" + letters[-1]
    stem = "ь?".join(letters)
    match = re.search(rf'(?:^|[^\w])({COUNT})\s+(?:[а-яё-]+\s+){{0,2}}?' + stem,
                      item_words(value), re.I)
    if not match:
        return None
    count = match[1].casefold()
    if count in ('оба', 'обе'):
        return 2
    return int(count) if count.isdigit() else WORDS.get(count)


def stated_stock(value):
    value = proof_text(value)
    match = EXPLICIT_STOCK.search(value) or STOCK.search(value)
    if not match:
        return None
    count = match[1].casefold()
    if re.fullmatch(EMPTY_STOCK, count):
        return 0
    if count in ('оба', 'обе'):
        return 2
    return int(count) if count.isdigit() else WORDS[count]


def displayed_offer(item, text):
    shown = [(count, name) for display in DISPLAYED_LIST.finditer(text)
             for count, name in DISPLAYED_COUNT.findall(display[1]) if mentions_item(item, name)]
    return shown[0] if len(shown) == 1 else None


def item_stock_quotes(evidence):
    for match in ITEM_STOCK_QUOTE.finditer(evidence):
        name, count, per_unit, unit_suffix = match.groups()
        if per_unit or unit_suffix or count.casefold() in ('1', 'один', 'одна', 'одну', 'одной'):
            yield name, count, match[0]


def explicit_quote_item(match):
    name = match[1].strip()
    trailing = TRAILING_STOCK.fullmatch(name)
    if not match[2] and trailing and (
            re.search(r'[—–]\s*по\s+', match[0], re.I) or UNIT_PRICE_SUFFIX.search(match[0])):
        return trailing[1], trailing[2]
    return name, match[2]


def offer_stock(item, evidence):
    """Associate a count with its quoted item even when several are shown together."""
    clean = proof_text(evidence)
    quotes = (explicit_quote_item(match) for match in EXPLICIT_QUOTE.finditer(clean))
    counts = [count for name, count in quotes if count and same_item(name, item)]
    counts.extend(match[1] for match in COUNTED_LIST_QUOTE.finditer(clean)
                  if same_item(match[2], item))
    counts.extend(count for name, count, _ in item_stock_quotes(clean)
                  if same_item(name, item))
    if len(set(counts)) == 1:
        count = counts[0]
        return int(count) if count.isdigit() else WORDS[count.casefold()]
    shown = displayed_offer(item, clean)
    if shown:
        count, _ = shown
        return int(count) if count.isdigit() else WORDS[count.casefold()]
    return stated_stock(clean)


def offers_from_story(reply, action=""):
    """Recover explicitly priced items from a sign or a merchant's quote."""
    asks_about_trade = TRADE_CONTEXT.search(action) and re.search(
        r'\b(?:цен\w*|стоит|ассортимент\w*|наличи\w*|остат\w*)\b', action, re.I)
    context = TRADE_CONTEXT.search(reply) or ASK_PRICE.search(action) or asks_about_trade
    if not context:
        return []
    quotes = []
    clean = proof_text(reply)
    for match in EXPLICIT_QUOTE.finditer(clean):
        quoted_name, _ = explicit_quote_item(match)
        name = re.sub(rf'^(?:{COUNT})\s+', '', quoted_name, flags=re.I)
        price = coin_mentions(match[0])
        if not price or len(name.split()) > 6 or re.search(
                r"\b(?:если|может|не|доступно|нужно|называ\w*|подтвержда\w*|говор\w*|"
                r"переда\w*|плати\w*|покупа\w*|прода\w*|цен[ауые])\b", name, re.I):
            continue
        tail = clean[match.end():match.end()+125]
        stock_match = ADJACENT_STOCK.match(tail)
        if stock_match and stock_match[1].strip():
            remainder = stock_match[1].strip()
            if not (re.match(r'^(?:шт\b|штук\w*|единиц\w*)', remainder, re.I)
                    or mentions_item(remainder, name)):
                stock_match = None
        stock = stated_stock(stock_match[0]) if stock_match else offer_stock(name, match[0])
        start = match.start()
        lookback = max(0, start - 260)
        displays = list(DISPLAYED_LIST.finditer(clean[lookback:match.end()]))
        if stock is None and len(displays) == 1:
            candidate = lookback + displays[0].start()
            shown = displayed_offer(name, clean[candidate:match.end()])
            if shown:
                count, display_name = shown
                stock = int(count) if count.isdigit() else WORDS[count.casefold()]
                start = candidate
                if trade_key(display_name).endswith(" " + trade_key(name)):
                    name = display_name
        evidence = clean[start:match.end() + (stock_match.end() if stock_match else 0)].strip(' «»":')
        currency, amount = price[0]
        quotes.append({"item": name, "currency": currency, "price": amount, "stock": 1 if stock is None else stock,
                       "stock_explicit": stock is not None, "evidence": evidence})
    counted = [(match[1], match[2], match[0]) for match in COUNTED_LIST_QUOTE.finditer(clean)]
    counted.extend((count, name, evidence) for name, count, evidence in item_stock_quotes(clean))
    for count, name, evidence in counted:
        currency, price = coin_mentions(evidence)[-1]
        stock = int(count) if count.isdigit() else WORDS[count.casefold()]
        quotes.append({"item": name, "currency": currency, "price": price, "stock": stock,
                       "stock_explicit": True, "evidence": evidence.strip()})
    stocked = [(match[2], match[0]) for pattern in (STOCKED_QUOTE, HIS_STOCK_QUOTE)
               for match in pattern.finditer(clean)]
    stocked.extend((match[1], match[0]) for match in COUNTED_QUOTE.finditer(clean))
    for match in DISPLAYED_ITEM.finditer(clean):
        tail = clean[match.end():match.end()+185]
        unit_price = UNIT_PRICE.search(tail)
        if not unit_price:
            continue
        between = tail[:unit_price.start()]
        if len(re.findall(r'[.!?]', between)) > 1 or DISPLAYED_ITEM.search(between) or EXPLICIT_STOCK.search(between):
            continue
        stocked.append((match[1], clean[match.start():match.end()+unit_price.end()]))
    for name, evidence in stocked:
        price = coin_mentions(evidence)
        if price:
            currency, amount = price[-1]
            if trade_key(name) in ('пайки', 'пайков', 'пайка'):
                name = 'Паёк'
            quotes.append({"item": name, "currency": currency, "price": amount,
                           "stock": stated_stock(evidence), "stock_explicit": True,
                           "evidence": evidence})
    return quotes[:6]


PURCHASE_CANCELLED = re.compile(
    r'\b(?:покупка\s+не\s+состоялась|сделка\s+(?:не\s+состоялась|отменена)|'
    r'ты\s+отказываешься|отказ(?:ался|алась|ываюсь)\s+от\s+покупки|'
    r'не\s+(?:покупаешь|покупаю|купил[аи]?))\b', re.I
)
PURCHASE_COMPLETE = re.compile(
    r'\b(?:покупк\w* состоял\w*|сделка состоял\w*|покупа(?:ешь|ет|ю)|'
    r'купил[аи]?|отда(?:л[аи]?|[её]шь|[её]т)|переда(?:л[аи]?|[её]шь|[её]т)|'
    r'оплатил[аи]?|продал[аи]?|покупка заверш[её]на|принима\w* монет\w*|платишь|забираешь|получаешь|'
    r'бер[её]шь|отсчитываешь|вручает|протягивает|переходит к тебе)\b', re.I
)


def confirmed_purchase(proposal, reply):
    if not isinstance(proposal, dict) or PURCHASE_CANCELLED.search(reply):
        return None
    quantity = proposal.get('quantity', 1)
    # Отсутствующее количество — это одна штука, а не повод отклонить сделку.
    quantity = quantity if type(quantity) is int and 0 < quantity <= 99 else 1
    chunks = re.split(r'(?<=[.!?])\s+|\n+', reply)
    windows = [*chunks, *(' '.join(chunks[i:i + 2]) for i in range(len(chunks) - 1))]
    for evidence in [proposal.get('evidence'), *windows]:
        if not isinstance(evidence, str) or len(evidence) > 400:
            continue
        # A price quote can sit next to an explicit handoff or closing of the
        # deal. Keep them together, without accepting an unrelated transaction.
        if not PURCHASE_COMPLETE.search(evidence):
            continue
        candidate = {**proposal, 'quantity': quantity, 'evidence': evidence}
        if trade_evidence(candidate, reply, quantity=quantity):
            return candidate
    return None


def settle_offer(state, offer, quantity, *, make_change=False):
    if not amount(quantity) or quantity>99: raise ValueError('Количество от 1 до 99.')
    stock=offer.get('stock',1)
    if type(stock) is int and quantity>stock: raise ValueError('У продавца недостаточно товара.')
    result=apply_purchase(state,{**offer,'price':offer['price']*quantity,'quantity':quantity},
                          make_change=make_change)
    consume_offer(state, offer, quantity)
    return result


def consume_offer(state, offer, quantity):
    stock = offer.get("stock", 1)
    if type(stock) is int:
        for saved in state.get('shop_offers',[]):
            if (saved.get('offer_id') and saved.get('offer_id')==offer.get('offer_id')) or (not offer.get('offer_id') and all(saved.get(k)==offer.get(k) for k in ('location','item','seller_id','price','currency','direction'))):
                saved['stock']=stock-quantity


def pay_with_change(balance, currency, price):
    costs = {coin: data[1] for coin, data in COINS.items()}
    needed = price * costs[currency]
    available = sum(balance[coin] * costs[coin] for coin in COINS)
    if available < needed:
        raise ValueError(f"Недостаточно денег. Нужно {price} {COINS[currency][0]}, "
                         f"в кошельке {wallet_text(balance)}.")
    for coin in (currency, *(coin for coin in COINS if coin != currency)):
        used = min(balance[coin], needed // costs[coin])
        balance[coin] -= used
        needed -= used * costs[coin]
    if needed:
        coin = next(coin for coin in reversed(COINS) if balance[coin] and costs[coin] > needed)
        balance[coin] -= 1
        change = costs[coin] - needed
        for coin, value in costs.items():
            count, change = divmod(change, value)
            balance[coin] += count
    return balance


def apply_purchase(state, change, *, make_change=False):
    currency, price, quantity = (change.get(k) for k in ("currency", "price", "quantity"))
    name = change.get("item")
    if (not isinstance(currency, str) or currency not in COINS or not amount(price)
            or not amount(quantity) or quantity > 99 or not trade_key(name) or len(name) > 160):
        raise ValueError("Проверьте цену, валюту и количество покупки.")
    balance = wallet(state)
    converted = make_change and balance[currency] < price
    if converted:
        balance = pay_with_change(balance, currency, price)
    elif balance[currency] < price:
        raise ValueError(f"Покупка не состоялась. Нужно {price} {COINS[currency][0]}, "
                         f"в кошельке {balance[currency]} {COINS[currency][0]}.")
    else:
        balance[currency] -= price
    inventory = deepcopy(state.get("inventory")) if isinstance(state.get("inventory"), list) else []
    # Купленный вариант из базы несёт свои редкость/зачарование/характеристики.
    variant = {field: deepcopy(change[field]) for field in ("mechanics", "rarity", "enchantment", "base")
               if change.get(field)}
    for index, entry in enumerate(inventory):
        if trade_key(entry.get("name") if isinstance(entry, dict) else entry) == trade_key(name):
            item = entry if isinstance(entry, dict) else {"name": entry}
            count = item.get("quantity", 1)
            item["quantity"] = (count if type(count) is int and count > 0 else 1) + quantity
            for field, value in variant.items():
                item.setdefault(field, value)
            inventory[index] = item
            break
    else:
        inventory.append({"name": name.strip(), "quantity": quantity, **variant})
    state.update(inventory=inventory, **(balance if converted else {currency: balance[currency]}))
    result = f"Куплено: {name.strip()} ×{quantity} за {price} {COINS[currency][0]}."
    return f"{result} Кошелёк: {wallet_text(state)}." if converted else result


def apply_exchange(state, change):
    source, target, paid = (change.get(k) for k in ("from", "to", "amount"))
    if (not isinstance(source, str) or not isinstance(target, str) or source not in COINS
            or target not in COINS or source == target or not amount(paid)):
        raise ValueError("Проверьте валюты и сумму размена.")
    received, remainder = divmod(paid * COINS[source][1], COINS[target][1])
    if remainder or not amount(received):
        raise ValueError("Эту сумму нельзя разменять без остатка.")
    balance = wallet(state)
    if balance[source] < paid:
        raise ValueError(f"Размен не состоялся. В кошельке {balance[source]} {COINS[source][0]}.")
    state.update({source: balance[source] - paid, target: balance[target] + received})
    return f"Размен выполнен: {paid} {COINS[source][0]} → {received} {COINS[target][0]}."


def coin_mentions(content):
    found = []
    for match in COIN_PHRASE.finditer(content.casefold().replace("*", "")):
        count, word = match.groups()
        coin = next(key for key, (label, _) in COINS.items()
                    if word == label or word.startswith({"gold": "золот", "silver": "серебрян", "copper": "медн"}[key]))
        found.append((coin, int(count) if count.isdigit() else WORDS[count]))
    return list(dict.fromkeys(found))


def exchange_from_story(action, reply):
    """Old prose-only turns still settle an explicit, confirmed two-coin exchange."""
    if (not EXCHANGE_INTENT.search(action) or not EXCHANGE_DONE.search(reply)
            or re.search(r'\b(?:если|может|готов|пока не|не состоялся)\b', reply, re.I)):
        return None
    expressed = PAID_COIN.search(action)
    if not expressed or re.search(r"\bне\s*$", action[:expressed.start()], re.I):
        return None
    paid = coin_mentions(expressed[0])[:1]
    credited = coin_mentions(reply)
    pairs = [(source, quantity, target, count) for source, quantity in paid
             for target, count in credited if source != target and
             quantity * COINS[source][1] == count * COINS[target][1]]
    if len(pairs) != 1:
        return None
    source, quantity, target, _ = pairs[0]
    return {"from": source, "to": target, "amount": quantity}


def current_offers(state, *, include_sold_out=False, direction="buy"):
    scene = state.get("scene")
    location = trade_key(scene.get("location")) if isinstance(scene, dict) else ""
    raw = state.get("shop_offers")
    if not location or not isinstance(raw, list):
        return []
    from engine.world import records, life_state
    local_sellers={e['id'] for e in records(state) if e.get('kind')=='npc' and life_state(e)=='alive' and trade_key(e.get('location'))==location}
    return [offer for offer in raw if isinstance(offer, dict) and offer.get("direction", "buy") == direction
            and trade_key(offer.get("location")) == location and trade_key(offer.get("item"))
            and isinstance(offer.get("currency"), str) and offer["currency"] in COINS
            and amount(offer.get("price"))
            and (amount(offer.get("stock",1)) or
                 include_sold_out and type(offer.get("stock")) is int and offer["stock"] == 0)
            and (not offer.get('seller_id') or (isinstance(offer.get('seller_id'),str) and offer['seller_id'] in local_sellers))][:20]


# Кто из NPC торгует оружием: витрина вариантов из базы (engine/arsenal.py).
WEAPON_SELLER_ROLES = {'торговец', 'кузнец', 'оружейник'}
# Три полки витрины: улучшенное обычное, магическое редкое, магическое очень редкое.
MERCHANT_VARIANTS = (('необычный', False), ('редкий', True), ('очень редкий', True))


def _coin_price(price):
    """Цена из make_variant() (медные монеты) → удобный номинал: зм, см или мм."""
    if price >= 100 and price % 100 == 0:
        return "gold", price // 100
    if price >= 10 and price % 10 == 0:
        return "silver", price // 10
    return "copper", price


def merchant_restock(state):
    """Витрина торговцев оружием: варианты из базы (engine/arsenal.py).

    Один набор на продавца, локацию и игровой день; кость, стихия, бонус и цена —
    из make_variant(), поэтому в базу варианты не попадают. Купленное (stock 0)
    не восстанавливается. Возвращает обновлённый список shop_offers.
    """
    raw = state.get("shop_offers")
    offers = [offer for offer in raw if isinstance(offer, dict)] if isinstance(raw, list) else []
    scene = state.get("scene")
    location = scene.get("location") if isinstance(scene, dict) else ""
    if not trade_key(location):
        return offers
    from campaign import campaign_minute
    from engine.arsenal import ENCHANTMENTS, roll_variant
    from engine.world import entry_roles, life_state, records
    day = campaign_minute(state) // 1440
    sellers = [e for e in records(state) if e.get("kind") == "npc" and life_state(e) == "alive"
               and trade_key(e.get("location")) == trade_key(location)
               and entry_roles(e) & WEAPON_SELLER_ROLES]
    for seller in sellers[:3]:
        if any(offer.get("source") == "arsenal" and offer.get("seller_id") == seller["id"]
               and offer.get("day") == day and trade_key(offer.get("location")) == trade_key(location)
               for offer in offers):
            continue
        seed = f"arsenal:{seller['id']}:{trade_key(location)}:{day}"
        rng = random.Random(seed)
        shown = set()
        last_charm = None
        for index, (rarity, enchanted) in enumerate(MERCHANT_VARIANTS):
            enchantment = None
            if enchanted:
                charms = [charm for charm in sorted(ENCHANTMENTS) if charm != last_charm]
                enchantment = rng.choice(charms)
                last_charm = enchantment
            variant = None
            for _ in range(8):
                candidate = roll_variant(rng, rarity=rarity, enchantment=enchantment)
                if candidate["name"] not in shown:
                    variant = candidate
                    break
            if variant is None:
                continue
            shown.add(variant["name"])
            offer_id = hashlib.sha256(f"{seed}:{index}:{variant['name']}".encode()).hexdigest()[:16]
            currency, price = _coin_price(variant["price"])
            offers.append({
                "offer_id": offer_id, "location": location, "item": variant["name"],
                "currency": currency, "price": price, "stock": 1,
                "seller_id": seller["id"], "source": "arsenal", "day": day,
                "mechanics": variant["mechanics"], "rarity": variant["rarity"],
                "enchantment": variant["enchantment"], "base": variant["base"],
            })
    return offers[-100:]


BUYBACK = re.compile(
    r"\b(?:" + "|".join((
        verb("скупа", "выкупа", "выкуп", "выкупл"),
        "(?:" + verb("куп", "купл", "покупа") + r")\s+у\s+тебя",
    )) + r")\b", re.I
)
BUYBACK_LIMIT = re.compile(rf'\bдо\s+({COUNT})\s*(?:шт\b|штук\w*|единиц\w*)', re.I)
BUYBACK_QUOTE = re.compile(
    rf'(?:^|[«"„“]|[.:!?—–]\s+)(?P<quote>{BUYBACK.pattern}\s+'
    rf'(?P<item>[^.!?;«»"„“”\n]{{1,120}}?)\s+по\s+'
    rf'{COIN_PHRASE.pattern}(?:,?\s+{BUYBACK_LIMIT.pattern})?)(?=\s*(?:$|[.!?»"“”]))', re.I,
)


def buyback_quotes(state, reply):
    entries = state.get("inventory")
    if not isinstance(entries, list):
        return []
    names = [entry.get("name") if isinstance(entry, dict) else entry for entry in entries]
    unique_names = list(dict.fromkeys(name for name in names if isinstance(name, str)))
    quotes = []
    for match in BUYBACK_QUOTE.finditer(proof_text(reply)):
        matches = trade_matches(unique_names, match["item"], label=lambda name: name, identifier=lambda name: None)
        if len(matches) == 1:
            currency, price = coin_mentions(match["quote"])[0]
            quotes.append({"direction": "sell", "item": matches[0], "currency": currency,
                           "price": price, "evidence": match["quote"]})
    return quotes[:6]


def merge_offers(state, proposed, reply, *, action=""):
    offers = [offer for offer in state.get("shop_offers", []) if isinstance(offer, dict)] if isinstance(state.get("shop_offers"), list) else []
    scene = state.get("scene")
    location = scene.get("location") if isinstance(scene, dict) else ""
    if not trade_key(location):
        return offers
    inferred = offers_from_story(reply, action)
    buybacks = buyback_quotes(state, reply)
    proposals = proposed[:10] if isinstance(proposed, list) else []
    buyback_evidence = [quote["evidence"] for quote in [*proposals, *buybacks] if grounded(quote, reply)
                        and BUYBACK.search(quote["evidence"])]
    accepted = set()
    for quote in [*proposals, *buybacks, *inferred]:
        if not trade_evidence(quote, reply):
            continue
        direction = quote.get("direction", "buy")
        if direction not in ("buy", "sell"):
            continue
        evidence = quote["evidence"]
        if direction == "sell":
            if (not BUYBACK.search(evidence) or re.search(r'\bне\b', evidence, re.I)
                    or len(coin_mentions(evidence)) != 1
                    or not re.search(rf'\bпо\s+{COIN_PHRASE.pattern}|\bза\s+(?:штук\w*|единиц\w*|кажд\w*)\b',
                                     evidence, re.I)):
                continue
        elif BUYBACK.search(evidence) or any(proof_text(evidence) in proof_text(line) for line in buyback_evidence):
            continue
        name, coin, price = (quote.get(k) for k in ("item", "currency", "price"))
        if (not trade_key(name) or len(name) > 160 or not isinstance(coin, str)
                or coin not in COINS or not amount(price)):
            continue
        seller_id=quote.get('seller_id')
        if seller_id is not None and not isinstance(seller_id,str): continue
        if seller_id:
            from engine.world import records, life_state
            seller=next((e for e in records(state) if e['id']==seller_id and e.get('kind')=='npc' and life_state(e)=='alive' and trade_key(e.get('location'))==trade_key(location)),None)
            if not seller or trade_key(seller['name']) not in trade_key(quote['evidence']): continue
        if direction == "sell":
            limit = BUYBACK_LIMIT.search(evidence)
            raw = limit[1].casefold() if limit else None
            evidence_stock = (int(raw) if raw.isdigit() else WORDS[raw]) if raw else None
        else:
            evidence_stock = offer_stock(name, evidence)
        stock = evidence_stock if evidence_stock is not None else quote.get('stock', 1)
        if evidence_stock is None and direction == "buy":
            corroboration = [extra for extra in inferred if extra['stock_explicit']
                             and extra['price'] == price and extra['currency'] == coin
                             and same_item(extra['item'], name)
                             and (proof_text(quote['evidence']) in proof_text(extra['evidence'])
                                  or proof_text(extra['evidence']) in proof_text(quote['evidence']))]
            if len(corroboration) == 1:
                stock = corroboration[0]['stock']
                quote = {**quote, 'evidence': corroboration[0]['evidence'], 'stock_explicit': True}
        elif evidence_stock is None:
            stock = 1
        if type(stock) is not int or not 0 <= stock <= 99:
            continue
        if stock == 0 and offer_stock(name, quote['evidence']) != 0:
            continue
        if stock > 1 and direction == "buy" and offer_stock(name, quote['evidence']) != stock:
            continue
        canonical = next((old["item"] for old in offers
                          if trade_key(old.get("location")) == trade_key(location)
                          and old.get("seller_id") == seller_id and old.get("direction", "buy") == direction
                          and same_item(old.get("item"), name)), name)

        def category(old):
            return trade_key(old.get("location")), item_key(old.get("item")), old.get("direction", "buy")

        group = (trade_key(location), item_key(canonical), direction)
        if not seller_id and (group in accepted or any(
                category(old) == group
                and old.get("seller_id") for old in offers)):
            continue
        previous = next((old for old in offers if category(old) == group and old.get("seller_id") == seller_id), None)
        if previous and previous.get("source") == "arsenal":
            # Витрина торговца из базы: цену и запас задаёт движок, модель их не переписывает.
            continue
        if previous and evidence_stock is None and (direction == "sell" or
                not quote.get('stock_explicit') and not re.search(
                    r"\b(?:в наличии|есть|остал\w*|поступил\w*|запас)\b", quote['evidence'], re.I)):
            stock = previous.get('stock', stock)
        offers = [old for old in offers if category(old) != group or old.get("seller_id") != seller_id]
        saved = {"location": location, "item": (previous or {}).get("item") or name.strip(), "currency": coin, "price": price,
                 "seller_id": seller_id, "stock": stock, "offer_id": (previous or {}).get('offer_id') or uuid4().hex}
        if direction == "sell":
            saved["direction"] = direction
        offers.append(saved)
        accepted.add(group)
    return offers[-100:]


TRADE_PROMPT = """
Торговля: подтверждённый размен передай как exchange:{from,to,amount,evidence}, где amount — сколько монет отдал герой, from/to — gold/silver/copper. Курс 1 зм = 10 см = 100 мм, полученную сумму считает сервер. Названную за единицу цену сохрани в shop_offers:[{item,currency,price,seller_id,stock,evidence}]. evidence содержит название товара, продавца и цену; stock — доступное количество. При покупке используй сохранённую цену, quantity и кошелёк; не объявляй оплату, если нужного номинала не хватает. Для сверки кошелька используй только лист. Успешную покупку передай через purchase и не дублируй кошелёк или инвентарь.
Если герой спрашивает, за сколько торговец купит его предмет, торговец может предложить цену без передачи предмета и выплаты. Покажи явную цену за единицу и лимит, например «Орен говорит: „Скупаю железные мечи по 4 см, до 3 штук“». Передай это в shop_offers с direction:"sell", item — точное название предмета героя, stock — сколько штук торговец примет, evidence — дословная цитата с именем, товаром, ценой и лимитом. Если лимит не указан, доступна продажа одной штуки. Предложи использовать /sell после оценки. Обсуждение цены не меняет кошелёк и инвентарь. /buy и /sell проводит сервер по подтверждённым ценам в текущей локации, /shop показывает оба направления. Торговцы оружием (торговец, кузнец, оружейник) сами выставляют улучшенные и зачарованные варианты из базы: они уже в shop_offers с source:"arsenal", rarity и enchantment — называй цену из витрины и не придумывай другую.
"""
