# tests/ — индекс тестов

Всё, что проверяет проект, лежит здесь: 65 файлов `test_*.py`, на Alpha 7.0.2 —
1228 тестов и 457 подтестов, около 16 секунд на прогон. Сеть и ключи не нужны:
модель везде подменяется заглушкой, eval идёт с `--provider scripted`.

## Запуск

    python3 -m pytest -q                              # все тесты
    python3 -m unittest discover -s tests -q          # то же на unittest
    coverage run -m pytest -q && coverage report      # с покрытием, порог 80% в .coveragerc
    ruff check .                                      # линтер (только F и E9, ruff.toml)

## Правила

  * новый выпуск — новый файл `tests/test_alphaNNN_имя.py`; старые файлы не
    удаляются и не переписываются (как и разделы README.txt);
  * тест проверяет поведение, а не строку в исходнике: если можно посчитать
    результат вызовом функции — считаем вызовом;
  * тесты не ходят в сеть и не требуют переменных окружения;
  * в CI (`.github/workflows/tests.yml`) идут: coverage-прогон с порогом 80%,
    сплошной аудит инвариантов, `ruff check .` и сверка eval-отчёта.

## Файлы

| Файл | Тестов | Что проверяет |
|---|---:|---|
| `test_agent_tools.py` | 13 | Страховка для самих агентов: сканер ловит известный баг, мутатор видит охрану |
| `test_alpha31_regression.py` | 15 | Regression cases found in the Alpha 3 audit, no paid model calls |
| `test_alpha3_rules.py` | 8 | правила 3.x: сервер сам считает попадание, сопротивление, ману и кулдаун; чужую цель атаковать нельзя; профиль не принимает произвольные числа и кости |
| `test_alpha4.py` | 8 | конструктор: пять типов чертежей за один ход, отклонённая формула не попадает в книгу рецептов, цена из живой сцены, подтверждение покупки |
| `test_alpha41.py` | 11 | караван: NPC и противники из открытия, карточки гоблинов из следующих сцен, одинаковое стартовое здоровье |
| `test_alpha411.py` | 5 | прилавок: повторное предложение, остатки, покупка по соседней квитанции, побег сохраняет hp |
| `test_alpha412.py` | 5 | рынок: цены из живых ответов, подтверждение только по цитате, остатки чужого товара не меняют предложение |
| `test_alpha5.py` | 4 | групповой бой: смена цели, инициатива, побег, отступление, явные цели |
| `test_alpha51.py` | 11 | укрытия и выстрелы: одна DC на укрытие, броня, тренировочные существа |
| `test_alpha52_levels.py` | 13 | Level curve (engine/rewards.py) |
| `test_alpha52_names.py` | 8 | One name comparison for the whole engine (Alpha 5.3.2) |
| `test_alpha53_eval.py` | 15 | Guards for the eval harness itself |
| `test_alpha53_provider.py` | 11 | Provider selection is config, and config that silently flips costs a day of debugging |
| `test_alpha546_death.py` | 42 | Alpha 5.4.6: режим смерти — мягкий, обычный, жёсткий |
| `test_alpha547_choices.py` | 70 | Alpha 5.4.7: что делать после гибели — новая жизнь, откат, конец истории |
| `test_alpha54_runtime.py` | 39 | Alpha 5.4: turn journal, solo delta validation, latency percentiles, smoke test, log corpus |
| `test_alpha550_offline_fixes.py` | 28 | Alpha 5.4.10: ошибки, найденные независимой проверкой 5.4.6 |
| `test_alpha55_defense.py` | 33 | Alpha 5.4.3: одна Защита на класс существа, поправка — только на ситуацию |
| `test_alpha56_evidence.py` | 19 | Alpha 5.4.4: улика по словам, hp решает смерть, льгота не платится дважды |
| `test_alpha57_hp_evidence.py` | 16 | Alpha 5.4.5: улика для урона по герою сравнивается по словам |
| `test_alpha58_enemy_hp.py` | 12 | Alpha 5.8: HP противника виден с первого хода боя |
| `test_alpha592_inventory_economy.py` | 19 | Предмет из рук НПС и деньги за товар должны доходить до листа героя |
| `test_alpha593_eval_baseline.py` | 16 | The eval must be able to measure silence, not just success |
| `test_alpha594_per_field_delta.py` | 25 | One bad field used to throw away the whole delta |
| `test_alpha595_nested_rejections.py` | 22 | The engine already refused nested elements; now it says so |
| `test_alpha596_repair.py` | 27 | Three fixes, one each: the ruler, the fence, and the second question |
| `test_alpha597_inert_and_format.py` | 24 | The fourth outcome, one policy for empty deltas, and a retry that says what went wrong |
| `test_alpha598_parser_and_schema.py` | 17 | One parser, a schema marker, a witness for `inert`, and a fallback that is run, not guessed |
| `test_alpha599_narration_kept.py` | 11 | The narrator used to be silenced by an internal refusal |
| `test_alpha59_combat_hp_header.py` | 18 | Alpha 5.9: HP противников виден и в ответе движка, и в повествовании мастера |
| `test_alpha600_entity_death.py` | 14 | Нулевое состояние существ: один владелец, односторонний переход, честный контекст |
| `test_alpha601_engine_first.py` | 14 | Alpha 6.1 — движок делает больше, модель зовут реже |
| `test_alpha630_kill_xp.py` | 9 | Alpha 6.3.0: опыт за победу над существом, на которое герой напал первым |
| `test_alpha631_civilian_xp.py` | 14 | Alpha 6.3.1: гражданский тариф за мирного NPC без класса угрозы |
| `test_alpha632_eval_truncated.py` | 9 | Alpha 6.3.2: вторая попытка извлечения и честный отчёт eval |
| `test_alpha633_access.py` | 12 | Alpha 6.3.3: закрытый контур доступа — коды приглашения, robots/noindex, лимиты аккаунта |
| `test_alpha633_inv6_guards.py` | 4 | Alpha 6.3.3: охранные проверки INV-6 («патч без цитаты не применяется») под тестом |
| `test_alpha633_state_fuzz.py` | 8 | Alpha 6.3.3: фаззинг переходов состояния — hp, life_state, инвентарь |
| `test_alpha634_civilian_consequences.py` | 21 | Alpha 6.3.4: последствия убийства мирных NPC — свидетели и репутация |
| `test_alpha635_legacy_civilians.py` | 27 | Alpha 6.3.5: старые сохранения — мирный NPC, которому движок до 6.3.1 поставил normal |
| `test_alpha636_workflows.py` | 18 | Alpha 6.3.6: CI — .github/workflows/agent-review.yml и tests.yml |
| `test_alpha637_word_forms.py` | 22 | Alpha 6.3.7: русские словоформы в парсерах engine/quests.py и engine/economy.py |
| `test_alpha638_party_delete.py` | 10 | Alpha 6.3.8: удаление партии — кнопкой 🗑 в окне «Сохранения» и командой DELETE /api/parties/<id> |
| `test_alpha640_death_save_server.py` | 26 | Alpha 6.4.0: один спасбросок от смерти — серверный |
| `test_alpha641_quest_accept.py` | 10 | Alpha 6.4.1: квесты — принятие по факту подтверждения, этапы из offered, списание предмета |
| `test_alpha642_inventory_world.py` | 32 | Alpha 6.4.2: инвентарь, энциклопедия, NPC и каталог |
| `test_alpha642_variants_shop.py` | 19 | Alpha 6.4.2: варианты из базы в конструкторе и на витрине торговцев |
| `test_alpha643_balance_long_play.py` | 10 | Alpha 6.4.3: баланс мелких существ и длинная партия (много ходов подряд) |
| `test_alpha644_armor_variants.py` | 33 | Alpha 6.4.4: варианты редкости и зачарования для доспехов и щитов |
| `test_alpha645_master_state.py` | 18 | Alpha 6.4.5: мастеру — актуальное состояние перед ответом |
| `test_alpha646_observability.py` | 21 | Alpha 6.4.6: покрытие — журнал токенов и служебные маршруты без модели |
| `test_alpha647_gunicorn_timeout.py` | 7 | Alpha 6.4.7: gunicorn — gthread и таймаут длиннее хода; голая команда, порт из PORT, живой прогон 2-секундного запроса |
| `test_alpha648_enchant_dice.py` | 18 | Alpha 6.4.8: чары оружия — свой кубик урона к основному и сумма бросков |
| `test_alpha650_story_mode.py` | 25 | Alpha 6.5.0: режимы истории — обычный, облегчённый и свободный; /skip-check и спасбросок без броска |
| `test_alpha700_engine_brief.py` | 20 | Alpha 7.0.0: сводка хода — движок сам читает рассказ (время, урон, монеты); флаг ENGINE_BRIEF |
| `test_alpha700_rules.py` | 12 | Alpha 7.0.0: числа мира в engine/rules.py и те же объекты в campaign и engine.combat |
| `test_alpha701_passive_rules.py` | 21 | Alpha 7.0.1: способности классов по D&D 5e (PHB 2014) — Боевой стиль Воина, Защита без доспехов Монаха, мастерство только за владение |
| `test_alpha702_content_mode.py` | 41 | Alpha 7.0.2: режим содержания 18+ — согласие с дисклеймером, редакция, запрет дельты, промпт |
| `test_campaign.py` | 18 | campaign.py: проверки и кости, урон и лечение, отдых и траты, дыхание дракона |
| `test_dynamic_world.py` | 15 | протокол динамического мира: границы чанков, битый/усечённый/null-ответ, защищённые поля |
| `test_effects.py` | 13 | эффекты: урон и лечение без мутации, смерть не отменяется лечением, дубли и знаки hp |
| `test_inline_integration.py` | 87 | Core route/SQLite integration with a fake model (no external API calls). If Flask/OpenAI are unavailable, minimal import stubs are used, not HTTP tests |
| `test_npc_identity.py` | 25 | NPC identity: namesakes, titled names and grammatical forms must not multiply entities |
| `test_party_store.py` | 6 | party_store: владельцы и персонажи независимы, рестарт, идемпотентный коммит, гонки вкладок |
| `test_readme_single.py` | 4 | Один README: заметки о выпусках — только в README.txt, не россыпью файлов |

