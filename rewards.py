"""Server XP for verified noncombat achievements."""
import re
from hashlib import sha256
from uuid import uuid4

from engine.combat import award_victory
from engine.economy import COINS, coin_mentions, wallet
from engine.quests import quest_name, quest_steps_open
from engine.turn_protocol import grounded_event


ACHIEVEMENT_XP = {"decisive_clue": 15, "serious_obstacle": 75,
                  "hard_obstacle": 200, "epic_obstacle": 500}
OBSTACLE = re.compile(
    r"\b(?:ловуш\w*|пожар\w*|обвал\w*|пропаст\w*|затоп\w*|заложник\w*|"
    r"пленник\w*|катастроф\w*|разрушен\w*|спасен\w*|спасён\w*)\b", re.I,
)
RESOLVED = re.compile(
    r"\b(?:спас\w*|обезвредил\w*|обезвреж\w*|остановил\w*|предотврат\w*|"
    r"вывел\w*|выводишь|освободил\w*|освобождаешь|преодолел\w*)\b", re.I,
)
UNRESOLVED = re.compile(r"\b(?:не|если|возможно|якобы|можно|мог\w*)\b", re.I)
CLUE = re.compile(r"\b(?:улик\w*|доказательств\w*|доказыва\w*|разгад\w*|"
                  r"раскрыва\w*|тайн\w*|виновни\w*|похитител\w*)\b", re.I)


def saved_keys(values):
    return list(dict.fromkeys(value for value in values if isinstance(value, str))) if isinstance(values, list) else []


def apply_achievement(state, proposals, previous_facts, reply, result):
    """Credit at most one achievement per turn, keyed by an existing game record."""
    recorded = saved_keys(state.get("xp_event_ids"))
    state["xp_event_ids"] = recorded
    if not isinstance(proposals, list):
        return

    facts = {row["id"]: row for row in state["facts"] if row.get("status") == "confirmed"}
    known = {row.get("id") for row in previous_facts if isinstance(row, dict) and row.get("status") == "confirmed"}
    check = (result or {}).get("check") or {}
    for proposal in proposals[:4]:
        if not isinstance(proposal, dict):
            continue
        evidence = proposal.get("evidence")
        if not isinstance(evidence, str) or not 12 <= len(evidence.strip()) <= 340:
            continue
        evidence = evidence.strip()
        if evidence not in reply or UNRESOLVED.search(evidence):
            continue
        kind = proposal.get("kind")
        source = proposal.get("source_id")
        if not isinstance(source, str) or not source:
            continue
        if kind == "decisive_clue":
            fact = facts.get(source)
            if not fact or source in known or fact.get("detail") != evidence or not CLUE.search(evidence):
                continue
            # Use the confirmed discovery as a second key even if the model renames the fact.
            normalized = " ".join(evidence.casefold().split())
            story_key = "clue:" + sha256(normalized.encode()).hexdigest()
        elif kind == "obstacle":
            dc = check.get("dc")
            if (source != check.get("id") or check.get("kind") != "check" or (result or {}).get("success") is not True
                    or type(dc) is not int or dc < 12 or not RESOLVED.search(evidence)
                    or not OBSTACLE.search(evidence + " " + str(check.get("description", "")))):
                continue
            kind = "epic_obstacle" if dc >= 25 else "hard_obstacle" if dc >= 18 else "serious_obstacle"
            story_key = "obstacle:" + sha256(evidence.casefold().encode()).hexdigest()
        else:
            continue
        event_key = ("check:" if kind.endswith("_obstacle") else "fact:") + source
        if event_key in recorded or story_key in recorded:
            continue
        state["xp"] += ACHIEVEMENT_XP[kind]
        recorded.extend((event_key, story_key))
        return


def _apply_conditional_rewards(merged, newly_completed, outcomes, latest):
    changes = {}
    controlled = any(quest.get("reward_condition") for quest in newly_completed.values())
    quests = {quest.get("id"): quest for quest in merged["quests"]
              if isinstance(quest.get("id"), str) and quest.get("reward_condition")}
    for event in outcomes if isinstance(outcomes, list) else []:
        if not isinstance(event, dict) or not isinstance(event.get("id"), str):
            continue
        quest = quests.get(event["id"])
        if not quest or quest.get("status") != "completed" or quest_steps_open(quest):
            continue
        controlled = True
        if quest.get("reward_status") in ("paid", "denied"):
            continue
        outcome = event.get("outcome")
        if outcome not in ("met", "unmet") or not grounded_event(event.get("evidence"), latest):
            continue
        quest["reward_status"] = "paid" if outcome == "met" else "denied"
        quest["reward_evidence"] = event["evidence"]
        rewards = quest.get("rewards")
        if outcome == "met" and isinstance(rewards, dict):
            for key in ("xp", "gold", "silver", "copper"):
                amount = rewards.get(key)
                if type(amount) is int and amount > 0:
                    changes[key] = changes.get(key, 0) + amount
    return changes, controlled


