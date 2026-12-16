Alpha 6.0.0 + агенты — полный слепок проекта
============================================

Собран 2026-12-16 из последней версии дерева (APP_REVISION = "world-alpha6.0.0").
Внутри — весь проект целиком, а не только правки последнего дня: код движка и
сервера, все тесты, шаблоны, документация по выпускам и инструменты-агенты.

Что внутри
----------

  app.py, campaign.py, party_store.py, token_usage.py, journal_admin.py, smoke.py
  engine/          — движок (death, effects, state, world, turns, combat, quests, ...)
  eval/            — офлайн-оценка
  templates/       — HTML-шаблоны
  tests/           — 30 файлов тестов, включая test_agent_tools.py и тесты 5.9.9/6.0.0
  tools/agent/     — агенты проверки патчей (invariants, repro, mutate, reviewer, run)
                     и кнопка запуска run_agent.bat для Windows
  tools/probe_damage.py
  .github/workflows/agent-review.yml
  README-alpha59x / RELEASE-alpha59x / патчи alpha59x и alpha600
  requirements.txt, Procfile, railway.json, .gitignore
  README-FULL-PROJECT.txt, manifest-alpha600-full-project.json

Итого: 112 файлов проекта и манифест, около 1,7 МБ в распакованном виде.

Чего нет (и правильно)
----------------------

  saves/           — локальные базы (в .gitignore, у вас свои)
  __pycache__/, .pytest_cache/, *.pyc
  *.zip            — сборочные архивы (предыдущие alpha600-agent-tools.zip,
                     alpha600-full-update.zip)

Как поставить
-------------

Проще всего — заменить содержимое репозитория целиком (сохранив свои saves/ и .env):

  Windows: правый клик по архиву -> «Извлечь всё…» -> папка проекта -> «Извлечь»,
           на вопрос о замене файлов — «Да».
  Linux/macOS:

      unzip -o alpha600-full-project.zip -d путь/к/репозиторию

Архив можно распаковать и в пустую папку — получится рабочая копия проекта.

Проверка после установки
------------------------

      python -m unittest discover -s tests -q        # OK, 721 тест
      python -m unittest tests.test_agent_tools -q   # OK, 10 тестов

Агент на патче 6.0.0:

      python -m tools.agent.run --diff alpha600-entity-death.patch \
                                 --tests tests/test_alpha600_entity_death.py

Windows-кнопка: tools\agent\run_agent.bat (перетащить на неё .patch).

Ключ API для умной части — tools/agent/api_key.txt (одна строка с ключом),
файл в .gitignore и в репозиторий не попадёт. Без ключа всё остальное работает.
