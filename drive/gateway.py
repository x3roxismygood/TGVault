"""Local staging and reads from Telegram."""

import asyncio
import hashlib
import os
import re
import shutil
import tempfile
import time
import uuid
from collections import Counter
from contextlib import aclosing, contextmanager

from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .catalog import meta
from .i18n import label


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


# El archivo temporal solo vive durante la lectura de un bloque ya verificado.
# Su clave efímera nunca se escribe en disco ni se comparte entre bloques.
WINDOW = 256 * 1024


def stage_reader(file, cipher, plain, start, end):
    for number, offset in enumerate(range(start, end, WINDOW)):
        data = plain[offset : min(end, offset + WINDOW)]
        file.write(cipher.encrypt(number.to_bytes(12, "big"), data, None))
    file.seek(0)


def master_path(root, db):
    generation = meta(db, "generation", "")
    if generation and not re.fullmatch("[a-f0-9]{32}", generation):
        raise ValueError("Generación de clave incorrecta")
    return root / (f"master.{generation}.key" if generation else "master.key")


class Gateway:
    max_readers = 32

    def __init__(self, root, db, remote):
        self.db = db
        self.remote = remote
        self.spool = root / "queue"
        self.spool.mkdir(exist_ok=True)
        self.policy_lock = asyncio.Lock()
        self.editing = 0
        self.load_key()
        self.slots = asyncio.Semaphore(2)
        self.readers = 0
        self.receiving = Counter()
        self.cached = None
        self.expiry = None

    def load_key(self):
        self.keys = {}
        if not self.db.execute(
            "SELECT 1 FROM td_formats WHERE mode='inherited' LIMIT 1"
        ).fetchone():
            return
        cipher = AESGCM(master_path(self.spool.parent, self.db).read_bytes())
        self.keys[meta(self.db, "generation", "")] = cipher
        for generation, wrapped in self.db.execute(
            "SELECT generation,wrapped FROM td_keys"
        ):
            self.keys[generation] = AESGCM(
                cipher.decrypt(
                    wrapped[:12], wrapped[12:], b"TGVault/key/" + generation.encode()
                )
            )

    @contextmanager
    def receiving_block(self, uid):
        self.receiving[uid] += 1
        try:
            yield
        finally:
            self.receiving[uid] -= 1
            if not self.receiving[uid]:
                del self.receiving[uid]

    def clear_cache(self):
        if self.expiry:
            self.expiry.cancel()
        self.cached = self.expiry = None

    def abort(self, key, uid):
        if self.db.execute(
            "DELETE FROM td_uploads WHERE id=? AND key=?", (uid, key)
        ).rowcount:
            self.db.execute("DELETE FROM td_staging WHERE upload=?", (uid,))

    def retire(self, key, *, keep=False):
        if self.cached and self.cached[0][0] == key:
            self.clear_cache()
        if keep:
            if self.db.execute(
                "SELECT 1 FROM td_parts WHERE key=? AND local IS NOT NULL LIMIT 1",
                (key,),
            ).fetchone():
                raise ValueError("Espera a que termine la subida a Telegram")
        else:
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
        local = uuid.uuid4().hex
        try:
            await asyncio.to_thread(write_block, self.spool / local, body)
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
        mode = meta(self.db, "mode", "standard")
        self.db.execute("INSERT INTO td_formats VALUES(?,?,NULL)", (key, mode))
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
        fmt = self.db.execute(
            "SELECT mode,generation FROM td_formats WHERE key=?", (part["key"],)
        ).fetchone()
        if not fmt or fmt[0] not in ("inherited", "standard", "enhanced", "maximum"):
            raise ValueError("Formato de bloque desconocido")
        plain = (
            self.keys[fmt[1]].decrypt(payload[:12], payload[12:], aad)
            if fmt[0] == "inherited"
            else payload
        )
        if len(plain) != part["size"] or sha(plain) != part["digest"]:
            raise ValueError("Bloque dañado")
        return plain

    async def load_part(self, part, partial):
        key = part["key"]
        if part["local"]:
            try:
                payload = await asyncio.to_thread(
                    (self.spool / part["local"]).read_bytes
                )
            except FileNotFoundError:
                part = self.db.execute(
                    "SELECT * FROM td_parts WHERE key=? AND num=?", (key, part["num"])
                ).fetchone()
                if not part:
                    raise FileNotFoundError("Bloque retirado") from None
            else:
                return self.decrypt(part, payload)
        identity = (key, part["num"], part["message"], part["document"], part["digest"])
        if partial and self.cached and self.cached[0] == identity:
            return self.cached[1]
        if self.remote is None:
            raise OSError("Telegram sin conexión")
        plain = self.decrypt(part, await self.remote.download(part))
        if (
            partial
            and self.db.execute(
                "SELECT 1 FROM td_objects WHERE key=?", (key,)
            ).fetchone()
        ):
            self.clear_cache()
            self.cached = (identity, plain)
            self.expiry = asyncio.get_running_loop().call_later(15, self.clear_cache)
        return plain

    async def windows(self, part, start, end):
        partial = start > 0 or end < part["size"]
        if end - start <= WINDOW:
            async with self.slots:
                data = (await self.load_part(part, partial))[start:end]
            yield data
            return
        with tempfile.TemporaryFile(dir=self.spool) as file:
            cipher = AESGCM(AESGCM.generate_key(bit_length=256))
            async with self.slots:
                plain = await self.load_part(part, partial)
                writer = asyncio.create_task(
                    asyncio.to_thread(stage_reader, file, cipher, plain, start, end)
                )
                del plain
                try:
                    await asyncio.shield(writer)
                except asyncio.CancelledError:
                    # No cerrar el archivo ni liberar el turno mientras el hilo escribe.
                    await writer
                    raise
            for number, offset in enumerate(range(start, end, WINDOW)):
                count = min(WINDOW, end - offset)
                yield cipher.decrypt(
                    number.to_bytes(12, "big"),
                    await asyncio.to_thread(file.read, count + 16),
                    None,
                )

    async def chunks(self, key, start, end):
        # La saturación se comunica sin esperar ni ocupar turnos de subida.
        if self.readers >= self.max_readers:
            raise web.HTTPServiceUnavailable(
                text=label("tooManyDownloads"), headers={"Retry-After": "2"}
            )
        self.readers += 1
        try:
            pos = 0
            number = 0
            while pos < end:
                parts = self.db.execute(
                    "SELECT * FROM td_parts WHERE key=? AND num>? ORDER BY num LIMIT 64",
                    (key, number),
                ).fetchall()
                if not parts:
                    break
                for part in parts:
                    number = part["num"]
                    a, b = max(start - pos, 0), min(end - pos, part["size"])
                    pos += part["size"]
                    if a >= b:
                        continue
                    if part["legacy"]:
                        if self.remote is None:
                            raise OSError("Telegram sin conexión")
                        source = self.remote.legacy(part, a, b)
                    else:
                        source = self.windows(part, a, b)
                    async with aclosing(source) as stream:
                        async for data in stream:
                            yield data
                    if pos >= end:
                        return
        finally:
            self.readers -= 1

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
                    data = await anext(chunks, None)
                    if not data:
                        break
                    async with asyncio.timeout(60):
                        if not res.prepared:
                            await res.prepare(req)
                        await res.write(data)
                    remaining -= len(data)
            if remaining:
                raise OSError("Descarga truncada")
        except web.HTTPServiceUnavailable:
            raise
        except Exception:
            if res.prepared:
                if req.transport:
                    req.transport.close()
                raise
            raise web.HTTPServiceUnavailable(text=label("unavailable")) from None
        return res

    def clean(self):
        with self.db:
            self.db.execute("DELETE FROM temp.td_rekey WHERE touched<unixepoch()-86400")
            self.db.execute("DELETE FROM td_receipts WHERE expires<=unixepoch()")
            for u in self.db.execute(
                "SELECT * FROM td_uploads WHERE touched < unixepoch()-86400"
            ).fetchall():
                if u["id"] not in self.receiving:
                    self.abort(u["key"], u["id"])
        keep = {
            r[0]
            for r in self.db.execute(
                "SELECT local FROM td_staging UNION SELECT local FROM td_parts UNION SELECT local FROM temp.td_rekey"
            )
        }
        for path in self.spool.iterdir():
            if (
                re.fullmatch("[a-f0-9]{32}", path.name)
                and path.name not in keep
                and path.stat().st_mtime < time.time() - 3600
            ):
                path.unlink(missing_ok=True)
