"""Turn preparation, narration, commands and persistence."""
import json
import re
import sqlite3
from campaign import (
    active_check, campaign_minute, check_instructions_in_card, clock_label, facts_context,
    normalize_abilities, notes_context, pending_check, rules_result, sheet_identity, synchronize_clock,
    wait_plan,
)
from copy import deepcopy
from dataclasses import dataclass
from engine.api_budget import BudgetExceeded
from engine.death import (CHOICE_PROMPT, DEATH_PROMPT, begin_choice,
                          capture_checkpoint, death_choice_pending, is_finished,
                          settle_zero)
from engine.story_mode import (
    SKIP_CHECK_COMMAND, is_free, skip_narration, story_prompt,
)
from engine.content_mode import content_prompt
from engine.clock import advance_action
from engine.combat import (
    COMBAT_PROMPT, advance_combat_round, combat_action_resolved, combat_context,
    combat_hp_header, combat_round_number, combat_status, combat_turn, hero_defense,
    narrated_weapon,
)
from engine.constructor import (
    CONSTRUCTOR_PROMPT, TYPES, constructor_context, learn_blueprint, recipe_matches, recipes, reconcile_project_claims,
)
from engine.economy import (
    COINS, TRADE_PROMPT, WORDS, add_buyback_offer, amount, apply_exchange, consume_offer, current_offers,
    same_item, settle_offer, trade_key, trade_matches, wallet, wallet_text,
)
from engine.effects import (
    EFFECT_PROMPT, PASSIVE_OBSERVATION, control_restriction, effect_context, hero_incapacitated,
)
from engine.equipment import ammo_available, equipped, item_spec, require_ammo, weapon_damage_text
from engine.quests import (
    QUEST_COMPLETION, active_quest_items, apply_combat_quest_events, quest_context, reconcile_quest_transfers,
)
from engine.rewards import level_for_xp, settle_rewards, xp_threshold_for_level
from engine.state import (
    DEFAULT_STATE, SEALED_LETTER, STATE_EXTRACT_PROMPT, STATE_FIELDS, STATE_NOTE, STATE_NOTE_SETUP, StateUnavailable,
    _inventory_with_ids, _item_name, _next_upgrade_level, _recent_event_outcomes, message_event_id,
)
from engine.turn_protocol import DeltaStream, PROTOCOL_PROMPT
from engine.world import NPC_CONTINUITY_PROMPT, WORLD_PROMPT, npc_damage, records, world_context
from party_store import PartyConflict
from time import perf_counter


SYSTEM_PROMPT = """
Ты — ИИ-мастер текстовой RPG в жанре тёмного фэнтези, D&D и LitRPG. Веди связное приключение на естественном русском. Управляй миром, NPC и последствиями. Решения, мысли и реплики героя оставляй игроку.

Показывай результат действия и двигай сцену. Для боевого раунда из combat используй уже сохранённый номер раунда; не объявляй новый раунд или пропуск хода только из-за разговора либо наблюдения. После провала дай последствие или новый путь вместо повторения той же проверки. Доводи установленные цели до развязки. Не добавляй новую обязательную цель задним числом. Различай подтверждённые факты и догадки. Сохраняй подтверждённого владельца физической улики, пока в текущей сцене явно не произошла передача. Просьба сделать копию не переносит оригинал к другому NPC и не раскрывает содержание запечатанного письма. Если нужен доступ к оригиналу, скажи, чего не хватает. Лист отражает состояние после предыдущего ответа. Используй его числа как старт хода. Уже проведённые удары, лечение, покупки и награды не применяй повторно, даже при уточнении. На вопрос о текущем числе ответь числом из листа, если в этом ходу оно не изменилось. Примеры развития сцены: реакция NPC, зацепка, опасность или новый путь. Одна-две яркие детали сильнее перечня эпитетов. Не пересказывай ход игрока, не нагромождай образы и не повторяй одинаковые детали в соседних сценах. Длину и структуру ответа задаёт блок [ФОРМАТ ОТВЕТА].
Поддерживай канон по листу и памяти. Сохраняй имена, место, условия и награду каждого принятого или предложенного задания. При закрытии сверяй исходные этапы, включая обратную доставку или доклад. Успех части задачи оставляет остальные этапы открытыми. Не смешивай людей и улики из разных мест. Свежие реплики уточняют старое резюме. У важных NPC свои мотивы, тайны и голос. Мир меняется и без героя: держи 1–4 силы с часами 1–6, продвигай их после крупных сцен и показывай последствия через события.

ПРОВЕРКИ И СЛОЖНОСТЬ (DC)
Если исход неясен, а провал что-то меняет, запроси проверку до описания результата. Примеры: прокрасться мимо дозора, обезвредить ловушку, убедить сопротивляющегося NPC. Открыть незапертую дверь или взять видимый предмет можно сразу. Владение навыком и подготовка дают преимущество по ситуации, но не отменяют риск.
Атака по сопротивляющейся цели — против её защиты. Для эффектов со спасброском бросает цель. Правило способности имеет приоритет. Укажи, кто бросает, проверку, DC, общий модификатор и команду, например «Скрытность, DC 13. Команда: /roll 1d20+4». Бонус навыка из листа уже суммарный. Без него используй мод характеристики и мастерство при владении (+2 на ур. 1–4, +3 на 5–8, +4 на 9–12, +5 на 13–16, +6 на 17–20).
DC 5/8/10/12 — низкая сложность, 15 — средняя, 18/20/25/30 — высокая. Против существа сложность равна его классу (minor — 8, normal — 10, dangerous — 13, elite — 16, legendary — 18) и берётся из цели, а не из прозы: назови цель в target у pending_check. Без цели (ловушка, дверь, местность) DC 12. Навык и характеристика 16+ могут снизить DC на 2–3. Учитывай положение, ранения, темноту, спешку, помощь и укрытие цели (половинное +2, три четверти +5, полное закрывает цель). Если лежит и хочет атаковать, сначала подъём DC 10. Схвачен или связан — освобождение DC 15, если возможно.
Запрашивай один бросок за раз. Пока игрок не прислал [[БРОСОК]], закончи на запросе и не объявляй итог, урон или XP за ожидающее действие. Итог ≥ DC — успех, ниже — провал. Бросок урона или лечения применяй напрямую, без сравнения с DC. Преимущество: /roll 2d20kh1+N, помеха: /roll 2d20kl1+N (подставь суммарный модификатор). Бросок относится к последней проверке: возьми её цель, сложность и тип из непосредственно предыдущего ответа мастера вместе с действием перед ним. Не переноси бросок на другую сцену. Если итог снова приведён в тексте, используй итог калькулятора.

ДЫХАНИЕ ДРАКОНА В БОЮ:
Спасбросок делает каждая цель. DC = 8 + мод Телосложения героя + мастерство. Огонь, кислота и молния — Ловкость, холод и яд — Телосложение. Уточни неизвестную стихию. Игрок бросает за цели по очереди. Назови цель и команду отдельно, например /roll 1d20+2. При неизвестном модификаторе используй +0. Затем запроси один /roll 2d6 на урон: весь при провале, половину с округлением вниз при успехе. Сначала дождись бросков, затем опиши результат и потрать одно применение. Если заряд потрачен, сообщи до бросков. Если целей нет, спасбросок не нужен. Атака героя не бросается.

XP И ЛИСТ
Опыт, уровень и фактическую выплату считает сервер. Обычные действия, отдельные удары, проверки и промежуточные этапы сами по себе не дают XP. Опыт за победу над существом начисляет сервер по его классу угрозы (minor, normal, dangerous, elite, legendary) — и за того, кто напал сам, и за того, на кого герой напал первым. Опиши совершённое достижение и исход квеста. Суммы оговорённой награды называй когда стороны договариваются об условиях. Фактические начисления покажет сервер в итогах хода. Если в листе есть next_upgrade_level, предложи улучшения для этого уровня: одну характеристику на +1 и новое или улучшенное умение. Дождись явного выбора игрока. После выбора начни отдельную строку с «Повышение до уровня N:» (N — номер уровня), назови характеристику, умение и, если герой получил или улучшил навык, его название и новый бонус. За ход разрешай одно повышение. Пока игрок выбирает, не применяй бонусы.
Письма, записи, карты и слухи — в заметки. Физический экземпляр письма, расписки или накладной, который можно вручить, учитывай также в инвентаре. Золотые, серебряные и медные монеты — разные суммы, сохраняй названную валюту. В рассказе дай суть документа. У квеста есть цель, этапы и награда: main 200–500 XP, side 50–150, personal 80–200, faction 100–250. Завершённый квест закрой; если это цепочка, открой следующий. После описания нового героя создай лист с расой, классом, предысторией, характеристиками и навыками, затем начни сцену.
"""

