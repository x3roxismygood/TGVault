import asyncio
import base64
import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections import deque
from contextlib import closing
from pathlib import Path

from aiohttp import web
from cryptography.exceptions import InvalidTag
from telethon import errors

from . import bootstrap, indexes
from .account import factor
from .backup import recovery_header
from .catalog import DB_NAME, LEGACY_SCHEME, SCHEMA, meta, open_db, set_meta
from .database import DB_ERRORS
from .gateway import Gateway
from .i18n import LANGUAGES
from .link import Link
from .network import Network
from .privacy import HTTPS, Preferences
from .telegram import WAITS, Telegram, bind, cooldown, sync_index
from .tgvault import BRAND, DESIGN, Account, listen_address, setup

ROOT = Path(__file__).parent
COOKIE = "tgv_install"
PREFS = ("index_sync", "verify_upload", "verify_download", "auto_update")
START = """(()=>{const ticket=location.hash.slice(1);history.replaceState(null,"","/setup");
import("/setup/app.js").then(({start})=>start(ticket))})()"""
CSP = (
    "default-src 'none'; script-src 'self' 'sha256-"
    + base64.b64encode(hashlib.sha256(START.encode()).digest()).decode()
    + "'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def normal_session(db, secure):
    account = Account(db)
    sid = secrets.token_hex(16)
    theme = meta(db, "theme", "auto")
    settings = {} if theme == "auto" else {"preferred_dark_mode": theme == "dark"}
    response = web.json_response(
        {
            "session": {
                "user": account.user(),
                "token": account.session(sid=sid),
                "settings": settings,
            },
            "storage": LEGACY_SCHEME + "_session",
        },
        headers={"Cache-Control": "no-store"},
    )
    account.avatar_cookie(response, sid, secure)
    return response


class Wizard(Account):
    def __init__(self, home):
        self.home = home
        self.root = home / "instance"
        host, port = listen_address()
        self.site = os.getenv("TD_SITE", f"http://127.0.0.1:{port}")
        with closing(sqlite3.connect(":memory:")) as tmp:
            tmp.executescript(SCHEMA)
            set_meta(tmp, "site", self.site)
            self.network = Network(tmp, host, port)
        self.lock = asyncio.Lock()
        self.login_lock = asyncio.Lock()
        self.failures = {}
        self.attempts = deque()
        self.grant = None
        self.expiry = 0
        self.done = asyncio.Event()
        self.db = self.link = None
        self.records = []
        self.loaded = False
        self.progress = None
        self.enrollment = {}
        if self.root.exists():
            if not (self.root / DB_NAME).is_file():
                raise ValueError("Instalación incompleta. Revisa los datos locales")
            self.open()
            if not meta(self.db, "setup_stage") or not meta(self.db, "password"):
                self.db.close()
                raise ValueError("Esta instalación ya está configurada")

    def open(self):
        self.db = open_db(self.root)
        if meta(self.db, "setup_kind") == "restore" and meta(
            self.db, "setup_stage"
        ) in ("api", "restore"):
            with self.db:
                if meta(self.db, "index_message") and meta(self.db, "index_id"):
                    set_meta(self.db, "setup_stage", "security")
                elif meta(self.db, "restore_pending"):
                    set_meta(self.db, "setup_stage", "restore")
        self.gw = Gateway(self.root, self.db, None)
        self.privacy = Preferences(self.db)
        self.link = Link(self.root, self.db)

    def valid(self, req):
        return bool(
            self.grant
            and self.expiry > time.monotonic()
            and secrets.compare_digest(
                self.grant, bootstrap.digest(req.cookies.get(COOKIE, ""))
            )
        )

    def issue(self, req):
        token = secrets.token_urlsafe(32)
        self.grant = bootstrap.digest(token)
        self.expiry = time.monotonic() + 1800
        response = web.json_response(self.state())
        response.set_cookie(
            COOKIE,
            token,
            httponly=True,
            secure=req[HTTPS],
            samesite="Strict",
            path="/setup",
            max_age=1800,
        )
        return response

    def state(self):
        if not self.db:
            return {"stage": "admin"}
        stage = meta(self.db, "setup_stage")
        link = self.link.state()
        if not self.link.account or stage == "api":
            stage = link["stage"]
        return {
            **link,
            "stage": stage,
            "username": meta(self.db, "username"),
            "factor": bool(meta(self.db, "totp")),
            "name": meta(self.db, "index_name"),
            "id": meta(self.db, "index_id"),
            "mode": meta(self.db, "mode"),
            "restored": bool(meta(self.db, "index_message"))
            and meta(self.db, "setup_kind") == "restore",
            "delete": json.loads(meta(self.db, "setup_delete", "null")),
            "databases": self.records,
            "loaded": self.loaded,
            "autoStart": os.getenv("TD_INSTALLATION") == "windows",
            "preferences": {
                k: meta(self.db, k, "0" if k == "auto_update" else "1") == "1"
                for k in PREFS
            },
            "language": meta(self.db, "language", "es-ES"),
            "theme": meta(self.db, "theme", "auto"),
        }

    async def close(self):
        if self.link:
            await self.link.close()
        if self.db:
            self.db.close()

    @web.middleware
    async def guard(self, request, handler):
        req = request
        try:
            local, secure = self.network.check(req)
            req[HTTPS] = secure
            if not local and not secure:
                raise web.HTTPForbidden()
            if req.method == "POST" and (
                not req.headers.get("Origin") or req.headers.get("X-TGV-Setup") != "1"
            ):
                raise web.HTTPForbidden()
            response = await handler(req)
        except web.HTTPException as exc:
            response = web.Response(
                status=exc.status,
                headers={"Location": exc.location}
                if isinstance(exc, web.HTTPMove)
                else None,
            )
        except WAITS as exc:
            cooldown(self.db, exc)
            response = web.json_response(
                {"error": "wait", "wait": exc.seconds}, status=429
            )
        except errors.ApiIdInvalidError:
            await self.link.close()
            self.link.stage = "api"
            response = web.json_response({"error": "badApi"}, status=400)
        except (OSError, errors.RPCError):
            response = web.json_response({"error": "offline"}, status=503)
        except (
            InvalidTag,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            *DB_ERRORS,
        ):
            response = web.json_response({"error": "invalid"}, status=400)
        response.headers.update(
            {
                "Cache-Control": "private, no-store",
                "Content-Security-Policy": CSP,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            }
        )
        if req.get(HTTPS):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    async def static(self, req):
        path = req.path
        if path == "/api/v4/site/ping":
            return web.json_response({"setup": True})
        if path == "/setup":
            html = (
                (ROOT / "setup.html")
                .read_text(encoding="utf-8")
                .replace("{start}", START)
            )
            return web.Response(text=html, content_type="text/html")
        if path in ("/setup/app.js", "/setup/style.css"):
            script = path.endswith(".js")
            return web.FileResponse(
                ROOT / ("setup.js" if script else "setup.css"),
                headers={"Content-Type": "text/javascript" if script else "text/css"},
            )
        if path.lstrip("/") in BRAND:
            return web.FileResponse(DESIGN / BRAND[path.lstrip("/")])
        if path.startswith("/setup/lang/") and path.split("/")[-1] in LANGUAGES:
            return web.json_response(LANGUAGES[path.split("/")[-1]])
        if path.startswith("/api/"):
            raise web.HTTPNotFound()
        raise web.HTTPFound("/setup")

    def limit(self):
        now = time.monotonic()
        while self.attempts and self.attempts[0] < now - 60:
            self.attempts.popleft()
        if len(self.attempts) >= 10:
            raise web.HTTPTooManyRequests()
        self.attempts.append(now)

    async def post(self, req):
        if self.done.is_set():
            raise web.HTTPGone()
        action = req.match_info["action"]
        if action == "progress" and self.valid(req):
            return web.json_response({"progress": self.progress})
        async with self.lock:
            if self.done.is_set():
                raise web.HTTPGone()
            if action == "state":
                if self.valid(req):
                    return web.json_response(self.state())
                return web.json_response({"stage": "login" if self.db else "ticket"})
            if action != "unlock":
                if (
                    not req.content_length
                    or req.content_length > 16384
                    or req.content_type != "application/json"
                ):
                    raise web.HTTPBadRequest()
                data = await req.json()
                if not isinstance(data, dict):
                    raise web.HTTPBadRequest()
            if action == "claim":
                self.limit()
                if self.db or not bootstrap.consume(self.home, data["ticket"]):
                    raise web.HTTPForbidden()
                return self.issue(req)
            if action == "login" and self.db:
                if not await self.check_password(
                    req, data["username"], data["password"], data.get("code", "")
                ):
                    raise web.HTTPForbidden()
                await self.link.cancel()
                self.enrollment.clear()
                return self.issue(req)
            if not self.valid(req):
                raise web.HTTPUnauthorized()
            if not self.db:
                if (
                    action != "admin"
                    or data["password"] != data["repeat"]
                    or data["language"] not in LANGUAGES
                    or data["theme"] not in ("light", "dark", "auto")
                ):
                    raise web.HTTPBadRequest()
                await setup(
                    self.home,
                    data["username"],
                    data["password"],
                    self.site,
                    onboarding=True,
                )
                self.open()
                with self.db:
                    set_meta(self.db, "language", data["language"])
                    set_meta(self.db, "theme", data["theme"])
                    set_meta(self.db, "index_sync", 1)
                return self.issue(req)
            if action in ("enroll", "enable"):
                self.limit()
                return web.json_response(
                    factor(
                        self.gw,
                        self.enrollment,
                        self.grant,
                        action,
                        data.get("code", ""),
                    )
                )
            if action in (
                "api",
                "qr",
                "phone",
                "code",
                "password",
                "resume",
                "cancel",
                "unlink",
            ):
                if action in ("code", "password", "phone", "api", "qr"):
                    self.limit()
                if (
                    action in ("api", "unlink")
                    and meta(self.db, "setup_stage") != "api"
                ):
                    raise web.HTTPConflict()
                if action in ("api", "unlink"):
                    self.records = []
                    self.loaded = False
                async with asyncio.timeout(45):
                    await self.link.step(action, data)
                return web.json_response(self.state())
            if not self.link.account:
                raise web.HTTPConflict()
            if self.link.state()["wait"]:
                return web.json_response(
                    {"error": "wait", "wait": self.link.state()["wait"]}, status=429
                )
            if action == "unlock":
                return await self.restore(req)
            return await self.configure(req, action, data)

    async def restore(self, req):
        if meta(self.db, "setup_stage") != "restore":
            raise web.HTTPConflict()
        if not req.can_read_body:
            archive, _ = await asyncio.to_thread(
                recovery_header, self.root / "restore.tgv"
            )
            return web.Response(body=archive, content_type="application/octet-stream")
        record = json.loads(meta(self.db, "setup_record"))
        msg = await indexes.unchanged(self.link.client, self.link.account.id, record)
        indexes.unlock(
            self.root,
            self.db,
            msg,
            await indexes.recovery_body(req, self.root / "restore.tgv"),
        )
        with self.db:
            set_meta(self.db, "setup_stage", "security")
        return web.json_response(self.state())

    async def configure(self, req, action, data):
        db = self.db
        stage = meta(db, "setup_stage")
        owner = self.link.account.id
        if (
            action == "back"
            and stage == "restore"
            and meta(db, "restore_pending")
            and not meta(db, "index_id")
        ):
            with db:
                db.execute("""DELETE FROM td_meta WHERE name IN ('setup_record','setup_kind','restore_pending',
                    'index_name','index_document','index_remote_name','index_size','owner')""")
                set_meta(db, "setup_stage", "api")
            (self.root / "restore.tgv").unlink(missing_ok=True)
            self.loaded = False
            self.records = []
        elif action == "search" and stage == "api":
            self.loaded = False
            self.records = []
            self.records = [
                indexes.describe(msg)
                for msg in await indexes.discover(self.link.client, owner)
            ]
            self.loaded = True
        elif action in ("new", "restore") and stage == "api" and self.loaded:
            await self.choose(action, data, owner)
        elif (
            stage == "security"
            and action in ("challenge", "proof")
            and meta(db, "setup_kind") == "new"
        ):
            origin = req.headers["Origin"]
            if action == "challenge":
                if (
                    data["action"] != "activate"
                    or data["mode"] == "standard"
                    or not data["method"]
                ):
                    raise web.HTTPBadRequest()
                return web.json_response(
                    self.privacy.challenge(self.grant, data, origin)
                )
            self.privacy.finish(self.gw, self.grant, data, origin)
        elif stage in ("security", "summary") and action == "preferences":
            if meta(db, "mode") != data["mode"] or any(
                type(data[k]) is not bool for k in PREFS
            ):
                raise web.HTTPConflict()
            if (
                meta(db, "setup_delete")
                and data.get("keep") is not True
                and not data["index_sync"]
            ):
                raise web.HTTPConflict()
            with db:
                if data.get("keep") is True:
                    db.execute("DELETE FROM td_meta WHERE name='setup_delete'")
                for k in PREFS:
                    set_meta(db, k, int(data[k]))
                set_meta(db, "setup_stage", "summary")
        elif stage == "summary" and action == "finish":
            return await self.finish(req, owner, data)
        else:
            raise web.HTTPConflict()
        return web.json_response(self.state())

    async def choose(self, action, data, owner):
        selected = next(
            (m for m in self.records if m["message"] == data.get("message")), None
        )
        db = self.db
        if action == "restore":
            if not selected:
                raise web.HTTPBadRequest()
            msg = await indexes.unchanged(self.link.client, owner, selected)

            async def progress(done, total):
                self.progress = [done, total]

            bind(db, owner)
            with db:
                set_meta(db, "setup_record", json.dumps(selected))
                set_meta(db, "setup_kind", "restore")
            try:
                self.progress = [0, selected["size"]]
                standard = await indexes.download(
                    self.root, db, self.link.client, msg, progress
                )
            finally:
                self.progress = None
            with db:
                set_meta(db, "setup_stage", "security" if standard else "restore")
        else:
            name = indexes.filename(data["name"])
            if any(name.casefold() == m["name"].casefold() for m in self.records):
                raise web.HTTPConflict(reason="duplicateName")
            delete = data.get("delete") is True
            if delete and (
                not selected or data.get("confirmation") != selected["name"]
            ):
                raise web.HTTPForbidden()
            bind(db, owner)
            with db:
                set_meta(db, "setup_kind", "new")
                set_meta(db, "index_name", name)
                set_meta(db, "index_id", secrets.token_hex(16))
                if delete:
                    set_meta(db, "setup_delete", json.dumps(selected))
                set_meta(db, "setup_stage", "security")

    async def finish(self, req, owner, data):
        db = self.db
        me = await self.link.client.get_me()
        if (
            not me
            or me.id != owner
            or str(owner) != meta(db, "owner")
            or not meta(db, "password")
            or not meta(db, "index_id")
            or meta(db, "restore_pending")
            or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
        ):
            raise web.HTTPConflict()
        old = json.loads(meta(db, "setup_delete", "null"))
        if old and data.get("confirm") != old["name"]:
            raise web.HTTPForbidden()
        if meta(db, "setup_kind") == "new" and meta(db, "index_sync") == "1":
            self.gw.remote = Telegram(self.link.client, owner, db)
            await sync_index(self.gw)
            if not meta(db, "index_message"):
                raise web.HTTPConflict()
        if old:
            await indexes.confirm_saved(self.link.client, owner, db)
            await indexes.remove(self.link.client, owner, old, db)
        with db:
            db.execute("DELETE FROM td_meta WHERE name LIKE 'setup!_%' ESCAPE '!'")
        response = normal_session(db, req[HTTPS])
        response.del_cookie(COOKIE, path="/setup")
        self.grant = None
        self.done.set()
        return response

    def app(self):
        app = web.Application(
            middlewares=[self.guard], client_max_size=32 * 1024**2 + 128
        )
        app.router.add_post("/setup/{action}", self.post)
        app.router.add_get("/{path:.*}", self.static)
        return app


async def run(home, launch):
    bootstrap.provision(home)
    wizard = Wizard(home)
    runner = web.AppRunner(wizard.app(), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, *listen_address()).start()
        if launch:
            import webbrowser

            await asyncio.to_thread(webbrowser.open, bootstrap.issue(home))
        await wizard.done.wait()
    finally:
        await runner.cleanup()
        await wizard.close()
