import asyncio
import hashlib
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import make_mocked_request

from drive import files, telegram
from drive.catalog import configure, open_db, set_meta
from drive.gateway import Gateway
from drive.privacy import overhead


@pytest.fixture
def gw(tmp_path):
    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        yield Gateway(tmp_path, db, AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["standard", "enhanced", "maximum"])
async def test_progress_until_telegram_ack(gw, mode):
    recipient = "" if mode == "standard" else "0" * 64
    set_meta(gw.db, "mode", mode)
    set_meta(gw.db, "recipient", recipient)
    uid = files.create_session(
        gw.db, {"uri": "tgvault://my/test", "size": 13}, recipient
    )["session_id"]
    size = 13 + (overhead(uid) if recipient else 0)
    await files.upload(gw, uid, 0, bytes(size), bool(recipient))
    status = gw.upload_progress(uid)
    assert (
        status["server"] == 13 and status["confirmed"] == 0 and status["pending"] == 1
    )
    local = gw.db.execute("SELECT local FROM td_parts").fetchone()[0]
    gw.remote.sending = (local, size)
    assert gw.upload_progress(uid)["sending"] == 13
    assert gw.upload_progress(uid)["confirmed"] == 0
    gw.remote.send.return_value = (1, 2)
    assert await telegram.upload_one(gw)
    status = gw.upload_progress(uid)
    assert status["confirmed"] == status["server"] == 13
    assert status["sending"] == status["pending"] == 0


@pytest.mark.asyncio
async def test_worker_wakes_on_new_block(gw):
    set_meta(gw.db, "index_sync", "0")
    gw.remote.client.is_connected = lambda: True
    gw.remote.send.return_value = (4, 7)
    task = asyncio.create_task(telegram.worker(gw))
    try:
        await asyncio.sleep(0.05)
        for key in ["a", "b"]:
            await gw.put(key, None, 1, b"x")
            async with asyncio.timeout(0.7):
                while gw.db.execute(
                    "SELECT 1 FROM td_parts WHERE local IS NOT NULL"
                ).fetchone():
                    await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_download_progress_and_failure(gw):
    from drive.transfers import Download

    req = make_mocked_request("GET", "/content/a")
    await gw.put("file", None, 1, b"abc")
    with gw.db:
        gw.db.execute("UPDATE td_parts SET local=NULL,message=1,document=2")
    gw.remote.download.return_value = b"abc"
    transfer = Download("file", 3)
    await gw.read(req, "file", progress=transfer)
    assert transfer.status()["sent"] == 3 and transfer.state == "sent"
    gw.remote.download.return_value = b"bad"
    transfer = Download("file", 3)
    from aiohttp import web

    with pytest.raises(web.HTTPServiceUnavailable):
        await gw.read(
            make_mocked_request("GET", "/content/a"), "file", progress=transfer
        )
    assert transfer.status()["error"] == "corrupt"
    assert transfer.status()["sent"] == 0


def remote_parts(gw, chunks):
    with gw.db:
        gw.record_object("clip", sum(map(len, chunks)), "test")
        for i, chunk in enumerate(chunks, 1):
            gw.db.execute(
                "INSERT INTO td_parts(key,num,size,message,document,digest) VALUES('clip',?,?,?,?,?)",
                (i, len(chunk), i, i, hashlib.sha256(chunk).hexdigest()),
            )

    async def get(part):
        return chunks[part["num"] - 1]

    gw.remote.download.side_effect = get


@pytest.mark.asyncio
async def test_player_aborts_while_writing(gw, monkeypatch):
    from aiohttp import web

    from drive.transfers import Download

    remote_parts(gw, [b"abc", b"def"])
    write = AsyncMock(side_effect=ConnectionError("Connection lost"))
    monkeypatch.setattr(web.StreamResponse, "write", write)
    progress = Download("clip", 6)
    req = make_mocked_request("GET", "/content/clip")
    await gw.read(req, "clip", progress=progress)
    assert progress.state == "cancelled" and progress.sent == 0
    assert not gw.ahead and not gw.readers


@pytest.mark.asyncio
async def test_prefetch_before_reader_continues(gw, monkeypatch):
    chunks = [bytes(512 * 1024), b"b" * 1234]
    remote_parts(gw, chunks)

    def no_temp(*a, **kw):
        pytest.fail("La primera lectura no necesita otra copia en disco")

    monkeypatch.setattr("drive.gateway.tempfile.TemporaryFile", no_temp)
    reader = gw.chunks("clip", 0, sum(map(len, chunks)))
    first = await anext(reader)
    await asyncio.sleep(0.05)
    assert gw.remote.download.await_count == 2
    assert first + b"".join([x async for x in reader]) == b"".join(chunks)
    assert gw.remote.download.await_count == 2


