"""Campaign state extraction and validated state updates."""
import hashlib
import json
import random
import re
from campaign import (
    CANCEL_CHECK_COMMAND, CANCEL_CHECK_REPLY, ROLL_COMMAND, active_check, advance_clock,
    apply_ability_event, campaign_minute, clock_label, close_overdue_events, facts_context,
    initial_identity, merge_facts, merge_scene, normalize_abilities, normalize_ability, pending_check,
    record_npc_actions, rules_result, server_check_dc, update_agenda, wait_plan,
)
from copy import deepcopy
from engine.clock import advance_action
from engine.death import (
    DEATH_PROMPT, announced_revival, death_save_like,
    normalize_death_check, settle_zero,
    CHOICE_PROMPT, begin_choice, down_state,
    normalize_death_mode, revive, sync as sync_death,
)
from engine.story_mode import (
    SKIP_CHECK_COMMAND, extract_prompt as story_extract_prompt,
    is_free, normalize_story_mode, skippable_check,
)
from engine.content_mode import normalize_content_fields
from engine.combat import (
    COMBAT_PROMPT, SHOT_EVENT, announced_advantage, attack_defense, attack_target,
    bind_ranged_weapon, bounded_int,
    combat_context,
    hero_cover, hero_defense, narrated_attacker, narrated_ranged_check, narrated_weapon, profile,
    safe_ability, situation_modifier,
)
from engine.constructor import (
    CONSTRUCTOR_PROMPT, apply_blueprints, apply_character_blueprints, attach_item_blueprints,
    attach_learned_spell, constructor_context, equipment_blueprints, learned_spell_from_story, narrated_projects,
    unrecorded_weapon_receipt,
)
from engine.economy import (
    COINS, PURCHASE_CANCELLED, TRADE_PROMPT, apply_exchange, apply_purchase, coin_change_grounded,
    confirmed_purchase, consumed_items, current_offers, exchange_from_story, grounded as trade_grounded,
    item_handoff, mentions_item, merchant_restock, merge_offers, same_item, settle_offer, trade_key,
)
from engine.effects import (
    EFFECT_PROMPT, STATS, check_bonus, complete_hero_damage, control_restriction, descriptive_damage,
    effect_context, hero_incapacitated, hp_direction_conflict, resolve_effects,
)
from engine.equipment import ammo_kind, consume_ammo, equipment_spec
from engine.quests import active_quest_items, apply_quest_events, merge_quests, reconcile_quest_transfers
from engine.rejections import EVIDENCE, collect
from engine.rewards import level_for_xp, settle_rewards, xp_threshold_for_level
from engine.turn_protocol import (KNOWN_FIELDS, SERVER_OWNED, evidence_ok,
                                  grounded_event, validate_delta)
from engine.world import (
    DEAD_STATES, NPC_CONTINUITY_PROMPT, WORLD_PROMPT, apply_npc_damage, bind_damage_target, combat_ready,
    default_threat, entity_names, entry_roles, is_present, key as world_key, life_state,
    merge_entities, migrate_legacy_peaceful, npc_damage,
    restore_scene_people, sync_life, world_context,
)


STATE_EXTRACT_PROMPT = """
Игровые часы. При создании верни world_minute — минута первого дня 0..1439. В обычном ходе верни elapsed: {minutes,evidence}, где minutes — только новые фактически прошедшие минуты, evidence — дословная фраза из новой реплики. Если явно указан час в конце действия, верни clock_end: {evidence} с точной фразой о текущем времени или завершённом прибытии. Не бери час из обещания, прошлого или расписания. Если roll_result.check.clock_spent указан, прежняя длительность уже учтена. Если время относится к отдельному предшествующему действию, например дороге до места проверки, верни elapsed.before_check: true. Верни elapsed.additional: true только для нового, явно дополнительного интервала после броска, с цитатой именно о дополнительных минутах. При wait_plan конец ожидания определён сервером.
События. Для новых обещанных встреч, ответов, возвращений и уже отправленных важных посыльных верни schedule: [{id,title,location,in_minutes,evidence}]. Используй стабильный id, название с именем или ролью участника, и срок от конца текущего хода. Если участник отправился или взялся ответить, а срок не назван, верни check_in: true вместо in_minutes. Сервер назначит время проверки известий. evidence — цитата о принятом поручении или состоявшейся отправке. Не записывай неподтверждённые предложения как события. Для нового конкретного исхода события верни resolve_events: [{id,outcome,evidence}], при явной досрочной отмене или прибытии добавь early: true. Не создавай повторно то же поручение, если новость лишь задержалась.
Достижения вне боя. Предлагай achievement_events: [{kind,source_id,evidence}] без суммы. kind obstacle — окончательное преодоление серьёзной опасности после успешной серверной проверки. source_id — ID текущей проверки. kind decisive_clue — новая решающая улика, подтверждённая новым facts; source_id — ID факта, evidence — дословный факт из повествования. Не предлагай обычное взаимодействие, повтор, промежуточный этап или достижение, уже оплаченное квестом.
Награда квеста. Согласованные XP и монеты записывай в rewards при предложении или принятии квеста. Условия сохранённого активного квеста фиксированы. Сервер начисляет их при завершении обычного квеста, поэтому не включай эти суммы в изменения кошелька. stages — условия завершения; reward_condition — отдельное условие выплаты из исходного предложения, если оно есть. Сохраняй его и суммы rewards при принятии и позже. При завершении условного задания или новой подтверждённой информации о награде верни reward_outcomes: [{id,outcome,evidence}], outcome — met, unmet или pending. evidence — дословная фраза о том, что условие выполнено или не выполнено. Не меняй золото, серебро, медь и XP при расчёте условной награды: сервер начисляет согласованные суммы. Если точного подтверждения нет, используй pending. Условие выплаты не входит в stages и не определяет status. Если цель выполнена, отметь этапы и завершение даже при outcome: unmet или pending. Оставляй pending при неопределённости, unmet только при установленном несоблюдении условия.

Сохраняй канон кампании. Для новой сцены или изменений верни scene: {location,time,participants,goal,situation}. Указывай устойчивое название локации. participants — только те, кто сейчас рядом. При смене локации обнови участников, цель и обстановку сцены. Возвращай только изменения. Для подтверждённых событий, показаний, версий и владения уликами верни обновления facts: [{id,subject,detail,source,holder,status}]. Устойчивый id привязан к одному факту или предмету, сохрани его при уточнении и передаче. status: confirmed, reported, suspected или resolved. Для значимого действия NPC, которое действительно произошло в новой сцене, верни npc_actions: [{id,actor,location,evidence}]. Дай одному действию устойчивый ID. evidence — дословная фраза, где рассказчик описал действие, а не слова о том, что кто-то якобы сделал. Записывай уходы, прибытия, принятые поручения и важные передачи. Показания и догадки пиши отдельно в facts. Не повторяй прежнее действие при пересказе. Для передачи физической улики обнови holder и inventory_remove в том же ходе. Для новой объявленной команды /roll верни pending_check: {kind,title,target,effect,ability}; kind — check, attack, save, damage, heal или initiative. effect только hero_damage для урона персонажу игрока или hero_heal для его лечения. Для урона NPC effect опусти. Формулу сервер получает из реплики, а DC проверки против существа берёт из его класса сложности (minor — 8, normal — 10, dangerous — 13, elite — 16, legendary — 18); для этого укажи name или id цели в target; без цели (ловушка, дверь, местность) — 12. Для ожидающей проверки верни cancel_check: {evidence}, если проверка явно отменена или прежнее действие заменено и новая реплика подтверждает, что проверка больше не нужна. Если объявлена новая проверка, верни её отдельно в pending_check.
Для завершённого отдыха верни rest_event: {kind,evidence}, где kind — short_rest или long_rest, evidence — фраза из новой реплики о завершении отдыха. Для состоявшегося использования умения без отдельного броска верни ability_event: {name,evidence}, где name совпадает с карточкой и evidence описывает применение в этом ходе. Дыхание дракона и Второе дыхание с проверкой расходует сервер. При изменении описания существующего умения сохраняй текущие заряды.
При покупке верни purchase: {item,quantity,currency,price,evidence}, где item — точное название, quantity — число полученных предметов, currency — gold, silver или copper, price — общая цена, evidence — цитата новой подтверждённой покупки. Для покупки используй только purchase, не возвращай отдельные изменения кошелька или инвентаря.

Обнови лист RPG по последнему ходу. Верни строго JSON только изменённых полей, {} при отсутствии изменений.
Для выстрела из лука или арбалета объявляй один /roll на попадание и указывай точную цель из сцены. Сервер фиксирует результат и расход одного боеприпаса. При наличии world_target_id сервер также вычисляет урон. Если есть ranged_result, следуй ему и npc_rule_effect. Не объявляй бросок урона при промахе или если сервер уже рассчитал урон. Не меняй количество боеприпасов в дельте.
Меняй состояние только по новому результату в последней реплике мастера. Предыдущие реплики и пересказ старых событий служат контекстом. Лист уже учитывает прошлые удары, лечение, покупки и расходы. Изменяй кошелёк и инвентарь лишь при реальном новом обмене, расходе или находке. Для кошелька при находке процитируй, что герой нашёл монеты, с точной суммой каждого номинала. Пересказ, проверка числа, предложения и суммы до прошлого обмена ничего не меняют. Для существующего героя верни hp_delta (отрицательный урон или положительное лечение) только за новый результат, и hp_event: короткая дословная фраза из последнего ответа, где этот урон или лечение произошли, а не где обсуждается итоговое здоровье. На запросе броска, сверке или пересказе не возвращай hp_delta. При создании используй hp и max_hp. Для изменений инвентаря или монет у существующего героя верни resource_events: {"inventory":"дословная фраза нового получения, траты или передачи", "wallet":"дословная фраза новой оплаты"}. Укажи только затронутые группы. Цифры в пересказе или сверке не являются событиями. xp, xp_next, level, level_pending, xp_event_ids считает сервер.
Имя, раса, класс и предыстория меняются только по событию. Поля: name, race, class, background, hp, max_hp, gold, silver, copper, stats {str,dex,con,int,wis,cha}. HP не выше max_hp. Базовые характеристики, владения, навыки и умения назначай при создании, беря их из блока [[ЛИСТ]]: строка «📊» — характеристики, «❤️» — hp, уровень, опыт и кошелёк, «🛡» — владения, «🗣» — языки, «🎯» — навыки с суммарным бонусом (мод характеристики; мастерство прибавляется только к навыкам, которыми герой владеет), «⚡» — активные умения с uses_max, uses_left и recharge (short_rest, long_rest или day), «🌀» — пассивные и постоянные эффекты с recharge passive и без uses_max (действуют всегда, но их бонус не складывается сам с собой и не применяется чаще, чем написано в описании), «🎒» — инвентарь. Значки и метки [[ЛИСТ]] в лист не переноси. Название умения бери из блока как есть, включая числовой эффект. Инвентарь, кошелёк и характеристики из блока переноси сразу, в том же ходе. Навык {name,bonus,source}; умение {name,description,uses_max,uses_left,recharge}. Трать применения по событию и восстанавливай по отдыху. Для Дыхания дракона спиши одно применение после разрешения урона, а не пока мастер ждёт бросок. Сохраняй полное описание эффекта при изменении только зарядов. Активное умение «без ограничений» передавай с recharge: "unlimited", без uses_max и uses_left. Пассивный эффект передавай с recharge: "passive". Не используй отрицательные заряды, Markdown и HTML-сущности в названии.
Для передачи физической вещи из инвентаря персонажа используй item_transfers: [{id,quantity,holder,evidence}]. id — точный ID из инвентаря, holder — имя получателя, evidence — цитата о состоявшейся передаче в этой реплике. Не используй одновременно inventory_remove для той же передачи.
Изменённую запись коллекции возвращай целиком с прежним id или именем. inventory содержит только добавленные или изменённые вещи. Для удаления верни inventory_remove: [{"name":"точное имя из листа","quantity":1}]. Удаляй за фактический расход, передачу или потерю. Для замены старого названия новым явно удали старую запись. Количество у изменённого предмета указывай итоговое. notes — содержание документов, писем, слухов и записей. Полученный физический документ также добавь в inventory, при вручении удали его из inventory. Заметка {id,type,title,content,source,date,unread}; type: note, letter, document, notification, rumor или journal.
Квест {id,name,type,status,chain,chain_order,stages,current_stage,rewards,giver,location}. Для нового задания записывай offered с отдельным устойчивым id, даже если название совпадает с другим заданием. Для каждого этапа запиши {text,condition:{event,...}}. Типы event: receive_item (NPC вручает предмет герою), deliver_item (NPC принимает предмет), present_item (NPC проверяет предъявленный предмет без изъятия), report (NPC принимает доклад), visit (герой прибыл), check_passed (успешная серверная проверка), defeat (подтверждённая победа). Для первых четырёх condition запиши npc (точное имя), location (точная локация) и role для тёзок. npc_id добавляй только если точный ID уже есть в энциклопедии. Для расписки, которую необходимо показать при сдаче доставки, запиши receive_item между доставкой и предъявлением. Для *_item нужен item: одно неизменное каноническое название предмета. Для visit нужна location, для check_passed — check_title, для defeat — target_id. Если типовое условие не выражает задачу, сохрани обычные stages {text,done} по прежним правилам.
Для квеста с steps передавай quest_events:[{quest_id,event,stage_id,npc_id,item,check_id,evidence}]. При согласии игрока сначала добавь event:accept с quest_id и цитатой о принятии. При явном отказе игрока верни event:abandon и цитату об отказе. Затем, в порядке событий, передай фактически выполненные этапы с точными stage_id из контекста. Для сделки с NPC укажи его ID и процитируй имя и совершённое действие. Для передачи и предъявления укажи ещё item, для проверки — check_id. Цитата должна быть дословной и описывать состоявшееся действие с названием предмета. В видимом предложении о вручении или принятии назови NPC и предмет. Если квест принят и предмет вручён тем же ходом, запиши оба события по порядку. Не ставь done, completed и не добавляй или списывай предмет отдельно, если это делает quest_events. Сервер сам сменит статус и выплатит награду. Если нужный NPC впервые встретился в этом ходе и его ID ещё неизвестен, укажи npc и location вместо npc_id.
Квесты без формальных условий обновляй прежним способом. Передавай тот же id квеста и этапа, сохраняй исходные названия и награду. Закрывай квест после выполнения всех оговорённых этапов, включая сдачу.
Временные поля по сцене: conditions, position, cover, weapon_in_hand, restrained, dc_modifier, dc_modifier_reasons. Отрази уже совершённое перемещение даже перед запросом броска. При смене сцены обнови cover: "нет", если герой покинул прежнее укрытие без нового. При пустых руках верни weapon_in_hand: "". Если условия прошли, верни пустой список; при отсутствии помех — 0 и []. Связи {name,attitude,note}; faction_clocks {name,progress,max,goal}. При обучении или событии в мире обновляй skills и abilities даже после создания героя.
Повышение передавай отдельным полем level_upgrade только когда игрок явно выбрал улучшения и мастер подтвердил их в последнем ответе строкой «Повышение до уровня N:». Формат: {"level_upgrade":{"level":2,"stat":"str","ability":{"name":"Рывок","description":"...","uses_max":1,"uses_left":1,"recharge":"short_rest"},"skills":[{"name":"Атлетика","bonus":4,"source":"Воин"}]}}. Используй next_upgrade_level из листа. Для улучшения существующего умения передай его точное имя и новый максимум, сервер сохранит число потраченных зарядов. skills включай, если выбран или улучшен навык. Не дублируй бонусы повышения в других полях JSON. level_history записывает сервер.
"""



