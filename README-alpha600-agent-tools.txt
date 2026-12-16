Alpha 6.0.0 + агенты — архив обновления
=======================================

Собран 2026-12-16. Внутри — всё, что менялось за день: выпуск 5.9.9,
выпуск 6.0.0 и инструменты-агенты для проверки патчей.

Состав
------

1. Alpha 5.9.9 — рассказ больше не затирается
   engine/turns.py
   tests/test_alpha599_narration_kept.py
   tests/test_inline_integration.py
   RELEASE-alpha598.txt, RELEASE-alpha599.txt

2. Alpha 6.0.0 — у нулевого состояния один хозяин
   engine/death.py, engine/effects.py, engine/state.py, engine/world.py
   app.py
   tests/test_alpha600_entity_death.py
   README-alpha600-entity-death.txt, RELEASE-alpha600.txt
   alpha600-entity-death.patch, alpha600-release.patch

3. Инструменты-агенты (tools/agent)
   invariants.py  — AST-скан патча против каталога инвариантов
   repro.py       — реплей журнала на старом и новом дереве
   mutate.py      — мутационная проверка охраны инвариантов
   reviewer.py    — LLM-разбор находок (нужен ANTHROPIC_API_KEY)
   run.py         — оркестратор
   run_agent.bat  — кнопка запуска для Windows
   prompts/, fixtures/, README.md, .gitignore
   tests/test_agent_tools.py
   .github/workflows/agent-review.yml

Не входит: saves/, .pytest_cache/, __pycache__/, alpha600-agent-tools.zip.

Как поставить
-------------

Windows: правый клик по архиву -> «Извлечь всё…» -> папка проекта -> «Извлечь»,
на вопрос о замене файлов ответить «Да».

Linux/macOS:

    unzip -o alpha600-full-update.zip -d путь/к/репозиторию

Проверка после установки
------------------------

    python -m unittest discover -s tests -q       # OK, 721 тест
    python -m unittest tests.test_agent_tools -q  # OK, 10 тестов

Агент на патче 6.0.0:

    python -m tools.agent.run --diff alpha600-entity-death.patch --tests tests/test_alpha600_entity_death.py

Windows-кнопка: tools\agent\run_agent.bat (перетащить на неё .patch).

Ключ API для умной части — tools/agent/api_key.txt (одна строка с ключом),
файл в .gitignore и в репозиторий не попадёт. Без ключа всё остальное работает.
