"""Quest records, progression and model context."""
import json
import random

from engine.rejections import collect
import re
from copy import deepcopy
from itertools import chain
from uuid import uuid4

from engine.morph import stems, verb, verb1, verb2, verb3, word_stem
from engine.turn_protocol import grounded_event
from engine.world import entry_roles, key, npc_title_and_name, records


NPC_EVENTS = {
    "receive_item": "|".join((
        verb("вруч", "вруча"), verb("переда", "передава"), verb("отда", "отдава"),
        verb("протягива", "протян"), verb("получа", "получ"), verb("да", "дава"),
        verb("вкладыва", "влож"), verb("клад", "кла", "полож", "лож"),
        verb("опуска"), verb("помеща"),
    )),
    "deliver_item": "|".join((
        verb("принима", "приня", "прим"), verb("забира", "забер", "забра", "забир"),
        verb("получа", "получ"), verb("переда", "передава"), verb("вруч", "вруча"),
    )),
    "present_item": "|".join((
        verb("сверя", "свер"), verb("проверя", "провер"), verb("осматрива", "осмотр"),
        verb("подтвержда", "подтверд"), verb("предъявля", "предъяв", "предъявл"),
    )),
    "report": "|".join((
        verb("принима", "приня", "прим"), verb("подтвержда", "подтверд"),
        verb("выслушива", "выслуша"), verb("докладыва", "долож"),
    )),
}
EVENT_TYPES = {*NPC_EVENTS, "visit", "check_passed", "defeat"}

# Формы согласия — одни и на «принимаю», и на «не принимаю».
# «Беру» — про меч, «берусь» — про поручение: возвратные формы отдельно.
ACCEPT_FORMS = "|".join((
    verb1("принима"), r"прим(?:у|ем)", r"принял(?:а|и)?",
    verb1("соглаша"), r"соглашусь", r"согласимся", r"согласил(?:ся|ась|ись)",
    r"соглас(?:ен|на|но|ны)", r"бер(?:усь|ёмся|емся|ёшься|ешься|ётся|ется|утся|ись|итесь)",
    r"брал(?:ся|ась|ись)", r"взял(?:ся|ась|ись)",
))
UNCONFIRMED = re.compile(
    r"\b(?:если|возможно|якобы|мог\w*|уже)\b|\bне\s+(?:" + ACCEPT_FORMS + "|" + "|".join((
        verb("принима", "приня", "прим"), verb("вруч", "вруча"), verb("переда", "передава"),
        verb("проверя", "провер"), verb("подтвержда", "подтвер"), verb("отда", "отдава"),
        verb("получа", "получ"), verb("да", "дава"),
    )) + r")\b",
    re.I,
)
ACCEPT_INTENT = re.compile(r"\b(?:" + ACCEPT_FORMS + r")\b", re.I)
IN_HAND = r"(?:в|на) (?:(?:твою|вашу|раскрытую|протянутую|открытую) ){0,2}(?:руку|ладонь|руки)"
HAND_DESTINATION = r"(?:тебе|вам|" + IN_HAND + r")"
PUT_ITEM = "|".join((
    verb("кла", "клад"), verb("полож"), verb("опуска"), verb("помеща"),
))
RECEIPT_ACTION = re.compile(r"\b(?:" + NPC_EVENTS["receive_item"] + r")\b(.*)", re.I)
TRANSFER_SUBJECT = re.compile(
    r"^[\s*—–-]*(?P<actor>[^:«»,]{1,65}?)\s+"
    r"(?:" + "|".join((
        verb3("кива"), verb3("отвеча"), verb3("подтвержда", "подтвер"), verb3("говор"),
        verb3("наклоня"), verb3("бер", "бра"), verb3("снима", "сня"),
    )) + "|"
    + NPC_EVENTS["receive_item"] + "|" + NPC_EVENTS["deliver_item"] + "|"
    + NPC_EVENTS["present_item"] + r")\b", re.I,
)
TRANSFER_SPEAKER = re.compile(
    r"[—–]\s*(?:" + "|".join((
        verb3("отвеча"), verb3("подтвержда", "подтвер"), verb3("говор"),
    )) + r")\s+(?P<actor>[^,:«»]{1,65}?)(?=\s+и\b|$)", re.I,
)
TRANSFER_INTRODUCTION = re.compile(
    r"\b(?:тебя|вас)\s+" + verb3("встреча") + r"\s+(?P<actor>[^,:«»]{1,65})$", re.I,
)
TRANSFER_PRONOUN = re.compile(r"^[\s*—–-]*(?:он|она)\b", re.I)
TAKES_ITEM = re.compile(
    r"\b(?:" + "|".join((
        verb3("принима", "приня", "прим"), verb3("забира", "забер", "забра", "забир"),
        verb3("получа", "получ"),
    )) + r")\b", re.I,
)
TRANSFER_EVENTS = {"receive_item", "deliver_item", "present_item"}
ACCEPT_CONFIRMATION = re.compile(
    r"\b(?:поручение|задание|квест)\b[^.!?;\n]{0,130}\bпринят(?:о|ы)?\b|"
    r"\b(?:подтвержда\w*|принима\w*)\s+(?:тво[её]\s+)?согласие\b|\bдоговорились\b|"
    r"\b(?:поручение|задание|квест)\s+за\s+(?:вами|тобой)\b", re.I,
)
QUEST_COMPLETION = re.compile(
    r"\b(?:(?:квест\w*|поручени\w*|задани\w*)\b(?:\s+[«\"][^»\"\n]{1,80}[»\"])?\s+"
    r"(?:(?:уже|ещ[её]|пока|полностью|успешно|не)\s+)*"
    r"(?:закрыт(?:о|а|ы)?|заверш[её]н(?:о|а|ы)?|выполнен(?:о|а|ы)?|сдан(?:о|а|ы)?)"
    r"|(?:выполнил|выполнила|закрыл|закрыла|сдал|сдала|завершил|завершила)\s+"
    r"(?:этот\s+|сво[её]\s+)?(?:квест\w*|поручени\w*|задани\w*)\b"
    r"|(?:все\s+)?(?:\d+|два|три|четыре)\s+этапа\s+выполнены)\b", re.I,
)


