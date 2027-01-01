"""Local staging and reads from Telegram."""

import asyncio
import hashlib
import os
import re
import shutil
import tempfile
import time
import uuid
from collections import Counter, OrderedDict
from contextlib import ExitStack, aclosing, contextmanager

from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .catalog import meta
from .i18n import label
from .transfers import current_download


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
        self.read_slots = asyncio.Semaphore(2)
        self.direct = False
        self.ahead = None
        self.prefetched = None
        self.loading = {}
        self.waiters = Counter()
        self.cached = OrderedDict()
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
        self.cached.clear()
        self.prefetched = self.expiry = None
        if self.ahead:
            self.ahead[2].cancel()
            self.ahead = None

    def abort(self, key, uid):
        if self.db.execute(
            "DELETE FROM td_uploads WHERE id=? AND key=?", (uid, key)
        ).rowcount:
            self.db.execute("DELETE FROM td_staging WHERE upload=?", (uid,))

    def retire(self, key, *, keep=False):
        if self.cached and next(iter(self.cached))[0] == key:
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

    async def verify(self, part, payload):
        fmt = self.db.execute(
            "SELECT mode,generation FROM td_formats WHERE key=?", (part["key"],)
        ).fetchone()
        if (
            not fmt
            and self.db.execute(
                "SELECT 1 FROM td_uploads WHERE key=?", (part["key"],)
            ).fetchone()
        ):
            fmt = ("standard", None)
        if not fmt or fmt[0] not in ("inherited", "standard", "enhanced", "maximum"):
            raise ValueError("Formato de bloque desconocido")
        cipher = self.keys[fmt[1]] if fmt[0] == "inherited" else None
        if len(payload) >= WINDOW:
            return await asyncio.to_thread(self.decrypt, part, payload, cipher)
        return self.decrypt(part, payload, cipher)

    def decrypt(self, part, payload, cipher):
        plain = payload
        if cipher:
            aad = f"{part['key']}/{part['num']}".encode()
            plain = cipher.decrypt(payload[:12], payload[12:], aad)
        if len(plain) != part["size"] or sha(plain) != part["digest"]:
            raise ValueError("Bloque dañado")
        return plain

    async def fetch_part(self, part, progress):
        if self.remote is None:
            raise ConnectionError("Telegram sin conexión")
        marker = current_download.set(progress)
        try:
            payload = await self.remote.download(part)
            return await self.verify(part, payload)
        finally:
            current_download.reset(marker)

    async def load_part(self, part, partial, progress=None):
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
                return await self.verify(part, payload)
        identity = (key, part["num"], part["message"], part["document"], part["digest"])
        if (partial or self.prefetched == identity) and identity in self.cached:
            self.prefetched = None
            self.cached.move_to_end(identity)
            return self.cached[identity]
        if identity in self.loading:
            task = self.loading[identity]
        else:
            task = asyncio.create_task(self.fetch_part(part, progress))
            self.loading[identity] = task
        self.waiters[identity] += 1
        try:
            plain = await asyncio.shield(task)
        finally:
            self.waiters[identity] -= 1
            if not self.waiters[identity]:
                del self.waiters[identity], self.loading[identity]
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        if (
            partial
            and self.db.execute(
                "SELECT 1 FROM td_objects WHERE key=?", (key,)
            ).fetchone()
        ):
            if self.cached and next(iter(self.cached))[0] != key:
                self.cached.clear()
            self.cached[identity] = plain
            if len(self.cached) > 2:
                self.cached.popitem(last=False)
            if self.expiry:
                self.expiry.cancel()
            self.expiry = asyncio.get_running_loop().call_later(60, self.clear_cache)
        return plain

    async def preload(self, part, progress):
        async with self.read_slots:
            value = await self.load_part(part, True, progress)
            self.prefetched = (
                part["key"],
                part["num"],
                part["message"],
                part["document"],
                part["digest"],
            )
            return value

    def anticipate(self, part, progress):
        if self.ahead or self.read_slots.locked():
            return
        following = self.db.execute(
            "SELECT * FROM td_parts WHERE key=? AND num=?",
            (part["key"], part["num"] + 1),
        ).fetchone()
        if not following or following["legacy"] or following["local"]:
            return
        task = asyncio.create_task(self.preload(following, progress))
        self.ahead = (part["key"], part["num"] + 1, task, progress)
        if progress:
            progress.tasks.add(task)
            task.add_done_callback(progress.tasks.discard)

        def done(t):
            if not t.cancelled():
                t.exception()
            if self.ahead and self.ahead[2] is t:
                self.ahead = None

        task.add_done_callback(done)

    async def windows(
        self, part, start, end, *, cache=False, progress=None, more=False
    ):
        partial = cache or start > 0 or end < part["size"]
        # La lectura normal usa un solo bloque en memoria. Si el cliente se
        # detiene, los demás lectores pueden seguir por el temporal cifrado.
        with ExitStack() as stack:
            async with self.read_slots:
                plain = await self.load_part(part, partial, progress)
                if end - start <= WINDOW or not self.direct:
                    if end - start > WINDOW:
                        self.direct = True
                        stack.callback(setattr, self, "direct", False)
                    data = plain[start:end] if end - start <= WINDOW else plain
                    del plain
                    file = None
                else:
                    file = stack.enter_context(tempfile.TemporaryFile(dir=self.spool))
                    cipher = AESGCM(AESGCM.generate_key(bit_length=256))
                    writer = asyncio.create_task(
                        asyncio.to_thread(stage_reader, file, cipher, plain, start, end)
                    )
                    del plain
                    try:
                        await asyncio.shield(writer)
                    except asyncio.CancelledError:
                        await writer
                        raise
            if more:
                self.anticipate(part, progress)
            if end - start <= WINDOW:
                yield data
                return
            for number, offset in enumerate(range(start, end, WINDOW)):
                count = min(WINDOW, end - offset)
                if file is None:
                    yield data[offset : offset + count]
                else:
                    yield cipher.decrypt(
                        number.to_bytes(12, "big"),
                        await asyncio.to_thread(file.read, count + 16),
                        None,
                    )

    async def chunks(
        self, key, start, end, *, progress=None, cache=False, anticipate=False
    ):
        # La saturación se comunica sin esperar ni ocupar turnos de subida.
        if self.readers >= self.max_readers:
            raise web.HTTPServiceUnavailable(
                text=label("tooManyDownloads"), headers={"Retry-After": "2"}
            )
        self.readers += 1
        try:
            pos = 0
            number = 0
            if start:
                first = self.db.execute(
                    "SELECT size FROM td_parts WHERE key=? AND num=1", (key,)
                ).fetchone()
                if not first or not first[0]:
                    if not self.db.execute(
                        "SELECT 1 FROM td_objects WHERE key=?", (key,)
                    ).fetchone():
                        return
                    raise OSError("Falta el primer bloque")
                number = start // first[0]
                pos = number * first[0]
            if (
                self.ahead
                and self.ahead[0] == key
                and self.ahead[1] != number + 1
                and self.ahead[3] is progress
            ):
                self.ahead[2].cancel()
            while pos < end:
                parts = self.db.execute(
                    "SELECT * FROM td_parts WHERE key=? AND num>? ORDER BY num LIMIT 64",
                    (key, number),
                ).fetchall()
                if not parts:
                    raise OSError("Descarga truncada")
                for part in parts:
                    if part["num"] != number + 1:
                        raise OSError("Falta un bloque")
                    number += 1
                    a, b = max(start - pos, 0), min(end - pos, part["size"])
                    pos += part["size"]
                    if a >= b:
                        continue
                    if part["legacy"]:
                        if self.remote is None:
                            raise OSError("Telegram sin conexión")
                        source = self.remote.legacy(part, a, b)
                    else:
                        source = self.windows(
                            part,
                            a,
                            b,
                            cache=cache,
                            progress=progress,
                            more=pos < end or anticipate,
                        )
                    async with aclosing(source) as stream:
                        async for data in stream:
                            if progress and part["legacy"]:
                                progress.receiving(len(data))
                            yield data
                    if pos >= end:
                        return
        finally:
            self.readers -= 1

    async def read(self, req, key, extra_headers=None, *, progress=None):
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
            if progress and req.method == "GET":
                progress.state = "sent"
            return res
        remaining = end - start
        # Un salto de vídeo puede cerrar la petición antes de la primera escritura.
        transport = getattr(req, "transport", None)
        reader = asyncio.current_task()
        loop = asyncio.get_running_loop()

        def connected():
            nonlocal watch
            if transport.is_closing():
                reader.cancel()
            else:
                watch = loop.call_later(0.25, connected)

        watch = loop.call_later(0.25, connected) if transport else None
        try:
            async with aclosing(
                self.chunks(
                    key,
                    start,
                    end,
                    progress=progress,
                    cache=bool(partial and not progress),
                    anticipate=bool(progress and req.headers.get("X-TGV-Next") == "1"),
                )
            ) as chunks:
                while remaining:
                    data = await anext(chunks, None)
                    if not data:
                        break
                    async with asyncio.timeout(60):
                        try:
                            if not res.prepared:
                                await res.prepare(req)
                            await res.write(data)
                        except ConnectionError:
                            # El reproductor cancela la petición al saltar a otra posición.
                            if progress:
                                progress.state = "cancelled"
                            res.force_close()
                            return res
                    remaining -= len(data)
                    if progress:
                        progress.sent = max(
                            progress.sent, progress.logical(end - remaining)
                        )
                        progress.updated = time.monotonic()
            if remaining:
                raise OSError("Descarga truncada")
            if progress and end == size:
                progress.state = "sent"
        except asyncio.CancelledError:
            if progress:
                progress.state = "cancelled"
            raise
        except web.HTTPServiceUnavailable:
            if progress:
                progress.fail("failed")
            raise
        except Exception as exc:
            reason = (
                "missing"
                if isinstance(exc, FileNotFoundError)
                else "corrupt"
                if isinstance(exc, ValueError)
                else "storage"
                if isinstance(exc, OSError) and exc.errno == 28
                else "offline"
                if self.remote is None or isinstance(exc, ConnectionError)
                else "failed"
            )
            if progress:
                progress.fail(reason)
            if res.prepared:
                if req.transport:
                    req.transport.close()
                raise
            raise web.HTTPServiceUnavailable(
                text=label("unavailable"), headers={"X-TGV-Error": reason}
            ) from None
        finally:
            if watch:
                watch.cancel()
            if (
                remaining
                and self.ahead
                and self.ahead[0] == key
                and self.ahead[3] is progress
            ):
                task = self.ahead[2]
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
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