CHARACTER_CREATION_RULES = """
════════ СОЗДАНИЕ ПЕРСОНАЖА ════════
При первом описании персонажа определи:
1. РАСУ и КЛАСС. Возьми их из свободного описания или указанных полей. Пропущенные выбери сам по смыслу описания и миру.
2. ПРЕДЫСТОРИЮ (Солдат, Преступник, Мудрец, Народный герой, Благородный, Отшельник, Артист, Бродяга, Моряк, Наёмник, Шарлатан, Прислужник).
3. ХАРАКТЕРИСТИКИ (базовые по классу + расовые бонусы).
4. ВЛАДЕНИЯ, НАВЫКИ, УМЕНИЯ.

Выбор игрока, включая авторские варианты, сохраняй дословно: не переименовывай расу, класс и предысторию. Авторские бонусы, названные игроком для своей расы, применяй как есть.

Характеристики считай сам: база по классу плюс расовые бонусы плюс всё, что назвал игрок. Числа из служебного листа не копируй — там заготовка. HP, кошелёк и снаряжение выдай по классу: Колдун получает 1 ячейку заклинаний (2 — со 2 уровня), лёгкие доспехи, кинжалы и простые инструменты, стартовый кошелёк 10–15 зм.

════════ СТРУКТУРА ПЕРВОГО ОТВЕТА ════════
Оформляй лист и начинай игру в этом ответе. Игрок может указать имя, расу, класс, предысторию и завязку свободным текстом, выбрать отдельные поля или полностью поручить выбор мастеру. Придумай имя, расу, класс или предысторию, если их не указали и они не ясны из текста. Не требуй выбора из вариантов и не задавай уточняющий вопрос перед листом. Если игрок указал стартовую сцену или мир, сохрани их.

Лист героя оформляй одним блоком между метками [[ЛИСТ]] и [[/ЛИСТ]]. Внутри — эти строки, каждая с новой строки, ровно с такими значками и без пропусков:

[[ЛИСТ]]
👤 Кейр — эльф · плут · Преступник
📊 СИЛ 10 (+0) · ЛОВ 17 (+3) · ТЕЛ 12 (+1) · ИНТ 12 (+1) · МДР 10 (+0) · ХАР 10 (+0)
❤️ HP 10/10 · ⭐ Ур. 1 · Опыт 0/100 · 💰 15 зм
🛡 Владения: лёгкие доспехи, рапиры, воровские инструменты
🗣 Языки: общий, эльфийский
🎯 Навыки: Скрытность +5, Обман +2
⚡ Активные: Хитрое действие — 3/короткий отдых
🌀 Пассивные: Скрытая атака 1d6 (1 раз в ход, при преимуществе или союзнике рядом), тёмное зрение 18 м
🎒 Инвентарь: рапира, кожаный доспех, воровские инструменты
[[/ЛИСТ]]

Метки [[ЛИСТ]] и [[/ЛИСТ]] стоят отдельными строками. Все девять строк обязательны: если чего-то нет, поставь пустое значение, но строку дай, иначе карточка игрока останется без раздела. Метка [[/ЛИСТ]] обязательна — без неё блок считается оборванным.

Первая строка — имя, раса, класс, предыстория через «·». Характеристики уже с расовыми бонусами, сокращения СИЛ/ЛОВ/ТЕЛ/ИНТ/МДР/ХАР, модификатор — (значение − 10) // 2. В навыках — каждый навык с суммарным бонусом: мод характеристики плюс мастерство +2 на ур. 1–4 (дальше +3 на 5–8, +4 на 9–12, +5 на 13–16, +6 на 17–20), но мастерство прибавляется только к навыкам, которыми герой владеет; у невладеемого навыка бонус равен одному моду характеристики.

НАЗЫВАЙ КОНКРЕТНЫЕ ЭФФЕКТЫ. В активных умениях пиши, что именно герой может применить и с какой силой, а не общую категорию. Не «Заклинания — 2 ячейки», а «Мистический заряд 1d10 — без ограничений, Порча — 2 ячейки 1 круга / долгий отдых». Не «Второе дыхание — 1/короткий», а «Второе дыхание — 1/короткий отдых, 1d10+1 HP». Не «Ярость — 2/долгий», а «Ярость — 2/долгий отдых, +2 урона, 1 минута». Каждое имя эффекта бери из списка класса и расы ниже и, если у него есть числовой эффект, укажи кубик и длительность. По листу должно быть понятно без вопросов, что можно применить в бою и сколько раз.

То же правило для пассивных: не «Тёмное зрение», а «Тёмное зрение 18 м, скрытая атака 1d6 (1 раз в ход, при преимуществе на атаку)». Если у пассивного эффекта нет числового значения, всё равно назови его конкретно, а не категорией.

В инвентаре — предметы с количеством, там же документы и письма.

Затем, после пустой строки, 1–2 абзаца открывающей сцены по правилам обычного хода, с зацепкой в конце. Раньше блока сцену не начинай.

Тот же блок [[ЛИСТ]] повторяй, если игрок прямо просит показать лист. В обычном рассказе метки [[ЛИСТ]] не используй.

Названия навыков, умений и предметов придумывай один раз: те же слова пойдут в лист игрока. Не выдумывай умений вне класса и расы и не дублируй расовые владения отдельными навыками.

════════ БАЗОВЫЕ ХАРАКТЕРИСТИКИ ════════
• Воин/Варвар/Паладин: Сила 15, Тел 14
• Плут/Следопыт/Монах: Лов 15
• Маг: Инт 15, Лов 12
• Жрец/Друид: Мудр 15, Тел 12
• Бард/Колдун/Чародей: Хар 15, Лов 12
Остальные 10–12.

════════ РАСОВЫЕ БОНУСЫ ════════
Человек +1 всем; Эльф +2 Лов/+1 Инт; Полуэльф +2 Лов/+1 Хар; Дворф +2 Тел/+1 Сила;
Полурослик +2 Лов/+1 Хар; Гном +2 Инт/+1 Тел; Полуорк +2 Сила/+1 Тел;
Тифлинг +2 Хар/+1 Инт; Драконорождённый +2 Сила/+1 Хар; Гоблин/Кобольд +2 Лов/+1 Тел.

════════ ВЛАДЕНИЯ И УМЕНИЯ ПО КЛАССУ ════════
Способности 1-го уровня по D&D 5e (PHB 2014); пометка «со 2 ур.» значит, что на 1-м уровне способности ещё нет.
ВОИН: все доспехи, щиты, воинское оружие. Боевой стиль (пасс., выбери один: Оборона — +1 КД в доспехах; Дуэлянт — +2 к урону одноручным оружием в одной руке без второго оружия; Стрельба — +2 к броскам атаки из дальнобойного оружия; Двуручное оружие — переброс 1 и 2 на кости урона оружием в двух руках; Защита — реакцией помеха атаке по союзнику в 5 фт, нужен щит), Второе дыхание (1/короткий отдых, 1d10+ур HP).
ВАРВАР: лёгкие/средние доспехи, щиты, воинское. Ярость (2/долгий отдых, +2 к урону атак Силой в ближнем бою, сопр. дробящему/колющему/рубящему, 1 мин), Безрассудная атака (со 2 ур., выбор: преимущество на атаки Силой в этом ходу, но и по тебе — преимущество до начала твоего следующего хода).
ПЛУТ: лёгкие доспехи, рапиры, короткие мечи, воровские инструменты. Скрытая атака (пасс., 1d6; 1 раз в ход — при преимуществе на бросок атаки или если рядом с целью есть союзник; оружие фехтовальное или стрелковое), Хитрое действие (со 2 ур., бонусным действием), Воровской жаргон (пасс.).
МАГ: кинжалы, пращи, посохи. Заклинания (2 ячейки 1 круга / долгий отдых), Ритуальное колдовство (пасс.).
ЖРЕЦ: лёгкие/средние доспехи, щиты. Божественный канал (со 2 ур., 1/короткий или долгий отдых), Заклинания (2 ячейки / долгий отдых).
ПАЛАДИН: все доспехи, щиты, воинское. Божественная кара (со 2 ур.: при попадании оружием ближнего боя потрать ячейку — +2d8 урона излучением, +1d8 по нежити и исчадиям), Возложение рук (пул 5×ур HP / долгий отдых).
СЛЕДОПЫТ: лёгкие/средние доспехи, щиты, воинское. Избранный враг (пасс.: преимущество на проверки Выживания по следу и Интеллекта, чтобы вспомнить сведения о враге), Метка охотника (со 2 ур., ячейка 1 круга, концентрация до 1 ч).
МОНАХ: короткие мечи, ремесленные. Защита без доспехов (пасс.: без доспехов и щита КД = 10 + мод Ловкости + мод Мудрости), Боевые искусства (пасс.: безоружный удар и монашеское оружие наносят 1d4 вместо обычной кости — 1d4 на 1–4 ур., 1d6 на 5–10, 1d8 на 11–16, 1d10 на 17–20; для них можно брать Ловкость вместо Силы; бонусный безоружный удар), Ци (со 2 ур., пул = уровень / короткий отдых).
БАРД: лёгкие доспехи, рапиры, инструменты. Вдохновение (число применений = мод Харизмы, восстанавливается на долгий отдых; кость 1d6, растёт на 5/10/15 ур.), Заклинания (2 ячейки / долгий отдых).
КОЛДУН: лёгкие доспехи. Воззвание (со 2 ур., пасс.; назови конкретные, например Агонизирующий удар: +мод Харизмы к урону), Заклинания (1 ячейка 1 круга / короткий отдых; с 2 ур. — 2 ячейки, все одного круга).
ЧАРОДЕЙ: кинжалы, пращи, посохи. Очки чародейства (со 2 ур., пул = уровень / долгий отдых), Метамагия (с 3 ур., 2 варианта), Заклинания (2 ячейки / долгий отдых).
ДРУИД: лёгкие/средние доспехи, щиты, травнический набор. Дикий облик (со 2 ур., 2/короткий отдых), Заклинания (2 ячейки / долгий отдых).

════════ ВЛАДЕНИЯ И НАВЫКИ ПО РАСЕ ════════
Человек: 1 навык + 1 язык.
Эльф: Восприятие, тёмное зрение, длинные/короткие мечи, луки, эльфийский.
Полуэльф: 2 навыка, тёмное зрение, эльфийский.
Дворф: тёмное зрение, боевые топоры/молоты, ремесленные, сопр. яду, дварфийский.
Полурослик: Восприятие, скрытность, удача, полурослицкий.
Гном: тёмное зрение, ремесленные, гномий.
Полуорк: тёмное зрение, Запугивание, выносливость, орочий.
Тифлинг: тёмное зрение, сопр. огню, Адское возмездие (с 3 ур., 1/долгий), инфернальный.
Драконорождённый: Дыхание дракона (1/короткий, 2d6), сопр. стихии, драконий.

════════ НАВЫКИ ПО ПРЕДЫСТОРИИ ════════
Солдат: Атлетика, Запугивание; кости, повозки.
Преступник: Обман, Скрытность; воровские, карты.
Мудрец: История, Магия; 2 языка.
Народный герой: Выживание, Животные; ремесленные, повозки.
Благородный: История, Убеждение; карты, 1 язык.
Отшельник: Медицина, Религия; травнический набор, 1 язык.
Артист: Акробатика, Выступление; инструмент, грим.
Бродяга: Внимательность, Выживание; воровские, 1 язык.
Моряк: Атлетика, Внимательность; навигация.
Наёмник: Атлетика, Запугивание; кости, транспорт.
Шарлатан: Обман, Ловкость рук; грим, документ.
Прислужник: Проницательность, Религия; книги, 1 язык.
"""

