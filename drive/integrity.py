import asyncio
import hashlib
import json
import time
from collections import Counter, OrderedDict

from aiohttp import web
from cryptography.exceptions import InvalidTag
from telethon import errors, functions, types, utils

from .catalog import BLOCK, meta, set_meta
from .database import DB_ERRORS


class Mismatch(ValueError):
    def __init__(self):
        super().__init__("Bloque dañado")


class Unavailable(Exception):
    pass


async def file_hashes(remote, doc, start, end):
    """Solo acepta una cobertura continua del intervalo solicitado."""
    if not isinstance(doc, types.Document) or not doc.file_reference:
        return ()
    _, location = utils.get_input_location(doc)
    spans = []
    offset = start
    while offset < end:
        remote.check_wait()
        try:
            async with asyncio.timeout(30):
                page = await remote.client(
                    functions.upload.GetFileHashesRequest(location, offset)
                )
        except errors.LocationInvalidError:
            return ()
        if not page or len(page) > 4096:
            return ()
        previous = offset
        for span in page:
            if (
                not isinstance(span, types.FileHash)
                or not isinstance(span.hash, bytes)
                or len(span.hash) != 32
            ):
                return ()
            stop = span.offset + span.limit
            if (
                span.offset < 0
                or span.limit <= 0
                or stop > doc.size
                or span.limit > BLOCK + 4096
            ):
                return ()
            if stop <= offset:
                continue
            if span.offset > offset or (spans and span.offset != offset):
                return ()
            spans.append(span)
            if len(spans) > 4096:
                return ()
            offset = stop
            if offset >= end:
                break
        if offset == previous:
            return ()
    return tuple(spans)


def compare(spans, payload, start=0):
    if not spans:
        return False
    view = memoryview(payload)
    for span in spans:
        offset = span.offset - start
        if (
            offset < 0
            or offset + span.limit > len(view)
            or hashlib.sha256(view[offset : offset + span.limit]).digest() != span.hash
        ):
            raise Mismatch()
    return True


class Integrity:
    def __init__(self, gw):
        self.gw = gw
        self.uploads = OrderedDict()
        self.status = {}
        self.owner = None
        self.task = None

    def settings(self):
        return {
            key: meta(self.gw.db, key, "1") == "1"
            for key in ("verify_upload", "verify_download")
        }

    def confirmed(self, part, document, method):
        identity = (document, part["digest"])
        self.uploads[identity] = (int(time.time()), method)
        if len(self.uploads) > 128:
            self.uploads.popitem(last=False)

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.status["state"] = "cancelled"

    async def handle(self, req, sid):
        if req.method in ("POST", "PUT"):
            if not req.content_length or req.content_length > 65536:
                raise web.HTTPBadRequest()
            body = await req.json()
            if not isinstance(body, dict):
                raise web.HTTPBadRequest()
            if req.method == "PUT":
                if (
                    not body
                    or body.keys() - self.settings().keys()
                    or any(type(v) is not bool for v in body.values())
                ):
                    raise web.HTTPBadRequest()
                with self.gw.db:
                    for key, value in body.items():
                        set_meta(self.gw.db, key, int(value))
            else:
                await self.start(sid, body.get("ids"))
        elif req.method == "DELETE" and self.owner == sid:
            await self.close()
        return {
            **self.settings(),
            "job": self.status if self.owner == sid else None,
            "last": int(meta(self.gw.db, "last_integrity", 0)),
        }

    async def start(self, sid, ids):
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 1000
            or not all(isinstance(item, str) and 0 < len(item) <= 128 for item in ids)
        ):
            raise web.HTTPBadRequest()
        if self.task and not self.task.done():
            raise web.HTTPConflict()
        self.owner = sid
        self.status = {
            "files": 0,
            "blocks": 0,
            "total": 0,
            "errors": 0,
            "state": "checking",
            "issues": [],
        }
        self.task = asyncio.create_task(self.run(ids))

    async def run(self, ids):
        gw = self.gw
        status = self.status
        counts = Counter()
        # UNION deduplica selecciones que ya incluyen la carpeta de un archivo.
        tree = """WITH RECURSIVE tree(id) AS (
          SELECT id FROM entries WHERE id IN (SELECT value FROM json_each(?))
          UNION SELECT e.id FROM entries e JOIN tree ON e.parent=tree.id
        ) SELECT e.id,e.name,e.source FROM tree JOIN entries e USING(id) WHERE e.folder=0"""
        args = (json.dumps(ids),)
        gw.readers += 1
        try:
            status["total"] = gw.db.execute(
                f"SELECT count(*) FROM ({tree})", args
            ).fetchone()[0]
            for item, name, key in gw.db.execute(tree, args):
                try:
                    state = await self.check_file(item, key)
                except FileNotFoundError:
                    state = "missing"
                except Unavailable:
                    state = "unavailable"
                except (ValueError, InvalidTag):
                    state = "damaged"
                except (OSError, errors.RPCError):
                    state = "offline"
                counts[state] += 1
                if state != "checked":
                    if len(status["issues"]) < 20:
                        status["issues"].append({"name": name, "state": state})
                    if state in ("missing", "damaged", "offline"):
                        status["errors"] += 1
                status["files"] += 1
                await asyncio.sleep(0)
            state = (
                next(iter(counts))
                if len(counts) == 1
                else "partial"
                if counts
                else "unavailable"
            )
            status["state"] = state
            if state == "checked":
                status["last"] = int(time.time())
                with gw.db:
                    set_meta(gw.db, "last_integrity", status["last"])
        except asyncio.CancelledError:
            status["state"] = "cancelled"
            raise
        except DB_ERRORS:
            status["state"] = "unavailable"
        finally:
            gw.readers -= 1

    async def check_file(self, item, key):
        gw = self.gw
        row = gw.db.execute(
            "SELECT size,etag FROM td_objects WHERE key=?", (key,)
        ).fetchone()
        if not row:
            return "missing"
        size, etag = row
        count = total = 0
        state = "checked"
        for part in gw.db.execute(
            "SELECT * FROM td_parts WHERE key=? ORDER BY num", (key,)
        ):
            if part["num"] != count + 1:
                return "missing"
            total += part["size"]
            if part["local"] and part["error"] == "Corrupt":
                return "damaged"
            if part["local"] and not part["message"]:
                return "pending"
            if not part["size"] and not part["legacy"]:
                await gw.verify(part, b"")
            elif gw.remote is None:
                return "offline"
            elif not part["message"]:
                return "missing"
            else:
                async with gw.read_slots:
                    if part["legacy"]:
                        async for _ in gw.remote.legacy(
                            part, 0, part["size"], manual=True
                        ):
                            pass
                        # T-Drive no conservaba un digest contra el que contrastar Telegram.
                        state = "partial"
                    else:
                        await gw.remote.check_part(gw, part)
                        if part["local"] and part["error"] == "Mismatch":
                            # El documento ha vuelto a coincidir. La cola repetirá
                            # su propia validación antes de soltar la copia local.
                            with gw.db:
                                gw.db.execute(
                                    "UPDATE td_parts SET retry=0 WHERE local=? AND error='Mismatch'",
                                    (part["local"],),
                                )
                            gw.queued.set()
            self.status["blocks"] += 1
            count += 1
        if not count or total != size:
            return "missing"
        if not gw.db.execute(
            """SELECT 1 FROM entries e JOIN td_objects o ON o.key=e.source
             WHERE e.id=? AND o.key=? AND o.etag=?""",
            (item, key, etag),
        ).fetchone():
            return "unavailable"
        return state
