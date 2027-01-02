"""Selección de la base activa. Cada carpeta tiene su propia cola y claves."""

import asyncio
import secrets
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from cryptography.exceptions import InvalidTag
from telethon import errors

from . import indexes
from .backup import recovery_header, snapshot
from .catalog import configure, meta, open_db, set_meta
from .database import DB_ERRORS
from .gateway import Gateway
from .privacy import HTTPS, SAFE
from .telegram import WAITS, cooldown, save_snapshot

ACCOUNT = (
    "site",
    "username",
    "salt",
    "password",
    "totp",
    "last_otp",
    "avatar",
    "nick",
    "language",
    "network",
    "tls",
    "https_maximum",
    "https_enhanced",
    "auto_update",
    "wait_until",
    "theme",
)


def account(source, target):
    # La identidad web sigue a la instalación. No se copian sesiones ni claves de archivos.
    if meta(source, "owner") != meta(target, "owner"):
        raise ValueError("La cuenta de Telegram no coincide")
    if meta(source, "totp"):
        secret = (source.path.parent / "totp.key").read_bytes()
        from .bootstrap import atomic

        atomic(target.path.parent / "totp.key", secret)
    with target:
        for key in ACCOUNT:
            target.execute("DELETE FROM td_meta WHERE name=?", (key,))
            row = source.execute(
                "SELECT value FROM td_meta WHERE name=?", (key,)
            ).fetchone()
            if row:
                target.execute("INSERT INTO td_meta VALUES(?,?)", (key, row[0]))
        target.execute("DELETE FROM td_codes")
        target.executemany(
            "INSERT INTO td_codes VALUES(?)",
            source.execute("SELECT digest FROM td_codes"),
        )
        target.execute("DELETE FROM td_sessions")
        target.execute("DELETE FROM td_logins")


def busy(gw):
    return bool(
        gw.editing
        or gw.readers
        or gw.receiving
        or gw.writing
        or gw.ahead
        or (gw.integrity.task and not gw.integrity.task.done())
        or meta(gw.db, "restore_pending")
        or gw.db.execute("""SELECT 1 FROM td_uploads
             UNION ALL SELECT 1 FROM td_parts WHERE local IS NOT NULL LIMIT 1""").fetchone()
    )