## Где что искать

  * бой, урон, hp, смерть — `test_alpha5.py`, `test_alpha51.py`, `test_alpha55_defense.py`,
    `test_alpha56_evidence.py`, `test_alpha57_hp_evidence.py`, `test_alpha58_enemy_hp.py`,
    `test_alpha59_combat_hp_header.py`, `test_alpha546_death.py`, `test_alpha547_choices.py`,
    `test_alpha600_entity_death.py`, `test_alpha630_kill_xp.py`, `test_alpha631_civilian_xp.py`,
    `test_alpha634_civilian_consequences.py`, `test_alpha635_legacy_civilians.py`,
    `test_alpha640_death_save_server.py`, `test_effects.py`;
  * инвентарь, экономика, ремёсла — `test_alpha4.py`, `test_alpha411.py`, `test_alpha412.py`,
    `test_alpha592_inventory_economy.py`, `test_alpha642_inventory_world.py`,
    `test_alpha642_variants_shop.py`, `test_alpha644_armor_variants.py`, `test_alpha648_enchant_dice.py`;
  * квесты, мир, NPC — `test_alpha41.py`, `test_alpha601_engine_first.py`, `test_campaign.py`,
    `test_dynamic_world.py`, `test_npc_identity.py`, `test_alpha641_quest_accept.py`;
  * состояние, ход, протокол — `test_alpha54_runtime.py`, `test_alpha594_per_field_delta.py`,
    `test_alpha595_nested_rejections.py`, `test_alpha596_repair.py`,
    `test_alpha597_inert_and_format.py`, `test_alpha598_parser_and_schema.py`,
    `test_alpha599_narration_kept.py`, `test_alpha633_state_fuzz.py`,
    `test_alpha645_master_state.py`, `test_alpha650_story_mode.py`, `test_alpha700_engine_brief.py`,
    `test_inline_integration.py`;
  * классы и правила персонажа — `test_alpha700_rules.py`, `test_alpha701_passive_rules.py`;
  * сервер, доступ, партии, сохранения — `test_alpha53_provider.py`, `test_alpha633_access.py`,
    `test_alpha638_party_delete.py`, `test_alpha640_death_save_server.py`,
    `test_alpha646_observability.py`, `test_party_store.py`;
  * eval и его защита — `test_alpha53_eval.py`, `test_alpha593_eval_baseline.py`,
    `test_alpha632_eval_truncated.py`;
  * инфраструктура и мета-правила — `test_agent_tools.py`, `test_readme_single.py`,
    `test_alpha633_inv6_guards.py`, `test_alpha636_workflows.py`, `test_alpha647_gunicorn_timeout.py`;
  * режим содержания 18+ — `test_alpha702_content_mode.py`.