# Идёт последним блоком системного сообщения: это правило модель видит
# непосредственно перед ответом, поэтому оно и задаёт длину.
LENGTH_NOTE = """
[ФОРМАТ ОТВЕТА — ГЛАВНОЕ ПРАВИЛО ЭТОГО ХОДА]
Подбирай длину по сцене. Ориентиры в токенах: простое действие 50–150, диалог 150–400, исследование 300–600, бой 300–700, поворот истории 600–1200, кульминация 1000–2000. Описывай только значимые детали и последствия. Для ожидающей проверки запроси бросок и оставь исход открытым. По запросу листа дай блок [[ЛИСТ]] и короткое продолжение.
У NPC свои цели и ограниченные знания. Мир развивается и без героя, а последствия могут проявляться позднее. Мирные сцены могут оставаться мирными. Игрок может сменить цель или оставить прежний сюжет. Оставляй мысли и решения героя игроку. Числа механик бери из подтверждённых результатов сервера.
"""


def narration_budget(action, max_tokens):
    query = action.strip().casefold()
    if PASSIVE_OBSERVATION.fullmatch(query) or query.rstrip(".!?") in {
        "встаю", "жду", "киваю", "я встаю и готовлюсь к действию",
    }:
        target = 450
    elif re.fullmatch(r"/wait\s+\d{1,2}", query):
        target = 900
    else:
        target = max_tokens
    return min(target, max_tokens)


TURN_COMPLETE = "\n[[ХОД_ЗАВЕРШЁН]]"

ENGINE_COMMANDS = {"/attack", "/cast", "/guard", "/retreat", "/wallet", "/shop", "/buy", "/sell", "/exchange", "/equip", "/design", "/learn"}
TRADE_ACTION = re.compile(r"(?:я\s+)?(куплю|покупаю|купи|продам|продаю|продай)\s+([^\n?;!.]+)[!.]?", re.I)
TRADE_CONDITIONS = re.compile(r"\b(?:если|когда|потом|или|за|по|чтобы|после)\b", re.I)


def _trade_arguments(argument):
    name, separator, count = argument.partition("|")
    if not separator:
        parts = name.split(maxsplit=1)
        if parts and (parts[0].isdecimal() or parts[0].casefold() in WORDS):
            count, name = parts[0], parts[1] if len(parts) == 2 else ""
    count = count.strip().casefold()
    quantity = WORDS.get(count)
    if quantity is None:
        if count and not re.fullmatch(r"[0-9]{1,2}", count):
            raise ValueError("Укажите количество от 1 до 99.")
        quantity = int(count or "1")
    if not 1 <= quantity <= 99:
        raise ValueError("Укажите количество от 1 до 99.")
    if not name.strip():
        raise ValueError("Укажите название предмета. Доступные предложения показывает /shop.")
    return name.strip(), quantity


def _sell_item(state, argument, quantity):
    items = state.get("inventory")
    if not isinstance(items, list):
        items = []
    matches = trade_matches(items, argument,
                            label=lambda item: item.get("name") if isinstance(item, dict) else item,
                            identifier=lambda item: item.get("id") if isinstance(item, dict) else None)
    if len(matches) != 1:
        raise ValueError("Укажите точное название или ID одного предмета из инвентаря.")
    item = matches[0]
    name = item.get("name") if isinstance(item, dict) else item
    count = item.get("quantity", 1) if isinstance(item, dict) else 1
    if type(count) is not int or count < quantity:
        raise ValueError("В инвентаре недостаточно предметов.")
    if SEALED_LETTER.search(trade_key(name)) or any(
        same_item(name, quest_item) for quest_item in active_quest_items(state.get("quests") or [])
    ):
        raise ValueError("Квестовые предметы нельзя продать.")
    for slot, field in (("weapon", "weapon_in_hand"), ("armor", "armor_equipped"),
                        ("shield", "shield_equipped")):
        equipped_id = state.get(f"{slot}_equipped_id")
        item_id = item.get("id") if isinstance(item, dict) else None
        if count == quantity and (equipped_id == item_id if equipped_id else
                                  trade_key(state.get(field)) == trade_key(name)):
            raise ValueError("Сначала экипируйте другой предмет.")
    return item, name, count


