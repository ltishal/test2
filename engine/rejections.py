"""What the engine refused to apply, why, and whether asking again could help.

Two steps met here. Step 1 (alpha594) recorded whole fields refused by the protocol layer.
Step 2 (alpha595) recorded elements refused by the merge functions. Both wrote the same kind
of line — `facts[2]: нет id` — which is right for a human reading the journal and useless for
anything that wants to act on it.

Acting on it is step 3. The engine cannot repair a refusal it treats as one undifferentiated
thing, because the refusals are not one thing:

  SHAPE      the model sent a malformed element — no id, not an object. Asking again is the
             whole point: the model knows what it meant, it just wrote it wrong.
  EVIDENCE   the element is well formed but the narration does not support it — a transfer
             whose recipient was never mentioned, an NPC action invented out of nothing.
             Asking again is actively harmful. There is nothing to fix, and an invitation to
             retry invites the model to invent the missing evidence.
  DUPLICATE  nothing is wrong. The element was already recorded, and saying so twice changes
             nothing. Retrying it is wasted money.
  OVERFLOW   the list was cut at the engine's cap. Not the model's fault and not fixable by
             re-asking in the same turn — the cap exists because the state cannot hold more.

Only SHAPE earns a retry, and only on the three fields that are append-or-update by id, so a
second attempt cannot double-charge the player: facts, npc_actions, quests. Transfers and
removals are deliberately excluded — re-sending a transfer that already went through would
subtract the same item twice, and their failures are usually EVIDENCE anyway.
"""

MAX_ENTRIES = 24
MAX_TEXT = 160

SHAPE = "shape"
EVIDENCE = "evidence"
DUPLICATE = "duplicate"
OVERFLOW = "overflow"

# Append-or-update by id: a second attempt replaces, it does not accumulate.
REPAIRABLE_FIELDS = ("facts", "npc_actions", "quests")


class Rejections:
    """Bounded, ordered record of one turn's refusals, with the kind kept apart."""

    __slots__ = ("rows", "dropped")

    def __init__(self):
        self.rows = []            # (line, field, kind)
        self.dropped = 0

    def add(self, path, reason, kind=SHAPE):
        path = str(path)[:60]
        field = path.split("[", 1)[0].split(":", 1)[0].strip()
        if len(self.rows) >= MAX_ENTRIES:
            self.dropped += 1
            return
        self.rows.append((f"{path}: {str(reason)[:MAX_TEXT]}", field, kind))

    def extend(self, lines):
        """Lines from the protocol layer: already rendered, always shape."""
        for line in lines or []:
            if isinstance(line, str):
                path, _, reason = line.partition(": ")
                self.add(path, reason)

    def entries(self):
        rendered = [line for line, _field, _kind in self.rows]
        if self.dropped:
            rendered.append(f"…и ещё {self.dropped} отказов не записано")
        return rendered

    def fields(self):
        """Top-level fields carrying at least one SHAPE refusal, in first-seen order."""
        found = []
        for _line, field, kind in self.rows:
            if kind == SHAPE and field in REPAIRABLE_FIELDS and field not in found:
                found.append(field)
        return tuple(found)

    def reasons_for(self, fields):
        return [line for line, field, kind in self.rows if kind == SHAPE and field in fields]

    def counts(self):
        counted = {}
        for _line, _field, kind in self.rows:
            counted[kind] = counted.get(kind, 0) + 1
        counted[OVERFLOW] = counted.get(OVERFLOW, 0) + self.dropped
        return counted

    def __len__(self):
        return len(self.rows) + self.dropped

    def __bool__(self):
        return bool(self.rows) or bool(self.dropped)


class _Ignore:
    """Default collector: call sites write unconditionally, nobody pays for it."""

    __slots__ = ()

    def add(self, path, reason, kind=SHAPE):
        pass

    def extend(self, lines):
        pass

    def entries(self):
        return []

    def fields(self):
        return ()

    def reasons_for(self, fields):
        return []

    def counts(self):
        return {}

    def __len__(self):
        return 0

    def __bool__(self):
        return False


IGNORE = _Ignore()


def collect(rejected=None):
    """`rejected` if it can record, otherwise a collector that costs nothing."""
    return rejected if hasattr(rejected, "add") else IGNORE
