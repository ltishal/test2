@echo off
chcp 65001 >nul
setlocal EnableExtensions

rem Кнопку можно положить и в корень проекта, и в tools\agent - ищем корень сами.
set "HERE=%~dp0"
if exist "%HERE%run.py" (
  for %%I in ("%HERE%..\..") do set "ROOT=%%~fI"
) else (
  set "ROOT=%HERE%"
)
cd /d "%ROOT%"
title Агент-ревьюер

if not exist "tools\agent\run.py" (
  echo.
  echo   Не вижу папку tools\agent.
  echo   Положите run_agent.bat в корень проекта или в tools\agent.
  echo.
  pause
  exit /b 1
)

set "PY="
python --version >nul 2>&1 && set "PY=python"
if not defined PY ( py --version >nul 2>&1 && set "PY=py" )
if not defined PY (
  echo.
  echo   Python не найден. Установите Python и повторите.
  echo.
  pause
  exit /b 1
)

if exist "tools\agent\api_key.txt" (
  for /f "usebackq tokens=*" %%K in ("tools\agent\api_key.txt") do set "ANTHROPIC_API_KEY=%%K"
)

set "PATCH=%~1"
set "TESTS=%~2"
if "%PATCH%"=="" (
  echo.
  set /p "PATCH=Перетащите сюда файл патча и нажмите Enter: "
)
set "PATCH=%PATCH:"=%"
if "%PATCH%"=="" (
  echo   Патч не указан - проверять нечего.
  pause
  exit /b 1
)

echo.
echo   Проверяю: "%PATCH%"
if defined TESTS echo   Тесты: "%TESTS%"
echo.
if defined TESTS (
  %PY% -m tools.agent.run --diff "%PATCH%" --tests "%TESTS%" --out agent-report.json
) else (
  %PY% -m tools.agent.run --diff "%PATCH%" --out agent-report.json
)
set "RC=%ERRORLEVEL%"
echo.
if defined ANTHROPIC_API_KEY (echo   Ключ найден - умная часть включена.) else (echo   Ключа нет - умная часть пропущена. Как задать ключ: tools\agent\README.md)
if exist "agent-report.json" echo   Отчёт сохранён: agent-report.json
if "%RC%"=="0" echo   Итог: замечаний нет.
if "%RC%"=="1" echo   Итог: есть находки - смотрите отчёт выше.
if "%RC%"=="2" echo   Итог: агент не завершил проверку - смотрите текст ошибки выше.
echo.
pause