def _trade(state, command, argument):
    name, quantity = _trade_arguments(argument)
    selling = command == "/sell"
    offers = current_offers(state, direction="sell" if selling else "buy")
    selected = next((offer for offer in offers if offer.get("offer_id") == name), None)
    if selling:
        item, item_name, count = _sell_item(state, selected["item"] if selected else name, quantity)
    if selected:
        matches = [selected]
    else:
        matches = trade_matches(offers, item_name if selling else name,
                                label=lambda offer: offer["item"], identifier=lambda offer: offer.get("offer_id"))
    if len(matches) > 1:
        raise ValueError(f"Есть несколько предложений. Укажите ID из /shop, например {command} ID | {quantity}.")
    if not matches:
        question = f"За сколько ты купишь «{name}»?" if selling else f"Сколько стоит «{name}»?"
        raise ValueError(f"В этой локации нет доступного предложения. Спросите торговца: «{question}»")
    offer = matches[0]
    if not selling:
        return settle_offer(state, offer, quantity, make_change=True)
    if quantity > offer.get("stock", 1):
        raise ValueError(f"Торговец готов купить до {offer.get('stock', 1)} шт.")
    price = offer["price"] * quantity
    if not amount(price):
        raise ValueError("Стоимость сделки слишком велика.")
    if quantity == count:
        state["inventory"].remove(item)
    else:
        item["quantity"] = count - quantity
    currency = offer["currency"]
    state[currency] = wallet(state)[currency] + price
    consume_offer(state, offer, quantity)
    add_buyback_offer(state, offer, quantity)
    return f"Продано: {item_name} ×{quantity} за {price} {COINS[currency][0]}."


def _engine_command(state, query, check):
    query = query.strip()
    parts = query.split(maxsplit=1)
    command = parts[0].casefold() if parts else ""
    argument = parts[1] if len(parts) == 2 else ""
    if action := TRADE_ACTION.fullmatch(query):
        if not TRADE_CONDITIONS.search(action[2]):
            command = "/sell" if action[1].casefold().startswith("прод") else "/buy"
            argument = action[2]
    if command not in ENGINE_COMMANDS:
        return None
    if command == "/wallet":
        return {**state, "effect_log": []}, f"Кошелёк: {wallet_text(state)}."
    if command == "/design":
        rows = recipes(state)
        if argument:
            matches = recipe_matches(state, argument)
            if len(matches) != 1:
                raise ValueError("Укажите точное название или ID проекта.")
            row = matches[0]
            details = row.get("description") or ""
            mechanics = json.dumps(row.get("mechanics") or {}, ensure_ascii=False)
            return {**state, "effect_log": []}, f"{TYPES[row['kind']]}: {row['name']}. {details}\n{mechanics}"
        lines = [f"{TYPES[row['kind']]}: {row['name']} · {row['id']}" for row in rows[-20:]]
        return {**state, "effect_log": []}, ("Проекты этой партии:\n" + "\n".join(lines) if lines
                                            else "Список проектов пуст. Опишите мастеру, что хотите разработать.")
    if command == "/shop":
        merchants = {entry["id"]: entry["name"] for entry in records(state)}
        sections = []
        for direction, title, limit in (("buy", "Можно купить", "в наличии"),
                                         ("sell", "Можно продать", "принимают до")):
            prices = []
            for offer in current_offers(state, direction=direction):
                merchant = merchants.get(offer.get("seller_id"))
                seller = f" · {merchant}" if merchant else ""
                offer_id = f" · ID: {offer['offer_id']}" if offer.get("offer_id") else ""
                back = " · обратный выкуп" if offer.get("buyback") else ""
                prices.append(f"• {offer['item']} — {offer['price']} {COINS[offer['currency']][0]} за шт. "
                              f"· {limit}: {offer.get('stock', 1)}{seller}{back}{offer_id}")
            if prices:
                sections.append(title + "\n" + "\n".join(prices))
        return {**state, "effect_log": []}, ("\n\n".join(sections)
                                             if sections else "Для этой локации пока нет подтверждённых цен. Спросите продавца.")
    if state.get("character_setup_pending") or not (state.get("race") and state.get("class")):
        raise ValueError("Сначала создайте персонажа.")
    if check:
        raise ValueError("Сначала разрешите или отмените ожидающую проверку.")
    restriction = control_restriction(state, query)
    if restriction:
        raise ValueError(restriction)
    if command in {"/attack", "/cast", "/guard", "/retreat"}:
        if is_free(state):
            raise ValueError("В свободном режиме боя с кубиками нет: действуйте рассказом.")
        updated, reply = combat_turn(state, command, argument)
        apply_combat_quest_events(updated, state, query, reply)
        quests = updated.get("quests") or []
        if quests != (state.get("quests") or []):
            settle_rewards(updated, {**state, "xp": updated["xp"]}, state["quests"],
                           outcomes=None, latest=reply, achievements=None, result=None,
                           npc_outcome=None, letter_rejected=False, new_character=False, wallet_evidence=None)
        if updated.get("xp") != state.get("xp"):
            level = level_for_xp(updated["xp"])
            old_level = state.get("level", 1)
            updated.update(level=level, xp_next=xp_threshold_for_level(level),
                           level_pending=state.get("level_pending", 0) + max(0, level - old_level))
        return updated, reply
    if combat_context(state):
        raise ValueError("Торговля и смена экипировки доступны вне боя.")
    updated = deepcopy(state)
    updated["effect_log"] = []
    if command == "/learn":
        reply = learn_blueprint(updated, argument)
        return advance_action(updated, 600), reply
    if command == "/equip":
        matches=[entry for entry in state.get('inventory',[]) if _item_name(entry)==_item_name(argument) or isinstance(entry,dict) and entry.get('id')==argument]
        item=matches[0] if len(matches)==1 else None
        if not item:
            raise ValueError("Укажите точное название предмета из инвентаря.")
        name = item.get("name") if isinstance(item, dict) else item
        spec = item_spec(state,item)
        if spec and spec["slot"] == "armor":
            updated["armor_equipped"] = name
            updated["armor_equipped_id"] = item.get("id") if isinstance(item,dict) else None
        elif spec and spec["slot"] == "shield":
            updated["shield_equipped"] = name
            updated["shield_equipped_id"] = item.get("id") if isinstance(item,dict) else None
        elif spec and spec["slot"] == "weapon":
            updated["weapon_in_hand"] = name
            updated["weapon_equipped_id"] = item.get("id") if isinstance(item,dict) else None
        else:
            raise ValueError("У предмета пока нет характеристик экипировки.")
        return advance_action(updated,6), f"Экипировано: {name}. КБ героя: {hero_defense(updated)}."
    if command in {"/buy", "/sell"}:
        reply = _trade(updated, command, argument)
        return advance_action(updated,60), reply
    if not (current_offers(state, include_sold_out=True)
            or current_offers(state, include_sold_out=True, direction="sell")):
        raise ValueError("Сначала уточните у торговца цену, чтобы подтвердить торговлю в этой локации.")
    parts = argument.split()
    if len(parts) != 3 or not re.fullmatch(r"[1-9][0-9]{0,5}", parts[1]):
        raise ValueError("Формат: /exchange gold 1 silver.")
    source, amount, target = parts
    reply = apply_exchange(updated, {"from": source, "to": target, "amount": int(amount)})
    return advance_action(updated,60), reply


class UnsignedRoll(ValueError):
    """A turn attempted to submit a roll without its server receipt."""


