"""Serve the TGVault web interface and API."""

import asyncio
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import time
import uuid
import zipfile
from collections import deque
from contextlib import asynccontextmanager, closing, suppress
from datetime import UTC, datetime
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pyvips
from aiohttp import web
from cryptography.exceptions import InvalidTag

from .about import About
from .account import factor, replace_codes, verify_factor
from .backup import (
    SQLITE,
    decrypt_index,
    file_hash,
    install_index,
    recovery_header,
    restore_index,
    sealed_header,
)
from .browser import (
    FRONTEND,
    LOCALES,
    UPDATE_PAGE,
    asset_prefix,
    read_asset,
    refresh_ui,
    render_page,
)
from .catalog import (
    BLOCK,
    child,
    configure,
    copy_index,
    create,
    meta,
    node,
    open_db,
    set_meta,
)
from .catalogs import Catalogs
from .compat import HOME_ROUTES, WEB
from .database import DB_ERRORS, INTEGRITY_ERRORS
from .files import (
    EXTS,
    ICONS,
    VIEWERS,
    change,
    client_scheme,
    create_session,
    describe,
    flags,
    listing,
    resolve,
    timestamp,
    upload,
)
from .gateway import Gateway, sha
from .i18n import LANGUAGES, error_message, label, language
from .network import LOCAL, NETWORK, Network
from .privacy import (
    HTTPS,
    OVERHEAD,
    SAFE,
    Preferences,
    context,
    overhead,
    protected,
    validate,
)
from .transfers import Download

DEFAULT_PORT = 5212
DESCRIPTION = "Tus archivos en Telegram"
DESIGN = WEB.parents[2] / "Design"
SIDEBAR = Path(__file__).with_name("sidebar.html").read_text(encoding="utf-8")
CLIENT = Path(__file__).with_name("vault.js").read_bytes()
WORKER = Path(__file__).with_name("vault-worker.js").read_bytes()
BRAND = {
    "brand/light.svg": "horizontal-transparente-para-fondo-claro.svg",
    "brand/dark.svg": "horizontal-transparente-para-fondo-oscuro.svg",
    "brand/favicon.ico": "favicon.ico",
    "brand/192.png": "icono-app-192.png",
    "brand/512.png": "icono-app-512.png",
}


def theme(dark):
    """Site theme options. Leave layout and controls to the client."""
    background = "#171A1F" if dark else "#FFFFFF"
    return {
        "typography": {"fontFamily": "Helvetica, Arial, sans-serif"},
        "palette": {
            "primary": {"main": "#199DE3", "contrastText": "#171A1F"},
            "background": {"default": background, "paper": background},
            "grey": {"100": "#F4F5F7", "900": "#20242B"},
            "text": {
                "primary": "#FFFFFF" if dark else "#171A1F",
                "secondary": "#A7AEBA" if dark else "#5C6370",
            },
            "divider": "#323842" if dark else "#DDE0E5",
            "error": {"main": "#FF7B72" if dark else "#C62828"},
            "success": {"main": "#57C98A" if dark else "#1B7F4B"},
        },
    }


THEMES = json.dumps({"tgvault": {"light": theme(False), "dark": theme(True)}})


def derive(password, salt):
    return hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=2**15,
        r=8,
        p=3,
        maxmem=64 * 1024**2,
    ).hex()


def credentials(db, username, password, site):
    if not re.fullmatch(r"[\w.+-]{1,64}", username):
        raise ValueError(
            "El usuario admite hasta 64 letras, números, puntos, guiones y signos +"
        )
    if not 12 <= len(password) <= 256:
        raise ValueError("Usa una contraseña de 12 a 256 caracteres")
    u = urlsplit(site)
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or u.username
        or u.password
        or u.query
        or u.fragment
        or u.path not in ("", "/")
        or any(c.isspace() for c in site)
    ):
        raise ValueError(
            "Indica la URL pública con protocolo, sin rutas ni credenciales"
        )
    salt = secrets.token_hex(16)
    with db:
        set_meta(db, "salt", salt)
        set_meta(db, "password", derive(password, salt))
        set_meta(db, "username", username.casefold())
        set_meta(db, "site", site.rstrip("/"))
        set_meta(db, "instance", secrets.token_hex(16))
        db.execute("DELETE FROM td_sessions")


async def setup(
    home,
    username,
    password,
    site,
    source=None,
    *,
    restore=None,
    master_key=None,
    onboarding=False,
):
    if (home / "instance").exists():
        raise ValueError("Ya existe una instancia. Se ha conservado")
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        root = Path(tmp) / "init"
        root.mkdir()
        direct = bool(restore and master_key)
        if restore and not direct:
            with restore.open("rb") as f:
                direct = f.read(len(SQLITE)) == SQLITE
        if direct:
            restored = await restore_index(root, restore, master_key)
        elif source:
            copy_index(source, root)
        with closing(open_db(root)) as db:
            if direct:
                if (
                    not meta(db, "owner")
                    or not meta(db, "index_id")
                    or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                ):
                    raise ValueError("La base de datos de la copia no es válida")
                set_meta(db, "index_restore", restored)
            else:
                configure(db, site)
                set_meta(db, "mode", "standard")
            if restore and not direct:
                shutil.copyfile(restore, root / "restore.tgv")
                set_meta(
                    db,
                    "restore_pending",
                    json.dumps([None, None, 0, file_hash(root / "restore.tgv")]),
                )
            credentials(db, username, password, site)
            if onboarding:
                with db:
                    set_meta(db, "setup_stage", "api")
                    set_meta(db, "index_sync", 0)
        root.rename(home / "instance")


