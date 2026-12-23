"""Последствия убийства мирных NPC: свидетели и репутация.

Убийство гражданского (класс угрозы civilian) — не только 5 опыта. Момент —
award_victory (engine/combat.py): hp мирного дошёл до нуля от удара героя;
побеждён он при этом или мёртв, движок платит за это VICTORY_XP['civilian'],
и для свидетелей он убит. Кто видел расправу, тот это запоминает:

  * отношение свидетеля к герою падает на WITNESS_ATTITUDE (было 0 — станет -40);
  * при отношении WITNESS_HOSTILE_AT и ниже свидетель становится враждебен —
    той же меткой status, по которой движок уже отличает врага (hostile()),
    поэтому следующий бой с ним пойдёт по боевой таблице, а не по гражданской;
  * свидетель попадает в «связи» (relationships) с пометкой, что он видел;
  * репутация героя (state['reputation']) падает на REPUTATION_PER_WITNESS
    за каждого свидетеля.

Никто не видел — никто и не узнал: отношение и репутация не меняются.
Считает сервер по уже подтверждённому движком событию (hp цели дошёл до нуля
от удара героя), а не по прозе: evidence_ok здесь не нужен.
"""
from engine.world import is_present, key, text

WITNESS_ATTITUDE = 40            # на сколько падает отношение свидетеля
WITNESS_HOSTILE_AT = -40         # при таком отношении свидетель — враг
REPUTATION_PER_WITNESS = 15      # дурной славы за каждого свидетеля
REPUTATION_LIMIT = 100           # граница значения: -100..100
HOSTILE_STATUS = "враждебен"
RELATION_NOTE = "Видел(а), как герой убил {name}."


def is_civilian(entity):
    """Мирный NPC: класс угрозы civilian (его ставит default_threat, 6.3.1)."""
    return (isinstance(entity, dict) and entity.get("kind") == "npc"
            and entity.get("threat") == "civilian")


def witnesses(state, victim):
    """Живые NPC в локации жертвы, кроме неё самой, — те, кто мог видеть."""
    entities = state.get("world_entities")
    entities = entities if isinstance(entities, list) else []
    scene = state.get("scene") if isinstance(state.get("scene"), dict) else {}
    place = key(victim.get("location")) or key(scene.get("location"))
    participants = scene.get("participants") if isinstance(scene.get("participants"), list) else []
    in_scene = {key(name) for name in participants}
    found = []
    for entity in entities:
        if (not isinstance(entity, dict) or entity.get("kind") != "npc"
                or entity.get("id") == victim.get("id") or not is_present(entity)):
            continue
        here = key(entity.get("location"))
        if (place and here == place) or (not here and key(entity.get("name")) in in_scene):
            found.append(entity)
    return found


def record_civilian_kill(state, victim):
    """Убийство мирного увидели свидетели: их отношение падает, слава — тоже.

    Возвращает список свидетелей (пустой — никто не видел).
    Идемпотентно: повторный вызов для той же жертвы ничего не меняет.
    """
    if not is_civilian(victim) or victim.get("civilian_kill_recorded"):
        return []
    victim["civilian_kill_recorded"] = True
    seen = witnesses(state, victim)
    if not seen:
        return []
    name = text(victim.get("name"), 160) or "мирного жителя"
    relationships = state.get("relationships")
    relationships = list(relationships) if isinstance(relationships, list) else []
    for witness in seen:
        before = witness.get("attitude") if type(witness.get("attitude")) is int else 0
        after = max(-REPUTATION_LIMIT, min(REPUTATION_LIMIT, before - WITNESS_ATTITUDE))
        witness["attitude"] = after
        if after <= WITNESS_HOSTILE_AT:
            witness["status"] = HOSTILE_STATUS
        who = text(witness.get("name"), 160)
        note = RELATION_NOTE.format(name=name)
        entry = next((item for item in relationships if isinstance(item, dict)
                      and key(item.get("name")) == key(who)), None)
        if entry is None:
            relationships.append({"name": who, "attitude": after, "note": note})
        else:
            entry.update({"attitude": after, "note": note})
    state["relationships"] = relationships
    old = state.get("reputation") if type(state.get("reputation")) is int else 0
    state["reputation"] = max(-REPUTATION_LIMIT,
                              min(REPUTATION_LIMIT, old - REPUTATION_PER_WITNESS * len(seen)))
    return seen