DEFAULT_STATE = {
    "name": "Пустой", "race": "", "class": "", "background": "",
    "level": 1, "xp": 0, "xp_next": 100,
    "hp": 10, "max_hp": 10, "gold": 0, "silver": 0, "copper": 0,
    "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
    "proficiencies": [], "skills": [], "abilities": [],
    "inventory": [], "notes": [], "quests": [], "conditions": [],
    "relationships": [], "faction_clocks": [],
    "dc_modifier": 0, "dc_modifier_reasons": [],
    "position": "стоит", "cover": "нет",
    "weapon_in_hand": "", "restrained": False,
    "scene": {}, "facts": [],
    "level_history": [], "xp_event_ids": [], "quest_xp_awards": [], "level_pending": 0,
    # Репутация героя, -100..100. Считает сервер (engine/crime.py) по свидетелям
    # убийств мирных NPC; модель её не пишет — поле в SERVER_OWNED.
    "reputation": 0,
    # Правило нуля хитов. Влияет только на переход при hp 0.
    "death_mode": "standard",
    # Режим истории: сколько кубиков в рассказе. Меняется только игроком отдельным запросом.
    "story_mode": "standard",
    # Режим содержания: обычный или 18+. Поле сервера: модель его не меняет, включает
    # игрок отдельным запросом и только по согласию (content_consent — запись согласия).
    "content_mode": "standard",
    "content_consent": None
}

# Основные поля листа и краткие условия текущих квестов для мастера.
STATE_FIELDS = ("name", "race", "class", "background", "level", "xp", "xp_next",
                "hp", "max_hp", "gold", "silver", "copper", "stats", "conditions", "position",
                "cover", "weapon_in_hand", "armor_equipped", "shield_equipped", "restrained", "mana", "max_mana",
                "reputation")
# Лист состояния идёт мастеру последним сообщением перед действием игрока (см.
# engine.turns.prepare_narration): модель читает актуальные числа непосредственно перед
# ответом, а не в начале контекста, где их перекрывает её собственный прошлый рассказ.
STATE_NOTE = ("[ЛИСТ ПЕРЕД ХОДОМ ИГРОКА. Это состояние движка после предыдущего ответа мастера; "
              "текущий ход ещё не учтён. Числа, предметы и статусы отсюда — единственные верные; "
              "свой прошлый рассказ сверяй с листом.]\n")

# На первом ходу лист ещё пуст: числа в state_context — заготовка DEFAULT_STATE,
# и подсказка «используй числа отсюда» заставляла модель скопировать десятки.
STATE_NOTE_SETUP = ("[ПЕРСОНАЖ ЕЩЁ НЕ СОЗДАН. Числа заготовки сюда не подставлены. "
                    "Характеристики с расовыми бонусами, HP, кошелёк и снаряжение "
                    "назначь сам по расе, классу и предыстории.]\n")



