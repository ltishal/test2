"""Append-only log of real turns, so the model eval can eventually run on real play.

The eval shipped with hand-written scenarios because `saves/parties.sqlite3` had zero rows.
This turns every played turn into corpus material: action, narrator reply, the delta the
model returned, and what the engine actually changed. Then `python -m eval.run --from-log`
measures a candidate model on the audience's own material.

Journaling must never break a turn: every write is best-effort and swallows OSError.
"""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

MAX_FIELD_CHARS = 4000          # a runaway reply must not bloat the log
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
# Keys apply_state touches every turn regardless of what the model said. Excluding them is
# what makes "silent delta" mean "the model's change did not land" rather than "a timestamp moved".
NOISE_KEYS = frozenset({"last_state_event_id"})

# Bumped when what a recorded field *means* changes, not when a field is added.
#
# 2 (5.9.7): `delta` is what the model sent. Before this the journal held a reference to the
# dict apply_state fills in place while merging, so every line carried a normalized delta with
# a default scene, world_minute and facts. `noop` could not fire on any such line, and a corpus
# built from them would rebuild the eval on the ruler that lied. There is no way to recover the
# real deltas - they were never written - so old lines are excluded rather than reinterpreted.
JOURNAL_SCHEMA = 2

# Without the state a turn started from, replaying it is guesswork: whether the hero already
# existed, whether a roll was pending, where they stood — all of it changes the outcome. Only
# small scalar keys and two bounded structures are kept; a snapshot must never bloat the log.
SNAPSHOT_KEYS = ("name", "race", "class", "background", "hp", "max_hp", "gold", "silver",
                 "copper", "stats", "position", "cover", "weapon_in_hand", "pending_check",
                 "scene", "world_minute", "world_second", "character_setup_pending")


def state_snapshot(state):
    if not isinstance(state, dict):
        return {}
    snapshot = {}
    for key in SNAPSHOT_KEYS:
        if key in state and state[key] is not None:
            snapshot[key] = state[key]
    return snapshot


# Which state keys a delta field is allowed to move. Only unambiguous pairs are listed: a field
# that might touch anything is evidence of nothing, and guessing would turn a measurement into
# an opinion. `hp_event` and similar are deliberately absent — they are narration, not state.
DELTA_TARGETS = {
    "hp": ("hp",), "hp_delta": ("hp",), "max_hp": ("max_hp",),
    "gold": ("gold",), "silver": ("silver",), "copper": ("copper",),
    "facts": ("facts",), "npc_actions": ("facts",),
    "quests": ("quests",), "quest_events": ("quests",),
    "inventory": ("inventory",), "inventory_remove": ("inventory",),
    "item_transfers": ("inventory",),
    "scene": ("scene",), "notes": ("notes",),
    "world_minute": ("world_minute",), "elapsed": ("world_minute",),
    "schedule": ("agenda",), "agenda": ("agenda",),
    "relationships": ("relationships",),
    "stats": ("stats",), "skills": ("skills",), "abilities": ("abilities",),
    "position": ("position",), "cover": ("cover",), "weapon_in_hand": ("weapon_in_hand",),
    "languages": ("languages",), "proficiencies": ("proficiencies",),
    "dc_modifier": ("dc_modifier",),
}


def refused_fields(lines):
    """Top-level field names out of `facts[1]: нет id` style lines."""
    found = set()
    for line in lines or []:
        head = str(line).split("[", 1)[0].split(":", 1)[0].strip()
        if head:
            found.add(head)
    return found


def inert_fields(delta, before, after, refused=()):
    """Applicable fields that were accepted, merged, and changed nothing.

    The fourth outcome, and the one that had no name. `rejected` covers what the engine threw
    away, `noop` covers a delta with nothing to apply, `effect` covers what moved. A known field
    that arrives, merges, and leaves the state identical was invisible in all three — the same
    silence this work started from.

    `refused` holds fields that already have element-level refusals. A field that refused
    everything it was given did not "merge to nothing"; it was rejected, and counting it twice
    would inflate the number.
    """
    if not isinstance(delta, dict) or not isinstance(before, dict) or not isinstance(after, dict):
        return []
    refused = set(refused or ())
    inert = []
    for field in delta:
        targets = DELTA_TARGETS.get(field)
        if not targets or field in refused:
            continue
        if all(before.get(key) == after.get(key) for key in targets):
            inert.append(field)
    return sorted(set(inert))


