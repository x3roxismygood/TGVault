"""Wire format for opaque blocks sealed by the browser. No client keys here."""

import re
import secrets
import time
import uuid

from aiohttp import web

from .catalog import BLOCK, meta, set_meta

# X-Wing ciphertext, AES-GCM IV and tag. One complete frame per Cloudreve part.
OVERHEAD = 1120 + 12 + 16
KEY_ID = re.compile("[0-9a-f]{64}")
CONTEXT = re.compile(r"v1\.([0-9]+)\.([0-9a-f]{64})\.([0-9a-f]{32})")


def context(size, recipient):
    return f"v1.{size}.{recipient}.{uuid.uuid4().hex}"


def protected(db, key):
    row = db.execute("SELECT context FROM td_private WHERE key=?", (key,)).fetchone()
    return row[0] if row else ""


def validate(db, token, length):
    match = CONTEXT.fullmatch(token)
    if (
        not match
        or match[2] != meta(db, "recipient", "")
        or int(match[1]) != length - OVERHEAD
        or length > BLOCK + OVERHEAD
    ):
        raise ValueError("Bloque privado inválido o clave incorrecta")
    return int(match[1])


class Preferences:
    """A settings visit authorizes these preferences for ten minutes."""

    def __init__(self, db):
        self.db = db
        self.grants = {}

    def authorize(self, response, access, secure):
        now = time.time()
        self.grants = {k: v for k, v in self.grants.items() if v[1] > now}
        grant = secrets.token_urlsafe(32)
        self.grants[grant] = (access, now + 600)
        response.set_cookie(
            "tgv_preference",
            grant,
            httponly=True,
            secure=secure,
            samesite="Strict",
            max_age=600,
            path="/api/ui/privacy",
        )

    def require_access(self, request):
        grant = self.grants.get(request.cookies.get("tgv_preference"))
        if (
            request.headers.get("X-TGV-Preference") != "1"
            or not grant
            or grant[1] <= time.time()
            or not self.db.execute(
                "SELECT 1 FROM td_sessions WHERE access=? AND deadline>unixepoch() AND expires>unixepoch()",
                (grant[0],),
            ).fetchone()
        ):
            raise web.HTTPUnauthorized()

    async def handle(self, request):
        self.require_access(request)
        if request.method == "PUT":
            if not request.content_length or request.content_length > 512:
                raise web.HTTPBadRequest()
            data = await request.json()
            if not isinstance(data, dict):
                raise web.HTTPBadRequest()
            if "index_sync" in data:
                if len(data) != 1 or not isinstance(data["index_sync"], bool):
                    raise web.HTTPBadRequest()
                with self.db:
                    set_meta(self.db, "index_sync", int(data["index_sync"]))
            else:
                self.set_recipient(data)
        return web.json_response(
            {
                "recipient": meta(self.db, "recipient", ""),
                "index_sync": meta(self.db, "index_sync", "1") == "1",
                "index_time": int(meta(self.db, "index_time", 0)),
                "index_error": meta(self.db, "index_error", ""),
            },
            headers={"Cache-Control": "no-store"},
        )

    def set_recipient(self, data):
        current = meta(self.db, "recipient", "")
        recipient = data.get("recipient")
        if not isinstance(recipient, str) or (
            recipient and not KEY_ID.fullmatch(recipient)
        ):
            raise web.HTTPBadRequest()
        if data.get("previous") != current or (
            recipient and current and current != recipient
        ):
            raise web.HTTPConflict()
        if self.db.execute("SELECT 1 FROM td_uploads LIMIT 1").fetchone():
            raise web.HTTPConflict(text="Termina o cancela las subidas pendientes.")
        with self.db:
            set_meta(self.db, "recipient", recipient)