def _budgeted_dialogue(messages, max_chars, preserve_latest=False):
    """Сохраняет формат и порядок реплик, сокращая самые длинные фрагменты."""
    if not messages:
        return []
    recent = messages[-1:] if preserve_latest else []
    earlier = messages[:-1] if recent else messages
    available = max(0, max_chars - sum(len(m.get("content", "")) for m in recent))
    if available < len(earlier) * 40:
        keep = available // 40
        earlier = earlier[-keep:] if keep else []
    ordered = sorted(range(len(earlier)), key=lambda index: len(earlier[index].get("content", "")))
    limits = [0] * len(earlier)
    for position, index in enumerate(ordered):
        limit = min(len(earlier[index].get("content", "")), available // (len(ordered) - position))
        limits[index] = limit
        available -= limit
    clipped = []
    for message, limit in zip(earlier, limits):
        content = message.get("content", "")
        if len(content) > limit:
            excerpt_chars = limit - len(" […] ")
            head = excerpt_chars * 2 // 3
            tail = excerpt_chars - head
            content = content[:head] + " […] " + content[-tail:]
        clipped.append({**message, "content": content})
    return clipped + recent



def normalize_note(n):
    if isinstance(n, dict):
        if "id" not in n:
            n["id"] = "n" + str(random.randint(1000, 9999))
        if "type" not in n:
            n["type"] = "note"
        if "title" not in n:
            n["title"] = (n.get("content", "") or "")[:40]
        if "content" not in n:
            n["content"] = ""
        if "unread" not in n:
            n["unread"] = True
        return n
    if isinstance(n, str):
        return {
            "id": "n" + str(random.randint(1000, 9999)),
            "type": "note", "title": n[:40], "content": n,
            "source": "", "date": "", "unread": True
        }
    return None



LEVEL_UPGRADE_RE = re.compile(r"^(?:\*\*)?Повышение до уровня[ \t]+(\d{1,2})(?:\*\*)?:", re.IGNORECASE | re.MULTILINE)



def message_event_id(message, index):
    event_id = message.get("event_id")
    if isinstance(event_id, str) and re.fullmatch(r"[a-f0-9]{64}", event_id):
        return event_id
    raw = f"{index}\0{message.get('role','')}\0{message.get('content','')}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def _item_name(item):
    if isinstance(item, dict):
        item = item.get("name")
    return " ".join(item.casefold().split()) if isinstance(item, str) else ""


def _inventory_with_ids(items):
    result = []
    for item in items if isinstance(items, list) else []:
        name = _item_name(item)
        if not name:
            result.append(item)
            continue
        entry = dict(item) if isinstance(item, dict) else {"name": item, "quantity": 1}
        entry["id"] = entry.get("id") or hashlib.sha256(("item:" + name).encode()).hexdigest()[:24]
        result.append(entry)
    return result


SEALED_LETTER = re.compile(r'\bзапечатанн\w*\s+(?:конверт\w*|письм\w*)\b', re.I)
LETTER_HANDOFF = re.compile(r'\b(?:передаю|вручаю|отдаю)\b[^.!?;\n]*\b(?:письм\w*|конверт\w*)\b', re.I)
LETTER_RECEIVED = re.compile(
    r'\b(?:протягивает|вручает|переда[её]т)\s+(?:тебе\s+)?' + SEALED_LETTER.pattern, re.I
)
LETTER_NPC_TITLE = r'страж|стражник|торговец|купец|архивистка|архивист'
LETTER_RECIPIENT = re.compile(
    rf'\b((?:(?i:{LETTER_NPC_TITLE})\s+)?'
    rf'[А-ЯЁ][а-яё-]{{2,30}}(?: [А-ЯЁ][а-яё-]{{2,30}})?(?:\s+\((?i:{LETTER_NPC_TITLE})\))?)\s+'
    r'(?i:принимает|принял[аи]?|бер[её]т|взял[аи]?)\s+(?:у тебя\s+)?' + SEALED_LETTER.pattern
)
LETTER_DELIVERED = re.compile(
    r'\bты\s+(?:переда[её]шь|вручаешь|отда[её]шь)\b[^.!?;\n]{0,120}', re.I
)
LETTER_ROLES = {
    'страж': r'страж(?:у|нику)?|стражник',
    'торговец': r'торгов(?:ец|цу)|куп(?:ец|цу)',
    'архивист': r'архивист(?:у|ка|ке)?',
}


def letter_recipient(reference, candidates, *, dative=False):
    normalized = world_key(reference)
    roles = {role for role, pattern in LETTER_ROLES.items() if re.search(rf'\b(?:{pattern})\b', normalized)}
    title = '|'.join(LETTER_ROLES.values())
    def bare_name(value):
        return re.sub(rf'^(?:{title})\s+|\s*\((?:{title})\)$', '', world_key(value))

    name_reference = bare_name(reference)

    def matches_name(alias):
        name = bare_name(alias)
        if not name:
            return False
        if not dative:
            return name == name_reference
        forms = []
        for word in name.split():
            declined = (word[:-1] + 'е' if word.endswith(('а', 'я')) else
                        word[:-1] + 'ю' if word.endswith(('й', 'ь')) else word + 'у')
            forms.append(rf'(?:{re.escape(word)}|{re.escape(declined)})')
        return bool(re.search(r'\b' + r'\s+'.join(forms) + r'\b', normalized))

    by_name = [npc for npc in candidates if any(matches_name(alias) for alias in entity_names(npc))]
    if not by_name and not (dative and roles):
        return None
    # A role alone can identify a recipient, but a title with an unknown name cannot.
    if not by_name and any(re.search(rf'\b(?i:{LETTER_ROLES[role]})\s+[А-ЯЁ][а-яё-]+', reference)
                           for role in roles):
        return None
    def matches_role(npc):
        return not roles or bool(roles & entry_roles(npc)) or any(
            re.search(rf'\((?:{LETTER_ROLES[role]})\)$', world_key(alias))
            for alias in entity_names(npc) for role in roles
        )

    matches = [npc for npc in (by_name or candidates) if matches_role(npc)]
    return matches[0] if len(matches) == 1 else None


def narrated_letter_transfer(items, action, latest, entities, location):
    letters = [item for item in items if SEALED_LETTER.search(_item_name(item))]
    action = re.sub(r'[*_`]', '', action)
    handoff = LETTER_HANDOFF.search(action)
    if len(letters) != 1 or not handoff or re.search(r'\bне\s*$', action[:handoff.start()], re.I):
        return None
    # Keep the recipient after the letter as well as before it in the same clause.
    clause = re.split(r'[.!?;\n]', action[handoff.start():], maxsplit=1)[0]
    latest_clean = re.sub(r'[*_`]', '', latest)
    matches = list(LETTER_RECIPIENT.finditer(latest_clean))
    by_recipient = bool(matches)
    if not matches:
        matches = [match for match in LETTER_DELIVERED.finditer(latest_clean) if SEALED_LETTER.search(match[0])]
    if len(matches) != 1:
        return None
    match, = matches
    prefix = re.split(r'[.!?;\n]', latest_clean[:match.start()])[-1]
    suffix = re.split(r'[.!?;\n]', latest_clean[match.end():], maxsplit=1)[0]
    if re.search(r'\b(?:если|может|не)\b', prefix, re.I) or re.search(r'\bесли\b', match[0] + suffix, re.I):
        return None
    candidates = [npc for npc in entities if npc.get('kind') == 'npc' and is_present(npc)
                  and world_key(npc.get('location')) == world_key(location)]
    intended = letter_recipient(clause, candidates, dative=True)
    actual = letter_recipient(match[1] if by_recipient else match[0], candidates, dative=not by_recipient)
    if not intended or not actual or intended['id'] != actual['id']:
        return None
    holder = match[1] if by_recipient else actual['name']
    if not by_recipient and isinstance(actual.get('role'), str) and actual['role']:
        holder = f"{actual['role'].capitalize()} {holder}"
    return {"id": letters[0]["id"], "quantity": 1, "holder": holder,
            "holder_id": actual['id'], "evidence": match[0]}


def receives_sealed_letter(action, latest):
    if not re.search(r"\b(?:прошу|принимаю|беру)\b", action, re.I) or not re.search(r"письм|конверт", action, re.I):
        return False
    if re.search(r"\bне\s+(?:беру|принимаю)\b", action, re.I):
        return False
    match = LETTER_RECEIVED.search(latest)
    if not match:
        return False
    prefix = re.split(r"[.!?;\n]", latest[:match.start()])[-1]
    if re.search(r"\b(?:если|может|не)\b", prefix, re.I):
        return False
    return " тебе " in match[0].casefold() or bool(
        re.search(r"\b(?:письмо|конверт)\s+у тебя\b", latest[match.end():match.end() + 100], re.I)
    )


def narrated_loan(action, reply):
    request = re.search(r"\bодолжи(?:ть|те)?\b[^.!?;\n]{0,115}", action, re.I)
    if not request:
        return ""
    prefix = re.split(r"[.!?;\n]", action[:request.start()])[-1]
    if re.search(r"\bне\b", prefix, re.I):
        return ""
    clean = re.sub(r"[*_`]", "", reply)
    offered = list(re.finditer(
        r"\b(?:протягивает|переда[её]т|да[её]т)\s+тебе\s+"
        r"([а-яё-]+(?:\s+[а-яё-]+){0,3})(?=[.,:;!?]|$)", clean, re.I
    ))
    if len(offered) != 1:
        return ""
    match, = offered
    clause = re.split(r"[.!?;\n]", clean[:match.start()])[-1]
    if re.search(r"\b(?:если|может|не|готов\w*)\b", clause, re.I) or re.search(
            r"\b(?:ты\s+)?не\s+(?:бер[её]шь|принимаешь)\b", clean[match.end():match.end() + 90], re.I):
        return ""
    name = match[1]
    return name if re.search(r"\b" + re.escape(name) + r"\b", request[0], re.I) else ""


PIN = re.compile(r"\bштифт(?:а|ы|ов|у|ом)?\b", re.I)
PIN_INSTALLED = re.compile(
    r"\b(?:ты\s+(?:вставляешь|устанавливаешь)\s+(?:\w+\s+){0,2}штифт|"
    r"штифт\s+вставляется)\s+в\s+гнездо\b", re.I
)


def installed_pin(items, action, reply):
    if not PIN.search(action) or not re.search(r'\b(?:вставляю|вставить|устанавливаю|установить)\b', action, re.I):
        return None
    clean = re.sub(r"[*_`]", "", reply)
    match = PIN_INSTALLED.search(clean)
    if not match:
        return None
    clause = re.split(r"[.!?;\n]", clean[:match.start()])[-1]
    if re.search(r"\b(?:если|не|уже)\b", clause, re.I):
        return None
    pins = [item for item in items if PIN.search(_item_name(item))]
    return pins[0] if len(pins) == 1 else None


def _transfer_items(items, transfers, latest, *, letter_transfer=None, rejected=None):
    """Hand items to a named holder. Every `continue` here is a transfer that did not happen."""
    rejected = collect(rejected)
    owners = []
    applied = set()
    if not isinstance(transfers, list):
        return items, owners
    for index, event in enumerate(transfers):
        path = f"item_transfers[{index}]"
        if not isinstance(event, dict):
            rejected.add(path, "не объект")
            continue
        if event is not letter_transfer and not grounded_event(event.get("evidence"), latest):
            rejected.add(path, "передача не подтверждена последней репликой", kind=EVIDENCE)
            continue
        item_id, quantity, holder = event.get("id"), event.get("quantity"), event.get("holder")
        if not isinstance(item_id, str):
            rejected.add(path, "нет id предмета")
            continue
        if type(quantity) is not int or quantity <= 0:
            rejected.add(path, "количество не целое положительное")
            continue
        if not isinstance(holder, str) or not holder.strip():
            rejected.add(path, "нет получателя")
            continue
        transfer = (item_id, quantity, _item_name(holder), event["evidence"].strip())
        if transfer in applied:
            continue
        item = next((item for item in items if isinstance(item, dict) and item.get("id") == item_id), None)
        if not item:
            rejected.add(path, "предмета с таким id нет в инвентаре")
            continue
        if type(item.get("quantity", 1)) is not int or item.get("quantity", 1) < quantity:
            rejected.add(path, "в инвентаре меньше предметов, чем передают")
            continue
        items = _remove_inventory_items(items, [{"id": item_id, "quantity": quantity}])
        applied.add(transfer)
        holder_id = letter_transfer["holder_id"] if event is letter_transfer else None
        owners.append({"id": "item-" + item_id + "-" + (holder_id or _item_name(holder)), "subject": item["name"],
                       "item_id": item_id,
                       "holder_id": holder_id,
                       "detail": f"Передано: {quantity}.", "holder": holder,
                       "source": event["evidence"], "status": "confirmed"})
    return items, owners


def narrated_receipts(inventory, entities, reply, location):
    """Предметы, вручённые герою по тексту и уже записанные в энциклопедию.

    Модель часто рассказывает о подарке и забывает поле inventory: в энциклопедии
    предмет есть, в инвентаре — нет. Здесь источник истины — запись мира,
    поэтому подарить выдуманный предмет нельзя: его просто нет в списке.
    """
    if not isinstance(entities, list) or not isinstance(reply, str):
        return []
    owned = {_item_name(item) for item in inventory or []}
    place = " ".join(str(location or "").casefold().split())
    granted = []
    for entity in entities:
        if not isinstance(entity, dict) or entity.get("kind") != "item":
            continue
        name = entity.get("name")
        if not isinstance(name, str) or _item_name(entity) in owned:
            continue
        saved = " ".join(str(entity.get("location") or "").casefold().split())
        if saved and place and saved != place:
            continue
        if item_handoff(name, reply):
            granted.append(name)
    return granted


def _remove_inventory_items(items, removals, rejected=None):
    rejected = collect(rejected)
    if not isinstance(removals, list):
        return items
    remaining = list(items)
    for index, removal in enumerate(removals):
        path = f"inventory_remove[{index}]"
        if not isinstance(removal, dict):
            rejected.add(path, "не объект")
            continue
        name = _item_name(removal)
        item_id = removal.get("id")
        quantity = removal.get("quantity", 1)
        if not name and not isinstance(item_id, str):
            rejected.add(path, "нет ни id, ни названия")
            continue
        if type(quantity) is not int or quantity <= 0:
            rejected.add(path, "количество не целое положительное")
            continue
        updated = []
        for item in remaining:
            matches = (isinstance(item, dict) and item.get("id") == item_id) if item_id else _item_name(item) == name
            if quantity <= 0 or not matches:
                updated.append(item)
                continue
            count = item.get("quantity", 1) if isinstance(item, dict) else 1
            count = count if type(count) is int and count > 0 else 1
            removed = min(quantity, count)
            quantity -= removed
            if count > removed:
                updated.append({**item, "quantity": count - removed})
        remaining = updated
    return remaining


def _next_upgrade_level(state):
    pending = int(state.get("level_pending", 0) or 0)
    level = max(1, int(state.get("level", 1) or 1))
    if pending <= 0 or level <= 1:
        return None
    history = state.get("level_history")
    history = history if isinstance(history, list) else []
    applied = {record["level"] for record in history
               if isinstance(record, dict) and isinstance(record.get("level"), int)}
    return next((number for number in range(max(2, level - pending + 1), level + 1)
                 if number not in applied), None)


def _update_named_entry(entries, change):
    name = change["name"].strip()
    for index, entry in enumerate(entries):
        if isinstance(entry, dict) and str(entry.get("name", "")).strip().casefold() == name.casefold():
            entries[index] = {**entry, **change, "name": name}
            return
    entries.append({**change, "name": name})


_SKILL_STATS = {
    "атлетика": "str", "акробатика": "dex", "ловкость рук": "dex", "скрытность": "dex",
    "магия": "int", "история": "int", "расследование": "int", "анализ": "int",
    "природа": "int", "религия": "int", "восприятие": "wis", "внимательность": "wis",
    "проницательность": "wis", "медицина": "wis", "выживание": "wis",
    "животные": "wis", "уход за животными": "wis", "обман": "cha",
    "запугивание": "cha", "убеждение": "cha", "выступление": "cha",
}


def _apply_level_upgrade(state, upgrade, next_level):
    if next_level is None or not isinstance(upgrade, dict) or upgrade.get("level") != next_level:
        return False

    stat = upgrade.get("stat")
    ability = normalize_ability(upgrade.get("ability"))
    if not isinstance(stat, str) or stat not in DEFAULT_STATE["stats"] or not isinstance(ability, dict):
        return False
    if not isinstance(ability.get("name"), str) or not ability["name"].strip():
        return False
    if not isinstance(ability.get("description"), str) or not ability["description"].strip():
        return False

    history = state.get("level_history")
    history = list(history) if isinstance(history, list) else []
    if any(isinstance(entry, dict) and entry.get("level") == next_level for entry in history):
        return False

    abilities = state.get("abilities")
    abilities = list(abilities) if isinstance(abilities, list) else []
    name = ability["name"].strip().casefold()
    previous = next((entry for entry in abilities
                     if isinstance(entry, dict) and str(entry.get("name", "")).strip().casefold() == name), {})
    old_limit, old_remaining, new_limit = previous.get("uses_max"), previous.get("uses_left"), ability.get("uses_max")
    if all(type(value) is int and value >= 0 for value in (old_limit, old_remaining, new_limit)):
        spent = max(0, old_limit - old_remaining)
        ability = {**ability, "uses_left": max(0, new_limit - spent)}
    _update_named_entry(abilities, ability)
    state["abilities"] = abilities

    existing_stats = state.get("stats")
    stats = dict(existing_stats) if isinstance(existing_stats, dict) else dict(DEFAULT_STATE["stats"])
    previous_stat = int(stats.get(stat, 10))
    stats[stat] = previous_stat + 1
    state["stats"] = stats
    modifier_gain = (stats[stat] - 10) // 2 - (previous_stat - 10) // 2

    skills = state.get("skills")
    skills = list(skills) if isinstance(skills, list) else []
    if modifier_gain:
        for index, skill in enumerate(skills):
            if not isinstance(skill, dict) or type(skill.get("bonus")) is not int:
                continue
            name = str(skill.get("name", "")).strip().casefold()
            if skill.get("stat", _SKILL_STATS.get(name)) == stat:
                skills[index] = {**skill, "bonus": skill["bonus"] + modifier_gain}

    skill_changes = upgrade.get("skills")
    if isinstance(skill_changes, list):
        for skill in skill_changes:
            if (isinstance(skill, dict) and isinstance(skill.get("name"), str)
                    and skill["name"].strip() and type(skill.get("bonus")) is int):
                _update_named_entry(skills, skill)
    state["skills"] = skills

    hp_gain = max(1, 2 + (int(stats.get("con", 10)) - 10) // 2)
    state["max_hp"] = max(1, int(state.get("max_hp", 1) or 1)) + hp_gain
    state["hp"] = state["max_hp"]
    history.append({"level": next_level, "hp": f"+{hp_gain}", "stats": f"+1 {stat}",
                    "abilities": ability["name"].strip()})
    state["level_history"] = history
    return True


def _recent_event_outcomes(state):
    return [event for event in (state.get("agenda") or [])
            if isinstance(event, dict) and event.get("status") == "resolved"][-4:]


class StateUnavailable(Exception):
    pass



STATE_HISTORY_CHARS = 1800

def _model_state_for_extraction(current, action, latest, result, plan, next_upgrade_level):
    """Снимок состояния для промпта извлечения: что видит мастер, а не весь лист."""
    model_state = {key: value for key, value in current.items()
                   if key not in {"xp_event_ids", "quest_xp_awards", "quest_xp_paid_ids",
                                  "last_state_event_id", "level_history", "world_entities", "active_effects", "effect_log"}}
    model_state["facts"] = facts_context(current.get("facts"), action + " " + latest)
    model_state["world_entities"] = world_context(current, action + " " + latest, player_query=action)
    model_state["active_effects"] = effect_context(current)
    model_state["constructor"] = constructor_context(current, action)
    active_events = [event for event in (current.get("agenda") or [])
                     if isinstance(event, dict) and event.get("status") == "scheduled"]
    model_state["agenda"] = active_events[:12]
    model_state["recent_event_outcomes"] = _recent_event_outcomes(current)
    if plan:
        model_state["wait_plan"] = plan
    if result:
        model_state["roll_result"] = result
        model_state["rule_effect"] = rules_result(current, result)
        model_state["npc_rule_effect"] = npc_damage(current, result)
    if next_upgrade_level is not None:
        model_state["next_upgrade_level"] = next_upgrade_level
    if isinstance(current.get("quests"), list):
        model_state["quests"] = [
            {key: quest[key] for key in ("id", "name", "status", "reward_condition", "reward_status", "rewards") if key in quest}
            if isinstance(quest, dict) and quest.get("status") in {"completed", "failed"} else quest
            for quest in current["quests"]
        ]
    if isinstance(current.get("notes"), list):
        # Полные тексты остаются в листе. Имена и ID помогают избежать дублей.
        model_state["notes"] = [
            {key: note[key] for key in ("id", "type", "title") if key in note}
            if isinstance(note, dict) else note
            for note in current["notes"]
        ]
    model_inventory = model_state.get("inventory")
    if isinstance(model_inventory, list):
        # Для дельты достаточно имени и количества: описания предметов не нужны.
        model_state["inventory"] = [
            {key: item[key] for key in ("id", "name", "quantity", "mechanics", "world_id") if key in item}
            if isinstance(item, dict) else item
            for item in _inventory_with_ids(model_inventory)
        ][:40]
    return model_state


def _advance_clock_and_rest(new_state, current, campaign_scene, previous_minute, previous_check, resolved_previous, plan, action, latest, new_character, grounded):
    """Часы хода и отдых: сколько прошло времени, был ли длинный отдых, сдвиг повестки. Возвращает также elapsed — он нужен карточке проверки."""
    proposed_minute = new_state.pop("world_minute", None)
    elapsed = new_state.pop("elapsed", None)
    clock_end = new_state.pop("clock_end", None)
    scheduled = new_state.pop("schedule", None)
    resolved_events = new_state.pop("resolve_events", None)
    minute = previous_minute
    if minute is None:
        minute = (proposed_minute if type(proposed_minute) is int and 0 <= proposed_minute < 1440
                  else campaign_minute({"scene": campaign_scene}))
        if minute is None:
            minute = 480
    elif plan:
        minute = plan["until"]
    else:
        minute = advance_clock(minute, latest, elapsed, clock_end, previous_check, resolved_previous, grounded)
    rest_event = new_state.pop("rest_event", None)
    rest = (rest_event.get("kind") if isinstance(rest_event, dict)
            and grounded(rest_event.get("evidence")) else "")
    completed_rest = (
        not new_character and not plan and not previous_check
        and not re.search(r"\b(?:не|если|напомни\w*|перескаж\w*)\b", action, re.I)
        and re.search(r"\b(?:отдых\w*|отдыха\w*|сплю|ложусь|спим)\b", action, re.I)
        and re.search(r"\b(?:отдых\s+заверш[её]н|ты\s+выспал[асься]+|ты\s+закончил[аи]? отдых)\b", latest, re.I)
        and re.search(r"\b(?:8|восемь)\s+часов\b", latest, re.I)
    )
    if completed_rest:
        rest = "long_rest"
        if previous_minute is not None and minute == previous_minute:
            minute += 480
    if minute is not None:
        new_state["world_minute"] = minute
        campaign_scene["time"] = clock_label(minute)
        new_state["agenda"] = update_agenda(current, scheduled, resolved_events, minute, grounded)
        close_overdue_events(new_state["agenda"], minute)
    else:
        new_state.pop("agenda", None)
    return minute, rest, elapsed


def _resolve_combat_and_world(current, new_state, campaign_scene, world_patches, latest, action, result, plan, previous_check, resolved_previous, previous_minute, minute, elapsed, last_event_id, new_character, grounded):
    """Мир и бой: слияние сущностей, урон, следующая проверка, защита цели дальнего удара."""
    # Урон считаем до слияния: нужно знать, кого он оставил живым, чтобы описание
    # не могло отменить результат броска.
    npc_outcome = npc_damage(current, result)
    survivor_id = (npc_outcome.get("id") if npc_outcome and npc_outcome.get("hp_after", 0) > 0
                   else None)
    entities = merge_entities({**current, "scene": campaign_scene}, world_patches, latest,
                              previous_scene=current.get("scene"), survivor_id=survivor_id)
    restore_scene_people(entities, campaign_scene, latest, current.get("scene"),
                         new_state.get("name") if new_character else current.get("name"))
    proposed = new_state.pop("pending_check", None)
    if death_save_like(proposed):
        # Спасбросок от смерти назначает только сервер: предложенную мастером карточку
        # (флагом или заголовком) не разбираем вовсе — normalize_death_check() поставит свою.
        proposed = None
    cancellation = new_state.pop("cancel_check", None)
    cancel_check = (isinstance(cancellation, dict) and grounded(cancellation.get("evidence")))
    resolved_check = (result.get("check") or {}) if result else {}
    resolved_ammo = resolved_check.get("ammo")
    shot_weapon = narrated_weapon(current, action) if not new_character and not previous_check and not result else None
    ranged_check = narrated_ranged_check(
        {**current, "world_entities": entities, "scene": campaign_scene},
        shot_weapon, action, latest, proposed)
    attacker = narrated_attacker(entities, proposed, latest, hero_name=current.get("name"),
                                 location=campaign_scene.get("location"))
    # Сложность check/save назначает движок, а не проза; сцена передаёт поправку
    # структурным полем dc_modifier в этой же дельте. Если проверка идёт против
    # существа, база — его класс сложности (гоблин 8, человек 10, тролль 16–18);
    # без цели (ловушка, дверь, местность) — общая средняя 12.
    lookup_state = {**current, "world_entities": entities, "scene": campaign_scene}
    subject = None
    if isinstance(proposed, dict) and proposed.get("kind") in {"check", "save"}:
        subject = attack_target(lookup_state, proposed)
        if subject is None and isinstance(proposed.get("actor_id"), str):
            subject = next((entity for entity in entities
                            if entity.get("id") == proposed["actor_id"]
                            and entity.get("kind") in {"npc", "creature"}), None)
    server_dc = server_check_dc({**current, "dc_modifier": new_state.get("dc_modifier", current.get("dc_modifier", 0))},
                                target=subject)
    if ranged_check:
        next_check = ranged_check
    elif attacker and (not proposed or isinstance(proposed, dict) and proposed.get("kind") in (None, "attack")):
        proposed = {**(proposed or {}), "kind": "attack", "title": f"Атака: {attacker['name']}",
                    "target": current.get("name", "Герой")}
        # Защита героя — его собственная, плюс поправка на укрытие и обстановку.
        hero_dc = hero_defense(current) + hero_cover(current) + situation_modifier(
            latest, current.get("name", ""), action=action)
        next_check = pending_check(latest, proposed, campaign_scene,
                                   defense_dc=bounded_int(hero_dc, 5, 30, hero_defense(current)))
        if next_check:
            practice = bool(re.search(r"учебн|спарринг|тренировоч", action + " " + latest, re.I))
            combat_ready(attacker, "minor" if practice else "normal")
            if type(attacker.get("hp")) is int:
                attacker["combat_profile"] = profile(attacker)
                attacker["location"] = campaign_scene.get("location") or attacker.get("location")
                next_check["actor_id"] = attacker["id"]
                next_check["practice"] = practice
    else:
        # Сложность попадания по существу берётся из его Защиты, а не из числа в прозе.
        # Иначе один и тот же гоблин получает 13 на одном ходу и 15 на следующем.
        target_entity = None
        if isinstance(proposed, dict) and proposed.get("kind") == "attack":
            target_entity = attack_target({**current, "world_entities": entities}, proposed)
        if target_entity is not None:
            # Герой напал на того, кто ещё не был бойцом. Даём существу класс угрозы и HP —
            # иначе удару не по чему считаться, смерть не записать и опыт за победу не дать.
            # Мирный NPC без threat получает civilian (5 опыта), а не normal (50).
            combat_ready(target_entity, default_threat(target_entity))
        if target_entity is None:
            next_check = pending_check(latest, proposed, campaign_scene, check_dc=server_dc)
        else:
            next_check = pending_check(
                latest, proposed, campaign_scene, check_dc=server_dc,
                defense_dc=attack_defense({**current, "world_entities": entities}, target_entity,
                                          latest, action, ranged=bool(shot_weapon),
                                          advantage=announced_advantage(latest)))
        if shot_weapon and not attacker:
            bind_ranged_weapon(current, next_check, shot_weapon)
    if (resolved_ammo and next_check and next_check.get("kind") == "damage"
            and not next_check.get("effect")
            and (resolved_check.get("world_target_id") or result.get("success") is False)):
        next_check = None
    previous_scene = current.get("scene")
    previous_location = previous_scene.get("location") if isinstance(previous_scene, dict) else None
    moved = bool(previous_location and previous_location != campaign_scene.get("location"))
    if previous_check and not resolved_previous:
        optional = previous_check.get("kind") == "check"
        replacement = next_check and isinstance(proposed, dict) and any(
            next_check.get(key) != previous_check.get(key) for key in ("kind", "title", "target", "expr", "dc")
        )
        if not optional or not (moved or cancel_check or replacement):
            next_check = previous_check
    ranged_target = (ranged_check or resolved_check).get("world_target_id") if ranged_check or resolved_ammo else None
    protected_target = next((entry for entry in entities if entry["id"] == ranged_target), None)
    if protected_target:
        existing_target = next((entry for entry in current.get("world_entities", [])
                                if isinstance(entry, dict) and entry.get("id") == ranged_target), None)
        # A model patch may describe a death before the signed throw has resolved.
        if existing_target and life_state(existing_target) == "alive" and not (
                npc_outcome and npc_outcome["hp_after"] == 0):
            protected_target["life_state"] = "alive"
            if "status" in existing_target:
                protected_target["status"] = existing_target["status"]
            else:
                protected_target.pop("status", None)
            if type(existing_target.get("hp")) is int:
                protected_target["hp"] = existing_target["hp"]
    # Мастер вправе объявить смерть описанием. Если он это сделал про того же, кому
    # сейчас обнулили хиты, обнуление обязано записать смерть, а не «побеждён».
    lethal = bool(npc_outcome) and any(
        isinstance(patch, dict) and world_key(patch.get("status")) in DEAD_STATES
        and (patch.get("id") == npc_outcome["id"]
             or world_key(patch.get("name")) == world_key(npc_outcome.get("name")))
        for patch in (world_patches or []))
    new_state["world_entities"] = apply_npc_damage(entities, npc_outcome, lethal=lethal)
    if next_check and next_check is not previous_check:
        bind_damage_target({"world_entities": entities}, next_check, proposed)
        if last_event_id:
            next_check["id"] = last_event_id[:32]
        time_before_check = isinstance(elapsed, dict) and elapsed.get("before_check") is True
        if not plan and not time_before_check and previous_minute is not None and minute > previous_minute:
            next_check["clock_spent"] = minute - previous_minute
    if moved:
        new_state.setdefault("position", "стоит")
        new_state.setdefault("cover", "нет")
    if is_free(current):
        # Свободный режим: кубиков нет — ни проверок, ни спасбросков, ни бросков урона.
        next_check = None
    return entities, next_check, npc_outcome, previous_location, proposed, protected_target, ranged_target, resolved_ammo, resolved_check, shot_weapon


def _apply_trade(current, new_state, campaign_scene, entities, latest, action, new_character):
    """Торговля: витрины, размен, покупка; возвращает журнал и текст для квитанции снаряжения."""
    trade_log = []
    price_proposals = new_state.pop("shop_offers", None)
    purchase = new_state.pop("purchase", None)
    # Let the transaction path own item changes on purchase turns, even if it rejects the proposal.
    equipment_receipt_story = '' if purchase or PURCHASE_CANCELLED.search(latest) else latest
    offers_at_scene = {**current, "scene": campaign_scene, "world_entities":entities}
    stored_offers = current_offers(offers_at_scene, include_sold_out=True)
    current["shop_offers"] = merge_offers(offers_at_scene, price_proposals, latest, action=action)
    if not new_character:
        # Торговцы оружием в этой локации сами выставляют варианты из базы (редкость/зачарование).
        current["shop_offers"] = merchant_restock({**current, "scene": campaign_scene, "world_entities": entities})
    exchange = new_state.pop("exchange", None)
    if not new_character:
        structured_exchange = exchange is not None
        exchange = exchange if structured_exchange else exchange_from_story(action, latest)
        if exchange:
            for field in COINS:
                new_state.pop(field, None)
            try:
                if structured_exchange and not trade_grounded(exchange, latest):
                    exchange = exchange_from_story(action, latest)
                    if not exchange:
                        raise ValueError("Размен не удалось подтвердить по этому ходу.")
                trade_log.append(apply_exchange(current, exchange))
            except (ValueError, TypeError, AttributeError) as exc:
                trade_log.append(f"Отклонено: {exc}")
        if purchase:
            for field in ("inventory", "inventory_remove", *COINS):
                new_state.pop(field, None)
            try:
                purchase = confirmed_purchase(purchase, latest)
                if not purchase:
                    raise ValueError("Покупку не удалось подтвердить по этому ходу.")
                # The closing narration may already quote the post-sale balance.
                # Settle against stock at the beginning of the turn when it exists.
                refreshed = current_offers({**current, "scene": campaign_scene, "world_entities": entities}, include_sold_out=True)
                prior_ids = {offer.get("offer_id") for offer in stored_offers if offer.get("offer_id")}
                candidates = [offer for offer in [*stored_offers, *(offer for offer in refreshed if offer.get("offer_id") not in prior_ids)]
                              if same_item(offer["item"], purchase.get("item"))
                              and (not purchase.get("seller_id") or offer.get("seller_id")==purchase.get("seller_id"))]
                if len(candidates)>1: raise ValueError("Уточните продавца.")
                quote=candidates[0] if candidates else None
                if purchase.get('seller_id') and not quote: raise ValueError("Нет подтверждённого предложения этого продавца.")
                if quote and quote.get('seller_id'):
                    seller=next((e for e in entities if e['id']==quote['seller_id']),None)
                    if not seller or trade_key(seller['name']) not in trade_key(purchase['evidence']):
                        raise ValueError("Покупка не привязана к продавцу.")
                if quote:
                    quantity = purchase.get("quantity")
                    quantity = quantity if type(quantity) is int and quantity > 0 else 1
                    if purchase.get("price") == quote["price"] and quantity > 1:
                        # Модель назвала цену за штуку — считаем по прайсу продавца.
                        purchase = {**purchase, "price": quote["price"] * quantity}
                    if (purchase.get("currency") != quote["currency"]
                            or purchase.get("price") != quote["price"] * quantity):
                        raise ValueError("Цена покупки не совпадает с подтверждённой ценой продавца.")
                trade_log.append(settle_offer(current,quote,purchase["quantity"]) if quote else apply_purchase(current,purchase))
            except ValueError as exc:
                # A failed settlement must not replace the matching offer with a
                # stock figure narrated for a sale that never committed.
                if isinstance(purchase, dict):
                    for old in stored_offers:
                        if same_item(old.get("item"), purchase.get("item")) and old.get("offer_id"):
                            current["shop_offers"] = [old if offer.get("offer_id") == old["offer_id"] else offer
                                                      for offer in current["shop_offers"]]
                trade_log.append(f"Отклонено: {exc}")
    return trade_log, equipment_receipt_story


def _merge_array_fields(current, new_state, merged):
    """Слияние списковых полей: модель не должна стирать записи, которых не прислала."""
    # Preserve arrays when the model accidentally returns empty/missing arrays.
    for f in ("inventory", "notes", "conditions", "relationships", "faction_clocks",
              "dc_modifier_reasons", "proficiencies", "skills", "abilities"):
        if f not in new_state:
            continue
        if f in ("conditions", "dc_modifier_reasons") and isinstance(new_state[f], list):
            merged[f] = new_state[f]
            continue
        old = current.get(f, [])
        new_items = merged.get(f, [])
        if not isinstance(old, list): old = []
        if not isinstance(new_items, list): new_items = old
        if not new_items and old:
            merged[f] = old
        elif old and new_items:
            # Keep existing entries omitted by a model response. Identity by id/name/title,
            # otherwise stable JSON; this conservative merge avoids accidental data loss.
            def ident(item):
                if f == "inventory" and _item_name(item):
                    return _item_name(item)
                if isinstance(item, dict):
                    return item.get("id") or item.get("name") or item.get("title") or json.dumps(item, sort_keys=True, ensure_ascii=False)
                return str(item)
            old_by_id = {ident(item): item for item in old}
            seen = {ident(item) for item in new_items}
            if f in ("notes", "skills", "abilities"):
                updated_items = []
                for item in new_items:
                    previous = old_by_id.get(ident(item))
                    if isinstance(item, dict) and isinstance(previous, dict):
                        item = {**previous, **item}
                    updated_items.append(item)
                new_items = updated_items
            merged[f] = list(new_items) + [item for item in old if ident(item) not in seen]


def _apply_hp_and_death(current, merged, new_state, result, rest, history, latest, new_character):
    """Здоровье и смерть: hp из броска или улики, затем режим смерти и выбор исхода."""
    if not new_character:
        # A status line can describe old damage. Only apply a delta tied to the new narration.
        before = int(current.get("hp", 0) or 0)
        delta = new_state.get("hp_delta")
        evidence = new_state.get("hp_event")
        applied = rules_result(current, result)
        # Защита от повторного счёта: та же улика уже звучала в прошлых репликах.
        # Сравнение должно быть тем же, что и в grounded_event, иначе послабление
        # для пунктуации откроет дыру для повторного применения старого урона.
        grounded = (grounded_event(evidence, latest) and not any(
            evidence_ok(evidence, message.get("content", ""), min_words=2)
            for message in history[-8:]
            if message.get("role") == "assistant"
        ))
        if applied:
            merged["hp"] = applied["hp_after"]
        elif rest == "long_rest" and before > 0:
            merged["hp"] = current.get("max_hp", DEFAULT_STATE["max_hp"])
        else:
            wrong_way = hp_direction_conflict(
                evidence, delta,
                others=[entry.get("name") for entry in (current.get("world_entities") or [])
                        if isinstance(entry, dict)],
                hero=current.get("name"))
            merged["hp"] = before + delta if (type(delta) is int and grounded
                                              and not wrong_way
                                              and not (delta < 0 and descriptive_damage(evidence))) else before
        merged["max_hp"] = current.get("max_hp", DEFAULT_STATE["max_hp"])
    merged["hp"] = max(0, min(int(merged.get("hp", 0) or 0), int(merged.get("max_hp", 1) or 1)))
    # Смерть героя решает hp, а не проза. Правило нуля живёт отдельно от боя.
    if not new_character:
        merged["death_mode"] = normalize_death_mode(current.get("death_mode"))
        if isinstance(current.get("down"), dict):
            merged["down"] = deepcopy(current["down"])
        was_dead = bool((down_state(current) or {}).get("state") == "dead")
        sync_death(merged, result=result)
        # Гибель окончательна — предлагаем выбрать исход. Идемпотентно.
        begin_choice(merged)
        # Чудо возвращает из мёртвых. Лечение — нет. Обычное лечение уже
        # снимает состояние через hp > 0, а мёртвого поднимает только рассказ.
        if was_dead and (down_state(merged) or {}).get("state") == "dead":
            if announced_revival(latest, merged.get("name")):
                revive(merged)
        # Спасбросок от смерти один и он серверный: флаг, 1d20, DC 10. Мастер не может
        # предложить свой — ни полем pending_check, ни заголовком в прозе, — а пока герой
        # при смерти, любая другая проверка уступает место карточке спасброска.
        normalize_death_check(merged)


def _apply_level_progress(current, merged, new_state, messages, next_upgrade_level):
    """Уровень из опыта: порог, подтверждённое повышение, сколько повышений ещё не выдано."""
    previous_level = max(1, int(current.get("level", 1) or 1))
    derived_level = level_for_xp(merged["xp"])
    merged["level"] = derived_level
    merged["xp_next"] = xp_threshold_for_level(derived_level)
    confirmation = messages[-1].get("content", "") if messages and messages[-1].get("role") == "assistant" else ""
    confirmed_levels = {int(level) for level in LEVEL_UPGRADE_RE.findall(confirmation)}
    applied_upgrade = (next_upgrade_level in confirmed_levels
                       and _apply_level_upgrade(merged, new_state.get("level_upgrade"), next_upgrade_level))
    pending = (previous_level - next_upgrade_level + 1) if next_upgrade_level is not None else 0
    merged["level_pending"] = max(0, pending + max(0, derived_level - previous_level) - int(applied_upgrade))


def _normalize_merged(current, merged):
    """Нормализация листа после слияния: деньги, укрытие, строковые поля, механика предметов."""
    for currency in ("gold", "silver", "copper"):
        amount = merged.get(currency)
        if type(amount) is not int:
            amount = current.get(currency, 0)
        merged[currency] = max(0, amount) if type(amount) is int else 0
    if str(merged.get("cover", "")).strip().casefold() in {"", "без укрытия", "нет укрытия"}:
        merged["cover"] = "нет"
    merged["dc_modifier"] = int(merged.get("dc_modifier", 0) or 0)
    merged["story_mode"] = normalize_story_mode(merged.get("story_mode"))
    merged.update(normalize_content_fields(merged))
    for f in ("race", "class", "background", "position", "cover", "weapon_in_hand"):
        if not isinstance(merged.get(f), str): merged[f] = current.get(f, DEFAULT_STATE[f])
    if not isinstance(merged.get("restrained"), bool): merged["restrained"] = bool(current.get("restrained", False))
    for f in ("inventory", "notes", "quests", "conditions", "relationships", "faction_clocks",
              "dc_modifier_reasons", "proficiencies", "skills", "abilities", "level_history", "xp_event_ids"):
        if not isinstance(merged.get(f), list): merged[f] = current.get(f, [])
    for item in merged.get('inventory',[]):
        if isinstance(item,dict) and 'mechanics' in item:
            spec=equipment_spec(item['mechanics'])
            if spec: item['mechanics']=spec
            else: item.pop('mechanics',None)
    merged["notes"] = [n for n in (normalize_note(x) for x in merged["notes"]) if n]


def _apply_designs(merged, latest, action, blueprint_proposals, world_patches, equipment_receipt_story, inline_delta, new_character):
    """Конструктор: проекты из прозы, заклинания и квитанции снаряжения."""
    proposed_spells = learned_spell_from_story(latest, merged.get("name"))
    blueprints = blueprint_proposals if isinstance(blueprint_proposals, list) else []
    item_projects = equipment_blueprints(world_patches, merged["inventory"], equipment_receipt_story)
    recovered_projects = narrated_projects(latest, action)
    design_log = apply_blueprints(merged, [*blueprints, *proposed_spells, *item_projects, *recovered_projects], latest)
    attach_learned_spell(merged, proposed_spells)
    attach_item_blueprints(merged, equipment_receipt_story)
    if inline_delta is not None and not new_character and unrecorded_weapon_receipt(merged, equipment_receipt_story):
        raise StateUnavailable("Нужна отдельная сверка полученного оружия.")
    return design_log


def _resolve_turn_effects(merged, current, result, npc_outcome, ranged_target, protected_target, effect_proposals, action, latest, rest, minute, previous_minute, plan, resolved_previous, previous_check, ammo_log, letter_log, trade_log, proposed, new_character):
    """Эффекты хода: урон/яды/горение, расход времени на действие, лог эффектов, карточка проверки."""
    if new_character:
        apply_character_blueprints(merged)
        merged.pop("character_setup_pending", None)
    else:
        blocked = set()
        if rules_result(current, result): blocked.add("hero")
        if npc_outcome:
            blocked.add(npc_outcome["id"])
        elif ranged_target:
            blocked.add(ranged_target)
        effect_proposals = effect_proposals if isinstance(effect_proposals, list) else []
        if protected_target:
            names = set(entity_names(protected_target))
            effect_proposals = [effect for effect in effect_proposals if not (
                isinstance(effect, dict) and effect.get("type") == "damage"
                and ((effect.get("target") == ranged_target)
                     or (isinstance(effect.get("target"), str) and effect["target"] in names)
                     or (isinstance(effect.get("target"), dict) and isinstance(effect["target"].get("name"), str)
                         and effect["target"]["name"] in names)))]
        if "hero" not in blocked:
            effect_proposals = complete_hero_damage(current, action, latest, effect_proposals)
        hp_base = merged["hp"] if rest == "long_rest" else current["hp"]
        merged = resolve_effects(merged, effect_proposals, latest, minute, blocked,
                                 hero_before=(hp_base, merged["hp"]))
        if ((minute == previous_minute or previous_minute is None) and not plan
                and not (resolved_previous and previous_check.get('clock_spent'))):
            logs=merged.get('effect_log',[])[:]
            advance_action(merged,6)
            merged['effect_log']=logs+merged['effect_log']
        for entity in merged.get('world_entities',[]):
            if isinstance(entity,dict): sync_life(entity)
        merged["effect_log"].extend([*ammo_log, *letter_log, *trade_log])
        merged["combat"] = combat_context(merged)
        check = merged.get("pending_check")
        if check and check.get("kind") != "save" and hero_incapacitated(merged):
            merged["pending_check"] = check = None
        if check and not check.get("ammo") and check.get("id") != (previous_check or {}).get("id") and isinstance(proposed, dict):
            stat = proposed.get("stat")
            if isinstance(stat, str) and stat in STATS and check.get("kind") in ("check", "attack", "save"):
                check["stat"] = stat
                check["effect_bonus"] = check_bonus(merged, stat)
    return merged


def apply_state(messages, current_state, turn_id=None, result=None, *, inline_delta=None, fetch_delta,
                rejected=None):
    current = dict(DEFAULT_STATE)
    if isinstance(current_state, dict):
        current.update(deepcopy(current_state))
    # Старые сохранения: мирный NPC с классом normal из alpha ≤ 6.3.0 — в civilian.
    migrate_legacy_peaceful(current.get("world_entities"))
    if (len(messages) >= 2 and messages[-2].get("role") == "user"
            and messages[-2].get("content") == CANCEL_CHECK_COMMAND
            and messages[-1].get("content") == CANCEL_CHECK_REPLY):
        check = active_check(current, messages[:-2])
        if not check or check.get("kind") != "check":
            raise ValueError("Нет необязательной проверки для отмены.")
        return {**current, "pending_check": None, "effect_log": []}
    if (len(messages) >= 2 and messages[-2].get("role") == "user"
            and isinstance(messages[-2].get("content"), str)
            and messages[-2]["content"].strip() == SKIP_CHECK_COMMAND):
        # Облегчённый режим: игрок пропустил проверку без броска, исход решил рассказ.
        skipped = active_check(current, messages[:-2])
        if not skippable_check(skipped, current):
            raise ValueError("Эту проверку нельзя пропустить без броска.")
        current = {**current, "pending_check": None}
    current["abilities"] = normalize_abilities(current.get("abilities"))
    # Режим истории читается с листа каждым ходом: битое сохранённое значение приводим к виду.
    current["story_mode"] = normalize_story_mode(current.get("story_mode"))
    current.update(normalize_content_fields(current))
    next_upgrade_level = _next_upgrade_level(current)
    last_index = len(messages) - 1
    last_reply = messages[-1] if messages and messages[-1].get("role") == "assistant" else None
    last_event_id = message_event_id(last_reply, last_index) if last_reply else None
    if last_event_id and current.get("last_state_event_id") == last_event_id:
        return current
    latest = last_reply.get("content", "") if last_reply else ""
    action_turn = messages[-2] if last_reply and len(messages) >= 2 else None
    action = action_turn.get("content", "") if action_turn and action_turn.get("role") == "user" else ""
    context_messages = _budgeted_dialogue(messages[-3:-2], STATE_HISTORY_CHARS)
    plan = wait_plan(current, action)
    result_check = (result or {}).get("check") or {}
    restriction = control_restriction(current, action, waiting=bool(plan) or result_check.get("kind") == "save")
    if restriction and not current.get("character_setup_pending"):
        raise ValueError(restriction)
    context = "\n".join(f"{m['role']}: {m['content']}" for m in context_messages if m.get("content"))
    model_state = _model_state_for_extraction(current, action, latest, result, plan, next_upgrade_level)
    prompt = (f"ТЕКУЩЕЕ СОСТОЯНИЕ:\n{json.dumps(model_state, ensure_ascii=False)}\n\n"
              f"ПРЕДЫДУЩИЙ КОНТЕКСТ (события уже учтены):\n{context}\n\n"
              f"ТЕКУЩЕЕ ДЕЙСТВИЕ ИГРОКА:\n{action}\n\n"
              f"НОВАЯ РЕПЛИКА МАСТЕРА:\n{latest}\n\nВерни JSON только с изменёнными полями.")
    new_character = (current.get("character_setup_pending")
                     or not (current.get("race") and current.get("class")))
    state_messages = [{"role": "system", "content": STATE_EXTRACT_PROMPT + NPC_CONTINUITY_PROMPT + WORLD_PROMPT + EFFECT_PROMPT
                       + COMBAT_PROMPT + DEATH_PROMPT + CHOICE_PROMPT + TRADE_PROMPT + CONSTRUCTOR_PROMPT
                       + story_extract_prompt(current)},
                      {"role": "user", "content": prompt}]
    if inline_delta is not None and not new_character:
        new_state = validate_delta(inline_delta)
        if new_state is None:
            raise StateUnavailable("Некорректный встроенный блок состояния.")
    else:
        new_state = fetch_delta(turn_id, state_messages, new_character or next_upgrade_level is not None)
    if new_character:
        identity = initial_identity(latest, current)
        if not identity:
            raise StateUnavailable("В ответе мастера не удалось прочитать имя, расу, класс и предысторию.")
        new_state.update(identity)
    previous_minute = campaign_minute(current)
    reward_outcomes = new_state.pop("reward_outcomes", None)
    quest_events = new_state.pop("quest_events", None)
    quest_inventory = deepcopy(current["inventory"]) if isinstance(current.get("inventory"), list) else []
    achievements = new_state.pop("achievement_events", None)
    campaign_scene = merge_scene(current.get("scene"), new_state.pop("scene", None))
    campaign_scene = dict(campaign_scene)
    history = messages[:max(0, last_index - 1)]
    previous_check = active_check(current, history)
    if plan and hero_incapacitated(current) and (previous_check or {}).get("kind") != "save":
        previous_check = None
    resolved_id = (result.get("check") or {}).get("id") if result else None
    resolved_previous = previous_check and resolved_id == previous_check.get("id")
    grounded = lambda evidence: grounded_event(evidence, latest)
    minute, rest, elapsed = _advance_clock_and_rest(new_state, current, campaign_scene, previous_minute, previous_check, resolved_previous, plan, action, latest, new_character, grounded)
    fact_updates = new_state.pop("facts", None)
    campaign_facts = merge_facts(current.get("facts"), [])
    npc_actions = new_state.pop("npc_actions", None)
    npc_actions = npc_actions[:8] if isinstance(npc_actions, list) else []
    # Some replies put NPC actions under facts. Keep the same evidence checks.
    for fact in fact_updates[:12] if isinstance(fact_updates, list) else []:
        if not isinstance(fact, dict) or fact.get("status") != "confirmed":
            continue
        fact_id = fact.get("id")
        if isinstance(fact_id, str) and fact_id.startswith("npc-action:"):
            npc_actions.append({"id": fact_id.removeprefix("npc-action:"),
                                "actor": fact.get("subject"), "evidence": fact.get("detail")})
    campaign_facts = record_npc_actions(campaign_facts, npc_actions, campaign_scene, minute, grounded,
                                        rejected=rejected)
    effect_proposals = new_state.pop("effects", None)
    # Never trust direct writes to engine-owned fields, including legacy extraction.
    for protected in ("active_effects", "effect_log", "mana", "max_mana", "hero_form",
                      "combat", "combat_rounds", "ability_cooldowns", "armor_equipped", "shield_equipped",
                      "world_second", "life_state", "weapon_equipped_id", "armor_equipped_id", "shield_equipped_id"):
        new_state.pop(protected, None)
    blueprint_proposals = new_state.pop("blueprints", None)
    for field in ("constructor", "casting_stat", "character_blueprints"):
        new_state.pop(field, None)
    world_patches = new_state.pop("world_entities", None)
    (entities, next_check, npc_outcome, previous_location, proposed, protected_target,
     ranged_target, resolved_ammo, resolved_check, shot_weapon) = _resolve_combat_and_world(
        current, new_state, campaign_scene, world_patches, latest, action, result, plan,
        previous_check, resolved_previous, previous_minute, minute, elapsed, last_event_id,
        new_character, grounded)
    new_state["scene"] = campaign_scene
    new_state["facts"] = campaign_facts
    ability_event = new_state.pop("ability_event", None)
    used_ability = (ability_event.get("name") if isinstance(ability_event, dict)
                    and grounded_event(ability_event.get("evidence"), latest) else "")
    if resolved_check.get("kind") == "damage" and resolved_check.get("ability") == "Дыхание дракона":
        used_ability = "Дыхание дракона"
    if (next_check and next_check != previous_check and next_check.get("kind") == "heal"
            and next_check.get("ability") == "Второе дыхание"):
        used_ability = "Второе дыхание"
        next_check["charge_spent"] = True
        if "воин" in str(current.get("class", "")).casefold() and not new_character:
            next_check["expr"] = f"1d10+{current.get('level', 1)}"
    elif resolved_check.get("kind") == "heal" and resolved_check.get("ability") == "Второе дыхание":
        used_ability = "" if resolved_check.get("charge_spent") else "Второе дыхание"
    if "abilities" in new_state:
        new_state["abilities"] = normalize_abilities(new_state["abilities"])
        for entry in new_state["abilities"]:
            data = entry.pop("mechanics", None)
            if isinstance(data, dict) and (mechanics := safe_ability({**data, "name": entry["name"]}, power=max(1,min(20,current.get("level",1))))):
                entry["mechanics"] = mechanics
    if not new_character:
        rest = rest if rest in ("short_rest", "long_rest") else ""
        used_ability = used_ability if isinstance(used_ability, str) else ""
        before_abilities = current.get("abilities") or []
        changed_abilities = new_state.get("abilities")
        if isinstance(changed_abilities, list):
            existing = {_item_name(entry): entry for entry in before_abilities if isinstance(entry, dict)}
            for entry in changed_abilities:
                if not isinstance(entry, dict):
                    continue
                previous = existing.get(_item_name(entry))
                if previous:
                    for field in ("uses_left", "uses_max", "recharge"):
                        entry.pop(field, None)
        abilities, spent = apply_ability_event(before_abilities, used_ability, rest)
        if used_ability and not spent:
            raise StateUnavailable(f"Умение «{used_ability}» сейчас недоступно.")
        current["abilities"] = abilities
        if rest == "long_rest" and type(current.get("max_mana")) is int:
            current["mana"] = current["max_mana"]

    transfers = new_state.pop("item_transfers", None)
    letter_log = []
    letter_transfer = None
    if not new_character:
        items = _inventory_with_ids(current.get("inventory"))
        managed_items = active_quest_items(current.get("quests") or [])
        managed_ids = {item["id"] for item in items if world_key(item.get("name")) in managed_items}

        def quest_item(item):
            return (world_key(item.get("name") if isinstance(item, dict) else item) in managed_items
                    or (isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in managed_ids))

        for field in ("inventory", "inventory_remove"):
            if isinstance(new_state.get(field), list):
                new_state[field] = [item for item in new_state[field] if not quest_item(item)]
        letter_ids = {item["id"] for item in items if SEALED_LETTER.search(_item_name(item)) and not quest_item(item)}
        transfers = transfers if isinstance(transfers, list) else []
        transfers = [event for event in transfers if not quest_item(event)]
        proposed_letter = any(isinstance(event, dict) and isinstance(event.get("id"), str)
                              and event["id"] in letter_ids for event in transfers)
        protect_letter = letter_ids and (LETTER_HANDOFF.search(action) or proposed_letter)
        if protect_letter:
            letter_transfer = narrated_letter_transfer([item for item in items if not quest_item(item)], action, latest,
                                                      entities, campaign_scene.get("location"))
            transfers = [event for event in transfers if not isinstance(event, dict)
                         or not isinstance(event.get("id"), str) or event["id"] not in letter_ids]
            if letter_transfer:
                transfers.append(letter_transfer)
            else:
                letter_log.append("Отклонено: передача письма не подтверждена. Уточните получателя.")
            for field in ("inventory", "inventory_remove"):
                if isinstance(new_state.get(field), list):
                    new_state[field] = [item for item in new_state[field]
                                        if not SEALED_LETTER.search(_item_name(item))
                                        and not (isinstance(item, dict) and isinstance(item.get("id"), str)
                                                 and item["id"] in letter_ids)]
            if isinstance(fact_updates, list):
                letter_facts = {fact["id"] for fact in campaign_facts if SEALED_LETTER.search(fact.get("subject", ""))}
                fact_updates = [patch for patch in fact_updates if not isinstance(patch, dict) or not (
                    isinstance(patch.get("subject"), str) and SEALED_LETTER.search(patch["subject"])
                    or isinstance(patch.get("id"), str) and patch["id"].casefold() in letter_facts)]
    new_state["facts"] = merge_facts(new_state["facts"], fact_updates, rejected=rejected)
    owned_ammo = resolved_ammo or (shot_weapon or {}).get("ammo")
    ammo_log = []
    if resolved_ammo or (shot_weapon and not next_check and not ROLL_COMMAND.search(latest) and SHOT_EVENT.search(latest)
                         and not re.search(r"\bне\s+(?:стреляешь|выпускаешь|выстреливаешь)\b", latest, re.I)):
        ammo_log.append(consume_ammo(current, owned_ammo))
    if owned_ammo and ammo_log:
        # Движок уже списал патрон — правку модели выбрасываем, иначе выстрел съест два.
        # Если движок НЕ списывал (выстрел без готовой проверки), правка модели остаётся:
        # иначе проза говорит «стрела ушла», а в инвентаре всё ещё пять.
        for field in ("inventory", "inventory_remove"):
            if isinstance(new_state.get(field), list):
                new_state[field] = [item for item in new_state[field] if ammo_kind(item) != owned_ammo]
        if isinstance(transfers, list):
            ammo_ids = {item.get("id") for item in current.get("inventory", [])
                        if isinstance(item, dict) and ammo_kind(item) == owned_ammo}
            transfers = [item for item in transfers if ammo_kind(item) != owned_ammo
                         and (not isinstance(item, dict) or item.get("id") not in ammo_ids)]
    if transfers and not new_character:
        current["inventory"], transfer_facts = _transfer_items(
            _inventory_with_ids(current.get("inventory")), transfers, latest, letter_transfer=letter_transfer,
            rejected=rejected,
        )
        new_state["facts"] = merge_facts(new_state["facts"], transfer_facts)
        transferred_names = {_item_name(fact["subject"]) for fact in transfer_facts}
        transferred_ids = {fact["item_id"] for fact in transfer_facts}
        for field in ("inventory", "inventory_remove"):
            if isinstance(new_state.get(field), list):
                new_state[field] = [item for item in new_state[field]
                                    if _item_name(item) not in transferred_names
                                    and (not isinstance(item, dict) or item.get("id") not in transferred_ids)]
    trade_log, equipment_receipt_story = _apply_trade(current, new_state, campaign_scene, entities, latest, action, new_character)
    resources = new_state.pop("resource_events", {})
    resources = resources if isinstance(resources, dict) else {}
    if not new_character:
        inventory_evidence = resources.get("inventory")
        wallet_evidence = resources.get("wallet")
        cancelled = PURCHASE_CANCELLED.search(latest) and any(
            isinstance(value, str) and re.search(r"покуп|прод|па[её]к|серебрян|золот|медн|цен|плат", value, re.I)
            for value in (inventory_evidence, wallet_evidence))
        if cancelled:
            for field in ("inventory", "inventory_remove", *COINS):
                new_state.pop(field, None)
        else:
            # Поле resource_events больше не обязательно и больше не решает всё за нас.
            # Раньше его отсутствие стирало ЛЮБЫЕ изменения инвентаря и кошелька — вместе
            # с патронами, израсходованными движком, и с наградой, которую проза уже
            # объявила. Теперь правило читает саму реплику: новый предмет принимается,
            # только если он назван и передан герою, а списание — если предмет упомянут.
            proposed = new_state.get("inventory")
            if isinstance(proposed, list):
                owned = {_item_name(item) for item in current.get("inventory") or []}
                kept = [item for item in proposed
                        if _item_name(item) and (_item_name(item) in owned
                                                 or item_handoff(_item_name(item), latest, inventory_evidence))]
                if kept:
                    new_state["inventory"] = kept
                else:
                    new_state.pop("inventory", None)
            removals = new_state.get("inventory_remove")
            if isinstance(removals, list):
                kept = [item for item in removals
                        if _item_name(item) and (mentions_item(_item_name(item), latest)
                                                 or grounded_event(inventory_evidence, latest))]
                if kept:
                    new_state["inventory_remove"] = kept
                else:
                    new_state.pop("inventory_remove", None)
            for coin in COINS:
                if coin in new_state and not coin_change_grounded(
                        coin, current.get(coin, 0), new_state[coin], latest, wallet_evidence):
                    new_state.pop(coin, None)
    inventory = current.get("inventory")
    if isinstance(inventory, list):
        removals = new_state.get("inventory_remove")
        removals = removals if isinstance(removals, list) else []
        if not new_character:
            # Зелье, паёк, факел: проза уже израсходовала предмет — списываем,
            # даже если модель не прислала inventory_remove. Только когда предмет
            # ещё не в списке списаний, иначе одна порция съест две.
            for entry in consumed_items(inventory, latest, action):
                if not any(_item_name(row) == _item_name(entry) for row in removals if isinstance(row, dict)):
                    removals = [*removals, entry]
        installation = history[-1].get("content", "") if resolved_previous and result.get("success") and history else action
        pin = installed_pin(inventory, installation, latest) if not new_character else None
        if pin:
            pin_id = pin.get("id") if isinstance(pin, dict) else None
            removals = [item for item in removals if not isinstance(item, dict) or not (
                PIN.search(_item_name(item)) or pin_id and item.get("id") == pin_id)]
            removals.append({"name": _item_name(pin), "id": pin_id, "quantity": 1})
            if isinstance(new_state.get("inventory"), list):
                new_state["inventory"] = [item for item in new_state["inventory"] if not PIN.search(_item_name(item))]
        current["inventory"] = _remove_inventory_items(inventory, removals, rejected=rejected)
        proposed_items = new_state.get("inventory")
        proposed_items = proposed_items if isinstance(proposed_items, list) else []
        if not new_character and receives_sealed_letter(action, latest) and not any(
                SEALED_LETTER.search(_item_name(item))
                for item in [*current["inventory"], *proposed_items]):
            current["inventory"].extend(_inventory_with_ids(["Запечатанное письмо"]))
        loan = narrated_loan(action, latest) if not new_character else ""
        if loan and not any(_item_name(item) == _item_name(loan)
                            for item in [*current["inventory"], *proposed_items]):
            current["inventory"].extend(_inventory_with_ids([loan]))
    merged = dict(current)
    merged["pending_check"] = next_check
    dropped = set()
    for k, v in new_state.items():
        if v is None or k in {"inventory_remove", "level_upgrade", "level_history", "hp_delta",
                              "hp_event", "quests", "quest_xp_awards", "quest_xp_paid_ids",
                              "xp_event_ids", "last_state_event_id"}:
            continue
        # Серверные поля и незнакомые ключи не переносятся: лист — не место,
        # куда рассказ пишет что угодно. Раньше «bogus» оседал в состоянии,
        # а «down» убивал живого героя.
        # Разрешено то, что уже есть в листе, плюс поля протокола: иначе
        # отсечение мусора задевало бы настоящие поля вроде agenda.
        if k in SERVER_OWNED or (k not in KNOWN_FIELDS and k not in current):
            dropped.add(k)
            continue
        merged[k] = v
    if isinstance(current.get("stats"), dict) and isinstance(new_state.get("stats"), dict):
        merged["stats"] = {**current["stats"], **new_state["stats"]}
    old_quests = current.get("quests")
    old_quests = old_quests if isinstance(old_quests, list) else []
    letter_rejected = bool(letter_log)
    quest_changes = new_state.get("quests")
    if letter_rejected:
        # Quest progress and rewards cannot depend on a transfer the server rejected.
        merged["quests"] = old_quests
        reward_outcomes = None
    else:
        merged["quests"] = merge_quests(
            old_quests, quest_changes if isinstance(quest_changes, list) else [], rejected=rejected,
        )
    _merge_array_fields(current, new_state, merged)
    if not new_character and isinstance(merged.get("inventory"), list):
        for name in narrated_receipts(merged["inventory"], entities, latest,
                                      (campaign_scene or {}).get("location")):
            merged["inventory"].extend(_inventory_with_ids([name]))
    quest_notes = []
    if not letter_rejected:
        quest_notes = apply_quest_events(merged, quest_inventory, quest_events, action, latest, result, npc_outcome,
                                         previous_location=previous_location, previous_quests=old_quests)
    if quest_notes:
        previous_facts = {fact["id"]: fact for fact in current.get("facts") or []
                          if isinstance(fact, dict) and isinstance(fact.get("id"), str)}
        verified_facts = []
        for fact in merged["facts"]:
            previous_fact = previous_facts.get(fact["id"])
            detail = fact.get("detail", "")
            if (fact != previous_fact and fact.get("status") == "confirmed"
                    and reconcile_quest_transfers(detail, merged, action) != detail):
                if previous_fact:
                    verified_facts.append(previous_fact)
            else:
                verified_facts.append(fact)
        merged["facts"] = verified_facts
    settle_rewards(
        merged, current, old_quests, outcomes=reward_outcomes, latest=latest,
        achievements=achievements, result=result, npc_outcome=npc_outcome,
        letter_rejected=letter_rejected, new_character=new_character, wallet_evidence=resources.get("wallet"),
    )
    if last_event_id:
        merged["last_state_event_id"] = last_event_id
    # Protect core scalar values from blank/null model output.
    for f in ("name", "race", "class", "background", "position"):
        if not merged.get(f) and current.get(f):
            merged[f] = current[f]
    _apply_hp_and_death(current, merged, new_state, result, rest, history, latest, new_character)
    _apply_level_progress(current, merged, new_state, messages, next_upgrade_level)
    _normalize_merged(current, merged)
    design_log = _apply_designs(merged, latest, action, blueprint_proposals, world_patches, equipment_receipt_story, inline_delta, new_character)
    merged = _resolve_turn_effects(merged, current, result, npc_outcome, ranged_target, protected_target, effect_proposals, action, latest, rest, minute, previous_minute, plan, resolved_previous, previous_check, ammo_log, letter_log, trade_log, proposed, new_character)
    merged["effect_log"] = [*(merged.get("effect_log") or []), *design_log, *quest_notes]
    # Отчёт об отсечённом — здесь, а не в цикле слияния: лог собирается заново
    # несколькими проходами ниже, и запись из середины пропадала.
    if dropped:
        merged["effect_log"].append(
            "Отклонено: поле листа вне протокола — " + ", ".join(sorted(dropped)[:4]))
    # Эффекты считаются ПОСЛЕ sync_death: яд, горение и урон способности могли
    # обнулить hp уже после того, как режим смерти был определён. Второй расчёт
    # нужен только для этого случая — начатое умирание он не пересчитывает.
    return settle_zero(merged)
