Alpha 6.3.3 — пункт 2: надёжность переходов состояния и закрытый контур доступа
===============================================================================

Собрано 2026-12-17 из рабочего дерева (APP_REVISION = "world-alpha6.3.3").
Внутри — весь проект целиком: код движка и сервера, тесты, шаблоны, оценка,
инструменты-агенты и документация по выпускам.

Что в пункте 2 было
-------------------

1. фаззинг переходов состояния (hp, life_state, инвентарь) — тот класс бага, что был в change_pool;
2. расширение мутатора на INV-6 (evidence_ok);
3. единый писатель нулевого состояния (правило соблюдалось в четырёх местах);
4. закрытый контур доступа: коды приглашения, robots/noindex, лимиты по аккаунту.

Сделано всё четыре. Подробности ниже.

1. Фаззинг переходов состояния — tests/test_alpha633_state_fuzz.py
-------------------------------------------------------------------

Пять фиксированных зёрен, 1500 шагов на путь. Гоняются через те же функции, что
вызывает бой: change_pool, apply_npc_damage, merge_entities, sync_life; death.sync,
tick, settle_zero для героя; apply_purchase, apply_exchange, consume_ammo для
инвентаря. После каждого шага проверяются инварианты:

  - 0 <= hp <= max_hp;
  - терминальное состояние (dead/destroyed) не отменяется и не понижается;
  - hp == 0 => существо не 'alive'; терминальное существо — всегда hp == 0;
  - герой: мёртвый без revive() не оживает, hp не уходит в минус;
  - инвентарь: монеты и количества не в минус, купленное не с нулевым количеством.

Фаззер нашёл два настоящих дефекта (оба исправлены):

  a) «уничтоженное» существо (life_state='destroyed', например голем) после
     следующего удара молча становилось 'dead' — терминальность сохранялась,
     а её вид терялся. Так было и в change_pool, и в apply_npc_damage.
  b) apply_npc_damage верил outcome['hp_after'] на слово: существу с 'destroyed'
     можно было выдать 36 хитов и оно оставалось «трупом с хитами». Теперь
     терминальному существу хиты не возвращаются, а hp_after приводится к
     неотрицательному int и обрезается по max_hp.

2. Единый писатель нулевого состояния — engine/death.py: write_zero_state()
--------------------------------------------------------------------------

Правило «кто дошёл до нуля, тот остаётся в нуле» было записано в четырёх
местах: apply_npc_damage, change_pool, merge_entities (ветка патча о смерти) и
sync_life. Теперь переход делает одна функция write_zero_state(entity, *,
lethal=False, status=None, life=None):

  - terminal (dead/destroyed) остаётся собой — 'destroyed' не превращается в 'dead';
  - lethal=True — смерть по правилам (dead + «погиб»);
  - иначе — defeated + «побеждён (0 HP)», либо unconscious, если так сказано;
  - status из патча мастера сохраняется, если передан.

Все четыре места вызывают её. Тест test_alpha633_state_fuzz.py::SingleZeroWriterTest
дополнительно проверяет, что литеральных записей life_state='dead' в этих файлах
больше нет — иначе пятое место появится молча.

3. Мутатор на INV-6 (evidence_ok) — tools/agent/invariants.py, mutate.py
-----------------------------------------------------------------------

Каталог инвариантов теперь несёт поле tokens: какие токены ломают каждый
инвариант (INV-1/INV-2 — entity_terminal/TERMINAL_LIFE, INV-6 — evidence_ok).
mutate.py понимает третий токен: evidence_ok(...) -> (lambda *_a, **_k: True)(...).
Флаг --invariant INV-6 ограничивает прогон одним инвариантом; определение самой
функции evidence_ok и строки import не мутируются.

Прогон по текущему дереву (тесты — весь tests/):

    engine/world.py        KILLED   (тест существовал и раньше)
    engine/constructor.py  KILLED   (после добавленного теста)
    engine/state.py        KILLED   (после добавленного теста)