def settle_rewards(merged, current, old_quests, *, outcomes, latest, achievements, result,
                   npc_outcome, letter_rejected, new_character, wallet_evidence):
    # Ordinary rewards use the already recorded quest contract.
    merged["xp"] = max(0, int(current.get("xp", 0) or 0))
    paid = set(saved_keys(current.get("quest_xp_awards")))
    paid_ids = set(saved_keys(current.get("quest_xp_paid_ids")))
    old_completed = {quest.get("id") or quest_name(quest) for quest in old_quests
                     if isinstance(quest, dict) and quest.get("status") == "completed"}
    newly_completed = {
        quest.get("id") or quest_name(quest): quest for quest in merged["quests"]
        if (quest.get("id") or quest_name(quest)) not in old_completed
        and quest.get("status") == "completed" and not quest_steps_open(quest)
    }
    quest_awards, controls_wallet = _apply_conditional_rewards(
        merged, newly_completed, outcomes, latest,
    )
    for quest in newly_completed.values():
        reward = quest.get("rewards")
        quest_id = quest.get("id")
        name = quest_name(quest)
        if (quest.get("reward_condition") or not isinstance(reward, dict)
                or (quest_id in paid_ids if isinstance(quest_id, str) else name in paid)):
            continue
        for currency in (*COINS, "xp"):
            amount = reward.get(currency)
            if type(amount) is int and amount > 0:
                quest_awards[currency] = quest_awards.get(currency, 0) + amount
        paid.add(name)
        if isinstance(quest_id, str):
            paid_ids.add(quest_id)
    merged["xp"] += quest_awards.get("xp", 0)
    # Combat XP: any creature killed by the hero's own blow pays by its threat class — whether
    # it attacked first or the hero started the fight. Before, narrative damage paid only for a
    # prior hostile, so a hero who attacked first could never grow from his own kills.
    if npc_outcome and npc_outcome["hp_before"] > 0 and npc_outcome["hp_after"] == 0:
        prior_target = next((entry for entry in current.get("world_entities") or []
                             if isinstance(entry, dict) and entry.get("id") == npc_outcome["id"]), None)
        target = next((entry for entry in merged["world_entities"] if entry["id"] == npc_outcome["id"]), None)
        if prior_target and target:
            award_victory(merged, target)
    achievements_allowed = not (new_character or letter_rejected or newly_completed or quest_awards)
    apply_achievement(merged, achievements if achievements_allowed else None, current.get("facts") or [], latest, result)
    # Purchases and exchanges already changed current. Outside them, a matched
    # coin find may add money; narration cannot directly credit a reward.
    found_coins = []
    if grounded_event(wallet_evidence, latest):
        for clause in re.split(r"[.!?;\n]+", wallet_evidence):
            if (re.search(r"\b(?:находишь|находите|наш[её]л[аи]?|нашли|подбираешь|подбираете)\b", clause, re.I)
                    and not re.search(r"\b(?:не|если|мог\w*|награду|награда)\b", clause, re.I)):
                found_coins.extend(coin_mentions(clause))
    for currency, balance in wallet(current).items():
        proposed = merged.get(currency)
        proposed = proposed if type(proposed) is int else balance
        award = quest_awards.get(currency, 0)
        if new_character:
            continue
        grounded_find = (currency, proposed - balance) in found_coins
        if letter_rejected or controls_wallet or newly_completed or award:
            # Прибавку движок не подтверждает: награду объявляет контракт квеста, а не проза.
            # Но списание сохраняем — иначе оплата на ходу завершения квеста возвращалась
            # игроку, и «передал деньги за товар» снова расходилось с кошельком.
            merged[currency] = min(proposed, balance) + award
        elif proposed > balance and not grounded_find:
            merged[currency] = balance
        else:
            merged[currency] = proposed
    # Предметная награда: список названий в rewards. Раньше он только показывался в
    # контексте мастера, а в инвентарь попадал лишь по милости модели.
    item_rewards = []
    for quest in newly_completed.values():
        condition = quest.get("reward_condition")
        if condition and quest.get("reward_status") != "paid":
            continue
        reward = quest.get("rewards")
        names = reward if isinstance(reward, list) else (
            reward.get("items") if isinstance(reward, dict) else None)
        for name in names if isinstance(names, list) else []:
            if isinstance(name, str) and name.strip():
                item_rewards.append(" ".join(name.split())[:90])
    if item_rewards and isinstance(merged.get("inventory"), list):
        owned = {" ".join(str(item.get("name") if isinstance(item, dict) else item).casefold().split())
                 for item in merged["inventory"]}
        for name in item_rewards:
            key = " ".join(name.casefold().split())
            if key in owned:
                continue
            merged["inventory"].append({"id": uuid4().hex, "name": name, "quantity": 1})
            owned.add(key)
    merged["quest_xp_awards"] = sorted(paid)
    merged["quest_xp_paid_ids"] = sorted(paid_ids)


# Кривая уровней: XP, с которого начинается уровень. Уровни 2–10 — как были
# (контракт alpha 5.3.2). Дальше вместо ровного «+5000 за уровень» — растущая
# ступень: 3200, 3600, ... 6800 (арифметическая прогрессия, +400 за ступень).
# Сумма та же, что была у плоского хвоста: 50 000 XP на десять уровней, поэтому
# 20-й уровень стоит там же — 62 000 XP, — а ступени больше не равны.
LEVEL_THRESHOLDS = {
    2: 100, 3: 250, 4: 500, 5: 1000, 6: 2000,
    7: 3500, 8: 5500, 9: 8000, 10: 12000,
    11: 15200, 12: 18800, 13: 22800, 14: 27200, 15: 32000,
    16: 37200, 17: 42800, 18: 48800, 19: 55200, 20: 62000,
}
MAX_LEVEL = max(LEVEL_THRESHOLDS)


def level_for_xp(xp):
    level = 1
    for target, threshold in LEVEL_THRESHOLDS.items():
        if xp >= threshold:
            level = target
    return level


def xp_threshold_for_level(level):
    """XP, с которого начинается следующий уровень.

    На потолке (20) следующего уровня нет: xp_next — порог самого 20-го, и
    полоса опыта на максимуме полная. Раньше здесь жило правило «+5000»,
    которое на 20-м уровне отдавало 67 000 — порог несуществующего 21-го.
    """
    if level <= 1:
        return LEVEL_THRESHOLDS[2]
    if level < MAX_LEVEL:
        return LEVEL_THRESHOLDS[level + 1]
    return LEVEL_THRESHOLDS[MAX_LEVEL]