class Catalogs:
    def __init__(self, ui):
        self.ui = ui
        self.gw = ui.gw
        self.db = ui.db
        self.root = self.db.path.parent
        self.home = (
            self.root.parent.parent
            if self.root.parent.name == "catalogs"
            else self.root.parent
        )
        self.lock = asyncio.Lock()
        self.pending = None
        self.exclusive = False
        self.requests = 0
        self.progress = None

    def close(self):
        if self.pending:
            self.pending["temp"].cleanup()
            self.pending = None

    def locals(self):
        return list(indexes.local_roots(self.home, meta(self.db, "owner")))

    async def handle(self, req):
        sid = self.ui.privacy.require_access(req)
        if req.method == "GET":
            if "progress" in req.query:
                return web.json_response(
                    {"progress": self.progress}, headers={"Cache-Control": "no-store"}
                )
            result = {
                "local": [entry for _, entry in self.locals()],
                "active": meta(self.db, "index_id"),
                "name": meta(self.db, "index_name", indexes.DEFAULT),
                "size": int(meta(self.db, "index_size", 0)),
            }
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        if not req.get(SAFE) or not req.headers.get("Origin"):
            raise web.HTTPForbidden()
        if self.lock.locked():
            raise web.HTTPConflict()
        try:
            async with self.lock:
                if req.content_type == "application/octet-stream":
                    return await self.unlock(req, sid)
                if not req.content_length or req.content_length > 16384:
                    raise web.HTTPBadRequest()
                data = await req.json()
                action = data["action"]
                if not self.gw.remote and action != "download":
                    raise web.HTTPServiceUnavailable()
                if action == "search":
                    remote = self.gw.remote
                    async with remote.transfer():
                        records = [
                            indexes.describe(m)
                            for m in await indexes.discover(remote.client, remote.owner)
                        ]
                    return web.json_response(
                        records, headers={"Cache-Control": "no-store"}
                    )
                if not await self.ui.recheck(req, data):
                    raise web.HTTPForbidden()
                self.ui.privacy.require_access(req)
                if action == "download":
                    return await self.export(req)
                async with self.gw.policy_lock:
                    if action == "rename":
                        return await self.rename(data)
                    if action == "delete":
                        return await self.delete(data)
                    if action in ("create", "switch", "restore"):
                        return await self.select(req, sid, data)
                    raise web.HTTPBadRequest()
        except WAITS as exc:
            cooldown(self.db, exc)
            raise web.HTTPTooManyRequests() from None
        except (OSError, errors.RPCError):
            raise web.HTTPServiceUnavailable() from None
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            InvalidTag,
            *DB_ERRORS,
        ):
            raise web.HTTPConflict() from None

    async def export(self, req):
        if not meta(self.db, "index_id") or meta(self.db, "restore_pending"):
            raise web.HTTPConflict()
        name = indexes.filename(meta(self.db, "index_name", indexes.DEFAULT))
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            path = Path(tmp) / name
            result = await asyncio.to_thread(snapshot, self.root, None, path)
            if not result:
                raise web.HTTPConflict()
            if isinstance(result[1], bytes):
                path.write_bytes(result[1])
            self.ui.privacy.require_access(req)
            response = web.StreamResponse(
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(path.stat().st_size),
                    "Cache-Control": "no-store",
                    "Content-Disposition": "attachment; filename*=UTF-8''"
                    + quote(name, safe=""),
                }
            )
            await response.prepare(req)
            with path.open("rb") as stream:
                while block := await asyncio.to_thread(stream.read, 256 * 1024):
                    await response.write(block)
            await response.write_eof()
            return response

    async def unique(self, name, exclude=None):
        safe = indexes.filename(name)
        remote = self.gw.remote
        entries = [entry for _, entry in self.locals()]
        async with remote.transfer():
            entries.extend(
                indexes.describe(m)
                for m in await indexes.discover(remote.client, remote.owner)
            )
        if any(
            m["id"] != exclude and m["name"].casefold() == safe.casefold()
            for m in entries
        ):
            raise web.HTTPConflict(text="duplicateName")
        return safe

    async def rename(self, data):
        db = self.db
        if busy(self.gw):
            raise web.HTTPConflict(text="databaseBusy")
        name = await self.unique(data["name"], meta(db, "index_id"))
        previous = meta(db, "index_name", indexes.DEFAULT)
        if name != previous:
            with db:
                set_meta(db, "index_name", name)
                db.execute("DELETE FROM td_meta WHERE name='index_digest'")
            if meta(db, "index_sync", "1") == "1":
                try:
                    await save_snapshot(self.gw)
                    if meta(db, "index_remote_name") != name:
                        raise web.HTTPConflict()
                finally:
                    if meta(db, "index_remote_name") != name:
                        with db:
                            set_meta(db, "index_name", previous)
        return web.json_response({"name": name}, headers={"Cache-Control": "no-store"})

    async def delete(self, data):
        remote = self.gw.remote
        record = data["record"]
        if data.get("confirmation") != record["name"]:
            raise web.HTTPForbidden()
        async with remote.transfer():
            await indexes.remove(remote.client, remote.owner, record, self.db)
        return web.json_response({}, headers={"Cache-Control": "no-store"})

    async def select(self, req, sid, data):
        self.close()
        action = data["action"]
        db = self.db
        remote = self.gw.remote
        if busy(self.gw):
            raise web.HTTPConflict(text="databaseBusy")
        if action == "switch":
            for root, entry in self.locals():
                if entry["id"] == data["id"] and root != self.root:
                    return await self.switch(req, root)
            raise web.HTTPConflict()
        store = self.home / "catalogs"
        if store.is_symlink():
            raise web.HTTPConflict()
        store.mkdir(mode=0o700, exist_ok=True)
        record = None
        if action == "restore":
            record = data["record"]
            marker = record["id"]
            if not indexes.IDENTIFIER.fullmatch(marker) or any(
                entry["id"] == marker for _, entry in self.locals()
            ):
                raise web.HTTPConflict()
        else:
            marker = secrets.token_hex(16)
            name = await self.unique(data["name"])
        temp = tempfile.TemporaryDirectory(dir=store)
        candidate = Path(temp.name)
        try:
            with closing(open_db(candidate)) as new:
                configure(new, meta(db, "site"))
                with new:
                    set_meta(new, "owner", remote.owner)
                    set_meta(new, "instance", secrets.token_hex(16))
                    set_meta(new, "mode", "standard")
                if record:

                    async def progress(done, total):
                        self.progress = [done, total]

                    self.progress = [0, record["size"]]
                    async with remote.transfer():
                        msg = await indexes.unchanged(
                            remote.client, remote.owner, record
                        )
                        plain = await indexes.download(
                            candidate, new, remote.client, msg, progress
                        )
                    if not plain:
                        header, _ = await asyncio.to_thread(
                            recovery_header, candidate / "restore.tgv"
                        )
                        self.pending = {
                            "sid": sid,
                            "expires": time.monotonic() + 300,
                            "temp": temp,
                            "record": record,
                        }
                        return web.Response(
                            body=header,
                            content_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"},
                        )
                else:
                    with new:
                        set_meta(new, "index_id", marker)
                        set_meta(new, "index_name", name)
                        set_meta(new, "index_sync", int(data.get("sync") is True))
            return await self.switch(req, candidate, marker)
        finally:
            self.progress = None
            if not self.pending:
                temp.cleanup()

    async def unlock(self, req, sid):
        pending = self.pending
        if (
            not pending
            or pending["sid"] != sid
            or pending["expires"] <= time.monotonic()
        ):
            raise web.HTTPForbidden()
        remote = self.gw.remote
        if not remote:
            raise web.HTTPServiceUnavailable()
        record = pending["record"]
        root = Path(pending["temp"].name)
        body = await indexes.recovery_body(req, root / "restore.tgv")
        async with self.gw.policy_lock:
            async with remote.transfer():
                msg = await indexes.unchanged(remote.client, remote.owner, record)
            try:
                with closing(open_db(root)) as db:
                    indexes.unlock(root, db, msg, body)
                return await self.switch(req, root, record["id"])
            finally:
                if self.gw.changed.is_set():
                    self.close()

    async def switch(self, req, root, marker=None):
        from .wizard import normal_session

        if self.requests != 1 or busy(self.gw):
            raise web.HTTPConflict(text="databaseBusy")
        self.exclusive = True
        try:
            if not meta(self.db, "index_id"):
                with self.db:
                    set_meta(self.db, "index_id", secrets.token_hex(16))
            if meta(self.db, "index_sync", "1") == "1":
                await save_snapshot(self.gw)
                if (
                    not meta(self.db, "index_digest")
                    or meta(self.db, "index_dirty")
                    or meta(self.db, "index_error")
                ):
                    raise web.HTTPConflict()
            self.ui.privacy.require_access(req)
            with closing(open_db(root)) as new:
                if (
                    not meta(new, "initialized")
                    or meta(new, "restore_pending")
                    or new.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                ):
                    raise web.HTTPConflict()
                if marker and meta(new, "index_id") != marker:
                    raise web.HTTPConflict()
                account(self.db, new)
                Gateway(root, new, None).clear_cache()
                response = normal_session(new, req[HTTPS])
            if marker:
                root = root.rename(self.home / "catalogs" / marker)
            indexes.activate(self.home, root)
            self.gw.changed.set()
            return response
        finally:
            if not self.gw.changed.is_set():
                self.exclusive = False