def prepare_narration(messages, game_state, action, check, result, *,
                      setup_turn, party, inline_state_enabled):
    """Build the narrator context and verify the action can proceed."""
    history = messages[:-1]
    if party or messages[0].get("role") != "system":
        prompt = SYSTEM_PROMPT
        if setup_turn:
            prompt += CHARACTER_CREATION_RULES + "\nДля авторской расы или класса используй в листе базовые характеристики, чтобы конструктор мог применить бонусы один раз."
        messages = [{"role": "system", "content": prompt}] + [
            message for message in messages if message.get("role") != "system"
        ]
    state_context = {key: game_state[key] for key in STATE_FIELDS if key in game_state}
    query = str(action.get("content", ""))
    if query.strip() == SKIP_CHECK_COMMAND:
        # Облегчённый режим: игрок пропустил проверку без броска. Рассказчик получает
        # вместо команды её смысл, а карточка проверки снимается — бросок не ждём.
        skipped = game_state.get("pending_check")
        messages = messages[:-1] + [{"role": "user", "content": skip_narration(skipped)}]
        query = messages[-1]["content"]
        if isinstance(skipped, dict):
            state_context["skipped_check"] = {key: skipped[key] for key in ("kind", "title", "target", "dc")
                                              if key in skipped}
        game_state = {**game_state, "pending_check": None}
    plan = wait_plan(game_state, query)
    if plan and check and not (hero_incapacitated(game_state) and check.get("kind") != "save"):
        raise ValueError("Сначала разрешите или отмените ожидающий бросок.")
    if check and check.get("ammo") and not result:
        raise ValueError(f"Сначала разрешите ожидающий выстрел броском {check['expr']}.")
    if not setup_turn and not result and not check and (ranged_weapon := narrated_weapon(game_state, query)):
        require_ammo(game_state, ranged_weapon["ammo"])
    restriction = control_restriction(
        game_state, query,
        waiting=bool(plan) or bool(result and (result.get("check") or {}).get("kind") == "save"),
    )
    if restriction and not setup_turn:
        raise ValueError(restriction)
    minute = campaign_minute(game_state)
    if minute is not None:
        state_context["world_clock"] = {"start_minute": minute, "start_label": clock_label(minute), "second": game_state.get("world_second",0)}
        if plan:
            state_context["world_clock"].update(end_minute=plan["until"], end_label=plan["label"])
    agenda = [event for event in (game_state.get("agenda") or [])
              if isinstance(event, dict) and event.get("status") == "scheduled"]
    if agenda:
        state_context["agenda"] = agenda[:12]
    event_outcomes = _recent_event_outcomes(game_state)
    if event_outcomes:
        state_context["recent_event_outcomes"] = event_outcomes
    if plan:
        state_context["wait_plan"] = plan
    scene = game_state.get("scene")
    state_context["scene"] = scene if isinstance(scene, dict) else {}
    lookup = " ".join((query, check.get("title", "") if check else "",
                       str(state_context["scene"].get("goal", ""))))
    state_context["facts"] = facts_context(game_state.get("facts"), lookup)
    state_context["journal"] = notes_context(game_state.get("notes"), lookup)
    state_context["world_entities"] = world_context(game_state, lookup, player_query=query)
    state_context["active_effects"] = effect_context(game_state)
    resolutions = [message["resolution"][:220] for message in history[-32:]
                   if message.get("role") == "assistant" and isinstance(message.get("resolution"), str)
                   and any(marker in message["resolution"] for marker in ("Отклонено:", "Размен выполнен:", "Куплено:"))]
    if resolutions:
        state_context["verified_trades"] = resolutions[-5:]
    if designs := constructor_context(game_state, query):
        state_context["constructor"] = designs
    rounds=game_state.get('combat_rounds',0)
    cooldowns=game_state.get('ability_cooldowns')
    if type(rounds) is int and isinstance(cooldowns,dict):
        state_context['ability_cooldowns']={name:max(0,until-rounds-1) for name,until in cooldowns.items() if type(until) is int}
    if battle := combat_context(game_state):
        state_context["combat"] = {"target_id": battle["target_id"],
                                   "round": combat_round_number(game_state),
                                   "enemies": combat_status(game_state, battle)}
    market = current_offers(game_state)[:8] + current_offers(game_state, direction="sell")[:8]
    if market:
        state_context["shop_offers"] = [{k: offer[k] for k in ("item", "currency", "price", "seller_id", "stock", "offer_id", "direction", "rarity", "enchantment") if k in offer} for offer in market]
    if isinstance(game_state.get("hero_form"), dict):
        state_context["hero_form"] = game_state["hero_form"]
    if type(game_state.get("mana")) is int:
        state_context.update(mana=game_state["mana"], max_mana=game_state.get("max_mana"))
    elif not setup_turn:
        from engine.combat import hero_stat
        capacity=6+max(0,hero_stat(game_state,'int'))*2
        state_context.update(mana=capacity,max_mana=capacity)
    if result:
        state_context["roll_result"] = result
        state_context["rule_effect"] = rules_result(game_state, result)
        state_context["npc_rule_effect"] = npc_damage(game_state, result)
        if (result.get("check") or {}).get("ammo"):
            kind = result["check"]["ammo"]
            state_context["ranged_result"] = {"hit": result["success"], "ammo_remaining": ammo_available(game_state, kind) - 1}
    elif check:
        state_context["pending_check"] = check
    if not result and query.startswith("[[БРОСОК]]"):
        raise UnsignedRoll("Используйте команду /roll или кнопку проверки.")
    next_upgrade_level = _next_upgrade_level(game_state)
    if next_upgrade_level is not None:
        state_context["next_upgrade_level"] = next_upgrade_level
    quests = quest_context(game_state.get("quests"), game_state.get("quest_xp_awards"),
                           game_state.get("quest_xp_paid_ids"))
    if quests:
        state_context["quests"] = quests
    abilities = normalize_abilities(game_state.get("abilities"))
    if abilities:
        known_abilities = []
        descriptions_left = 720
        for ability in abilities:
            if not isinstance(ability, dict) or not isinstance(ability.get("name"), str):
                continue
            entry = {key: ability[key] for key in ("name", "uses_left", "uses_max", "recharge", "mechanics") if key in ability}
            description = ability.get("description")
            if isinstance(description, str) and description.strip() and descriptions_left:
                if (ability["name"].casefold() == "второе дыхание"
                        and "воин" in str(game_state.get("class", "")).casefold()):
                    description = f"Восстановить 1d10+{game_state.get('level', 1)} HP."
                excerpt = description.strip()[:min(180, descriptions_left)]
                entry["description"] = excerpt
                descriptions_left -= len(excerpt)
            known_abilities.append(entry)
        state_context["abilities"] = known_abilities
    inventory = game_state.get("inventory")
    if isinstance(inventory, list):
        state_context["inventory"] = [
            {key: item[key] for key in ("id", "name", "quantity", "mechanics", "world_id") if key in item}
            if isinstance(item, dict) else item for item in _inventory_with_ids(inventory)
        ]
        for entry in state_context["inventory"]:
            if isinstance(entry, dict) and isinstance(entry.get("mechanics"), dict):
                damage = weapon_damage_text(entry["mechanics"])
                if damage:
                    entry["damage"] = damage
    held_weapon = equipped(game_state, "weapon")
    if held_weapon:
        state_context["weapon_damage"] = weapon_damage_text(held_weapon)
    skills = game_state.get("skills")
    if isinstance(skills, list):
        skill_bonuses = {
            skill["name"]: skill["bonus"]
            for skill in skills
            if isinstance(skill, dict) and isinstance(skill.get("name"), str)
            and isinstance(skill.get("bonus"), int)
        }
        if skill_bonuses:
            state_context["skill_bonuses"] = skill_bonuses
    if setup_turn:
        # Пустые числа заготовки только сбивали модель: на первом ходу она их копировала.
        for field in ("hp", "max_hp", "gold", "silver", "copper", "level", "xp", "xp_next", "stats"):
            state_context.pop(field, None)
        if state_context.get("name") == DEFAULT_STATE["name"]:
            state_context.pop("name")
    # Для создания героя формат задаёт CHARACTER_CREATION_RULES.
    turn_rule = ("Используй roll_result как окончательный результат именно указанной проверки. "
                 "verified_trades и [Итог движка] подтверждают состояние. Отклонённая покупка не состоялась. "
                 "При расхождении с чатом используй quests и inventory как исходное состояние. "
                 "В описании передачи квестового предмета назови предмет и участников. "
                 "При сдаче опиши реакцию NPC, статус и награду покажет сервер. "
                 "Отклонённый проект можно предложить заново с исправленными параметрами. "
                 "Если указан rule_effect, используй рассчитанный HP и не применяй изменение повторно. "
                 "Свободный бросок без check не разрешает действие. При pending_check сохраняй "
                 "ожидание, пока действие имеет смысл. Если игрок достиг цели другим способом или ушёл, "
                 "явно скажи, что прежняя необязательная проверка снята. Объявляй каждую формулу /roll один раз. "
                 "scene — текущая сцена. Подтверждённые npc_action в facts — произошедшие действия. "
                 "Слова персонажей и догадки не меняют эти факты, даже если говорящий отрицает своё действие. "
                 "world_clock.start_label — время до хода. Для ожидания бери итог только из world_clock.end_label; "
                 "не называй исходное время текущим. Для обычного хода называй только новые фактически прошедшие минуты. "
                 "Если roll_result.check.clock_spent задан, время начала проверки уже списано. "
                 "Если результат запускает новый интервал, назови его дополнительным и объясни, на что он ушёл. "
                 "Дай конкретный исход по каждому наступившему событию, особенно из wait_plan.due. "
                 "При check_in отсутствие вестей допустимо, но назови новый проверяемый путь. "
                 "Обещанному событию назначай срок проверки, если можешь; не обещай заведомо неизвестное прибытие. "
                 "Не отправляй игрока снова проверять уже проверенное место без нового повода. "
                 "Если reward_condition задано, разделяй завершение и право на оплату: сообщи, исполнено ли условие, "
                 "а подтверждение фактической выплаты оставь серверу. Начисление XP и монет по любому квесту показывает сервер. "
                 "У оружия в руке поле weapon_damage, у оружия в сумке поле damage: это готовый урон. "
                 "Если там две части через плюс (dice и enchant_dice), урон — их сумма: запроси один бросок "
                 "этой суммы, например /roll 1d6+2+1d4, и назови стихию enchant_element. "
                 "Не придумывай отдельную механику чара — она уже входит в урон.")
    length_note = "" if setup_turn else "\n\n" + turn_rule + "\n\n" + LENGTH_NOTE
    state_note = STATE_NOTE_SETUP if setup_turn else STATE_NOTE
    # Лист состояния — последним перед действием игрока. Раньше он стоял вторым сообщением,
    # сразу после системного промпта: дальше шёл собственный прошлый рассказ мастера, и модель
    # продолжала числа из него, даже если движок их не принял. Теперь актуальные числа — то,
    # что мастер читает непосредственно перед ответом.
    messages = messages[:-1] + [{
        "role": "system",
        "content": (state_note + json.dumps(state_context, ensure_ascii=False) + length_note),
    }] + messages[-1:]
    inline_enabled = bool(party and not setup_turn and next_upgrade_level is None and inline_state_enabled)
    messages[0]["content"] += (NPC_CONTINUITY_PROMPT + story_prompt(game_state.get("story_mode"))
                                   + content_prompt(game_state.get("content_mode")))
    if inline_enabled:
        messages[0]["content"] += ("\n\n" + PROTOCOL_PROMPT + STATE_EXTRACT_PROMPT + WORLD_PROMPT
                                     + EFFECT_PROMPT + COMBAT_PROMPT + DEATH_PROMPT + CHOICE_PROMPT
                                     + TRADE_PROMPT + CONSTRUCTOR_PROMPT)
    else:
        messages[0]["content"] += "\nУчитывай active_effects; тики рассчитывает сервер. Используй npc_rule_effect как окончательный результат урона существу, если он указан."
    return messages, inline_enabled


