import asyncio
import hashlib
from contextlib import asynccontextmanager, closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from telethon import errors, functions, types

from drive.catalog import BLOCK, configure, create, meta, open_db, set_meta
from drive.gateway import Gateway
from drive.integrity import Mismatch, compare, file_hashes
from drive.telegram import Telegram, upload_one


class Client:
    def __init__(self, content):
        self.body = content
        self.step = 3
        self.offsets = []
        self.downloads = []
        self.bad = False
        self.document = types.Document(
            33, 99, b"ref", None, "application/octet-stream", len(content), 1, []
        )
        self.msg = SimpleNamespace(
            chat_id=7,
            document=self.document,
            media=self.document,
            file=SimpleNamespace(size=len(content)),
        )

    async def get_messages(self, peer, ids):
        return self.msg

    async def __call__(self, request):
        assert isinstance(request, functions.upload.GetFileHashesRequest)
        assert request.location.id == self.document.id
        assert request.location.file_reference == self.document.file_reference
        bytes(request)
        self.offsets.append(request.offset)
        if not self.step:
            return []
        start = request.offset // self.step * self.step
        body = self.body[start : start + self.step]
        return [
            types.FileHash(
                start,
                len(body),
                b"x" * 32 if self.bad else hashlib.sha256(body).digest(),
            )
        ]

    async def download_media(self, msg, file):
        self.downloads.append((0, len(self.body)))
        return self.body

    @asynccontextmanager
    async def iter_download(self, media, *, offset, request_size, **kwargs):
        async def chunks():
            for i in range(offset, len(self.body), request_size):
                piece = self.body[i : i + request_size]
                self.downloads.append((i, len(piece)))
                yield piece

        yield chunks()


@pytest.fixture
def gw(tmp_path):
    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        set_meta(db, "mode", "standard")
        tg = Telegram(Client(b"abcdefg"), 7, db)
        tg.send = AsyncMock(return_value=(47, 33))
        yield Gateway(tmp_path, db, tg)


def row(gw):
    return gw.db.execute("SELECT * FROM td_parts").fetchone()


@pytest.mark.asyncio
async def test_file_hash_ranges(gw):
    client = gw.remote.client
    spans = await file_hashes(gw.remote, client.document, 0, 7)
    assert client.offsets == [0, 3, 6]
    assert compare(spans, client.body)
    with pytest.raises(Mismatch):
        compare(spans, b"abXdefg")
    assert await file_hashes(gw.remote, client.document, 1, 6) == spans[:2]
    client.step = 0
    assert not await file_hashes(gw.remote, client.document, 0, 7)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["standard", "enhanced", "maximum"])