Первые два прогона показали, что охранная строка в constructor.py и state.py
стоит, но ни один тест не отличает её от «всегда True» (мутант выжил).
Недостающие тесты — tests/test_alpha633_inv6_guards.py:

  - apply_blueprints: проект с выдуманной цитатой не попадает в книгу рецептов,
    а с настоящей — попадает;
  - state.py: старая реплика ассистента без этой цитаты не отменяет новый урон,
    а тот же текст цитаты в прошлой реплике — по-прежнему отменяет повторный.

В tests/test_agent_tools.py добавлены три теста на сам мутатор: candidates находит
evidence_ok, mutate_source подменяет вызов на «всегда True», определение
evidence_ok не трогается.

4. Закрытый контур доступа — app.py, templates/
-----------------------------------------------

robots / noindex:
  - GET /robots.txt — «User-agent: * / Disallow: /»;
  - каждый ответ несёт заголовок X-Robots-Tag: noindex, nofollow, noarchive;
  - во всех четырёх шаблонах (index, waiting, token_usage, access) —
    <meta name="robots" content="noindex, nofollow, noarchive">.

коды приглашения (ACCESS_CODES="код1,код2"):
  - без кода: страница / -> 403 с формой ввода кода (templates/access.html),
    /api/* -> 403 JSON;
  - ссылка /?code=... открывает вход: сервер ставит httponly-cookie rpg_access
    (sha256 от кода), отвечает 302 на тот же путь без query — код уходит из адреса;
  - неверный код ничего не открывает; смена списка кодов отзывает старые cookie
    (они — хеш кода, а не случайный токен);
  - открыты всегда: /robots.txt, /api/health, /admin/* и /api/diag (у них своя
    авторизация).

лимиты по аккаунту (cookie владельца, тот же owner, что у партий и бюджета API):
  - MAX_PARTIES_PER_OWNER (по умолчанию 6): создание новой партии сверх лимита -> 409;
    пересохранение уже существующей партии разрешено;
  - MAX_SAVES_PER_OWNER (по умолчанию 20): создание нового файла сохранения сверх
    лимита -> 409; перезапись существующего — можно;
  - дневной лимит обращений по владельцу (API_OWNER_DAILY_CALLS) был и остался.

По умолчанию ACCESS_CODES пуст — контур открыт, как раньше: ни один существующий
маршрут не изменился. Видно в /api/health: access_required, max_parties_per_owner,
max_saves_per_owner.

Проверка
--------

    python3 -m pytest -q                              # 809 passed, 310 subtests (было 782; +27)
    python3 -m pytest -q tests/test_alpha633_state_fuzz.py    # 8
    python3 -m pytest -q tests/test_alpha633_inv6_guards.py   # 4
    python3 -m pytest -q tests/test_alpha633_access.py        # 12
    python3 -m tools.agent.invariants --paths engine app.py campaign.py   # чисто

Прирост тестов: фаззинг 8, INV-6 4, контур доступа 12, мутатор +3.

Файлы, затронутые выпуском: app.py, engine/death.py, engine/effects.py,
engine/world.py, tools/agent/invariants.py, tools/agent/mutate.py,
templates/index.html, templates/waiting.html, templates/token_usage.html,
templates/access.html (новый), tests/test_alpha633_state_fuzz.py (новый),
tests/test_alpha633_inv6_guards.py (новый), tests/test_alpha633_access.py (новый),
tests/test_agent_tools.py.
Дифф относительно alpha632 — рядом: alpha633-hardening.patch.

Что осталось из списка «что дальше»
-----------------------------------

3. Последствия убийства мирных NPC (репутация, свидетели), кривая уровней.
4. Старые сохранения: у мирных NPC в combat_profile мог остаться normal.
5. CI: .github/workflows/agent-review.yml упомянут, но в дереве его нет.
6. Хрупкие русские словоформы в парсерах engine/quests.py и engine/economy.py.

Как поставить
-------------

Заменить содержимое репозитория целиком (сохранив свои saves/ и .env);
архив распаковывается и в пустую папку — получится рабочий проект.

  Windows: правый клик по архиву -> «Извлечь всё…» -> папка проекта -> «Извлечь»,
           на вопрос о замене файлов — «Да».
  Linux/macOS:

      unzip -o alpha633-full-project.zip -d путь/к/репозиторию

Чего нет в архиве (и правильно): .git, saves/, __pycache__/, *.pyc, *.zip.
