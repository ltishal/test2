"""Quest records, progression and model context."""
import json
import random
import re
from copy import deepcopy
from itertools import chain
from uuid import uuid4

from engine.turn_protocol import grounded_event
from engine.world import entry_roles, key, npc_title_and_name, records


NPC_EVENTS = {
    "receive_item": r"вруч\w*|переда\w*|отда\w*|протягива\w*|получ[аи]\w*|вкладыва\w*",
    "deliver_item": r"принима\w*|приня\w*|забира\w*|получи\w*|переда\w*|вруча\w*",
    "present_item": r"сверя\w*|проверя\w*|осматрива\w*|подтвержда\w*|предъявля\w*",
    "report": r"принима\w*|подтвержда\w*|выслушива\w*|докладыва\w*",
}
EVENT_TYPES = {*NPC_EVENTS, "visit", "check_passed", "defeat"}
UNCONFIRMED = re.compile(r"\b(?:если|возможно|якобы|мог\w*|уже)\b|\bне\s+(?:прин\w*|вруч\w*|перед\w*|провер\w*|подтверд\w*)", re.I)
ACCEPT_INTENT = re.compile(r"\b(?:принимаю|соглашаюсь|берусь)\b", re.I)
ACCEPT_CONFIRMATION = re.compile(
    r"\b(?:поручение|задание|квест)\b[^.!?;\n]{0,130}\bпринят(?:о)?\b|"
    r"\b(?:подтвержда\w*|принима\w*)\s+(?:тво[её]\s+)?согласие\b|\bдоговорились\b|"
    r"\b(?:поручение|задание|квест)\s+за\s+(?:вами|тобой)\b", re.I,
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
    words = re.findall(r"[а-яa-z]{3,}", key(label))
    content = evidence.casefold().replace("ё", "е")
    return bool(words) and all(re.search(r"\b" + re.escape(word[:-1] if len(word) > 3 else word) + r"[а-яa-z]{0,4}\b",
                                         content) for word in words)


def _item_mentioned(name, evidence, managed):
    if _mentioned(name, evidence):
        return True
    if not key(name):
        return False
    head = key(name).split()[0]
    return _mentioned(head, evidence) and sum(_mentioned(head, label) for label in managed) == 1


STORY_INTENT = {
    "receive_item": r"принимаю|беру|забираю|получаю|протягиваю",
    "deliver_item": r"передаю|вручаю|отдаю|доставляю",
    "present_item": r"показываю|предъявляю|сдаю",
    "report": r"докладываю|рассказываю|сообщаю|отчитываюсь",
}


def _story_matches(condition, stage_text, action, clause, hero_name):
    kind = condition["event"]
    intent = STORY_INTENT.get(kind)
    if (not intent or not re.search(r"\b(?:" + intent + r")\b", action, re.I)
            or re.search(r"\b(?:если\s+|не\s+(?:" + intent + r")\b)", action, re.I)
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
    if kind == "receive_item":
        handoff = re.search(r"\b(?:" + NPC_EVENTS[kind] + r")\b(.*)", clause, re.I)
        if not (re.search(r"\b(?:тебе|вам|в тво[ию] (?:руки|ладонь))\b", handoff[1], re.I)
                or _mentioned(hero_name, handoff[1])):
            return False
    if kind == "deliver_item" and not re.search(
            r"\b(?:принима\w*|приня\w*|забира\w*|получи\w*|переда[её]шь|вручаешь)\b", clause, re.I):
        return False
    return _mentioned(key(condition["item"]).split()[0], action)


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


def _new_delivery_recipient(state, condition, action, evidence, scene_location, locations):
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
    subject = re.match(r"\s*[*«—–-]*\s*([^\n,;:]{1,100}?)\s+"
                       r"(?:принимает|принял[аи]?|забирает|получает)\b", evidence, re.I)
    if not subject or not _mentioned(bare_name, subject[1]):
        return None
    raw_name = condition["npc"]
    name = re.search(r"\b" + re.escape(bare_name) + r"\b", raw_name, re.I)
    return {"kind": "npc", "name": name[0] if name else bare_name.capitalize(),
            "location": state["scene"]["location"], "life_state": "alive", "evidence": evidence,
            **({"role": next(iter(roles))} if roles else {})}


def _participant(state, condition, proposal, evidence, locations):
    npc_id = _value(proposal, "npc_id")
    location = _quest_location(condition.get("location") or proposal.get("location"), state, locations)
    expected_roles = entry_roles({"role": condition.get("role")}) if condition.get("role") else set()
    if location and location not in locations:
        return ""
    candidates = [npc for npc in records(state) if npc.get("kind") == "npc"
                  and key(npc.get("location")) in locations
                  and (not location or key(npc.get("location")) == location)
                  and (not condition.get("npc_id") or npc["id"] == condition["npc_id"])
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
        if npc["id"] != npc_id:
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
    if proposal.get("_from_story") and homonyms:
        action = proposal.get("_action", "")
        if (any(_mentioned(role, action) for other in homonyms for role in entry_roles(other) - roles)
                or not any(_mentioned(role, evidence) or _mentioned(role, action) for role in roles)):
            return ""
    matched = _mentioned(npc_title_and_name(npc["name"])[1], evidence) and (
        not any(key(other.get("location")) == location for other in homonyms)
        or any(_mentioned(role, evidence) or (proposal.get("_from_story") and _mentioned(role, proposal["_action"]))
               for role in roles)
    )
    return npc_id if matched else ""


def apply_quest_events(state, previous_inventory, proposals, action, reply, result, npc_outcome, *,
                       previous_location=None, previous_quests=None):
    """Apply confirmed events in order and commit their item effects with quest progress."""
    proposals = [{k: v for k, v in event.items() if k not in {"_from_story", "_action", "_new_recipient"}}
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
    clauses = [match.group().strip() for match in re.finditer(r"[^.!?;\n]+", reply) if match.group().strip()]
    offered = [quest for quest in quests.values() if quest["status"] == "offered"
               and quest["id"] in previous_ids and _mentioned(quest["name"], action)]
    explicit_accept = ACCEPT_INTENT.search(action) and not re.search(
        r"\b(?:если|возможно|не\s+(?:принимаю|соглашаюсь|берусь))\b", action, re.I)
    if explicit_accept and len(offered) == 1:
        for clause in clauses:
            if (not UNCONFIRMED.search(clause) and ACCEPT_CONFIRMATION.search(clause)
                    and all(not _mentioned(other["name"], clause) for other in quests.values()
                            if quest_name(other) != quest_name(offered[0]))):
                proposals.insert(0, {"quest_id": offered[0]["id"], "event": "accept", "evidence": clause})
                break
    before = {quest["id"]: (quest["status"], quest.get("current_stage", 0)) for quest in quests.values()}

    def story_events():
        # Each quote may advance only one unambiguous pending stage.
        for clause in clauses:
            matches = []
            for quest in quests.values():
                if quest["id"] not in previous_ids or quest["status"] != "active":
                    continue
                stage = next((row for row in quest["stages"] if not row["done"]), None)
                if not stage:
                    continue
                condition = stage["condition"]
                if not _story_matches(condition, stage["text"], action, clause, state.get("name")):
                    continue
                participant = _participant(state, condition, {"_from_story": True, "_action": action}, clause, locations)
                recipient = None if participant else _new_delivery_recipient(
                    state, condition, action, clause, scene_location, locations,
                )
                if participant or recipient:
                    matches.append((quest, stage, recipient))
            if len(matches) == 1:
                quest, stage, recipient = matches[0]
                yield {"quest_id": quest["id"], "stage_id": stage["id"], "event": stage["condition"]["event"],
                       "evidence": clause, "item": stage["condition"].get("item"), "_from_story": True,
                       "_action": action, "_new_recipient": recipient}

    for event in chain(proposals, story_events()):
        quest = quests.get(_value(event, "quest_id"))
        evidence = event.get("evidence")
        if not quest or not grounded_event(evidence, reply) or len(evidence) > 600 or UNCONFIRMED.search(evidence):
            continue
        event_type = _value(event, "event")
        if event_type == "accept" and quest["status"] == "offered":
            if (_mentioned(quest["name"], action) and explicit_accept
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
        if quest["status"] != "active":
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
            npc_id = _participant(state, condition, event, evidence, locations)
            if (not (npc_id or new_recipient)
                    or not re.search(r"\b(?:" + NPC_EVENTS[event_type] + r")\b", evidence, re.I)):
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
                if not items:
                    inventory.append({"id": uuid4().hex, "name": item_name, "quantity": 1})
                owned[item_key] = max(1, owned.get(item_key, 0))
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
            condition.setdefault("npc_id", npc_id)
        stage["done"] = True
        stage["event"] = {"type": event_type, "evidence": evidence.strip(),
                          **({"npc_id": npc_id} if npc_id else {})}
        quest["current_stage"] = sum(stage["done"] for stage in quest["stages"])
        if not quest_steps_open(quest):
            quest["status"] = "completed"
    attempted = {event["quest_id"] for event in proposals if isinstance(event.get("quest_id"), str)}
    attempted.update(quest["id"] for quest in offered if explicit_accept)
    return [f"Квест «{quest['name']}» без изменений: не подтверждён переход или текущий этап."
            for quest in quests.values() if quest["id"] in attempted
            and before[quest["id"]] == (quest["status"], quest.get("current_stage", 0))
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


def merge_quests(old, changes):
    merged = [deepcopy(quest) if quest.get("event_driven") else quest
              for value in old if (quest := normalize_quest(value))]
    for change in changes:
        if not isinstance(change, dict) or not quest_name(change):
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