@pytest.mark.asyncio
async def test_seek_reuses_nearby_verified_frames(gw):
    remote_parts(gw, [b"abcdefgh", b"12345678"])
    for start, expected in [(1, b"bc"), (9, b"23"), (2, b"cd")]:
        assert (
            b"".join([part async for part in gw.chunks("clip", start, start + 2)])
            == expected
        )
    assert gw.remote.download.await_count == 2


@pytest.mark.asyncio
async def test_telegram_reads_dont_wait_for_upload(gw):
    payload = b"bytes"
    client = AsyncMock()
    tg = telegram.Telegram(client, 1, gw.db)
    tg.resolve = AsyncMock(
        return_value=SimpleNamespace(media=object(), file=SimpleNamespace(size=5))
    )
    client.download_media.return_value = payload
    async with tg.lock:
        async with asyncio.timeout(0.5):
            assert await tg.download({"size": 5}) == payload


@pytest.mark.asyncio
async def test_real_request_layout_and_integrity(gw):
    from contextlib import asynccontextmanager

    from drive.transfers import Download, current_download

    size = 3 * 1024**2 + 60
    body = hashlib.shake_256(b"payload").digest(size)
    active = 0
    peak = 0

    @asynccontextmanager
    async def stream(media, *, offset, limit, stride, request_size):
        async def chunks():
            nonlocal active, peak
            for i in range(limit):
                active += 1
                peak = max(active, peak)
                try:
                    await asyncio.sleep(0.01)
                    pos = offset + i * stride
                    yield body[pos : pos + request_size]
                finally:
                    active -= 1

        gen = chunks()
        try:
            yield gen
        finally:
            await gen.aclose()

    tg = telegram.Telegram(SimpleNamespace(iter_download=stream), 1, gw.db)
    tg.resolve = AsyncMock(
        return_value=SimpleNamespace(media=1, file=SimpleNamespace(size=size))
    )
    progress = Download("k", size - 60, 60)
    token = current_download.set(progress)
    try:
        assert await tg.download({"size": size}) == body
        assert progress.received == size - 60
        assert peak == 1 and not active
    finally:
        current_download.reset(token)


@pytest.mark.asyncio
async def test_parallel_upload_confirmed_only_after_last_request(gw):
    from telethon import functions, types

    packet = 512 * 1024
    data = b"x" * (11 * 1024 * 1024 + 15)

    class Client:
        active = peak = 0

        def __init__(self):
            self.parts = {}

        async def __call__(self, r):
            assert isinstance(r, functions.upload.SaveBigFilePartRequest)
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            assert r.file_total_parts == 23 and not r.file_part in self.parts
            assert len(r.bytes) <= packet
            self.parts[r.file_part] = r.bytes
            return True

    c = Client()
    tg = telegram.Telegram(c, 1, gw.db)
    f = await tg.upload(data, "sample")
    assert isinstance(f, types.InputFileBig)
    assert b"".join(c.parts[i] for i in range(23)) == data
    assert 1 < c.peak <= 4 and c.active == 0
    assert tg.sending == ("sample", len(data))


@pytest.mark.asyncio
async def test_upload_keeps_acknowledged_parts_after_premium_wait(gw):
    seen = {}
    stopped = None
    loop = asyncio.get_running_loop()

    async def accept(request):
        nonlocal stopped
        if request.file_part == 5 and stopped is None:
            stopped = loop.time()
            raise telegram.errors.FloodPremiumWaitError(None, capture=1)
        if stopped is not None:
            assert loop.time() - stopped >= 1
        assert request.file_part not in seen
        seen[request.file_part] = request.file_id
        return True

    tg = telegram.Telegram(accept, 1, gw.db)
    body = bytes(11 * 1024**2 + 1)
    file = await tg.upload(body, "part")
    assert seen == dict.fromkeys(range(23), file.id)
    assert tg.sending == ("part", len(body))
    assert tg.upload_requests < telegram.UPLOAD_REQUESTS