def reply(data=None, code=0, msg=""):
    return web.json_response(
        {"code": code, "data": data, "msg": error_message(msg)},
        headers={"Cache-Control": "no-store"},
    )


def private(obj):
    return web.json_response(obj, headers={"Cache-Control": "private, no-store"})


def profile_photo(body):
    try:
        image = pyvips.Image.pngload_buffer(
            body, access="sequential", fail_on="warning"
        )
        if image.width > 4096 or image.width != image.height:
            raise ValueError("Recorta una foto cuadrada de hasta 4096 píxeles")
        photo = image.thumbnail_image(400, size="down").colourspace("srgb")
        if not photo.hasalpha():
            photo = photo.addalpha()
        return photo.pngsave_buffer(keep="none", bitdepth=8)
    except pyvips.Error as exc:
        raise ValueError("La foto no es válida") from exc


class Account:
    def __init__(self, db):
        self.db = db

    def user(self):
        username = meta(self.db, "username")
        return {
            "id": "owner",
            "username": username,
            "nickname": meta(self.db, "nick", username),
            "status": "active",
            "created_at": timestamp(1),
            "language": meta(self.db, "language", "es-ES"),
            "group": {
                "id": "personal",
                "name": label("personal"),
                "permission": flags(12),
                "trash_retention": 0,
            },
            "pined": json.loads(meta(self.db, "pins", "[]")),
            "disable_view_sync": True,
        }

    def avatar_cookie(self, response, sid, secure):
        # El navegador solicita las imágenes sin la cabecera Authorization.
        response.set_cookie(
            "tgv_avatar",
            sha(("avatar/" + sid).encode()),
            path="/api/v4/user/avatar/owner",
            httponly=True,
            secure=secure,
            samesite="Strict",
            max_age=604800,
        )

    def session(self, previous=None, *, sid=None):
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = int(time.time())
        with self.db:
            self.db.execute("DELETE FROM td_sessions WHERE expires<=unixepoch()")
            values = (
                sha(access.encode()),
                sha(refresh.encode()),
                now + 1800,
                now + 604800,
            )
            if sid is not None:
                self.db.execute(
                    "INSERT INTO td_sessions(access,refresh,deadline,expires) VALUES(?,?,?,?)",
                    values,
                )
                self.db.execute(
                    "INSERT INTO td_session_ids(access,sid) VALUES(?,?)",
                    (values[0], sid),
                )
                self.db.execute("INSERT INTO td_logins VALUES(?,?,?)", (sid, now, now))
                self.db.execute(
                    "DELETE FROM td_logins WHERE sid NOT IN (SELECT sid FROM td_session_ids)"
                )
            elif not self.db.execute(
                "UPDATE td_sessions SET access=?,refresh=?,deadline=?,expires=? WHERE refresh=? AND expires>unixepoch()",
                (*values, previous),
            ).rowcount:
                return None
        return {
            "access_token": access,
            "refresh_token": refresh,
            "access_expires": timestamp(now + 1800),
            "refresh_expires": timestamp(now + 604800),
        }

    async def check_password(
        self, req, username, password, code="", *, require_totp=False
    ):
        async with self.login_lock:
            now = time.monotonic()
            ip = self.network.remote(req)
            self.failures = {
                k: v for k, v in self.failures.items() if v and v[-1] > now - 60
            }
            failures = self.failures.setdefault(ip, deque())
            while failures and failures[0] <= now - 60:
                failures.popleft()
            if len(failures) >= 8:
                raise web.HTTPTooManyRequests()
            candidate = await asyncio.to_thread(derive, password, meta(self.db, "salt"))
            if (
                not hmac.compare_digest(candidate, meta(self.db, "password"))
                or username.strip().casefold() != meta(self.db, "username")
                or not verify_factor(self.gw, code, require_totp=require_totp)
            ):
                failures.append(now)
                return False
            del self.failures[ip]
            return True


