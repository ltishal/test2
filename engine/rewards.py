"""Server XP for verified noncombat achievements."""
import re
from hashlib import sha256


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
                    or type(dc) is not int or dc < 13 or not RESOLVED.search(evidence)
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