def _value(record, field):
    value = record.get(field)
    return value.strip()[:160] if isinstance(value, str) else ""


def _formal_stages(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 12:
        return []
    stages = []
    for row in value:
        if not isinstance(row, dict) or not _value(row, "text") or not isinstance(row.get("condition"), dict):
            return []
        condition = row["condition"]
        kind = _value(condition, "event")
        required = ("item",) if kind.endswith("_item") else {"visit": ("location",),
                    "check_passed": ("check_title",), "defeat": ("target_id",)}.get(kind, ())
        if kind not in EVENT_TYPES or any(not _value(condition, field) for field in required):
            return []
        if kind in NPC_EVENTS and not (_value(condition, "npc_id")
                                       or (_value(condition, "npc") and _value(condition, "location"))):
            return []
        cleaned = {field: _value(condition, field) for field in (
            "event", "npc_id", "npc", "role", "item", "location", "check_title", "target_id",
        ) if _value(condition, field)}
        stages.append({"id": uuid4().hex, "text": _value(row, "text"), "done": False, "condition": cleaned})
    return stages


def active_quest_items(quests):
    """Return canonical names of items managed by an open formal quest."""
    return {key(stage["condition"]["item"])
            for quest in quests if isinstance(quest, dict) and quest.get("event_driven")
            and quest.get("status") in {"offered", "active"}
            for stage in quest.get("stages", []) if stage.get("condition", {}).get("item")}


def _mentioned(label, evidence):
    """Названо ли слово из названия — в любой форме: «овца», «овцу», «овец» — одна основа."""
    words = [word_stem(word) for word in re.findall(r"[а-яёa-z]{3,}", key(label))]
    return bool(words) and all(word in stems(evidence) for word in words)


def _item_mentioned(name, evidence, managed):
    if _mentioned(name, evidence):
        return True
    if not key(name):
        return False
    words = key(name).split()
    head = words[1] if len(words) >= 2 and words[0].endswith(("ый", "ая", "ое", "ий", "яя", "ее")) else words[0]
    return _mentioned(head, evidence) and sum(_mentioned(head, label) for label in managed) == 1


STORY_INTENT = {
    "receive_item": "|".join((verb1("принима", "бер", "бра", "забира", "получа", "протягива"),
                              r"прошу", r"возьм(?:у|ём|ем)")),
    "deliver_item": "|".join((verb1("переда", "вруч", "вруча", "отда", "отдава"), verb1("доставля"))),
    "present_item": "|".join((verb1("показыва", "покаж"), verb1("предъявля", "предъяв", "предъявл"),
                              r"сдаю|сдам|сдаём")),
    "report": "|".join((verb1("докладыва", "долож"), verb1("рассказыва", "расскаж"),
                        verb1("сообща", "сообщ"), verb1("отчитыва", "отчита"))),
}
# «Передаёшь/вручаешь/отдаёшь» — герой отдаёт сам; третье лицо здесь не годится.
HERO_GIVES = "|".join((verb2("переда"), verb2("вруч", "вруча"), verb2("отда", "отдава")))


def _received_in_story(clause, hero_name):
    handoff = RECEIPT_ACTION.search(clause)
    if not handoff:
        return False
    if re.match(PUT_ITEM, handoff[0], re.I):
        return bool(re.search(r"\b" + IN_HAND + r"\b", handoff[1], re.I))
    return bool(re.search(r"\b" + HAND_DESTINATION + r"\b", handoff[1], re.I)
                or _mentioned(hero_name, handoff[1]))


def _story_matches(condition, stage_text, action, clause, hero_name, managed):
    kind = condition["event"]
    intent = STORY_INTENT.get(kind)
    if (not intent or not re.search(r"\b(?:" + intent + r")\b", action, re.I)
            or re.search(r"\bне\s+(?:" + intent + r")\b", action, re.I)
            or (re.search(r"\bесли\b", action, re.I) and (
                kind != "deliver_item" or not re.search(
                    r"\bесли\b[^.!?;]{0,70}\b(?:у меня|в (?:сумке|рюкзаке|инвентаре))\b[^.!?;]{0,30},",
                    action, re.I) or re.search(r"\b(?:нет|не)\b", action, re.I)))
            or UNCONFIRMED.search(clause)
            or re.search(r"\bне\s+(?:" + NPC_EVENTS[kind] + r")\b", clause, re.I)
            or not re.search(r"\b(?:" + NPC_EVENTS[kind] + r")\b", clause, re.I)):
        return False
    if kind == "report":
        parts = re.split(r",\s*что\s+|:\s*", stage_text, maxsplit=1, flags=re.I)
        return (len(parts) == 2 and _mentioned(parts[1].rstrip("."), action)
                and _mentioned(parts[1].rstrip("."), clause)
                and re.search(r"\b(?:доклад\w*|отч[её]т\w*)\b", clause, re.I)
                and not re.search(r"\bне\b", clause, re.I))
    if kind == "receive_item" and not _received_in_story(clause, hero_name):
        return False
    if kind == "deliver_item" and not re.search(
            r"\b(?:" + verb("принима", "приня", "прим", "забира", "забер", "забра", "забир",
                             "получа", "получ") + "|" + HERO_GIVES + r")\b", clause, re.I):
        return False
    return _item_mentioned(condition["item"], action, managed)


def _quest_location(label, state, locations):
    wanted = key(label)
    if not wanted:
        return ""
    names = {key(row.get("location")) for row in records(state)}
    names.update(key(row["name"]) for row in records(state) if row.get("kind") == "location")
    names.update(locations)
    if wanted in names:
        return wanted
    candidates = {name for name in names if name.startswith(wanted + " ")}
    return candidates.pop() if len(candidates) == 1 else wanted


def _new_delivery_recipient(state, condition, action, clause, actor, evidence, scene_location, locations):
    """Resolve a first meeting when the agreed recipient explicitly takes the item."""
    if condition["event"] != "deliver_item" or condition.get("npc_id"):
        return None
    title, bare_name = npc_title_and_name(condition.get("npc"))
    roles = entry_roles({"role": condition.get("role")}) if condition.get("role") else set()
    if title:
        roles.add(title)
    destination = _quest_location(condition.get("location"), state, locations)
    if (not bare_name or not destination or destination != scene_location or len(roles) > 1
            or not _mentioned(bare_name, action)
            or any(npc_title_and_name(npc["name"])[1] == bare_name
                   for npc in records(state) if npc.get("kind") == "npc")):
        return None
    if roles and not any(_mentioned(role, action) or _mentioned(role, evidence) for role in roles):
        return None
    if not TAKES_ITEM.search(clause) or not _mentioned(bare_name, actor):
        return None
    raw_name = condition["npc"]
    name = re.search(r"\b" + re.escape(bare_name) + r"\b", raw_name, re.I)
    return {"kind": "npc", "name": name[0] if name else bare_name.capitalize(),
            "location": state["scene"]["location"], "life_state": "alive", "evidence": evidence,
            **({"role": next(iter(roles))} if roles else {})}


def _participant(state, condition, proposal, evidence, locations, stage_text):
    roster = [npc for npc in records(state) if npc.get("kind") == "npc"]
    known_ids = {npc["id"] for npc in roster}
    stored_id = condition.get("npc_id")
    # Model-generated aliases cannot stand in for a server ID. Recover old
    # conditions only when the original stage names a unique local NPC.
    unresolved_id = stored_id and stored_id not in known_ids
    if unresolved_id and not condition.get("npc") and not condition.get("location"):
        return ""
    npc_id = _value(proposal, "npc_id")
    location = _quest_location(condition.get("location") or proposal.get("location"), state, locations)
    expected_roles = entry_roles({"role": condition.get("role")}) if condition.get("role") else set()
    if location and location not in locations:
        return ""
    candidates = [npc for npc in roster if key(npc.get("location")) in locations
                  and (not location or key(npc.get("location")) == location)
                  and (not stored_id or unresolved_id or npc["id"] == stored_id)
                  and (not unresolved_id or condition.get("npc")
                       or _mentioned(npc_title_and_name(npc["name"])[1], stage_text))
                  and (not condition.get("npc") or npc_title_and_name(npc["name"])[1]
                       == npc_title_and_name(condition["npc"])[1])
                  and (not npc_title_and_name(condition.get("npc"))[0]
                       or npc_title_and_name(condition["npc"])[0] in entry_roles(npc))
                  and (not condition.get("role") or bool(expected_roles & entry_roles(npc)))]
    if len(candidates) != 1:
        return ""
    npc = candidates[0]
    location = key(npc.get("location"))
    if npc_id:
        if npc["id"] != npc_id and not (unresolved_id and stored_id == npc_id):
            return ""
    elif proposal.get("npc") or proposal.get("location"):
        if (npc_title_and_name(proposal.get("npc"))[1] != npc_title_and_name(npc["name"])[1]
                or _quest_location(proposal.get("location"), state, locations) != location):
            return ""
    elif not proposal.get("_from_story"):
        return ""
    npc_id = npc["id"]
    homonyms = [other for other in records(state) if other["id"] != npc_id and other.get("kind") == "npc"
                and npc_title_and_name(other["name"])[1] == npc_title_and_name(npc["name"])[1]]
    roles = entry_roles(npc)
    if any(_mentioned(role, evidence) for other in homonyms for role in entry_roles(other) - roles):
        return ""
    if (proposal.get("_from_story") or unresolved_id) and homonyms:
        action = proposal.get("_action", "")
        if (any(_mentioned(role, action) for other in homonyms for role in entry_roles(other) - roles)
                or not any(_mentioned(role, evidence) or _mentioned(role, action) for role in roles)):
            return ""
    matched = _mentioned(npc_title_and_name(npc["name"])[1], evidence) and (
        not any(key(other.get("location")) == location for other in homonyms)
        or any(_mentioned(role, evidence) or _mentioned(role, proposal.get("_action", ""))
               for role in roles)
    )
    return npc_id if matched else ""


def _transfer_actor(reply, spans, index, event):
    """Connect a pronoun to its nearest named speaker or actor in the same scene."""
    clause = spans[index].group().strip()
    if not TRANSFER_PRONOUN.match(clause):
        # A player-side delivery names the recipient in the object of the verb.
        if event == "deliver_item" and not TAKES_ITEM.search(clause):
            return clause, clause
        match = TRANSFER_SUBJECT.match(clause)
        if not match:
            return clause, clause
        actor = match["actor"]
        if event == "receive_item" and key(actor) in {"ты", "вы"}:
            source = re.search(r"\b(?:от|из рук)\s+([^,;:]+)$", clause, re.I)
            actor = source[1] if source else ""
        return actor, clause
    for offset in range(index - 1, max(-1, index - 4), -1):
        prefix = spans[offset].group().strip()
        if "\n" in reply[spans[offset].end():spans[offset + 1].start()]:
            break
        earlier = reply[:spans[offset].start()]
        if earlier.rfind("«") > earlier.rfind("»") or earlier.rfind("“") > earlier.rfind("”"):
            continue
        if UNCONFIRMED.search(prefix):
            break
        match = (TRANSFER_SPEAKER.search(prefix) or TRANSFER_INTRODUCTION.search(prefix)
                 or TRANSFER_SUBJECT.match(prefix))
        if match:
            actor = match["actor"].strip()
            if not TRANSFER_PRONOUN.match(actor) and not re.search(r"\b(?:с|у|рядом|вместе|или|и)\b", actor, re.I):
                return actor, reply[spans[offset].start():spans[index].end()].strip()
            break
        if not re.match(r"^\s*(?:[—–«]|(?:мне|нам)\s+нужн\w*\b)", prefix, re.I):
            break
    return "", clause


def reconcile_quest_transfers(reply, state, action):
    """Leave a failed transfer out of the committed narration and later context."""
    quests = state.get("quests") or []
    managed = active_quest_items(quests)
    owned = {key(item.get("name") if isinstance(item, dict) else item) for item in state.get("inventory") or []}
    pending = set()
    for quest in quests:
        if not isinstance(quest, dict) or not quest.get("event_driven") or quest["status"] not in {"offered", "active"}:
            continue
        stage = next((row for row in quest["stages"] if not row["done"]), None)
        condition = stage["condition"] if stage else {}
        name = condition.get("item")
        event = condition.get("event")
        if event == "receive_item" and key(name) not in owned and _item_mentioned(name, action, managed):
            pending.add((name, event))
        elif event == "deliver_item" and key(name) in owned and _item_mentioned(name, action, managed):
            pending.add((name, event))
    for name, event in sorted(pending):
        def replace(match):
            clause = match[0]
            if event == "receive_item":
                handoff = _received_in_story(clause, state.get("name"))
                possession = re.search(r"\bу\s+(?:тебя|вас)\b", clause, re.I)
                label = "Получение"
            else:
                handoff = TAKES_ITEM.search(clause) or re.search(r"\b(?:" + HERO_GIVES + r")\b", clause, re.I)
                possession = re.search(r"\b(?:уже|теперь)\s+у\s+(?:не[её]|него|них)\b", clause, re.I)
                label = "Передача"
            if (handoff or possession) and _item_mentioned(name, clause, managed) and not re.search(
                    r"\b(?:не|нет|если|возможно|якобы)\b", clause, re.I):
                verb = "подтверждено" if event == "receive_item" else "подтверждена"
                return re.match(r"\s*", clause)[0] + f"{label} предмета «{name}» пока не {verb}"
            return clause

        reply = re.sub(r"[^.!?;\n]+", replace, reply)
    return reply


def _record_quest_receipt(inventory, owned, name):
    item_key = key(name)
    if not any(isinstance(row, dict) and key(row.get("name")) == item_key for row in inventory):
        inventory.append({"id": uuid4().hex, "name": name, "quantity": 1})
    owned[item_key] = max(1, owned.get(item_key, 0))


def _clear_pending_document(state, sender_id, name, managed):
    sender = next((npc for npc in records(state) if npc["id"] == sender_id), None)
    if not sender or not isinstance(sender.get("description"), str):
        return
    parts = re.split(r"(?<=[.!?])\s+|;\s*", sender["description"])
    remaining = [part for part in parts if not (
        _item_mentioned(name, part, managed)
        and re.search(r"\bне\s+(?:напис\w*|выда\w*|переда\w*)\b", part, re.I))]
    if remaining != parts:
        sender["description"] = " ".join(remaining)


def _record_delivery_proof(state, quest, stage, action, clause, previous_clause, locations,
                           managed, inventory, owned):
    """A delivery can require a receipt without listing its collection as a separate stage."""
    condition = stage["condition"]
    if condition["event"] != "present_item" or owned.get(key(condition["item"])):
        return
    index = quest["stages"].index(stage)
    if not index:
        return
    delivery = quest["stages"][index - 1]
    if not delivery["done"] or delivery["condition"]["event"] != "deliver_item":
        return
    sender_id = (delivery.get("event") or {}).get("npc_id")
    if not sender_id:
        return
    name = condition["item"]
    receipt = {**delivery["condition"], "npc_id": sender_id, "event": "receive_item", "item": name}
    if not _story_matches(receipt, stage["text"], action, clause, state.get("name"), managed):
        return
    evidence = clause
    if re.match(r"^\s*(?:она|он)\b", clause, re.I):
        evidence = previous_clause + " " + clause
    transfer = re.search(r"\b(?:" + NPC_EVENTS["receive_item"] + r")\b(.*)", clause, re.I)
    if (transfer and (_item_mentioned(name, transfer[1], managed)
                      or (_item_mentioned(name, clause, managed)
                          and re.search(r"\b(?:документ|расписк|квитанц)\w*\b", transfer[1], re.I)))
            and _participant(state, receipt, {"_from_story": True, "_action": action},
                             evidence, locations, delivery["text"])):
        _record_quest_receipt(inventory, owned, name)
        stage["proof_receipt"] = {"npc_id": sender_id, "evidence": clause}
        _clear_pending_document(state, sender_id, name, managed)


def apply_quest_events(state, previous_inventory, proposals, action, reply, result, npc_outcome, *,
                       previous_location=None, previous_quests=None):
    """Apply confirmed events in order and commit their item effects with quest progress."""
    proposals = [{k: v for k, v in event.items() if k not in {"_from_story", "_action", "_actor", "_new_recipient"}}
                 for event in proposals[:16] if isinstance(event, dict)] if isinstance(proposals, list) else []
    quests = {quest["id"]: quest for quest in state["quests"] if quest.get("event_driven") and quest.get("id")}
    if not quests:
        return []
    previous_ids = {quest.get("id") for quest in previous_quests or [] if isinstance(quest, dict)}
    managed = active_quest_items(state["quests"])
    inventory = state.get("inventory")
    if not isinstance(inventory, list):
        inventory = []
    state["inventory"] = inventory
    scene_location = key((state.get("scene") or {}).get("location"))
    locations = {scene_location, key(previous_location)} - {""}
    owned = {}
    for item in previous_inventory:
        name = key(item.get("name") if isinstance(item, dict) else item)
        count = item.get("quantity", 1) if isinstance(item, dict) else 1
        if name and type(count) is int and count > 0:
            owned[name] = owned.get(name, 0) + count
    spans = [match for match in re.finditer(r"[^.!?;\n]+", reply) if match.group().strip()]
    clauses = [match.group().strip() for match in spans]
    offered = [quest for quest in quests.values()
               if quest["status"] == "offered" and quest["id"] in previous_ids]
    refused = bool(UNCONFIRMED.search(action))
    claimed_offer = set()
    for quest in offered:
        condition = quest["stages"][0]["condition"]
        others = [other for other in quests.values() if quest_name(other) != quest_name(quest)]
        for clause in clauses:
            echoed_accept = (condition["event"] == "receive_item" and _mentioned(quest["name"], clause)
                             and re.search(r"\bберусь\s+за\b[^.]{1,130}\bподтверждает\b", clause, re.I)
                             and _participant(state, condition, {"_from_story": True, "_action": action},
                                              clause, locations, quest["stages"][0]["text"]))
            if (not refused and not UNCONFIRMED.search(clause)
                    and (ACCEPT_CONFIRMATION.search(clause) or echoed_accept)
                    and all(not _mentioned(other["name"], clause) for other in others)
                    and (_mentioned(quest["name"], clause) or _mentioned(quest["name"], action)
                         or len(offered) == 1)):
                proposals.insert(0, {"quest_id": quest["id"], "event": "accept", "evidence": clause})
                claimed_offer.add(quest["id"])
                break
    before = {quest["id"]: (quest["status"], quest.get("current_stage", 0)) for quest in quests.values()}
    attempted = {event["quest_id"] for event in proposals if isinstance(event.get("quest_id"), str)}
    attempted.update(quest["id"] for quest in offered
                     if _mentioned(quest["name"], action)
                     and (ACCEPT_INTENT.search(action)
                          or any(ACCEPT_CONFIRMATION.search(clause) for clause in clauses)))
    claimed = {quest["id"] for quest in quests.values()
               if _mentioned(quest["name"], action) and QUEST_COMPLETION.search(reply)}
    attempted.update(claimed)
    transfer_attempts = {}
    story_proposal = {"_from_story": True, "_action": action}

    def story_events():
        # Each quote may advance only one unambiguous pending stage.
        for index, clause in enumerate(clauses):
            previous_clause = clauses[index - 1] if index else ""
            matches = []
            for quest in quests.values():
                if quest["id"] not in previous_ids or quest["status"] not in {"active", "offered"}:
                    continue
                stage = next((row for row in quest["stages"] if not row["done"]), None)
                if not stage:
                    continue
                condition = stage["condition"]
                _record_delivery_proof(state, quest, stage, action, clause, previous_clause,
                                       locations, managed, inventory, owned)
                if not _story_matches(condition, stage["text"], action, clause, state.get("name"), managed):
                    continue
                attempted.add(quest["id"])
                event_type = condition["event"]
                actor, evidence = (clause, clause)
                if event_type in TRANSFER_EVENTS:
                    transfer_attempts[quest["id"]] = stage["id"]
                    actor, evidence = _transfer_actor(reply, spans, index, event_type)
                if (index and event_type == "deliver_item"
                        and not _item_mentioned(condition["item"], clause, managed)
                        and _item_mentioned(condition["item"], previous_clause, managed)
                        and re.match(r"^[«*]*\s*(?:ты\s+)?(?:" + HERO_GIVES + r")\s+(?:е[её]|его)\b", clause, re.I)):
                    evidence = reply[spans[index - 1].start():spans[index].end()].strip()
                participant = _participant(state, condition, story_proposal, actor, locations, stage["text"])
                if (index and event_type == "receive_item" and participant
                        and not _item_mentioned(condition["item"], evidence, managed)
                        and _item_mentioned(condition["item"], previous_clause, managed)
                        and re.search(r"\b(?:его|е[её])\b", clause, re.I)
                        and _participant(state, condition, story_proposal, previous_clause,
                                         locations, stage["text"]) == participant
                        and "\n" not in reply[spans[index - 1].end():spans[index].start()]):
                    evidence = reply[spans[index - 1].start():spans[index].end()].strip()
                recipient = None if participant else _new_delivery_recipient(
                    state, condition, action, clause, actor, evidence, scene_location, locations,
                )
                if participant or recipient:
                    matches.append((quest, stage, recipient, evidence, actor))
            if len(matches) == 1:
                quest, stage, recipient, evidence, actor = matches[0]
                yield {"quest_id": quest["id"], "stage_id": stage["id"], "event": stage["condition"]["event"],
                       "evidence": evidence, "item": stage["condition"].get("item"), "_from_story": True,
                       "_actor": actor, "_new_recipient": recipient}

    for event in chain(proposals, story_events()):
        quest = quests.get(_value(event, "quest_id"))
        evidence = event.get("evidence")
        if not quest or not grounded_event(evidence, reply) or len(evidence) > 600 or UNCONFIRMED.search(evidence):
            continue
        event_type = _value(event, "event")
        if event_type == "accept" and quest["status"] == "offered":
            sole_offer = sum(1 for other in quests.values() if other["status"] == "offered") == 1
            if (not UNCONFIRMED.search(action)
                    and (_mentioned(quest["name"], action) or _mentioned(quest["name"], evidence) or sole_offer)
                    and (ACCEPT_CONFIRMATION.search(evidence)
                         or re.search(r"\b(?:принят\w*|соглас\w*|договорил\w*|подтвержда\w*)\b", evidence, re.I))):
                quest["status"] = "active"
            continue
        if event_type == "abandon" and quest["status"] in {"offered", "active"}:
            if (_mentioned(quest["name"], action)
                    and re.search(r"\b(?:отказываюсь\s+от|бросаю)\b", action, re.I)
                    and not re.search(r"\bне\s+(?:отказываюсь|бросаю)\b", action, re.I)
                    and re.search(r"\b(?:отказ\w*|прекращ\w*)\b", evidence, re.I)):
                quest["status"] = "failed"
            continue
        if quest["status"] not in {"active", "offered"}:
            continue
        stage = next((stage for stage in quest["stages"] if not stage["done"]), None)
        if not stage or stage["id"] != _value(event, "stage_id"):
            continue
        if any(old.get("event", {}).get("evidence", "").strip() == evidence.strip()
               for old in quest["stages"] if old["done"]):
            continue
        condition = stage["condition"]
        if event_type != condition["event"]:
            continue
        allowed_locations = {scene_location} if event_type == "visit" else locations
        if condition.get("location") and _quest_location(condition["location"], state, locations) not in allowed_locations:
            continue
        npc_id = ""
        new_recipient = event.get("_new_recipient")
        if event_type in NPC_EVENTS:
            actor = event["_actor"] if event.get("_from_story") else evidence
            if event_type in TRANSFER_EVENTS and TRANSFER_PRONOUN.match(actor):
                matching_spans = [index for index, clause in enumerate(clauses)
                                  if actor.strip().rstrip(".!?;") == clause]
                if len(matching_spans) == 1:
                    actor, _ = _transfer_actor(reply, spans, matching_spans[0], event_type)
            npc_id = _participant(state, condition, {**event, "_action": action}, actor, locations, stage["text"])
            if (not (npc_id or new_recipient)
                    or not re.search(r"\b(?:" + NPC_EVENTS[event_type] + r")\b", evidence, re.I)):
                continue
            if (event_type == "receive_item" and re.search(r"\b" + PUT_ITEM + r"\b", evidence, re.I)
                    and not re.search(r"\b" + IN_HAND + r"\b", evidence, re.I)):
                continue
        if event_type == "visit" and not re.search(r"\b(?:прибыва\w*|вход\w*|добира\w*|оказал\w*)\b", evidence, re.I):
            continue
        if event_type == "check_passed":
            check = (result or {}).get("check") or {}
            if ((result or {}).get("success") is not True or check.get("id") != _value(event, "check_id")
                    or key(check.get("title")) != key(condition["check_title"])):
                continue
        if event_type == "defeat" and not (
                npc_outcome and npc_outcome["id"] == condition["target_id"]
                and npc_outcome["hp_before"] > 0 and npc_outcome["hp_after"] == 0):
            continue
        item_name = condition.get("item")
        if item_name:
            item_key = key(item_name)
            if not _item_mentioned(item_name, evidence, managed) or key(event.get("item")) != item_key:
                continue
            items = [row for row in inventory if isinstance(row, dict) and key(row.get("name")) == item_key]
            if event_type == "receive_item":
                _record_quest_receipt(inventory, owned, item_name)
                if any(next_stage["condition"]["event"] == "present_item"
                       and key(next_stage["condition"].get("item")) == item_key
                       for next_stage in quest["stages"] if not next_stage["done"]):
                    _clear_pending_document(state, npc_id, item_name, managed)
            elif not owned.get(item_key):
                continue
            elif event_type == "deliver_item":
                owned[item_key] -= 1
                for row in items[:1]:
                    quantity = row.get("quantity", 1)
                    quantity = quantity if type(quantity) is int and quantity > 0 else 1
                    if owned[item_key]:
                        inventory[inventory.index(row)] = {**row, "quantity": min(quantity, owned[item_key])}
                    else:
                        inventory.remove(row)
        if new_recipient:
            npc_id = uuid4().hex
            state.setdefault("world_entities", []).append({**new_recipient, "id": npc_id})
        if npc_id:
            condition["npc_id"] = npc_id
        if quest["status"] == "offered":
            quest["status"] = "active"
        stage["done"] = True
        stage["event"] = {"type": event_type, "evidence": evidence.strip(),
                          **({"npc_id": npc_id} if npc_id else {})}
        quest["current_stage"] = sum(stage["done"] for stage in quest["stages"])
        if not quest_steps_open(quest):
            quest["status"] = "completed"
    return [f"Квест «{quest['name']}» без изменений: не подтверждён переход или текущий этап."
            + (f" Текущий этап: {pending['text'].rstrip('.')}." if (
                pending := next((stage for stage in quest["stages"] if not stage["done"]), None)) else "")
            for quest in quests.values() if quest["id"] in attempted
            and (quest["id"] in claimed or before[quest["id"]] == (quest["status"], quest.get("current_stage", 0))
                 or any(not stage["done"] and stage["id"] == transfer_attempts.get(quest["id"])
                        for stage in quest["stages"]))
            and quest["status"] in {"offered", "active"}]


def normalize_quest(q):
    if isinstance(q, dict):
        return q
    if isinstance(q, str):
        return {
            "id": "legacy-" + str(random.randint(1000, 9999)),
            "name": q, "type": "side", "status": "active",
            "chain": "", "chain_order": 0,
            "stages": [], "current_stage": 0,
            "rewards": {}, "giver": "", "location": ""
        }
    return None


def apply_combat_quest_events(updated, state, query, reply):
    quests = updated.get("quests") or []
    prior_hp = {entity["id"]: entity.get("hp") for entity in records(state)}
    for entity in records(updated):
        target = entity["id"]
        before = prior_hp.get(target)
        if not (type(before) is int and before > 0 and entity.get("hp") == 0):
            continue
        events = []
        for quest in quests:
            if not quest.get("event_driven") or quest.get("status") != "active":
                continue
            stage = next((stage for stage in quest["stages"] if not stage["done"]), None)
            if stage and stage["condition"].get("event") == "defeat" and stage["condition"]["target_id"] == target:
                events.append({"quest_id": quest["id"], "stage_id": stage["id"], "event": "defeat",
                               "evidence": next((line for line in reply.splitlines()
                                                 if entity["name"] in line and "0/" in line), "")})
        if events:
            apply_quest_events(updated, state.get("inventory") or [], events, query, reply, None,
                               {"id": target, "hp_before": before, "hp_after": 0})


def quest_name(quest):
    name = quest.get("name") if isinstance(quest, dict) else quest
    return " ".join(name.casefold().split()) if isinstance(name, str) else ""


def quest_steps_open(quest):
    stages = quest.get("stages")
    return isinstance(stages, list) and any(isinstance(stage, dict) and not stage.get("done") for stage in stages)


def merge_quests(old, changes, rejected=None):
    """Apply quest changes; every `continue` below writes down why it refused.

    The stage case is the one worth having: a model that lists stages as conditions
    (`{"condition": "..."}`) instead of text gets the whole quest dropped, and before this
    it looked exactly like a model that said nothing about quests at all.
    """
    rejected = collect(rejected)
    merged = [deepcopy(quest) if quest.get("event_driven") else quest
              for value in old if (quest := normalize_quest(value))]
    for index, change in enumerate(changes):
        path = f"quests[{index}]"
        if not isinstance(change, dict):
            rejected.add(path, "не объект")
            continue
        if not quest_name(change):
            rejected.add(path, "нет name")
            continue
        change = dict(change)
        change.pop("reward_terms_evidence", None)
        name = quest_name(change)
        ident = _value(change, "id")
        index = next((i for i, quest in enumerate(merged) if ident and quest.get("id") == ident), None)
        if index is None and not ident:
            matches = [i for i, quest in enumerate(merged)
                       if quest.get("status") in {"offered", "active"} and quest_name(quest) == name]
            index = matches[0] if len(matches) == 1 else None
        if index is None:
            item = {**change, "id": change.get("id") or uuid4().hex}
            item.pop("reward_status", None)
            item.pop("event_driven", None)
            stages = _formal_stages(item.get("stages"))
            staged_rows = item.get("stages")
            if (not stages and isinstance(staged_rows, list)
                    and any(isinstance(row, dict) and "condition" in row for row in staged_rows)):
                rejected.add(path, "стадии заданы условиями, а не текстом")
                continue
            if stages:
                item.update(stages=stages, status="offered", current_stage=0, event_driven=True)
            if item.get("status") == "completed":
                item.pop("rewards", None)
            if isinstance(item.get("reward_condition"), str) and item["reward_condition"].strip():
                item["reward_condition"] = item["reward_condition"].strip()[:360]
                item["reward_status"] = "pending"
            else:
                item.pop("reward_condition", None)
            if item.get("status") == "completed" and quest_steps_open(item):
                item["status"] = "active"
            merged.insert(0, item)
            continue
        previous = merged.pop(index)
        if previous.get("event_driven"):
            merged.insert(0, previous)
            continue
        updated = {**previous, **change, "id": previous.get("id") or change.get("id")}
        if previous.get("reward_condition"):
            updated["reward_condition"] = previous["reward_condition"]
            updated["reward_status"] = previous.get("reward_status", "pending")
        elif previous.get("status") == "offered" and isinstance(change.get("reward_condition"), str):
            condition = change["reward_condition"].strip()[:360]
            if condition:
                updated.update(reward_condition=condition, reward_status="pending")
            else:
                updated.pop("reward_condition", None)
        else:
            updated.pop("reward_condition", None)
            updated.pop("reward_status", None)
        if previous.get("status") in {"completed", "failed"}:
            updated["status"] = previous["status"]
        if "rewards" in previous or previous.get("status") != "offered" or updated.get("status") == "completed":
            updated.pop("rewards", None)
            if "rewards" in previous:
                updated["rewards"] = previous["rewards"]
        previous_stages = previous.get("stages")
        changed_stages = change.get("stages")
        if isinstance(previous_stages, list) and previous_stages:
            def stage_key(stage):
                return quest_name(stage.get("text")) if isinstance(stage, dict) else ""

            patches = [stage for stage in changed_stages if stage_key(stage)] if isinstance(changed_stages, list) else []
            stages = []
            for stage in previous_stages:
                key = stage_key(stage)
                stage_id = stage.get("id") if isinstance(stage, dict) else None
                patch = next((row for row in patches if stage_id and row.get("id") == stage_id), None)
                if patch is None:
                    patch = next((row for row in patches if stage_key(row) == key
                                  and not (stage_id and row.get("id"))), None)
                if key:
                    stage = dict(stage)
                    stage["id"] = stage.get("id") or uuid4().hex
                    if patch and patch.get("done") is True:
                        stage["done"] = True
                stages.append(stage)
            updated["stages"] = stages
        if (previous.get("status") in {"offered", "active"} and updated.get("status") == "completed"
                and quest_steps_open(updated)):
            updated["status"] = "active"
        merged.insert(0, updated)
    seen = set()
    result = []
    for quest in merged:
        stages = quest.get("stages")
        if (quest.get("status") == "active" and quest.get("reward_condition")
                and isinstance(stages, list) and stages
                and all(isinstance(stage, dict) and stage.get("done") is True for stage in stages)):
            quest = {**quest, "status": "completed"}
        identity = quest.get("id") or quest_name(quest)
        if identity and identity in seen:
            continue
        seen.add(identity)
        result.append(quest)
    return result


def quest_context(quests, awarded, awarded_ids=None):
    if not isinstance(quests, list):
        return []
    awarded = set(awarded) if isinstance(awarded, list) and all(isinstance(name, str) for name in awarded) else set()
    awarded_ids = set(awarded_ids) if isinstance(awarded_ids, list) and all(isinstance(i, str) for i in awarded_ids) else set()
    result = []
    for quest in quests:
        if not isinstance(quest, dict) or not isinstance(quest.get("name"), str):
            continue
        status = quest.get("status", "active")
        if status not in {"offered", "active", "completed", "failed"}:
            continue
        stages = quest.get("stages")
        entry = {"name": quest["name"][:100], "status": status}
        for field in ("giver", "location"):
            if isinstance(quest.get(field), str) and quest[field].strip():
                entry[field] = quest[field][:120]
        rewards = quest.get("rewards")
        if isinstance(rewards, dict):
            entry["rewards"] = {key: value for key, value in rewards.items()
                                if key in {"xp", "gold", "silver", "copper"} and type(value) is int}
        elif isinstance(rewards, list):
            entry["rewards"] = [item[:45] for item in rewards[:3] if isinstance(item, str)]
        if quest.get("reward_condition"):
            entry["reward_condition"] = quest["reward_condition"][:240]
            entry["reward_status"] = quest.get("reward_status", "pending")
        if quest.get("id"):
            entry["id"] = quest["id"]
        if quest.get("id") in awarded_ids or (status == "completed" and quest_name(quest) in awarded):
            entry["xp_paid"] = True
        if status in {"offered", "active"} and isinstance(stages, list):
            entry["open"] = [stage["text"][:130] for stage in stages
                             if isinstance(stage, dict) and not stage.get("done")
                             and isinstance(stage.get("text"), str)][:4]
            if quest.get("event_driven"):
                entry["steps"] = [{field: stage[field] for field in ("id", "text", "condition")}
                                  for stage in stages if not stage["done"]][:4]
                entry.pop("open", None)
        result.append(entry)
    result.sort(key=lambda q: q["status"] in {"completed", "failed"})
    excerpt = []
    budget = 2800
    for quest in result[:6]:
        size = len(json.dumps(quest, ensure_ascii=False))
        if size <= budget:
            excerpt.append(quest)
            budget -= size
    return excerpt