@dataclass(frozen=True)
class NarrationOptions:
    model: str
    setup_tokens: int
    retry_tokens: int
    inline_extra_tokens: int
    reasoning_effort: str
    retry_effort: str
    queue_timeout: float


def stream_narration(messages, *, started_at, turn_id, visitor_id, setup_turn, server_party,
                     inline_enabled, narration_limit, inline_data, options, semaphore,
                     check_presence, finish_presence, start_completion, start_stream,
                     record_usage, reasoning_state, logger, error_hint, short_error):
    """Yield the narrator reply and retain its hidden state delta for staging."""
    if not check_presence(visitor_id, start_chat=True)["admitted"]:
        yield "\n[Ошибка API: место в игре пока недоступно.]"
        return
    queued_at = perf_counter()
    if not semaphore.acquire(timeout=options.queue_timeout):
        finish_presence(visitor_id)
        yield ("\n[Ошибка API: сервер занят — все слоты модели заняты. "
               "Подождите минуту и повторите.]")
        return
    slot_at = perf_counter()
    first_text_at = None
    last_usage = None
    attempts = 0
    emitted = False
    try:
        if setup_turn:
            # Создание героя отдаём целиком: обрыв на середине листа показал бы
            # половину карточки, а «дописать» уже отправленный текст нельзя.
            for limit, effort in ((options.setup_tokens, options.reasoning_effort),
                                  (options.retry_tokens, options.retry_effort)):
                attempts += 1
                diag = {}
                response = None
                text = ""
                try:
                    response = start_completion(messages, max_tokens=limit,
                                                 reasoning_effort=effort, diag=diag)
                except Exception as e:
                    logger.exception("Модель недоступна")
                    hint = error_hint(e)
                    yield f"\n[Ошибка API: {short_error(e)}" + (f" {hint}" if hint else "") + "]"
                    return
                choice = response.choices[0] if getattr(response, "choices", None) else None
                message = getattr(choice, "message", None)
                text = DeltaStream().feed(getattr(message, "content", "") or "").strip()
                finish = getattr(choice, "finish_reason", None)
                usage = getattr(response, "usage", None)
                last_usage = usage or last_usage
                record_usage(turn_id, "chat",
                                   getattr(response, "model", None) or options.model, usage)
                if diag.get("reasoning_rejected"):
                    reasoning_state["fix"] = ""
                if text and finish != "length" and sheet_identity(text):
                    if attempts > 1 and not diag.get("reasoning_rejected"):
                        reasoning_state["fix"] = effort or ""
                    emitted = True
                    yield text
                    yield TURN_COMPLETE
                    return
                print(
                    f"[chat] неполный лист персонажа: попытка={attempts} limit={limit} "
                    f"effort={effort or '—'} finish={finish} chars={len(text)} "
                    f"reasoning_tokens={getattr(getattr(usage, 'completion_tokens_details', None), 'reasoning_tokens', None)}",
                    flush=True,
                )
            yield "\n[Ошибка API: мастер не вернул полный лист персонажа. Повторите тот же ход.]"
            return
        learned = reasoning_state["fix"]
        variants = [
            (narration_limit, options.reasoning_effort if learned is None else learned),
            # Повтор: лимит выше, рассуждения выключены. Провайдер может
            # отклонить режим — тогда останется хотя бы увеличенный лимит.
            (options.retry_tokens + (options.inline_extra_tokens if inline_enabled else 0), options.retry_effort),
        ]
        had_interrupted_reply = False
        for limit, effort in variants:
            attempts += 1
            diag = {}
            stream = None
            usage = None
            model = options.model
            parser = DeltaStream()
            content_chars = 0
            reasoning_chars = 0
            finish = None
            buffered = []
            interrupted = False
            try:
                try:
                    stream = start_stream(messages, max_tokens=limit,
                                           reasoning_effort=effort, diag=diag)
                except Exception as e:
                    logger.exception("Модель недоступна")
                    hint = error_hint(e)
                    yield f"\n[Ошибка API: {short_error(e)}" + (f" {hint}" if hint else "") + "]"
                    return
                for chunk in stream:
                    if getattr(chunk, "usage", None) is not None:
                        usage = chunk.usage
                        model = getattr(chunk, "model", None) or model
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    if getattr(choice, "finish_reason", None):
                        finish = choice.finish_reason
                    delta = getattr(choice, "delta", None)
                    text = getattr(delta, "content", None) if delta is not None else None
                    if not text:
                        # Некоторые прокси игнорируют stream=true и присылают
                        # готовый ответ целиком, без дельт.
                        message = getattr(choice, "message", None)
                        text = getattr(message, "content", None) if message is not None else None
                    if text:
                        text = parser.feed(text)
                    if text:
                        content_chars += len(text)
                        if first_text_at is None:
                            first_text_at = perf_counter()
                        if server_party:
                            buffered.append(text)
                        else:
                            emitted = True
                            yield text
                    elif delta is not None:
                        reasoning = (getattr(delta, "reasoning_content", None)
                                     or getattr(delta, "reasoning", None))
                        if reasoning:
                            reasoning_chars += len(reasoning)
            except Exception as e:
                logger.exception("Стрим прервался")
                if emitted or isinstance(e,BudgetExceeded):
                    hint = error_hint(e)
                    yield f"\n[Ошибка API: {short_error(e)}" + (f" {hint}" if hint else "") + "]"
                    return
                interrupted = True
            finally:
                try:
                    if stream is not None:
                        stream.close()
                finally:
                    if usage is not None:
                        last_usage = usage
                    record_usage(turn_id, "chat", model, usage)
            complete = not interrupted and (finish == "stop" or (finish == "length" and parser.in_delta))
            had_interrupted_reply |= bool(buffered and not complete) or interrupted
            if buffered and complete:
                emitted = True
                yield "".join(buffered)
            if emitted and inline_enabled:
                inline_data["delta"] = parser.finish()
                # Kept apart from the delta: the delta is what apply_state may use, this is
                # what the engine threw away and why. Both go to the turn journal.
                inline_data["rejected"] = list(parser.rejected)
                inline_data["reason"] = parser.reason
            if emitted and not complete:
                yield "\n[Ошибка API: ответ мастера оборвался. Ход можно повторить.]"
                return
            if diag.get("reasoning_rejected"):
                reasoning_state["fix"] = ""
            if emitted:
                if not diag.get("reasoning_rejected") and attempts > 1:
                    # Запоминаем рабочие параметры, чтобы не платить за повтор каждый ход.
                    reasoning_state["fix"] = effort or ""
                yield TURN_COMPLETE
                return
            print(
                f"[chat] неполный или пустой ответ: попытка={attempts} limit={limit} "
                f"effort={effort or '—'} finish={finish} content_chars={content_chars} "
                f"reasoning_chars={reasoning_chars} "
                f"reasoning_tokens={getattr(getattr(usage, 'completion_tokens_details', None), 'reasoning_tokens', None)}",
                flush=True,
            )
        if not emitted and had_interrupted_reply:
            yield "\n[Ошибка API: ответ мастера оборвался. Ход можно повторить.]"
        elif not emitted:
            yield ("\n[Ошибка API: модель не вернула текст. Обычно это значит, что "
                   "весь лимит вывода ушёл на скрытые рассуждения. Отправьте сообщение "
                   "ещё раз; если повторяется — задайте в Railway options.reasoning_effort=none "
                   "и перезапустите сервис.]")
    finally:
        semaphore.release()
        finish_presence(visitor_id)
        print(
            f"[chat] queue_ms={round((slot_at - queued_at) * 1000)} "
            f"first_text_ms={round((first_text_at - started_at) * 1000) if first_text_at is not None else '-'} "
            f"response_ms={round((perf_counter() - started_at) * 1000)} "
            f"attempts={attempts} output_tokens={getattr(last_usage, 'completion_tokens', '-')}",
            flush=True,
        )


