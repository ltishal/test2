"""Alpha 6.4.7: HTTP 500 на /api/state — gunicorn запускался sync-воркером с таймаутом 30 с.

Лог деплоя 2026-12-20 (Railway):

    [INFO] Using worker: sync
    [inf] [state] mode=fallback turn=d73945e3...
    [CRITICAL] WORKER TIMEOUT (pid:4)          — через 30 с после запроса
    [ERROR] Error handling request POST /api/state
    ... client.chat.completions.create(**options)

/api/state в режиме fallback ждёт ответа модели (второй вызов: извлечение листа),
а sync-воркер уведомляет арбитра только между запросами: ход дольше 30 секунд
(дефолтный timeout gunicorn) убивает воркер на середине вызова, и игрок получает 500.
Procfile и railway.json просили `--threads 8 --timeout 300`, но лог сказал
"Using worker: sync" — запущенная команда этих флагов не несла (start command из
панели Railway / сборщика перебивает файлы репозитория). Поэтому настройки лежат в
gunicorn.conf.py: gunicorn читает его из рабочего каталога при любой команде без -c.

Здесь — то, что должно остаться правдой: голая команда `gunicorn app:app` берёт
gthread и таймаут длиннее одного хода, а долгий запрос действительно не убивает воркер.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONF = ROOT / "gunicorn.conf.py"
PROCFILE = ROOT / "Procfile"
RAILWAY = ROOT / "railway.json"

try:
    import gunicorn  # noqa: F401  (gunicorn есть в requirements.txt)
    HAVE_GUNICORN = True
except ImportError:  # pragma: no cover - локально без установленных зависимостей
    HAVE_GUNICORN = False

SLOWAPP = '''\
import time


def app(environ, start_response):
    time.sleep(2)
    start_response("200 OK", [("Content-Type", "text/plain")])
    return [b"slow-ok"]
'''


def print_config(**env_extra):
    """Что gunicorn думает о настройках при голой команде `gunicorn app:app`.

    Окружение чистое: PORT, LLM_TIMEOUT и прочее задаёт сам тест, а не Railway.
    """
    # app.py на импорте требует провайдера; ключ-заглушка никуда не звонит (--print-config).
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
           "OPENAI_API_KEY": "test", **env_extra}
    proc = subprocess.run([sys.executable, "-m", "gunicorn", "app:app", "--print-config"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    values = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip()
    return proc, values


class GunicornConfigTest(unittest.TestCase):
    def test_config_file_sits_in_the_repository_root(self):
        self.assertTrue(CONF.is_file(), "gunicorn.conf.py — в корне, иначе gunicorn его не найдёт")

    @unittest.skipUnless(HAVE_GUNICORN, "gunicorn не установлен")
    def test_plain_command_gets_gthread_not_the_default_sync_worker(self):
        proc, values = print_config(PORT="18123")
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertEqual(values.get("worker_class"), "gthread", "sync-воркер и был причиной 500")
        self.assertEqual(values.get("threads"), "8")
        self.assertEqual(values.get("workers"), "1", "лимит LLM и бюджет живут в памяти процесса")
        self.assertEqual(values.get("bind"), "['0.0.0.0:18123']", "порт берётся из PORT")

    @unittest.skipUnless(HAVE_GUNICORN, "gunicorn не установлен")
    def test_timeout_outlives_a_whole_fallback_commit(self):
        _, values = print_config()
        timeout = int(values["timeout"])
        # Один /api/state в fallback: ожидание слота (120 с) + две попытки извлечения по 300 с.
        self.assertGreaterEqual(timeout, 2 * 300 + 120)
        self.assertEqual(timeout, 2 * 300 + 120 + 60)

    @unittest.skipUnless(HAVE_GUNICORN, "gunicorn не установлен")
    def test_timeout_follows_llm_timeout_from_the_environment(self):
        _, values = print_config(LLM_TIMEOUT="120", LLM_QUEUE_TIMEOUT="30")
        self.assertEqual(int(values["timeout"]), 2 * 120 + 30 + 60)

    def test_procfile_and_railway_leave_timings_to_the_config_file(self):
        procfile = PROCFILE.read_text(encoding="utf-8")
        self.assertIn("gunicorn app:app", procfile)
        start = json.loads(RAILWAY.read_text(encoding="utf-8"))["deploy"]["startCommand"]
        self.assertIn("gunicorn app:app", start)
        # Флаги, которые перебили бы gunicorn.conf.py (CLI главнее файла), — снова нет.
        for text in (procfile, start):
            self.assertNotIn("--timeout", text)
            self.assertNotIn("--threads", text)


@unittest.skipUnless(HAVE_GUNICORN, "gunicorn не установлен")
class GunicornLongRequestTest(unittest.TestCase):
    """Живой прогон: таймаут 1 с и запрос на 2 с. Sync-воркер тут умирает, gthread — нет."""

    def _run(self, extra_args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        (work / "gunicorn.conf.py").write_text(CONF.read_text(encoding="utf-8"), encoding="utf-8")
        (work / "slowapp.py").write_text(SLOWAPP, encoding="utf-8")
        log_path = work / "gunicorn.log"
        log_file = open(log_path, "w", encoding="utf-8")
        self.addCleanup(log_file.close)
        # Порт 0 — gunicorn сам берёт свободный и пишет его в лог; так нет гонки за портом.
        proc = subprocess.Popen(
            [sys.executable, "-m", "gunicorn", "slowapp:app",
             "-b", "127.0.0.1:0", "--timeout", "1", *extra_args],
            cwd=work, stdout=log_file, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self._stop, proc)
        started = time.monotonic()
        while time.monotonic() - started < 30:
            match = re.search(r"Listening at: http://127\.0\.0\.1:(\d+)", self._log(log_path))
            if match:
                return proc, int(match.group(1)), log_path
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        self.fail("gunicorn не начал слушать за 30 с: " + self._log(log_path)[-1500:])

    @staticmethod
    def _log(log_path):
        try:
            return log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    @staticmethod
    def _stop(proc):
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()

    def test_two_second_request_is_served_under_a_one_second_worker_timeout(self):
        proc, port, log_path = self._run([])
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=20) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"slow-ok")
        except Exception as exc:  # noqa: BLE001 - в сообщении нужен лог воркера
            self.fail(f"запрос не обслужен: {exc!r}\n" + self._log(log_path)[-1500:])
        output = self._log(log_path)
        self.assertIn("Using worker: gthread", output)
        self.assertNotIn("WORKER TIMEOUT", output)

    def test_sync_worker_under_the_same_timeout_is_killed(self):
        # Контроль: тест выше падал бы и без фикса — значит, он ловит именно sync-воркер.
        _, port, _ = self._run(["--threads", "1", "-k", "sync"])
        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=20)


if __name__ == "__main__":
    unittest.main()
