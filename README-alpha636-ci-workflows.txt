Alpha 6.3.6 — пункт 5: CI — agent-review.yml (и tests.yml)
========================================================

Собрано 2026-12-18 из рабочего дерева (APP_REVISION = "world-alpha6.3.6").
Внутри — весь проект целиком: код движка и сервера, тесты, шаблоны, оценка,
инструменты-агенты, workflow и документация по выпускам.

Что было
--------

С alpha 6.0.0 tools/agent/README.md и выпускные заметки ссылались на
`.github/workflows/agent-review.yml`, а alpha 6.1.0 обещал ещё и `tests.yml`. Но
каталога `.github` в дереве не было ни разу: ни один workflow не запускался ни на
push, ни на pull_request — тесты проверял только локальный запуск.

Что добавлено
-------------

.github/workflows/tests.yml — на каждый push и pull_request:
  - ставит Python 3.13 и зависимости (requirements.txt, pytest, pyyaml);
  - python -m pytest -q — весь набор;
  - сплошной аудит инвариантов: python -m tools.agent.invariants --paths engine app.py campaign.py.
  Офлайн, без ключей и секретов; устаревшие прогоны отменяются по ветке.

.github/workflows/agent-review.yml — на pull_request, меняющий engine/**, campaign.py или app.py:
  - ставит зависимости;
  - снимает git diff с базой PR (fetch-depth: 0, github.event.pull_request.base.sha);
    дифф ограничен исходниками — engine, campaign.py, app.py: тесты и сам инструмент
    не мутируются;
  - гоняет tools.agent.run --diff pr.diff --tests tests --out report.json: скан
    инвариантов, мутации по всему каталогу tests (а не по одному жёстко
    прописанному файлу), отчёт;
  - печатает отчёт в шапку задачи (Step Summary) и кладёт report.json и
    agent-report.md в артефакты (actions/upload-artifact@v4);
  - код возврата агента — код возврата задачи: 0 — чисто, 1 — есть подтверждённое
    (error у сканера, SURVIVED у мутанта, расхождение реплея), 2 — агент сломался.

ANTHROPIC_API_KEY берётся из секретов репозитория (Settings -> Secrets and
variables -> Actions -> New repository secret, имя ANTHROPIC_API_KEY). Без секрета
переменная пустая: run.py сам пропускает LLM-разбор, детерминированная часть
(сканер, мутации) всё равно идёт. --llm в workflow не передаётся намеренно: иначе
без ключа run.py вернул бы 2 и задача падала бы зря.

Как это проверено
-----------------

    python3 -m pytest -q                                         # 879 passed, 327 subtests (было 861 / 320; +18)
    python3 -m pytest -q tests/test_alpha636_workflows.py        # 18 passed
    python3 -m tools.agent.invariants --paths engine app.py campaign.py   # чисто

Оба workflow разобраны yaml.safe_load; триггеры и шаги закреплены тестами
(tests/test_alpha636_workflows.py): файлы на месте, без табов, pull_request с
paths engine/**, diff с базой PR, --tests tests, --out report.json, артефакты,
Step Summary, секрет ANTHROPIC_API_KEY и отсутствие --llm, код возврата как код
задачи, действия закреплены по мажору (checkout@v4, setup-python@v5,
upload-artifact@v4).

Шаги workflow прогнаны локально на копии репозитория: база — alpha635, ветка — это
дерево. git diff с базой (-- engine campaign.py app.py) собрался;
python -m tools.agent.run --diff pr.diff --tests tests --out report.json без ключа
вернул 0 и написал report.json. Мутатор на engine/death.py × entity_terminal по
всему каталогу tests: KILLED за ~6 с — на PR с десятком кандидатов это минуты при
таймауте задачи в 30.

Файлы, затронутые выпуском: .github/workflows/agent-review.yml (новый),
.github/workflows/tests.yml (новый), tests/test_alpha636_workflows.py (новый),
tools/agent/README.md (раздел CI), app.py (версия).
Дифф относительно alpha635 — рядом: alpha636-ci-workflows.patch.

Что осталось из списка «что дальше»
------------------------------------

6. Хрупкие русские словоформы в парсерах engine/quests.py и engine/economy.py.

Как поставить
-------------

Заменить содержимое репозитория целиком (сохранив свои saves/ и .env);
архив распаковывается и в пустую папку — получится рабочий проект.

  Windows: правый клик по архиву -> «Извлечь всё…» -> папка проекта -> «Извлечь»,
           на вопрос о замене файлов — «Да».
  Linux/macOS:

      unzip -o alpha636-full-project.zip -d путь/к/репозиторию

Чего нет в архиве (и правильно): .git, saves/, __pycache__/, *.pyc, *.zip.

После обновления на GitHub включите workflow: они лежат в .github/workflows/ и
подхватываются сами; для LLM-части агента добавьте секрет ANTHROPIC_API_KEY.
