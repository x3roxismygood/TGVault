"""Loopback-only subset of the S3 protocol used by Cloudreve in relay mode."""

import asyncio
import hashlib
import hmac
import os
import re
import shutil
import time
import uuid
from datetime import UTC, datetime
from urllib.parse import quote
from xml.etree import ElementTree as ET

from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .catalog import BLOCK


def sha(data):
    return hashlib.sha256(data).hexdigest()


def authorized(req, secret):
    """SigV4 for bounded, ASCII object names and the single configured region."""
    try:
        q = req.query
        signed_url = "X-Amz-Signature" in q
        if signed_url:
            stamp = q["X-Amz-Date"]
            expiry = min(int(q["X-Amz-Expires"]), 604800)
            credential = q["X-Amz-Credential"]
            names = q["X-Amz-SignedHeaders"]
            signature = q["X-Amz-Signature"]
            body = "UNSIGNED-PAYLOAD"
            if (
                req.method not in ("GET", "HEAD")
                or q["X-Amz-Algorithm"] != "AWS4-HMAC-SHA256"
            ):
                return False
        else:
            stamp = req.headers["x-amz-date"]
            expiry = 900
            auth = req.headers["Authorization"].removeprefix("AWS4-HMAC-SHA256 ")
            fields = dict(p.strip().split("=", 1) for p in auth.split(","))
            credential, names, signature = (
                fields["Credential"],
                fields["SignedHeaders"],
                fields["Signature"],
            )
            body = req.headers["x-amz-content-sha256"]
        age = (
            time.time()
            - datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).timestamp()
        )
        scope = stamp[:8] + "/us-east-1/s3/aws4_request"
        if (
            not -60 <= age <= expiry
            or credential != "tdrive/" + scope
            or "host" not in names.split(";")
        ):
            return False
        headers = "".join(
            k + ":" + " ".join(req.headers[k].split()) + "\n" for k in names.split(";")
        )
        query = "&".join(
            sorted(
                quote(k, safe="") + "=" + quote(v, safe="")
                for k, v in q.items()
                if k != "X-Amz-Signature"
            )
        )
        canonical = f"{req.method}\n{req.path}\n{query}\n{headers}\n{names}\n{body}"
        data = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, sha(canonical.encode())))
        key = ("AWS4" + secret).encode()
        for value in scope.split("/"):
            key = hmac.digest(key, value.encode(), "sha256")
        return hmac.compare_digest(
            signature, hmac.digest(key, data.encode(), "sha256").hex()
        )
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def xml(tag, **fields):
    node = ET.Element(tag)
    for k, v in fields.items():
        ET.SubElement(node, k).text = v
    return web.Response(body=ET.tostring(node), content_type="application/xml")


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
        self.secret = db.execute(
            "SELECT secret_key FROM cr.storage_policies WHERE id=1"
        ).fetchone()[0]
        self.cipher = AESGCM((root / "master.key").read_bytes())
        self.slots = asyncio.Semaphore(2)
        self.app = web.Application(client_max_size=BLOCK + 1)
        self.app.router.add_route("*", "/drive/{key:.*}", self.handle)

    async def handle(self, req):
        key = req.match_info["key"]
        if not re.fullmatch(
            r"(?:data|legacy)/[a-zA-Z0-9_-]{1,128}", key
        ) or not authorized(req, self.secret):
            raise web.HTTPForbidden()
        async with self.slots:
            if req.method in {"GET", "HEAD"}:
                return await self.read(req, key)
            if key.startswith("legacy/") and req.method != "DELETE":
                raise web.HTTPForbidden()
            if req.method == "DELETE":
                with self.db:
                    if "uploadId" in req.query:
                        self.abort(key, req.query["uploadId"])
                    else:
                        self.retire(key)
                return web.Response(status=204)
            body = await req.read()
            if sha(body) != req.headers.get("x-amz-content-sha256"):
                raise web.HTTPBadRequest()
            uid = req.query.get("uploadId")
            if req.method == "POST" and "uploads" in req.query:
                uid = uuid.uuid4().hex
                with self.db:
                    self.db.execute(
                        "INSERT INTO td_uploads VALUES(?,?,unixepoch())", (uid, key)
                    )
                return xml(
                    "InitiateMultipartUploadResult",
                    Bucket="drive",
                    Key=key,
                    UploadId=uid,
                )
            if req.method == "PUT":
                num = req.query.get("partNumber", "1")
                if not re.fullmatch(r"[0-9]{1,5}", num) or not 1 <= int(num) <= 10000:
                    raise web.HTTPBadRequest()
                return await self.put(key, uid, int(num), body)
            if req.method == "POST" and uid:
                return self.complete(key, uid, body)
            raise web.HTTPBadRequest()

    def abort(self, key, uid):
        if self.db.execute(
            "DELETE FROM td_uploads WHERE id=? AND key=?", (uid, key)
        ).rowcount:
            self.db.execute("DELETE FROM td_staging WHERE upload=?", (uid,))

    def retire(self, key):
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

    def complete(self, key, uid, body):
        try:
            root = ET.fromstring(body)
            requested = [
                (int(p.findtext("{*}PartNumber")), p.findtext("{*}ETag").strip('"'))
                for p in root.findall("{*}Part")
            ]
        except (ET.ParseError, TypeError, AttributeError, ValueError):
            raise web.HTTPBadRequest()
        parts = self.db.execute(
            """SELECT s.* FROM td_staging s JOIN td_uploads u ON s.upload=u.id
            WHERE u.key=? AND u.id=? ORDER BY s.num""",
            (key, uid),
        ).fetchall()
        expected = [(i, p["etag"]) for i, p in enumerate(parts, 1)]
        if (
            not parts
            or requested != expected
            or any(i != p["num"] for i, p in enumerate(parts, 1))
        ):
            raise web.HTTPBadRequest()
        etag = sha("".join(p["digest"] for p in parts).encode()) + "-" + str(len(parts))
        with self.db:
            self.publish(key, parts, etag)
            self.abort(key, uid)
        return xml(
            "CompleteMultipartUploadResult", Bucket="drive", Key=key, ETag=f'"{etag}"'
        )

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
                async for data in self.remote.legacy(part, a, b):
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
                if payload is None:
                    payload = await self.remote.download(part)
                yield self.decrypt(part, payload)[a:b]

    async def read(self, req, key):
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
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
        res = web.StreamResponse(status=206 if partial else 200, headers=headers)
        if req.method == "HEAD" or not size:
            return res
        remaining = end - start
        try:
            async for data in self.chunks(key, start, end):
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
