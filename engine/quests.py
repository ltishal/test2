"""Quest records, progression and model context."""
import json
import random
from uuid import uuid4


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


def quest_name(quest):
    name = quest.get("name") if isinstance(quest, dict) else quest
    return " ".join(name.casefold().split()) if isinstance(name, str) else ""


def quest_steps_open(quest):
    stages = quest.get("stages")
    return isinstance(stages, list) and any(isinstance(stage, dict) and not stage.get("done") for stage in stages)


def merge_quests(old, changes):
    merged = [quest for value in old if (quest := normalize_quest(value))]
    for change in changes:
        if not isinstance(change, dict) or not quest_name(change):
            continue
        change = dict(change)
        change.pop("reward_terms_evidence", None)
        name = quest_name(change)
        index = next((i for i, quest in enumerate(merged)
                      if (change.get("id") and quest.get("id") == change["id"])
                      or quest_name(quest) == name), None)
        if index is None:
            item = {**change, "id": change.get("id") or uuid4().hex}
            item.pop("reward_status", None)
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

            patches = {stage_key(stage): stage for stage in (changed_stages or [])
                       if stage_key(stage)} if isinstance(changed_stages, list) else {}
            stages = []
            for stage in previous_stages:
                key = stage_key(stage)
                patch = patches.pop(key, None)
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
    # Older versions could assign multiple IDs to the same quest.
    seen = set()
    result = []
    for quest in merged:
        stages = quest.get("stages")
        if (quest.get("status") == "active" and quest.get("reward_condition")
                and isinstance(stages, list) and stages
                and all(isinstance(stage, dict) and stage.get("done") is True for stage in stages)):
            quest = {**quest, "status": "completed"}
        name = quest_name(quest)
        if name and name in seen:
            continue
        seen.add(name)
        result.append(quest)
    return result


def quest_context(quests, awarded):
    if not isinstance(quests, list):
        return []
    awarded = set(awarded) if isinstance(awarded, list) and all(isinstance(name, str) for name in awarded) else set()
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
        if quest_name(quest) in awarded:
            entry["xp_paid"] = True
        if status in {"offered", "active"} and isinstance(stages, list):
            entry["open"] = [stage["text"][:130] for stage in stages
                             if isinstance(stage, dict) and not stage.get("done")
                             and isinstance(stage.get("text"), str)][:4]
        result.append(entry)
    result.sort(key=lambda q: q["status"] in {"completed", "failed"})
    excerpt = []
    budget = 1550
    for quest in result[:6]:
        size = len(json.dumps(quest, ensure_ascii=False))
        if size <= budget:
            excerpt.append(quest)
            budget -= size
    return excerpt
