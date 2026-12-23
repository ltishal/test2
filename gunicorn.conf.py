"""Gunicorn settings that are read without any flag on the command line.

Alpha 6.4.7. The log of the Railway deploy showed

    Using worker: sync
    [CRITICAL] WORKER TIMEOUT (pid:4)
    [ERROR] Error handling request POST /api/state

and the traceback ended in client.chat.completions.create(): /api/state in fallback mode
waits for the extraction answer of the model, and the sync worker was killed after 30
seconds (gunicorn's default timeout) right in the middle of the call - the player got
HTTP 500. Procfile and railway.json both say ``--threads 8 --timeout 300``, but the
running command did not carry them: with them gunicorn prints "Using worker: gthread",
the log said "sync". A start command set in the Railway dashboard (or picked by the
builder itself) wins over the repository settings, so the flags there were never seen.

A ``gunicorn.conf.py`` in the working directory is read by any gunicorn command line
that has no ``-c``, so the settings below apply even when the start command comes from
outside the repository (the command line still wins over this file where they overlap).

threads > 1 switches gunicorn to the gthread worker: its main loop notifies the arbiter
while worker threads are busy, so a long model call no longer looks like a dead worker.
"""
import os


def _seconds(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


# app.py: LLM_TIMEOUT bounds one model call, LLM_QUEUE_TIMEOUT - waiting for a free LLM slot.
_LLM_TIMEOUT = _seconds("LLM_TIMEOUT", 300)
_LLM_QUEUE_TIMEOUT = _seconds("LLM_QUEUE_TIMEOUT", 120)

bind = "0.0.0.0:%s" % os.environ.get("PORT", "8080")
# One worker: the LLM slot and the API budget live in process memory, a second worker
# would double both (app.py, LLM_MAX_CONCURRENT).
workers = 1
threads = 8
worker_class = "gthread"
# One /api/state commit in fallback mode: wait for a slot, then two extraction attempts
# (_fetch_state_delta) - each up to LLM_TIMEOUT. 780 s by default, 60 s short of that sum.
timeout = int(2 * _LLM_TIMEOUT + _LLM_QUEUE_TIMEOUT + 60)
graceful_timeout = 30
keepalive = 5
