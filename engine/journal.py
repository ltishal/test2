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
               silent=None, effect=None, state_before=None):
        if silent is None:
            silent = bool(delta) and not changed
        entry = {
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