class UI(Account):
    def __init__(self, gw, assets):
        self.gw, self.db, self.assets = gw, gw.db, assets
        self.login_lock = asyncio.Lock()
        self.failures = {}
        self.network = Network(self.db, *listen_address())
        self.catalogs = Catalogs(self)
        self.about = About(gw)
        self.links = {}
        self.downloads = {}
        self.legacy_transfers = 0
        self.privacy = Preferences(self.db)
        self.site = meta(self.db, "site")
        self.prefix = asset_prefix(WEB)
        self.index, self.version = render_page(
            assets.read("index.html"), self.prefix, SIDEBAR, DESCRIPTION, CLIENT
        )
        hashes = [
            "'sha256-"
            + base64.b64encode(
                hashlib.sha256(script.replace(b"\r\n", b"\n")).digest()
            ).decode()
            + "'"
            for script in re.findall(rb"<script>(.*?)</script>", self.index, re.DOTALL)
        ]
        self.policy = (
            "frame-ancestors 'none'; base-uri 'self'; object-src 'none'; "
            "form-action 'self'; worker-src 'self' blob:; script-src 'self' "
            + " ".join(hashes)
        )
        if not meta(self.db, "password"):
            raise ValueError("Ejecuta web-setup para configurar la cuenta web local")

    async def security_headers(self, request, response):
        if request.get(HTTPS) and not request.get(LOCAL):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if response.content_type == "text/html":
            viewer = request.path == "/pdfviewer.html"
            policy = self.policy
            if viewer:
                policy = policy.replace(
                    "frame-ancestors 'none'", "frame-ancestors 'self'"
                )
            response.headers.setdefault(
                "X-Frame-Options", "SAMEORIGIN" if viewer else "DENY"
            )
            response.headers.setdefault("Content-Security-Policy", policy)

    @web.middleware
    async def guard(self, request, handler):
        if self.catalogs.exclusive:
            raise web.HTTPServiceUnavailable()
        self.catalogs.requests += 1
        try:
            return await self.authorize(request, handler)
        finally:
            self.catalogs.requests -= 1

    async def authorize(self, request, handler):
        req = request
        locale = req.headers.get("X-TGV-Language")
        if locale not in LANGUAGES:
            locale = meta(self.db, "language", "es-ES")
        language.set(locale if locale in LANGUAGES else "es-ES")
        local, https = self.network.check(req)
        req[SAFE] = local or https
        req[HTTPS] = https
        mode = meta(self.db, "mode", "standard")
        if not https and (
            mode in ("maximum", "enhanced") or meta(self.db, "recipient")
        ):
            if not local:
                raise web.HTTPForbidden(text=label("https"))
            if not self.network.external and meta(self.db, "https_" + mode) == "1":
                if req.method == "GET" and "text/html" in req.headers.get("Accept", ""):
                    raise web.HTTPTemporaryRedirect(
                        self.network.local_url + req.path_qs
                    )
                raise web.HTTPForbidden(text=label("httpsRequired"))
        if (
            meta(self.db, "restore_pending")
            and req.path.startswith("/api/v4/file")
            and req.method not in ("GET", "HEAD")
        ):
            raise web.HTTPConflict(text=label("pendingRestore"))
        # Los workers anteriores a la actualización no usan Web Locks.
        if (
            req.path.startswith(("/private/", "/api/v4/file/"))
            and req.headers.get("X-TGV-Sealed") == "1"
            and "X-TGV-Worker" not in req.headers
        ):
            self.legacy_transfers += 1
            try:
                return await handler(req)
            finally:
                self.legacy_transfers -= 1
        return await handler(req)

    async def restore(self, req):
        db = self.db
        root = self.gw.spool.parent
        if not meta(db, "restore_pending") or not meta(db, "owner"):
            raise web.HTTPConflict()
        path = root / "restore.tgv"
        message, caption, stamp, digest = json.loads(meta(db, "restore_pending"))
        self.privacy.require_access(req)
        if await asyncio.to_thread(file_hash, path) != digest:
            raise web.HTTPConflict()
        archive, length = await asyncio.to_thread(recovery_header, path)
        if not req.can_read_body:
            return web.Response(
                body=archive, headers={"Cache-Control": "private, no-store"}
            )
        # Las copias anteriores se abrían enteras en el navegador.
        if not length and len(archive) > BLOCK:
            if not req.content_length or req.content_length > len(archive):
                raise web.HTTPBadRequest()
            payload = await req.content.readexactly(req.content_length)
        else:
            payload = await req.read()
        if len(payload) < 48 or not payload.startswith(b"TGVault restore\n"):
            raise web.HTTPBadRequest()
        payload = payload[16:]
        sealed = sealed_header(archive)
        key = (
            None
            if sealed and (len(payload) == 64 if length else payload.startswith(SQLITE))
            else payload[:32]
        )
        msg = SimpleNamespace(
            chat_id=meta(db, "owner"),
            raw_text=caption,
            id=message,
            date=datetime.fromtimestamp(stamp, UTC),
            edit_date=None,
        )
        async with self.gw.policy_lock:
            self.privacy.require_access(req)
            if not meta(db, "restore_pending"):
                raise web.HTTPConflict()
            try:
                if sealed:
                    plain = payload if key is None else payload[32:]
                else:
                    plain = decrypt_index(archive, key)
                install_index(
                    root,
                    db,
                    plain,
                    key,
                    msg,
                    digest,
                    sealed=sealed,
                    archive=path,
                    length=length,
                )
                self.gw.load_key()
            except (InvalidTag, ValueError, TypeError, KeyError, *DB_ERRORS):
                raise web.HTTPBadRequest(text=label("badBackup")) from None
            self.privacy.challenges.clear()
            self.privacy.signers.clear()
            path.unlink(missing_ok=True)
        return private({})

    async def alive(self, req):
        sid = self.privacy.leases.get(req.headers.get("X-TGV-Lease"))
        if (
            not sid
            or not self.db.execute(
                "SELECT 1 FROM td_session_ids JOIN td_sessions USING(access) WHERE sid=? AND expires>unixepoch()",
                (sid,),
            ).fetchone()
        ):
            raise web.HTTPUnauthorized()
        return private({})

    async def certificate(self, req):
        self.privacy.require_access(req)
        if not req[LOCAL] or not self.network.ca:
            raise web.HTTPForbidden()
        return web.Response(
            body=self.network.ca,
            content_type="application/x-x509-ca-cert",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="TGVault-CA.crt"',
            },
        )

    async def preferences(self, req):
        sid = self.privacy.require_access(req)
        action = req.match_info["action"]
        origin = req.headers.get("Origin")
        if not origin or not req[SAFE]:
            raise web.HTTPForbidden()
        if action == "restore":
            return await self.restore(req)
        if meta(self.db, "restore_pending") and action in ("challenge", "finish"):
            raise web.HTTPConflict()
        if action == "block":
            try:
                return await self.privacy.migrate_block(req, self.gw, sid)
            except (KeyError, ValueError):
                raise web.HTTPBadRequest() from None
        if action == "lease":
            return private({"lease": self.privacy.lease(sid)})
        if not req.content_length or req.content_length > 16384:
            raise web.HTTPBadRequest()
        try:
            data = await req.json()
            if not isinstance(data, dict):
                raise web.HTTPBadRequest()
            if action in ("network", "tls"):
                if self.network.external or not req[LOCAL]:
                    raise web.HTTPForbidden()
                async with self.gw.policy_lock:
                    if not await self.recheck(req, data):
                        raise web.HTTPForbidden()
                    self.privacy.require_access(req)
                    if action == "tls":
                        mode, strict = data["mode"], data["local"]
                        if mode not in ("enhanced", "maximum") or not isinstance(
                            strict, bool
                        ):
                            raise web.HTTPBadRequest()
                        if strict and (
                            not req[HTTPS] or data["setup"] != self.network.setup
                        ):
                            raise web.HTTPForbidden()
                        if meta(self.db, "https_" + mode) == "1" and not req[HTTPS]:
                            raise web.HTTPForbidden()
                        await self.network.configure(data["setup"], mode, strict)
                    else:
                        await self.network.change(data["mode"], data.get("ranges", ""))
                    return private(await self.network.settings(req))
            if action == "migrate":
                return private(self.privacy.migration(sid, data))
            if action == "finish":
                async with self.gw.policy_lock:
                    self.privacy.require_access(req)
                    reply = self.privacy.finish(self.gw, sid, data, origin)
                    return private(reply)
            if action == "revoke":
                if data["sid"] == sid:
                    raise web.HTTPBadRequest()
                with self.db:
                    self.db.execute(
                        "DELETE FROM td_sessions WHERE access IN (SELECT access FROM td_session_ids WHERE sid=?)",
                        (data["sid"],),
                    )
                return private({})
            if action == "challenge" and data.get("action") == "unlock":
                return private(self.privacy.challenge(sid, data, origin))
            if not await self.recheck(req, data, require_totp=action == "regenerate"):
                raise web.HTTPForbidden()
            self.privacy.require_access(req)
            if action == "regenerate":
                with self.db:
                    return private({"codes": replace_codes(self.db)})
            if action == "challenge":
                return private(self.privacy.challenge(sid, data, origin))
            if action == "password":
                password = data["new_password"]
                if not 12 <= len(password) <= 256:
                    raise web.HTTPBadRequest()
                salt = secrets.token_hex(16)
                digest = await asyncio.to_thread(derive, password, salt)
                self.privacy.require_access(req)
                with self.db:
                    set_meta(self.db, "password", digest)
                    set_meta(self.db, "salt", salt)
                    self.db.execute(
                        "DELETE FROM td_sessions WHERE access NOT IN (SELECT access FROM td_session_ids WHERE sid=?)",
                        (sid,),
                    )
                    previous = self.db.execute(
                        "SELECT refresh FROM td_sessions JOIN td_session_ids USING(access) WHERE sid=?",
                        (sid,),
                    ).fetchone()[0]
                    self.privacy.grants.clear()
                    self.privacy.signers.clear()
                    self.privacy.challenges.clear()
                    self.privacy.enrollment.clear()
                    self.privacy.leases.clear()
                    token = self.session(previous)
                return private({"token": token})
            if action in ("enroll", "enable", "disable"):
                return private(
                    factor(
                        self.gw,
                        self.privacy.enrollment,
                        sid,
                        action,
                        data.get("code", ""),
                    )
                )
        except (KeyError, ValueError, TypeError, AttributeError):
            raise web.HTTPBadRequest() from None
        raise web.HTTPNotFound()

    async def recheck(self, req, data, *, require_totp=False):
        password = data.get("password")
        return isinstance(password, str) and await self.check_password(
            req,
            meta(self.db, "username"),
            password,
            data.get("code", ""),
            require_totp=require_totp,
        )

    async def api(self, req):
        path = req.match_info["path"]
        op = f"{req.method} {path}"
        key = req.headers.get("Authorization", "")
        access = sha(key[7:].encode()) if key.startswith("Bearer ") else ""
        auth = self.db.execute(
            "SELECT sid FROM td_sessions JOIN td_session_ids USING(access) WHERE access=? AND deadline>unixepoch() AND expires>unixepoch()",
            (access,),
        ).fetchone()
        if path == "user/avatar/owner" and req.method in ("GET", "HEAD"):
            headers = {"Cache-Control": "private, no-store"}
            cookie = req.cookies.get("tgv_avatar")
            if auth or (
                cookie
                and any(
                    sha(("avatar/" + sid).encode()) == cookie
                    for (sid,) in self.db.execute(
                        "SELECT sid FROM td_sessions JOIN td_session_ids USING(access) WHERE expires>unixepoch()"
                    )
                )
            ):
                photo = meta(self.db, "avatar")
                if photo:
                    return web.Response(
                        body=photo, content_type="image/png", headers=headers
                    )
            return web.FileResponse(DESIGN / BRAND["brand/192.png"], headers=headers)
        try:
            if op == "GET site/ping":
                return reply(FRONTEND["version"])
            if op.startswith("GET site/config/"):
                cfg = {
                    "title": "TGVault",
                    "instance_id": meta(self.db, "instance"),
                    "logo": "/brand/light.svg",
                    "logo_light": "/brand/dark.svg",
                    "themes": THEMES,
                    "default_theme": "tgvault",
                    "custom_html": {
                        "sidebar_bottom": "<tgvault-sidebar hidden></tgvault-sidebar>",
                    },
                    "register_enabled": False,
                    "max_batch_size": 1000,
                }
                if auth:
                    cfg["user"] = self.user()
                if path.endswith("/explorer"):
                    cfg.update(
                        file_viewers=[{"viewers": VIEWERS}],
                        thumbnail_width=400,
                        thumbnail_height=300,
                        icons=json.dumps(
                            [
                                {"icon": ICONS.get(k, k), "exts": v.split()}
                                for k, v in EXTS.items()
                            ]
                        ),
                    )
                return reply(cfg)
            if op == "GET session/prepare":
                return reply(
                    {
                        "password_enabled": True,
                        "two_factor": bool(meta(self.db, "totp")),
                    }
                )
            if op == "POST user":
                return reply(None, 403, "Registro cerrado")
            if op in (
                "POST session/token",
                "POST session/token/refresh",
                "DELETE session/token",
            ):
                if not req.content_length or req.content_length > 4096:
                    raise ValueError("Petición inválida")
                data = await req.json()
                if op == "POST session/token":
                    try:
                        valid = await self.check_password(
                            req,
                            data.get("username", ""),
                            data["password"],
                            data.get("code", ""),
                        )
                    except web.HTTPTooManyRequests:
                        return reply(
                            None, 429, "Demasiados intentos. Espera un minuto."
                        )
                    if not valid:
                        return reply(
                            None,
                            40069,
                            "Usuario, contraseña o código incorrectos"
                            if meta(self.db, "totp")
                            else "Usuario o contraseña incorrectos",
                        )
                    sid = uuid.uuid4().hex
                    result = reply(
                        {"user": self.user(), "token": self.session(sid=sid)}
                    )
                    self.avatar_cookie(result, sid, req[HTTPS])
                    return result
                refresh = sha(data["refresh_token"].encode())
                if req.method == "POST":
                    token = self.session(refresh)
                    return (
                        reply(token) if token else reply(None, 401, "Sesión caducada")
                    )
                with self.db:
                    valid = self.db.execute(
                        "DELETE FROM td_sessions WHERE refresh=? AND expires>unixepoch()",
                        (refresh,),
                    ).rowcount
                if not valid:
                    return reply(None, 401, "Sesión caducada")
                return reply("")
            if not auth:
                return reply(None, 401, "Inicia sesión")
            if not self.db.execute(
                "SELECT 1 FROM td_logins WHERE sid=? AND seen>unixepoch()-60",
                (auth[0],),
            ).fetchone():
                with self.db:
                    self.db.execute(
                        "INSERT INTO td_logins VALUES(?,unixepoch(),unixepoch()) ON CONFLICT(sid) DO UPDATE SET seen=unixepoch()",
                        (auth[0],),
                    )
            if op in ("POST file/create", "PUT file/content"):
                self.gw.editing += 1
                try:
                    result = reply(await self.files(req, op, auth[0]))
                finally:
                    self.gw.editing -= 1
            else:
                result = reply(await self.files(req, op, auth[0]))
            if op in (
                "GET user/me",
                "GET user/setting",
                "GET user/capacity",
                "PUT user/setting/avatar",
            ):
                self.avatar_cookie(result, auth[0], req[HTTPS])
            if op == "GET user/setting":
                self.privacy.authorize(result, access, req.get(HTTPS, False))
            return result
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            *INTEGRITY_ERRORS,
            OverflowError,
        ) as exc:
            message = (
                str(exc)
                if type(exc) is ValueError
                else "Petición inválida o nombre duplicado"
            )
            return reply(None, 400, message)

    async def files(self, req, op, sid):
        db = self.db
        if op in ("GET site/about", "POST site/about", "PUT site/about"):
            return await self.about.handle(req)
        if op in (
            "GET file/integrity",
            "PUT file/integrity",
            "POST file/integrity",
            "DELETE file/integrity",
        ):
            return await self.gw.integrity.handle(req, sid)
        if meta(db, "mode") in ("enhanced", "maximum") and not meta(db, "recipient"):
            raise web.HTTPConflict(text=label("missingKey"))
        if op == "GET user/me" or op == "GET user/info/owner":
            return self.user()
        if op == "PUT user/setting/avatar":
            if req.content_length == 0:
                with db:
                    db.execute("DELETE FROM td_meta WHERE name='avatar'")
                return None
            if (
                req.content_type != "image/png"
                or not req.content_length
                or req.content_length > 8 * 1024**2
            ):
                raise ValueError("Elige una imagen PNG de hasta 8 MiB")
            photo = await asyncio.to_thread(profile_photo, await req.read())
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO td_meta VALUES('avatar',?)", (photo,)
                )
            return None
        if op == "GET user/capacity":
            used = db.execute(
                "SELECT coalesce(sum(coalesce(p.size,o.size)),0) FROM td_objects o LEFT JOIN td_private p USING(key)"
            ).fetchone()[0]
            # The client expects a numeric denominator. It is not a quota.
            return {"total": 2**60, "used": used}
        if op == "GET user/setting":
            return {
                "disable_view_sync": True,
                "version_retention_enabled": False,
                "passwordless": False,
                "two_fa_enabled": bool(meta(db, "totp")),
            }
        if op == "GET file":
            return listing(db, req.query)
        if op == "GET file/info":
            return describe(
                db,
                req.query.get("id") or resolve(db, req.query["uri"]),
                True,
                scheme=client_scheme(req.query.get("uri", "")),
            )
        if op.startswith(("GET file/transfer/", "DELETE file/transfer/")):
            ticket = op.split("/")[-1]
            progress = self.downloads.get((sid, ticket))
            if not progress:
                return {"state": "preparing"}
            if req.method == "DELETE":
                progress.cancel()
            return progress.status()
        if op.startswith("GET file/upload/"):
            uid = op.split("/")[-1]
            with db:
                db.execute(
                    "UPDATE td_uploads SET touched=unixepoch() WHERE id=? AND touched<unixepoch()-60",
                    (uid,),
                )
            return self.gw.upload_progress(uid)
        if op.startswith("POST file/upload/"):
            _, _, uid, index = op.split("/")
            if not index.isascii() or not index.isdecimal() or len(index) > 16:
                raise web.HTTPBadRequest()
            with self.gw.receiving_block(uid):
                async with self.gw.slots:
                    if meta(db, "recipient") and (
                        req.headers.get("X-TGV-Sealed") != "1"
                        or not req.headers.get("X-TGV-Signature")
                    ):
                        raise web.HTTPForbidden()
                    stream = req.headers.get("X-TGV-Stream") == "1"
                    body = await req.read()
                    if meta(db, "recipient"):
                        self.privacy.check_frame(req, sid, uid, int(index), body)
                    try:
                        await upload(
                            self.gw,
                            uid,
                            int(index),
                            body,
                            req.headers.get("X-TGV-Sealed") == "1",
                        )
                    except web.HTTPServiceUnavailable:
                        if stream:
                            return {"wait": True}
                        raise
                    return self.gw.upload_progress(uid) if stream else None
        if op == "PUT file/content":
            item = resolve(db, req.query["uri"])
            async with self.gw.slots:
                row = node(db, item)
                if not row["source"] or (
                    req.query.get("previous")
                    and req.query["previous"] != describe(db, item)["primary_entity"]
                ):
                    raise ValueError("El archivo ha cambiado")
                recipient = meta(db, "recipient", "")
                previous = protected(db, row["source"])
                if previous and previous.split(".")[2] != recipient:
                    raise ValueError(
                        "Activa la clave original antes de editar el archivo privado"
                    )
                if "X-TGV-Plan" in req.headers:
                    size = int(req.headers["X-TGV-Plan"])
                    if not 0 <= size <= BLOCK:
                        raise ValueError("Tamaño fuera de límites")
                    if not recipient:
                        return ""
                    token = context(size, recipient, meta(db, "mode"))
                    self.privacy.plans[sid, item] = (
                        token,
                        row["source"],
                        time.time() + 300,
                    )
                    return token
                token = req.headers.get("X-TGV-Context", "")
                if bool(recipient) != bool(token):
                    raise ValueError("Comprueba el cifrado en Preferencias")
                body = await req.read()
                if meta(db, "recipient", "") != recipient or (
                    not token and len(body) > BLOCK
                ):
                    raise ValueError("La configuración o el tamaño no son válidos")
                if token:
                    plan = self.privacy.plans.pop((sid, item), None)
                    if (
                        not plan
                        or plan[:2] != (token, row["source"])
                        or plan[2] <= time.time()
                    ):
                        raise web.HTTPForbidden()
                    self.privacy.check_frame(req, sid, token, 0, body)
                size = validate(db, token, len(body)) if token else len(body)
                return await self.replace(
                    item,
                    body,
                    row["source"],
                    client_scheme(req.query["uri"]),
                    token,
                    size,
                )
        data = await req.json() if req.can_read_body else {}
        if op == "PUT file/upload":
            recipient = meta(db, "recipient", "")
            if req.headers.get("X-TGV-Key", "") != recipient or (
                recipient
                and (sid, req.headers.get("X-TGV-Signer")) not in self.privacy.signers
            ):
                raise ValueError(
                    "Desbloquea la clave de cifrado en Ajustes → Preferencias."
                )
            return create_session(
                db, data, recipient, client=sid, receiving=self.gw.receiving
            )
        if op == "POST file/create":
            scheme = client_scheme(data["uri"])
            parent, name = resolve(db, data["uri"], parent=True)
            if child(db, parent, name):
                raise ValueError("Nombre duplicado")
            if data["type"] == "folder":
                with db:
                    return describe(db, create(db, parent, name)["id"], scheme=scheme)
            if meta(db, "recipient"):
                raise web.HTTPForbidden(text=label("emptyEncrypted"))
            uid = create_session(
                db,
                {"uri": data["uri"], "size": 0},
                client=sid,
                receiving=self.gw.receiving,
            )["session_id"]
            await upload(self.gw, uid, 0, b"")
            return describe(db, resolve(db, data["uri"]), scheme=scheme)
        if op == "POST file/url":
            now = int(time.time())
            self.links = {k: v for k, v in self.links.items() if v[0] > now}
            urls = []
            for uri in data["uris"]:
                item = resolve(db, uri)
                row = node(db, item)
                if not row["source"] or len(self.links) > 10000:
                    raise ValueError("Documento no disponible")
                code = secrets.token_urlsafe(32)
                self.links[code] = (
                    now + 900,
                    item,
                    row["source"],
                    bool(data.get("download")),
                    sid,
                )
                # Private links must stay under this tab's service worker.
                base = "/private/" if protected(db, row["source"]) else "/content/"
                urls.append({"url": base + code})
            return {"urls": urls, "expires": timestamp(now + 900)}
        if op == "PATCH user/setting":
            with db:
                for k in ("nick", "language"):
                    if (
                        k == "language"
                        and "language" in data
                        and data[k] not in LANGUAGES
                    ):
                        raise ValueError("Petición inválida")
                    if k in data and isinstance(data[k], str):
                        set_meta(db, k, data[k][:64])
                if "new_password" in data:
                    raise ValueError("Usa web-setup desde la terminal")
            return self.user()
        if op == "PATCH file/view":
            return None
        if op in (
            "DELETE file",
            "DELETE file/upload",
            "DELETE file/trash",
            "POST file/move",
            "POST file/restore",
            "POST file/rename",
            "PATCH file/metadata",
            "PUT file/pin",
            "DELETE file/pin",
        ):
            with db:
                return change(self.gw, op, data)
        raise ValueError("Función no disponible en TGVault")

    async def replace(self, item, body, previous, scheme, token, size):
        db = self.db
        key = "data/" + uuid.uuid4().hex
        await self.gw.put(key, None, 1, body)
        with db:
            if not db.execute(
                "UPDATE entries SET source=?,size=?,updated=unixepoch() WHERE id=? AND source=?",
                (key, size, item, previous),
            ).rowcount:
                self.gw.retire(key)
            else:
                if token:
                    db.execute(
                        "INSERT INTO td_private VALUES(?,?,?)", (key, token, size)
                    )
                if not db.execute(
                    "SELECT 1 FROM entries WHERE source=?", (previous,)
                ).fetchone():
                    self.gw.retire(previous)
                return describe(db, item, scheme=scheme)
        raise ValueError("El archivo ha cambiado")

    async def download(self, req):
        link = self.links.get(req.match_info["token"])
        if not link or link[0] <= time.time():
            raise web.HTTPGone()
        _, item, key, download, sid = link
        row = self.db.execute(
            "SELECT name,size FROM entries WHERE id=? AND source=?",
            (item, key),
        ).fetchone()
        if (
            not row
            or not self.db.execute(
                "SELECT 1 FROM td_sessions JOIN td_session_ids USING(access) WHERE sid=? AND expires>unixepoch()",
                (sid,),
            ).fetchone()
        ):
            raise web.HTTPNotFound()
        mime = mimetypes.guess_type(row[0])[0] or "application/octet-stream"
        safe = (
            mime.startswith(("image/", "video/", "audio/"))
            and mime != "image/svg+xml"
            or mime == "application/pdf"
        )
        disposition = "inline" if safe and not download else "attachment"
        headers = {
            "Content-Type": mime if safe else "application/octet-stream",
            "Content-Disposition": disposition
            + "; filename*=UTF-8''"
            + quote(row[0], safe=""),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
        }
        token = protected(self.db, key)
        if token:
            if not req.get(SAFE):
                raise web.HTTPForbidden()
            if req.headers.get("X-TGV-Sealed") != "1":
                raise web.HTTPForbidden(text=label("unlock"))
            headers["X-TGV-Context"] = token
        if req.method == "GET":
            self.links[req.match_info["token"]] = (time.time() + 900, *link[1:])
        ticket = getattr(req, "query", {}).get("transfer")
        if not ticket or req.method != "GET" or not download:
            return await self.gw.read(req, key, headers)
        if not re.fullmatch(r"[a-f0-9-]{36}", ticket):
            raise web.HTTPBadRequest()
        handle = (sid, ticket)
        if handle not in self.downloads:
            now = time.monotonic()
            self.downloads = {
                k: v
                for k, v in self.downloads.items()
                if v.tasks or now - v.updated < 600
            }
            if len(self.downloads) >= 128:
                idle = next((k for k, v in self.downloads.items() if not v.tasks), None)
                if idle is None:
                    raise web.HTTPServiceUnavailable()
                del self.downloads[idle]
            self.downloads[handle] = Download(
                key, row["size"], overhead(token) if token else 0
            )
        progress = self.downloads[handle]
        if progress.key != key or progress.state == "cancelled":
            raise web.HTTPGone()
        task = asyncio.current_task()
        progress.tasks.add(task)
        try:
            return await self.gw.read(req, key, headers, progress=progress)
        finally:
            progress.tasks.discard(task)
            progress.updated = time.monotonic()

    async def static(self, req):
        name = req.match_info["name"]
        versioned = name.startswith(self.prefix)
        if versioned:
            name = "assets/" + name[len(self.prefix) :]
        elif name.startswith("assets/tgvault-"):
            name = re.sub(r"^assets/tgvault-(?:v\d+|[a-f0-9]{16})/", "assets/", name)
        if name == "brand/vault.js":
            return web.Response(
                body=CLIENT
                if req.query.get("v", self.version) == self.version
                else UPDATE_PAGE + CLIENT,
                content_type="text/javascript",
                headers={"Cache-Control": "no-cache"},
            )
        if name in BRAND:
            path = DESIGN / BRAND[name]
            headers = {"Cache-Control": "no-cache"}
            if name.endswith(".svg"):
                # Fit the supplied wordmark into the native 35px logo slot.
                svg = path.read_bytes().replace(
                    b'viewBox="0 0 372 240" width="2232" height="1440"',
                    b'viewBox="32 66 308 116" width="308" height="116"',
                    1,
                )
                return web.Response(
                    body=svg, content_type="image/svg+xml", headers=headers
                )
            return web.FileResponse(path, headers=headers)
        if name == "manifest.json":
            return web.json_response(
                {
                    "name": "TGVault",
                    "short_name": "TGVault",
                    "description": label("description"),
                    "background_color": "#171A1F",
                    "theme_color": "#171A1F",
                    "start_url": "/",
                    "display": "standalone",
                    "icons": [
                        {
                            "src": f"/brand/{size}.png",
                            "sizes": f"{size}x{size}",
                            "type": "image/png",
                        }
                        for size in (192, 512)
                    ],
                },
                headers={"Cache-Control": "no-cache"},
            )
        if name not in self.assets.NameToInfo and name not in LOCALES:
            if name.startswith(("assets/", "static/", "locales/", "api/", "brand/")):
                raise web.HTTPNotFound()
            path = req.path.rstrip("/").lower()
            if path in HOME_ROUTES:
                raise web.HTTPFound("/home")
            if path == "/settings" and req.query.get("tab") == "security":
                raise web.HTTPFound("/settings")
            name = "index.html"
        if name == "index.html":
            content = self.index
        elif name == "sw.js":
            while self.legacy_transfers:
                await asyncio.sleep(0.25)
            content = WORKER
        else:
            content = await asyncio.to_thread(
                read_asset, self.assets, name, self.prefix
            )
        mime = (
            "text/javascript"
            if name.endswith((".js", ".mjs"))
            else mimetypes.guess_type(name)[0]
        )
        return web.Response(
            body=content,
            content_type=mime or "application/octet-stream",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "public,max-age=31536000,immutable"
                if versioned
                else "no-cache",
            },
        )