## Как устроены отдельные файлы

  * `test_alpha702_content_mode.py` — новый в 7.0.2: режим содержания 18+ — нормализация и
    согласие (редакция дисклеймера), промпт рассказчика, запрет дельты, HTTP и разметка;
  * `test_alpha701_passive_rules.py` — новый в 7.0.1: пассивные способности классов и правило
    бонусов навыков сверены с D&D 5e (PHB 2014) — Ки = уровень, кара и канал со 2 ур.,
    2 ячейки у мага, 1 у колдуна на коротком отдыхе, мастерство только за владение;
  * `test_alpha700_engine_brief.py` — новый в 7.0.0: сводка хода (engine/brief.py) —
    время, урон герою и монеты из прозы; флаг ENGINE_BRIEF снимает протокол дельты и
    второй вызов модели;
  * `test_alpha700_rules.py` — новый в 7.0.0: числа мира в engine/rules.py, копии в
    campaign и engine.combat — те же объекты, ни одно число не сдвинулось;
  * `test_alpha647_gunicorn_timeout.py` — новый в 6.4.7: настройки gunicorn из
    gunicorn.conf.py (gthread, threads 8, timeout 780, порт из PORT), согласие Procfile и
    railway.json и живой прогон: запрос на 2 с под таймаутом 1 с отвечает 200 у gthread
    и гибнет у sync-воркера;
  * `test_alpha646_observability.py` — новый в 6.4.6: журнал токенов, панель
    `/admin/tokens`, каталоги режимов смерти, партии, сохранения и `CiGuardsTest`
    (порог покрытия, шаги CI, конфиг ruff, чистота `ruff check .`);
  * `test_alpha636_workflows.py` — проверяет сам workflow: шаги, порог, отсутствие
    отключённых проверок;
  * `test_alpha633_inv6_guards.py` — охраняет инвариант «патч без цитаты не применяется»;
  * `test_readme_single.py` — правило одного README: разделы только в `README.txt`,
    верхний раздел — текущий выпуск.