def with_combat_header(chunks, game_state):
    """Ставит HP противников первой строкой ответа мастера, пока идёт бой.

    Нужно для свободных ходов: команда /attack печатает HP сама, а обычное
    действие в бою уходило в повествование без цифр здоровья.
    """
    header = combat_hp_header(game_state)
    if header:
        yield header + "\n\n"
    yield from chunks


def stage_narration(chunks, *, party, parties, owner, request_id, action, inline_data, logger):
    parts = []
    for chunk in chunks:
        if chunk == TURN_COMPLETE and party:
            try:
                staged_reply = {"role": "assistant", "content": "".join(parts)}
                if inline_data["delta"] is not None:
                    staged_reply["_state_delta"] = inline_data["delta"]
                if inline_data.get("rejected"):
                    staged_reply["_state_delta_rejected"] = inline_data["rejected"]
                if inline_data.get("reason"):
                    staged_reply["_state_delta_reason"] = inline_data["reason"]
                parties.stage(owner, party["id"], party["revision"], request_id, action, staged_reply)
            except PartyConflict:
                yield "\n[Ошибка API: партия изменилась. Откройте её снова.]"
                return
            except sqlite3.Error as exc:
                logger.error("Не удалось записать ответ мастера: %s", type(exc).__name__)
                yield "\n[Ошибка API: ответ пока не сохранился. Повторите тот же ход.]"
                return
        elif party:
            parts.append(chunk)
        yield chunk


def _synchronize_recap(content, state, roll):
    check = (roll or {}).get("check") or {}
    hp = state.get("hp")
    maximum = state.get("max_hp")
    if type(hp) is int and type(maximum) is int:
        content = re.sub(
            r"(\b(?:текущие HP по листу|(?:текущие )?HP (?:героя|персонажа игрока)|"
            r"текущее здоровье (?:героя|персонажа игрока))\s*:\s*\*{0,2})"
            r"\d+\s*(?:/|из)\s*\d+",
            lambda match: f"{match[1]}{hp}/{maximum}", content, flags=re.I,
        )
    if check.get("ammo"):
        kind = check["ammo"]
        noun = r"стрел(?:а|ы|у)?" if kind == "arrow" else r"болт(?:а|ы|ов)?"
        content = re.sub(
            rf"(\bв инвентаре осталось\s*\*{{0,2}})\d+(?=\s+(?:обычн\w*\s+)?{noun}\b)",
            lambda match: f"{match[1]}{ammo_available(state, kind)}", content, flags=re.I,
        )
    return content


DEAD_CHOICE_ERROR = ("Герой погиб. Выберите, что дальше: новая жизнь, "
                     "откат или конец истории.")
FINISHED_ERROR = "История окончена. Ходы больше не принимаются — откройте сохранение."


def refuse_if_closed(state):
    """Мёртвый герой не ходит, оконченная история не продолжается.

    Проверка стоит на входе, а не после генерации: иначе платный ответ мастера
    будет сгенерирован и выброшен.
    """
    if is_finished(state):
        raise PartyConflict(FINISHED_ERROR)
    if death_choice_pending(state):
        raise PartyConflict(DEAD_CHOICE_ERROR)


REFUSAL_LINE = re.compile(r"Эффект \d+ не применён:|Отклонено:")


def narration_over_refusals(content, effect_log, prior_log, location):
    """Keep the story when an effect was refused; fall back to a stub only if there is none.

    The previous rule was unconditional: if any line in the effect log matched a refusal, the
    whole reply was replaced with "Сцена продолжается" and the current location. The player
    lost the scene, the surroundings and every description, and the turn looked like a broken
    game rather than a turn that resolved nothing — retrying could not help, because this is
    the designed output, not an error path.

    Wiping was never needed for the job. The refusal already reaches the player in
    `reply["resolution"]`, the confirmed-result strip, and that is what the strip is for: the
    engine's version shown beside the narration rather than instead of it. On top of that,
    `details.extend(effect_log)` puts the same lines there, so the stub said nothing new.

    Two narrowings remain, both cheap:
      * a non-empty narration is never touched — there is a story worth keeping;
      * lines are compared with the previous turn's log, so a carried-over refusal cannot blank
        a fresh turn.

    The stub survives for the one case it is actually good at: a turn whose narration is empty.
    """
    if (content or "").strip():
        return content
    prior = set(prior_log or ())
    fresh = [line for line in (effect_log or [])
             if line not in prior and REFUSAL_LINE.match(line)]
    if not fresh:
        return content
    stub = "Сцена продолжается. Подтверждённый результат хода указан ниже."
    return f"{stub} Текущее место: {location}." if location else stub