@pytest.mark.asyncio
async def test_files_after_reference_refresh(gw, monkeypatch):
    from telethon import errors

    tg = telegram.Telegram(AsyncMock(), 1, gw.db)
    tg.resolve = AsyncMock(
        side_effect=[
            SimpleNamespace(file=SimpleNamespace(size=10)),
            SimpleNamespace(file=SimpleNamespace(size=10)),
        ]
    )
    tg.client.download_media.side_effect = [
        errors.FileReferenceExpiredError(None),
        b"x" * 10,
    ]
    assert await tg.download({"size": 10}) == b"x" * 10
    assert tg.resolve.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", telegram.WAITS)
async def test_cooldown_shared_by_reads_and_uploads(gw, wait):
    client = AsyncMock()
    tg = telegram.Telegram(client, 1, gw.db)
    tg.resolve = AsyncMock(side_effect=wait(None, capture=15))
    with pytest.raises(wait):
        await tg.download({"size": 1})
    with pytest.raises(TimeoutError):
        await tg.send(b"x", "a")
    client.upload_file.assert_not_called()
    with pytest.raises(TimeoutError):
        await tg.download({"size": 1})
    assert tg.resolve.await_count == 1


@pytest.mark.asyncio
async def test_cancel_read_cleans_ahead_and_pending(gw):
    from drive.transfers import Download

    remote_parts(gw, [b"a" * 16, b"b" * 16])
    blocked = asyncio.Event()
    release = asyncio.Event()

    async def stalled(part):
        if part["num"] == 2:
            blocked.set()
            await release.wait()
        return (b"a" if part["num"] == 1 else b"b") * 16

    gw.remote.download.side_effect = stalled
    progress = Download("clip", 32)
    stream = gw.chunks("clip", 0, 32, progress=progress)
    assert await anext(stream) == b"a" * 16
    await asyncio.wait_for(blocked.wait(), 1)
    progress.cancel()
    await stream.aclose()
    await asyncio.sleep(0.05)
    assert not gw.loading and not gw.ahead and not gw.readers


@pytest.mark.asyncio
async def test_incomplete_telegram_part(gw):
    client = AsyncMock()
    tg = telegram.Telegram(client, 1, gw.db)
    tg.resolve = AsyncMock(return_value=SimpleNamespace(file=SimpleNamespace(size=10)))
    client.download_media.return_value = b"short"
    with pytest.raises(OSError):
        await tg.download({"size": 10})


@pytest.mark.asyncio
async def test_read_waits_until_cooldown_expires(gw, monkeypatch):
    tg = telegram.Telegram(None, 1, gw.db)
    tg.paused_until = 100
    clock = iter([99.9, 99.999, 100, 100])
    monkeypatch.setattr(
        telegram, "time", SimpleNamespace(time=lambda: next(clock), monotonic=lambda: 0)
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    async with tg.read_request():
        assert asyncio.sleep.await_count == 2


@pytest.mark.asyncio
async def test_download_continues_at_next_offset_after_telegram_wait(gw, monkeypatch):
    from contextlib import asynccontextmanager

    offsets = []
    packet = telegram.PACKET
    size = packet * 2

    @asynccontextmanager
    async def stream(media, *, offset, limit, stride, request_size):
        offsets.append(offset)

        async def chunks():
            if offset == 0:
                yield b"a" * packet
                raise telegram.errors.FloodWaitError(None, capture=1)
            yield b"b" * packet

        yield chunks()

    tg = telegram.Telegram(SimpleNamespace(iter_download=stream), 1, gw.db)
    tg.resolve = AsyncMock(
        return_value=SimpleNamespace(media=1, file=SimpleNamespace(size=size))
    )
    start = asyncio.get_running_loop().time()
    assert await tg.download({"size": size}) == b"a" * packet + b"b" * packet
    assert asyncio.get_running_loop().time() - start >= 1
    assert offsets == [0, packet]


@pytest.mark.asyncio
async def test_seek_stops_waiting_for_telegram_before_first_byte(gw):
    ready = asyncio.Event()
    cancelled = asyncio.Event()
    remote_parts(gw, [b"test"])

    async def stalled(part):
        ready.set()
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()

    gw.remote.download.side_effect = stalled
    transport = SimpleNamespace(is_closing=lambda: False)
    req = SimpleNamespace(
        method="GET", headers={"Range": "bytes=1-"}, transport=transport
    )
    task = asyncio.create_task(gw.read(req, "clip"))
    try:
        await asyncio.wait_for(ready.wait(), 1)
        transport.is_closing = lambda: True
        await asyncio.wait_for(cancelled.wait(), 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert gw.readers == 0 and not gw.loading