def listen_address():
    host, _, port = os.getenv("TD_LISTEN", f"127.0.0.1:{DEFAULT_PORT}").rpartition(":")
    try:
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            raise ValueError
        if host.startswith("[") and host.endswith("]"):
            host = str(IPv6Address(host[1:-1]))
        elif re.fullmatch(r"[0-9.]+", host):
            host = str(ip_address(host))
        elif not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in host.split(".")
        ):
            raise ValueError
    except ValueError:
        raise ValueError(
            "TD_LISTEN debe indicar host y puerto de 1 a 65535, por ejemplo 127.0.0.1:5212 o [::1]:5212"
        ) from None
    return host, int(port)


@asynccontextmanager
async def running(root, db, remote):
    gw = Gateway(root, db, remote)
    gw.changed = asyncio.Event()
    with zipfile.ZipFile(WEB) as archive:
        ui = UI(gw, archive)
        app = web.Application(
            middlewares=[ui.guard], client_max_size=BLOCK + OVERHEAD + 1
        )
        app[NETWORK] = ui.network
        app.on_response_prepare.append(ui.security_headers)
        app.router.add_get("/api/ui/refresh", refresh_ui)
        app.router.add_get("/api/ui/privacy", ui.privacy.handle)
        app.router.add_put("/api/ui/privacy", ui.privacy.handle)
        app.router.add_get("/api/ui/privacy/alive", ui.alive)
        app.router.add_get("/api/ui/privacy/ca", ui.certificate)
        app.router.add_get("/api/ui/privacy/catalogs", ui.catalogs.handle)
        app.router.add_post("/api/ui/privacy/catalogs", ui.catalogs.handle)
        app.router.add_post("/api/ui/privacy/{action}", ui.preferences)
        app.router.add_route("*", "/api/v4/{path:.*}", ui.api)
        app.router.add_get("/content/{token}", ui.download)
        app.router.add_get("/private/{token}", ui.download)
        app.router.add_get("/{name:.*}", ui.static)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await ui.network.start(runner)
            await ui.about.start()
            renewal = asyncio.create_task(ui.network.renew(gw.policy_lock))
            try:
                yield ui.site, gw
            finally:
                renewal.cancel()
                with suppress(asyncio.CancelledError):
                    await renewal
        finally:
            await runner.cleanup()
            ui.catalogs.close()
            await ui.about.close()
            await gw.integrity.close()
            ahead = gw.ahead
            gw.clear_cache()
            if ahead:
                await asyncio.gather(ahead[2], return_exceptions=True)