@pytest.mark.parametrize("size", [0, 1, BLOCK, BLOCK + 1])
async def test_upload_and_check(gw, mode, size):
    from drive import files
    from drive.privacy import overhead

    client = gw.remote.client
    recipient = "" if mode == "standard" else "0" * 64
    set_meta(gw.db, "mode", mode)
    set_meta(gw.db, "recipient", recipient)
    uid = files.create_session(
        gw.db, {"uri": "tgvault://my/test", "size": size}, recipient
    )["session_id"]
    client.step = 1024**2
    for i in range(max(1, (size + BLOCK - 1) // BLOCK)):
        frame = bytes(
            min(size - i * BLOCK, BLOCK) + (overhead(uid) if recipient else 0)
        )
        client.body = frame
        client.document.size = client.msg.file.size = len(frame)
        await files.upload(gw, uid, i, frame, bool(recipient))
        assert await upload_one(gw)
        assert not list(gw.spool.iterdir())
    assert bool(client.offsets) == bool(size or recipient)
    assert not client.downloads
    if size or recipient:
        assert gw.integrity.uploads


@pytest.mark.asyncio
async def test_bad_remote_keeps_original_and_never_resends(gw):
    client = gw.remote.client
    await gw.put("data/file", None, 1, client.body)
    client.bad = True
    for _ in range(3):
        with gw.db:
            gw.db.execute("UPDATE td_parts SET retry=0")
        assert await upload_one(gw)
    assert not await upload_one(gw)
    assert gw.remote.send.await_count == 1
    assert row(gw)["error"] == "Mismatch"
    assert (gw.spool / row(gw)["local"]).read_bytes() == client.body
    client.bad = False
    await gw.put("data/next", None, 1, client.body)
    assert await upload_one(gw)
    assert not gw.db.execute(
        "SELECT local FROM td_parts WHERE key='data/next'"
    ).fetchone()[0]


@pytest.mark.asyncio
async def test_replaced_document(gw):
    client = gw.remote.client
    await gw.put("data/file", None, 1, client.body)
    assert await upload_one(gw)
    client.document.id += 1
    with pytest.raises(Mismatch):
        await gw.load_part(row(gw), True)
    assert not client.downloads


@pytest.mark.asyncio
async def test_no_hash_fallback_and_switches(gw):
    client = gw.remote.client
    assert gw.integrity.settings() == {"verify_upload": True, "verify_download": True}
    client.step = 0
    await gw.put("data/file", None, 1, client.body)
    assert await upload_one(gw)
    assert len(client.downloads) == 1
    assert not row(gw)["local"]
    await gw.integrity.handle(
        SimpleNamespace(
            method="PUT",
            content_length=20,
            json=AsyncMock(return_value={"verify_upload": False}),
        ),
        "s",
    )
    assert meta(gw.db, "verify_upload") == "0"
    assert gw.integrity.settings()["verify_download"]
    client.offsets.clear()
    await gw.put("data/file", None, 1, client.body)
    assert await upload_one(gw)
    assert not client.offsets
    client.step = 3
    assert await gw.load_part(row(gw), True) == client.body
    assert client.offsets
    set_meta(gw.db, "verify_download", 0)
    client.offsets.clear()
    client.body = b"changed"
    with pytest.raises(ValueError, match="Bloque"):
        await gw.load_part(row(gw), True)
    assert not client.offsets
    with pytest.raises(web.HTTPBadRequest):
        await gw.integrity.handle(
            SimpleNamespace(
                method="PUT",
                content_length=20,
                json=AsyncMock(return_value={"verify_upload": 0}),
            ),
            "s",
        )


@pytest.mark.asyncio
async def test_bad_download_retries_once(gw):
    client = gw.remote.client
    set_meta(gw.db, "verify_upload", 0)
    await gw.put("data/file", None, 1, client.body)
    await upload_one(gw)
    client.bad = True
    with pytest.raises(Mismatch):
        await gw.load_part(row(gw), True)
    assert len(client.downloads) == 2
    assert not gw.cached


@pytest.mark.asyncio
async def test_manual_check(gw):
    client = gw.remote.client
    await gw.put("data/file", None, 1, client.body)
    await upload_one(gw)
    folder = create(gw.db, "0", "Carpeta")
    item = create(gw.db, folder["id"], "Prueba", "data/file", 7)
    gw.db.commit()
    job = gw.integrity
    await job.start("sid", [folder["id"], item["id"]])
    await job.task
    assert job.status["state"] == "checked"
    assert job.status["files"] == 1 and job.status["blocks"] == 1
    assert job.status["last"]
    client.msg = None
    await job.start("sid", [item["id"]])
    await job.task
    assert job.status["state"] == "missing" and job.status["errors"] == 1


@pytest.mark.asyncio
async def test_remote_wait(gw):
    client = gw.remote.client
    client.get_messages = AsyncMock(side_effect=errors.FloodWaitError(None, capture=3))
    await gw.put("data/file", None, 1, client.body)
    assert await upload_one(gw)
    assert meta(gw.db, "wait_until")
    assert row(gw)["local"]
    assert not await upload_one(gw)


@pytest.mark.asyncio
@pytest.mark.parametrize("offset,limit", [(0, 3), (4, 3), (3, 0), (3, 5)])
async def test_incomplete_or_repeated_hash_page(gw, offset, limit):
    client = gw.remote.client
    page = types.FileHash(0, 3, b"x" * 32)
    gw.remote.client = AsyncMock(
        side_effect=[[page], [types.FileHash(offset, limit, b"x" * 32)]]
    )
    assert not await file_hashes(gw.remote, client.document, 0, 7)
    assert gw.remote.client.await_count == 2


@pytest.mark.asyncio
async def test_reference_expires_when_checking_upload(gw):
    client = gw.remote.client
    request = AsyncMock(
        side_effect=[
            errors.FileReferenceExpiredError(None),
            [types.FileHash(0, 7, hashlib.sha256(client.body).digest())],
        ]
    )
    request.get_messages = AsyncMock(return_value=client.msg)
    gw.remote.client = request
    await gw.put("data/file", None, 1, client.body)
    assert await upload_one(gw)
    assert request.await_count == request.get_messages.await_count == 2
    assert not row(gw)["local"]


@pytest.mark.asyncio
async def test_legacy_range_and_partial_manual_result(gw):
    client = gw.remote.client
    client.body = b"a" * BLOCK
    client.step = 128 * 1024
    client.document.size = client.msg.file.size = BLOCK
    with gw.db:
        gw.record_object("clip", BLOCK, "original")
        gw.db.execute("UPDATE td_formats SET mode='import'")
        gw.db.execute(
            "INSERT INTO td_parts(key,num,size,message,legacy) VALUES('clip',1,?,47,1)",
            (BLOCK,),
        )
        item = create(gw.db, "0", "Video", "clip", BLOCK)
    start = BLOCK // 2 + 123
    chunk = b"".join([part async for part in gw.chunks("clip", start, start + 12)])
    assert chunk == b"a" * 12
    assert len(client.downloads) == 1
    assert client.offsets == [start]
    client.bad = True
    with pytest.raises(Mismatch):
        await anext(gw.chunks("clip", start, start + 5))
    client.bad = False
    await gw.integrity.start("s", [item["id"]])
    await gw.integrity.task
    assert gw.integrity.status["state"] == "partial"
    assert "last" not in gw.integrity.status


@pytest.mark.asyncio
async def test_manual_uses_original_digest_and_can_cancel(gw):
    client = gw.remote.client
    set_meta(gw.db, "verify_upload", 0)
    set_meta(gw.db, "verify_download", 0)
    await gw.put("key", None, 1, client.body)
    await upload_one(gw)
    item = create(gw.db, "0", "Example", "key", 7)
    gw.db.commit()
    client.body = b"changed"
    job = gw.integrity
    await job.start("s", [item["id"]])
    await job.task
    assert client.downloads
    assert job.status["state"] == "damaged"
    assert row(gw)["digest"] == hashlib.sha256(b"abcdefg").hexdigest()
    gate = asyncio.Event()

    async def hold(*_):
        gate.set()
        await asyncio.Event().wait()

    gw.remote.check_part = hold
    await job.start("s", [item["id"]])
    await asyncio.wait_for(gate.wait(), 2)
    with pytest.raises(web.HTTPConflict):
        await job.start("t", [item["id"]])
    foreign = await job.handle(SimpleNamespace(method="DELETE"), "t")
    assert foreign["job"] is None and not job.task.done()
    await job.handle(SimpleNamespace(method="DELETE"), "s")
    assert job.status["state"] == "cancelled" and not gw.readers
