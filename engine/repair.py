"""One more question, asked only where asking can help.

Step 2 gave the engine a list of what it refused. A list nobody acts on is a diary. This turns
it into a second, narrow request: the model is told exactly which elements did not land, why,
and is asked for those alone.

Three rules keep it from becoming a source of new problems.

**Only form is retried.** `Rejections.fields()` returns fields with a SHAPE refusal and nothing
else. An element refused for lack of evidence is not the model's mistake to fix — the narration
did not support it, and inviting a retry invites the model to supply the missing proof. That
would turn a strict engine into a suggestible one. A duplicate is not a mistake at all.

**Only three fields, all append-or-update by id.** facts, npc_actions, quests. A second attempt
replaces an entry rather than adding to it, so the repair cannot possibly double-apply. Transfers
and removals are excluded on purpose: re-sending a transfer that already went through would
subtract the same rope twice, and their failures are almost always about evidence anyway.

**One attempt, never a loop.** A model that has not understood the first correction will not
understand the fifth, and each round is a paid call. The brief says what to send and what not
to invent; if the answer is still unusable, the refusal stays in the journal and the turn ends.

The merge is done by the same functions the first pass used — merge_facts, record_npc_actions,
merge_quests. There is no second set of rules here, only a second chance to satisfy the first.
"""
from campaign import merge_facts, record_npc_actions
from engine.quests import merge_quests
from engine.turn_protocol import grounded_event

# A provider can recognise the corrective request by this line. It is stable on purpose: the
# eval's scripted archetypes branch on it, and a model that has seen it once will see it again.
# A provider can recognise the corrective request by this line. It is stable on purpose: the
# eval's scripted archetypes branch on it, and a model that has seen it once will see it again.
HEADER = "[СЛУЖЕБНЫЙ ПОВТОР]"

# A different request for a different failure. The delta never reached the merge: it was cut off
# by max_tokens, or one field had the wrong type, so nothing was applied at all. That makes the
# whole answer safe to re-ask for verbatim - the state has not moved.
#
# Deliberately not a prefix of HEADER: archetypes and the app tell the two apart by the first
# characters, and one being the start of the other would make both branches fire on one message.
PARSE_HEADER = "[СЛУЖЕБНАЯ ПРАВКА ФОРМАТА]"

BRIEF = """{header}
Предыдущий служебный блок принят частично. Эти элементы не применились:
{reasons}

Верни ОДИН JSON-объект, содержащий только эти ключи: {fields}.
Внутри — только исправленные элементы, без уже принятых.
Не добавляй новых сведений о мире и не придумывай подтверждений: правь форму, а не факты.
Если исправить нечего — верни {{}}."""


def parse_brief(reason):
    """The correction for an answer that could not be read at all.

    The old retry asked again with the same words. A model that ran out of tokens inside the
    object, or that wrote a number as a string, had no reason to behave differently the second
    time - measured: `truncated` and `trailing-comma` stayed at 0 of 8 while paying two calls
    per turn. Naming the failure is the only thing that makes a second attempt a different
    question.
    """
    reason = (reason or "форма ответа не принята").strip()[:300]
    return (f"{PARSE_HEADER}\n"
            f"Предыдущий ответ не принят: {reason}.\n"
            "Верни один компактный JSON-объект: начни прямо с { и заверши }. "
            "Без Markdown, без объяснений, только изменения этого хода. "
            "Для передачи предмета обнови инвентарь, цепочку владельцев и только выполненные этапы. "
            "Если видимый ответ не подтверждает событие, опусти его.")


def brief(refusals):
    """The corrective message, or None when nothing here is worth asking about again."""
    fields = refusals.fields()
    if not fields:
        return None
    reasons = "\n".join("  " + line for line in refusals.reasons_for(fields))
    return BRIEF.format(header=HEADER, reasons=reasons, fields=", ".join(fields))


def merge_repair(state, supplement, fields, *, latest, rejected=None):
    """Apply the second answer through the same merge functions. Returns what was applied."""
    if not isinstance(state, dict) or not isinstance(supplement, dict):
        return []
    applied = []
    if "facts" in fields and isinstance(supplement.get("facts"), list):
        state["facts"] = merge_facts(state.get("facts"), supplement["facts"], rejected=rejected)
        applied.append("facts")
    if "npc_actions" in fields and isinstance(supplement.get("npc_actions"), list):
        # Appends into facts, so it runs after the facts merge and reads the same list.
        state["facts"] = record_npc_actions(
            state.get("facts"), supplement["npc_actions"], state.get("scene") or {},
            state.get("world_minute") or 0,
            lambda evidence: grounded_event(evidence, latest), rejected=rejected,
        )
        applied.append("npc_actions")
    if "quests" in fields and isinstance(supplement.get("quests"), list):
        state["quests"] = merge_quests(state.get("quests"), supplement["quests"],
                                       rejected=rejected)
        applied.append("quests")
    return applied


def attempt(state, messages, refusals, fetch, *, latest, rejected=None):
    """Ask once for the refused elements.

    `fetch` takes a message list and returns a delta dict. It is the caller's job to count the
    call — this module deliberately does not know about budgets or journals.
    """
    text = brief(refusals)
    if not text:
        return []
    try:
        supplement = fetch([*messages, {"role": "user", "content": text}])
    except Exception:                      # noqa: BLE001 - a failed repair must not fail the turn
        return []
    return merge_repair(state, supplement, refusals.fields(), latest=latest, rejected=rejected)
