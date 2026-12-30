"""Encrypted local staging and reads from Telegram."""

import asyncio
import hashlib
import os
import re
import shutil
import time
import uuid
from contextlib import aclosing

from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def sha(data):
    return hashlib.sha256(data).hexdigest()


def byte_range(header, size):
    if not header:
        return 0, size
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
    if m and any(m.groups()) and max(map(len, m.groups())) <= 20:
        a, b = m.groups()
        start = int(a) if a else max(0, size - int(b))
        end = min(size, int(b) + 1) if b and a else size
        if 0 <= start < end:
            return start, end
    raise web.HTTPRequestRangeNotSatisfiable(
        headers={"Content-Range": f"bytes */{size}"}
    )


def write_block(path, payload):
    if shutil.disk_usage(path.parent).free < len(payload) + 64 * 1024**2:
        raise OSError("Disco lleno")
    with path.open("xb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class Gateway:
    def __init__(self, root, db, remote):
        self.db = db
        self.remote = remote
        self.spool = root / "queue"
        self.spool.mkdir(exist_ok=True)
        self.cipher = AESGCM((root / "master.key").read_bytes())
        self.slots = asyncio.Semaphore(2)
        self.cached = None
        self.expiry = None

    def clear_cache(self):
        if self.expiry:
            self.expiry.cancel()
        self.cached = self.expiry = None

    def abort(self, key, uid):
        if self.db.execute(
            "DELETE FROM td_uploads WHERE id=? AND key=?", (uid, key)
        ).rowcount:
            self.db.execute("DELETE FROM td_staging WHERE upload=?", (uid,))

    def retire(self, key):
        if self.cached and self.cached[0][0] == key:
            self.clear_cache()
        self.db.execute(
            """INSERT OR IGNORE INTO td_retired
            SELECT message,document,unixepoch() FROM td_parts
            WHERE key=? AND legacy=0 AND message IS NOT NULL""",
            (key,),
        )
        self.db.execute("DELETE FROM td_parts WHERE key=?", (key,))
        self.db.execute("DELETE FROM td_objects WHERE key=?", (key,))

    async def put(self, key, uid, num, body):
        digest = sha(body)
        nonce = os.urandom(12)
        payload = nonce + self.cipher.encrypt(nonce, body, f"{key}/{num}".encode())
        local = uuid.uuid4().hex
        try:
            await asyncio.to_thread(write_block, self.spool / local, payload)
        except OSError:
            raise web.HTTPInsufficientStorage()
        part = {
            "num": num,
            "size": len(body),
            "digest": digest,
            "local": local,
            "etag": digest,
        }
        with self.db:
            if uid:
                if not self.db.execute(
                    "UPDATE td_uploads SET touched=unixepoch() WHERE id=? AND key=?",
                    (uid, key),
                ).rowcount:
                    raise web.HTTPNotFound()
                self.db.execute(
                    "INSERT OR REPLACE INTO td_staging VALUES(?,?,?,?,?,?)",
                    (uid, num, len(body), digest, local, digest),
                )
            else:
                self.publish(key, [part], digest)
        return web.Response(headers={"ETag": f'"{digest}"'})

    def publish(self, key, parts, etag):
        self.retire(key)
        self.db.execute(
            "INSERT INTO td_objects VALUES(?,?,?,unixepoch())",
            (key, sum(p["size"] for p in parts), etag),
        )
        self.db.executemany(
            "INSERT INTO td_parts(key,num,size,digest,local) VALUES(?,?,?,?,?)",
            [(key, p["num"], p["size"], p["digest"], p["local"]) for p in parts],
        )

    def complete(self, key, uid, total):
        parts = self.db.execute(
            """SELECT s.* FROM td_staging s JOIN td_uploads u ON s.upload=u.id
            WHERE u.key=? AND u.id=? ORDER BY s.num""",
            (key, uid),
        ).fetchall()
        if (
            not parts
            or sum(p["size"] for p in parts) != total
            or any(i != p["num"] for i, p in enumerate(parts, 1))
        ):
            raise ValueError("Carga incompleta")
        etag = sha("".join(p["digest"] for p in parts).encode())
        self.publish(key, parts, etag)
        self.abort(key, uid)

    def decrypt(self, part, payload):
        aad = f"{part['key']}/{part['num']}".encode()
        plain = self.cipher.decrypt(payload[:12], payload[12:], aad)
        if len(plain) != part["size"] or sha(plain) != part["digest"]:
            raise ValueError("Bloque dañado")
        return plain

    async def chunks(self, key, start, end):
        pos = 0
        parts = self.db.execute(
            "SELECT * FROM td_parts WHERE key=? ORDER BY num", (key,)
        ).fetchall()
        for part in parts:
            a, b = max(start - pos, 0), min(end - pos, part["size"])
            pos += part["size"]
            if a >= b:
                continue
            if part["legacy"]:
                async with aclosing(self.remote.legacy(part, a, b)) as stream:
                    async for data in stream:
                        yield data
            else:
                payload = None
                if part["local"]:
                    try:
                        payload = await asyncio.to_thread(
                            (self.spool / part["local"]).read_bytes
                        )
                    except FileNotFoundError:
                        part = self.db.execute(
                            "SELECT * FROM td_parts WHERE key=? AND num=?",
                            (key, part["num"]),
                        ).fetchone()
                if payload is not None:
                    yield self.decrypt(part, payload)[a:b]
                    continue
                identity = (
                    key,
                    part["num"],
                    part["message"],
                    part["document"],
                    part["digest"],
                )
                partial = a > 0 or b < part["size"]
                if partial and self.cached and self.cached[0] == identity:
                    yield self.cached[1][a:b]
                    continue
                if self.remote is None:
                    raise OSError("Telegram sin conexión")
                payload = await self.remote.download(part)
                plain = self.decrypt(part, payload)
                if (
                    partial
                    and self.db.execute(
                        "SELECT 1 FROM td_objects WHERE key=?", (key,)
                    ).fetchone()
                ):
                    self.clear_cache()
                    self.cached = (identity, plain)
                    self.expiry = asyncio.get_running_loop().call_later(
                        15, self.clear_cache
                    )
                yield plain[a:b]
                del plain, payload

    async def read(self, req, key, extra_headers=None):
        obj = self.db.execute("SELECT * FROM td_objects WHERE key=?", (key,)).fetchone()
        if not obj:
            raise web.HTTPNotFound()
        size = obj["size"]
        partial = req.headers.get("Range")
        start, end = byte_range(partial, size)
        headers = {
            "Content-Length": str(end - start),
            "ETag": '"' + obj["etag"] + '"',
            "Content-Type": "application/octet-stream",
            "Accept-Ranges": "bytes",
        }
        headers.update(extra_headers or {})
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
        res = web.StreamResponse(status=206 if partial else 200, headers=headers)
        if req.method == "HEAD" or not size:
            return res
        remaining = end - start
        try:
            async with aclosing(self.chunks(key, start, end)) as chunks:
                while remaining:
                    async with self.slots:
                        data = await anext(chunks, None)
                    if not data:
                        break
                    if not res.prepared:
                        await res.prepare(req)
                    await res.write(data)
                    remaining -= len(data)
            if remaining:
                raise OSError("Descarga truncada")
        except Exception as exc:
            if res.prepared:
                if req.transport:
                    req.transport.close()
                raise
            raise web.HTTPServiceUnavailable(text=type(exc).__name__) from None
        return res

    def clean(self):
        with self.db:
            self.db.execute("DELETE FROM td_receipts WHERE expires<=unixepoch()")
            for u in self.db.execute(
                "SELECT * FROM td_uploads WHERE touched < unixepoch()-86400"
            ).fetchall():
                self.abort(u["key"], u["id"])
        keep = {
            r[0]
            for r in self.db.execute(
                "SELECT local FROM td_staging UNION SELECT local FROM td_parts"
            )
        }
        for path in self.spool.iterdir():
            if (
                re.fullmatch("[a-f0-9]{32}", path.name)
                and path.name not in keep
                and path.stat().st_mtime < time.time() - 3600
            ):
                path.unlink(missing_ok=True)