def meaningful_changes(before, after):
    """Top-level state keys whose value actually differs, ignoring per-turn bookkeeping."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    return sorted(key for key in set(before) | set(after)
                  if key not in NOISE_KEYS and before.get(key) != after.get(key))


def _clip(value, limit=MAX_FIELD_CHARS):
    if not isinstance(value, str):
        return value
    return value if len(value) <= limit else value[:limit] + "…"


class TurnJournal:
    def __init__(self, path, max_bytes=DEFAULT_MAX_BYTES):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.written = 0
        self.errors = 0
        self._lock = threading.Lock()

    def record(self, *, turn_id, mode, action, reply, delta, changed,
               model=None, provider=None, setup_turn=False, party_id=None,
               silent=None, effect=None, state_before=None, rejected=None,
               reject_reason=None, repaired=None, inert=None):
        if silent is None:
            silent = bool(delta) and not changed
        entry = {
            "schema": JOURNAL_SCHEMA,
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_id": _clip(turn_id, 64),
            "party_id": _clip(party_id, 64),
            "mode": mode,
            "setup_turn": bool(setup_turn),
            "model": model,
            "provider": provider,
            "action": _clip(action),
            "reply": _clip(reply),
            "delta": delta,
            "state_before": state_snapshot(state_before),
            "changed": list(changed or []),
            # state keys this delta actually moved, isolated from per-turn bookkeeping
            "effect": list(effect or []),
            "silent": silent,
            # Fields the model sent and the engine refused, with the reason. Empty on most
            # turns; a line here is the difference between "the model said nothing" and
            # "the model said something the engine dropped", which used to look identical.
            "rejected": [str(item)[:160] for item in (rejected or [])][:12],
            "reject_reason": _clip(reject_reason, 200),
            # Fields the corrective retry then recovered. A refusal and its repair belong to
            # the same turn: seeing one without the other is how the cost stays honest.
            "repaired": [str(item)[:40] for item in (repaired or [])][:6],
            # Accepted, merged, moved nothing. Neither a refusal nor an empty delta, so until
            # now it showed up nowhere: the turn looked fine and the state stayed put.
            "inert": [str(item)[:40] for item in (inert or [])][:8],
        }
        try:
            line = json.dumps(entry, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            self.errors += 1
            return False
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate()
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
                self.written += 1
        except OSError:
            self.errors += 1          # a full disk must not cost the player their turn
            return False
        return True

    def _rotate(self):
        """One generation of rotation keeps the log bounded without a cron job."""
        try:
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                self.path.replace(self.path.with_suffix(self.path.suffix + ".1"))
        except OSError:
            pass


def schema_trusted(entry):
    """Whether a line was written under a schema whose fields still mean what they say."""
    return isinstance(entry, dict) and entry.get("schema") == JOURNAL_SCHEMA


def usable_entries(path, limit=None):
    """(lines written under the current schema, how many were skipped as stale).

    The count is returned rather than logged because the caller is the one that can say it to
    a person: silently dropping half a journal looks exactly like an empty journal.
    """
    entries = read_entries(path)
    trusted = [entry for entry in entries if schema_trusted(entry)]
    if limit is not None:
        trusted = trusted[-limit:]
    return trusted, len(entries) - len(trusted)


def read_entries(path, limit=None):
    """Oldest first. Malformed lines are skipped: a truncated write must not poison the log."""
    entries, seen = [], 0
    path = Path(path)
    if not path.exists():
        return entries
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    if limit is not None:
        entries = entries[-limit:]
    return entries


def journal_from_env(saves_dir, env=None):
    """TURN_JOURNAL=off disables; TURN_JOURNAL=/path overrides; default <saves>/turns.jsonl."""
    env = os.environ if env is None else env
    raw = (env.get("TURN_JOURNAL") or "").strip()
    if raw.lower() in {"off", "0", "no", "false", "disabled"}:
        return None
    path = Path(raw) if raw else Path(saves_dir) / "turns.jsonl"
    try:
        size = int(env.get("TURN_JOURNAL_MAX_BYTES", DEFAULT_MAX_BYTES))
    except (TypeError, ValueError):
        size = DEFAULT_MAX_BYTES
    return TurnJournal(path, max_bytes=max(1024, size))