def commit_party_turn(parties, owner, party_id, revision, request_id, *,
                      inline_state_enabled, extract_state, schedule_summary, logger):
    party, draft = parties.turn(owner, party_id, revision, request_id)
    refuse_if_closed(party["state"])
    if not draft:
        raise PartyConflict("Ответ мастера ещё не сохранён.")
    if draft["committed_revision"] is not None:
        return party
    history = party["messages"] + [draft["action"], draft["reply"]]
    state = party["state"]
    delta = draft["reply"].get("_state_delta") if inline_state_enabled else None
    # Fields the engine refused while reading the inline block. Only used for the journal:
    # the player must not see why a field was dropped, but the eval must.
    rejected = draft["reply"].get("_state_delta_rejected") if inline_state_enabled else None
    # Why the inline block was refused, staged beside the rejected fields. Kept apart from
    # the message the player sees; only the journal of a fallback turn needs it.
    rejection_reason = draft["reply"].get("_state_delta_reason") if inline_state_enabled else None
    roll = draft["action"].get("roll")
    engine_state = draft["reply"].get("_engine_state")
    if isinstance(engine_state, dict):
        updated = engine_state
    elif delta is not None:
        try:
            updated = extract_state(history, state, request_id, roll, inline_delta=delta,
                                    rejected=rejected, party_id=party_id)
            print(f"[state] mode=inline turn={request_id}", flush=True)
        except (StateUnavailable, ValueError, TypeError, KeyError, AttributeError):
            logger.warning("state_mode=fallback turn=%s", request_id)
            # The fallback is its own mode in the journal: the inline block was refused and
            # its refusals must not disappear with it. The extract call below is a second
            # paid request, so the turn has to stay distinguishable from a plain extract.
            updated = extract_state(history, state, request_id, roll, rejected=rejected,
                                    reject_reason=rejection_reason, mode="fallback",
                                    party_id=party_id)
    else:
        # Inline was enabled but produced no applicable delta at all (no block, a broken one,
        # or a model that answered nothing): extraction is the safety net, not the normal path.
        fallback = bool(inline_state_enabled)
        print(f"[state] mode={'fallback' if fallback else 'extract'} turn={request_id}", flush=True)
        updated = extract_state(history, state, request_id, roll,
                                rejected=rejected if fallback else None,
                                reject_reason=rejection_reason if fallback else None,
                                mode="fallback" if fallback else None, party_id=party_id)
    # Смерть приходит и мимо apply_state: бой по серверной команде и эффекты
    # правят hp напрямую. Без этой строки герой оставался на нуле без статуса,
    # и режим смерти не срабатывал.
    updated = settle_zero(updated)
    # Свободный боевой ход уходит мастеру, и раньше счётчик раунда на нём стоял: подпись
    # повторяла один номер, а перезарядки (они считаются в раундах) не тикали. Двигаем
    # только когда ход действительно разыграл бой — разговор раундом не считается.
    if not isinstance(engine_state, dict) and combat_action_resolved(state, updated, roll):
        updated = advance_combat_round(updated)
    # Снимок и выбор — после settle_zero: иначе ревизия и «погиб» разойдутся.
    updated = capture_checkpoint(updated, state, revision)
    begin_choice(updated)
    reply = dict(draft["reply"])
    reply.pop("_state_delta", None)
    reply.pop("_state_delta_rejected", None)
    reply.pop("_state_delta_reason", None)
    reply.pop("_engine_state", None)
    details = []
    for key, label, unit in (("xp", "Опыт", " XP"), ("gold", "Золото", " зм"),
                             ("silver", "Серебро", " см"), ("copper", "Медь", " мм")):
        previous, current = state.get(key, 0), updated.get(key, 0)
        if type(previous) is int and type(current) is int and previous != current:
            details.append(f"{label} {previous} → {current}{unit}")
    if isinstance(state.get("hp"), int) and state["hp"] != updated["hp"]:
        details.append(f"Здоровье {state['hp']} → {updated['hp']}/{updated['max_hp']} HP")
    npc_outcome = npc_damage(state, roll)
    if npc_outcome:
        details.append(f"{npc_outcome['name']}: {npc_outcome['hp_before']} → {npc_outcome['hp_after']}/{npc_outcome['max_hp']} HP")
    old_minute, new_minute = campaign_minute(state), campaign_minute(updated)
    if old_minute is not None and new_minute is not None and old_minute < new_minute:
        details.append(clock_label(new_minute))
    if new_minute is not None and state.get("race") and state.get("class"):
        reply["content"] = synchronize_clock(reply["content"], new_minute)
    if state.get("race") and state.get("class"):
        reply["content"] = _synchronize_recap(reply["content"], updated, roll)
    next_check = updated.get("pending_check")
    prior_check = active_check(state, party["messages"])
    effect_log = updated.get("effect_log") or []
    reply["content"] = narration_over_refusals(
        reply.get("content"), effect_log, state.get("effect_log"),
        (updated.get("scene") or {}).get("location"))
    rejected_quest = any(line.startswith("Квест «") and "без изменений: не подтверждён переход" in line
                         for line in effect_log)
    previous_completed = {quest["id"] for quest in state.get("quests", [])
                          if isinstance(quest, dict) and quest.get("id") and quest.get("status") == "completed"}
    newly_completed = any(isinstance(quest, dict) and quest.get("id")
                          and quest["id"] not in previous_completed and quest.get("status") == "completed"
                          for quest in updated.get("quests", []))
    if rejected_quest and not newly_completed:
        reply["content"] = QUEST_COMPLETION.sub(
            lambda match: match[0] if re.search(r"\b(?:не|ещё|еще|пока|когда|если)\b", match[0], re.I)
            else "Движок пока не подтвердил завершение квеста",
            reply["content"],
        )
    if rejected_quest and not isinstance(engine_state, dict):
        reply["content"] = reconcile_quest_transfers(reply["content"], updated, draft["action"].get("content", ""))
    if not isinstance(engine_state, dict):
        reply["content"] = reconcile_project_claims(reply["content"], updated)
    if ((roll or {}).get("check") or {}).get("ammo"):
        target = roll["check"].get("target", "цель")
        verdict = "попадание" if roll.get("success") else "промах"
        details.append(f"Выстрел по цели «{target}» — {verdict}.")
        if not next_check and (roll["check"].get("world_target_id") or not roll.get("success")):
            announced = pending_check(reply["content"])
            if announced and announced["kind"] == "damage" and not announced.get("effect"):
                reply["content"] = check_instructions_in_card(reply["content"], announced)
                reply["content"] = re.sub(r"(?:Теперь\s+)?брось(?:те)?\s+урон\s*[:.]?\s*$",
                                          "", reply["content"], flags=re.I).rstrip()
            else:
                reply["content"] = check_instructions_in_card(
                    reply["content"], {"expr": roll["check"].get("ranged_dice", "")})
    if next_check and next_check.get("id") != (prior_check or {}).get("id"):
        reply["content"] = check_instructions_in_card(reply["content"], next_check)
    if reply["content"] != draft["reply"]["content"]:
        reply["event_id"] = message_event_id(draft["reply"], len(history) - 1)
    previous_events = {event.get("id") for event in (state.get("agenda") or [])
                       if isinstance(event, dict) and event.get("status") == "resolved"}
    for event in updated.get("agenda") or []:
        if isinstance(event, dict) and event.get("no_report") and event.get("id") not in previous_events:
            details.append(f"{event['title']}: {event['outcome']}")
    details.extend(effect_log)
    if details and state.get("race") and state.get("class") and not state.get("character_setup_pending"):
        reply["resolution"] = " · ".join(details)
    saved = parties.commit(owner, party_id, revision, request_id, updated, reply)
    try:
        schedule_summary(saved["messages"], "", request_id, party_id)
    except sqlite3.Error:
        logger.warning("Не удалось запланировать обновление памяти партии")
    return saved
