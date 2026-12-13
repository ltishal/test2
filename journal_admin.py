"""Password-protected way to get the turn journal off the server.

`saves/` is never committed and a hosted runtime gives no convenient shell, so real turns had
no way out of production and the eval corpus stayed empty. This is the exit: same Basic auth
as /admin/tokens, so there is one password to remember, not two.

    GET /admin/journal              → turns.jsonl as a download
    GET /admin/journal?summary=1    → counts only, cheap enough to check by hand
    GET /admin/journal?part=1       → the rotated previous file

Reading a large file into memory is fine here: rotation caps it at TURN_JOURNAL_MAX_BYTES
(8 MB by default), and this route is used a handful of times, not per request.
"""
import json
import os
import secrets

from flask import Response


def _headers(extra=None):
    base = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}
    base.update(extra or {})
    return base


def _authorised():
    """Same contract as the token dashboard: no password set means the route does not exist."""
    password = os.environ.get("TOKEN_ADMIN_PASSWORD", "")
    if not password:
        return None                       # 404, not 401: do not advertise the endpoint
    from flask import request
    auth = request.authorization
    if (not auth or auth.type != "basic" or auth.username != "admin"
            or not secrets.compare_digest((auth.password or "").encode(), password.encode())):
        return False
    return True


def _summarise(entries):
    """Enough to answer 'is there data, and does it look sane' without downloading anything."""
    modes, models, silent, with_effect = {}, {}, 0, 0
    for entry in entries:
        modes[entry.get("mode") or "?"] = modes.get(entry.get("mode") or "?", 0) + 1
        key = entry.get("model") or "?"
        models[key] = models.get(key, 0) + 1
        if entry.get("silent"):
            silent += 1
        if entry.get("effect"):
            with_effect += 1
    return {"turns": len(entries), "silent": silent, "with_effect": with_effect,
            "modes": modes, "models": models,
            "first": entries[0].get("ts") if entries else None,
            "last": entries[-1].get("ts") if entries else None}


def journal_view(journal):
    """Build the view function for a TurnJournal (or None when journaling is off)."""
    def view():
        state = _authorised()
        if state is None:
            return Response("Not found", 404, headers=_headers())
        if state is False:
            return Response("Authentication required", 401,
                            headers=_headers({"WWW-Authenticate": 'Basic realm="Turn journal", charset="UTF-8"'}))
        if journal is None:
            return Response("Журнал ходов выключен (TURN_JOURNAL=off).", 404, headers=_headers())

        from flask import request
        path = journal.path
        if request.args.get("part") == "1":
            path = path.with_suffix(path.suffix + ".1")
        if not path.exists():
            return Response("Журнал пуст: ещё ни одного хода. Проверьте, что играли на версии "
                            "5.4+, а не на 5.3.x — журнала там не было.", 404, headers=_headers())

        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return Response("Журнал временно недоступен.", 503, headers=_headers())

        entries = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                entries.append(parsed)

        if request.args.get("summary"):
            body = json.dumps(_summarise(entries), ensure_ascii=False, indent=2)
            return Response(body, headers=_headers({"Content-Type": "application/json; charset=utf-8"}))

        return Response(
            raw.encode("utf-8"),
            headers=_headers({"Content-Type": "application/x-ndjson; charset=utf-8",
                              "Content-Disposition": f'attachment; filename="{path.name}"'}),
        )

    view.__name__ = "journal_download"
    return view
