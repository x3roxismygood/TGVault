import asyncio
import sqlite3
import tracemalloc
from contextlib import closing
from hashlib import sha256
from types import SimpleNamespace

import pytest
from aiohttp import web
from telethon import types

from drive import backup, files, telegram
from drive.catalog import BLOCK, DB_NAME, SCHEMA, configure, open_db, set_meta
from drive.gateway import Gateway, byte_range
from drive.privacy import overhead
from drive.telegram import upload_one


class Telegram:
    def __init__(self):
        self.parts = {}

    async def send(self, payload, local):
        message = len(self.parts) + 1
        self.parts[message] = payload
        return message, message + 100

    async def download(self, part):
        return self.parts[part["message"]]


@pytest.fixture
def gw(tmp_path):
    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        yield Gateway(tmp_path, db, Telegram())


SIZES = [
    0,
    1,
    BLOCK - 1,
    BLOCK,
    BLOCK + 1,
    9999 * BLOCK,
    10000 * BLOCK,
    10001 * BLOCK,
    10000 * BLOCK + 1,
    500 * 10**9,
    10**12,
    5 * 10**12,
    10 * 10**12,
    100 * 10**12,
    2**53 - 1,
]


@pytest.mark.parametrize("mode", ["standard", "enhanced", "maximum"])
def test_virtual_sizes(gw, mode):
    recipient = "" if mode == "standard" else "f" * 64
    set_meta(gw.db, "mode", mode)
    set_meta(gw.db, "recipient", recipient)
    assert files.POLICY["max_size"] == 0
    for size in SIZES:
        uid = files.create_session(
            gw.db, {"uri": f"tgvault://my/{size}", "size": size}, recipient
        )["session_id"]
        count = max(1, (size + BLOCK - 1) // BLOCK)
        assert count <= 2**28
        for index in {0, count // 2, count - 1}:
            length = min(BLOCK, size - index * BLOCK)
            assert files.part_length(size, index) == length
            if length:
                assert byte_range(
                    f"bytes={index * BLOCK}-{index * BLOCK + length - 1}", size
                ) == (index * BLOCK, index * BLOCK + length)
        if recipient:
            assert int(uid.split(".")[1]) == size
        with pytest.raises(ValueError):
            files.part_length(size, count)
    for size in [-1, True, 2.5, "12", 2**53, 2**63]:
        with pytest.raises(ValueError):
            files.create_session(
                gw.db, {"uri": "tgvault://my/x", "size": size}, recipient
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["standard", "enhanced", "maximum"])
async def test_progressive(gw, mode, monkeypatch):
    monkeypatch.setattr(files, "BLOCK", 128)
    recipient = "" if mode == "standard" else "f" * 64
    set_meta(gw.db, "mode", mode)
    set_meta(gw.db, "recipient", recipient)
    uid = files.create_session(
        gw.db, {"uri": "tgvault://my/file", "size": 8193}, recipient
    )["session_id"]
    original = sha256()
    for i in range(65):
        payload = bytes([i]) * files.part_length(8193, i) + (
            bytes(overhead(uid)) if recipient else b""
        )
        original.update(payload)
        await files.upload(gw, uid, i, payload, bool(recipient))
        if i < 64:
            assert not gw.db.execute("SELECT 1 FROM td_objects").fetchone()
        assert await upload_one(gw)
        assert not list(gw.spool.iterdir())
        if i == 32:
            gw.db.execute("UPDATE td_uploads SET touched=0")
            gw.clean()
            gw = Gateway(gw.spool.parent, gw.db, gw.remote)
    key, size = gw.db.execute("SELECT key,size FROM td_objects").fetchone()
    reconstructed = sha256()
    async for piece in gw.chunks(key, 0, size):
        reconstructed.update(piece)
    assert reconstructed.digest() == original.digest()


@pytest.mark.asyncio
async def test_migrate_partial_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "BLOCK", 1)
    with closing(sqlite3.connect(tmp_path / DB_NAME)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA + "PRAGMA user_version=1;")
        configure(db, "http://localhost")
        set_meta(db, "mode", "standard")
        uid = files.create_session(db, {"uri": "tgvault://my/partial", "size": 2})[
            "session_id"
        ]
        digest = sha256(b"x").hexdigest()
        db.execute(
            "INSERT INTO td_staging VALUES(?,1,1,?,'block',?)", (uid, digest, digest)
        )
        db.commit()
    with closing(open_db(tmp_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        gw = Gateway(tmp_path, db, Telegram())
        (gw.spool / "block").write_bytes(b"x")
        assert await upload_one(gw)
        remote = gw.remote
    with closing(open_db(tmp_path)) as db:
        gw = Gateway(tmp_path, db, remote)
        assert gw.upload_status(uid)["received"] == 1
        await files.upload(gw, uid, 1, b"y")
        key = db.execute("SELECT key FROM td_objects").fetchone()[0]
        assert b"".join([part async for part in gw.chunks(key, 0, 2)]) == b"xy"


@pytest.mark.asyncio
async def test_backpressure_and_cancel(gw, monkeypatch):
    monkeypatch.setattr(files, "BLOCK", 1)
    uid = files.create_session(gw.db, {"uri": "tgvault://my/q", "size": 20})[
        "session_id"
    ]
    for i in range(8):
        await files.upload(gw, uid, i, b"x")
    assert gw.upload_status(uid) == {"received": 8, "full": True}
    with pytest.raises(web.HTTPServiceUnavailable):
        await files.upload(gw, uid, 8, b"x")
    with pytest.raises(web.HTTPServiceUnavailable):
        await gw.put("data/edit", None, 1, b"x")
    assert sum(p.stat().st_size for p in gw.spool.iterdir()) == 8
    set_meta(gw.db, "wait_until", 2**40)
    assert not await upload_one(gw)
    set_meta(gw.db, "wait_until", 0)
    assert await upload_one(gw)
    assert not gw.queue_full()
    with gw.db:
        files.change(gw, "DELETE file/upload", {"id": uid})
    gw.clean()
    assert not list(gw.spool.iterdir())
    assert gw.db.execute("SELECT message FROM td_retired").fetchone()[0] == 1
    assert not gw.db.execute("SELECT 1 FROM td_parts").fetchone()


@pytest.mark.asyncio
async def test_many_parts(gw, tmp_path):
    db = gw.db
    count = 150000
    key = "data/virtual"
    checksum = sha256(b"x").hexdigest()
    with db:
        set_meta(db, "owner", "42")
        set_meta(db, "index_id", "1" * 32)
        set_meta(db, "mode", "standard")
        db.execute("INSERT INTO td_uploads VALUES('id',?,unixepoch())", (key,))
        db.execute(
            """WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<?)
            INSERT INTO td_parts(key,num,size,digest,message,document)
            SELECT ?,i,1,?,1,101 FROM seq""",
            (count, key, checksum),
        )
        tracemalloc.start()
        try:
            gw.complete(key, "id", count)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 2 * 1024**2
    gw.remote.parts[1] = b"x"
    for idx in (0, count // 2, count - 1):
        steps = []
        db.set_progress_handler(lambda steps=steps: steps.append(1) or 0, 1000)
        try:
            assert await anext(gw.chunks(key, idx, idx + 1)) == b"x"
        finally:
            db.set_progress_handler(None, 0)
        assert len(steps) < 5
    with db:
        db.execute("INSERT INTO td_uploads VALUES('other','unpublished',unixepoch())")
        db.execute(
            "INSERT INTO td_parts(key,num,size,message,document) VALUES('unpublished',1,5,4,104)"
        )
    archive = tmp_path / "test.tgv"
    _, path = backup.snapshot(tmp_path, None, archive)
    assert path == archive
    restored = tmp_path / "new"
    restored.mkdir()
    await backup.restore_index(restored, path)
    with closing(open_db(restored)) as copy:
        assert copy.execute("SELECT count(*) FROM td_parts").fetchone()[0] == count
        assert (
            copy.execute(
                "SELECT max(num) FROM td_parts WHERE key=?", (key,)
            ).fetchone()[0]
            == count
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_repair_queued_part(gw, monkeypatch, missing):
    monkeypatch.setattr(files, "BLOCK", 1)
    uid = files.create_session(gw.db, {"uri": "tgvault://my/repair", "size": 3})[
        "session_id"
    ]
    await files.upload(gw, uid, 0, b"a")
    assert await upload_one(gw)
    await files.upload(gw, uid, 1, b"b")
    queued = next(gw.spool.iterdir())
    if missing:
        queued.unlink()
    else:
        queued.write_bytes(b"X")
    with pytest.raises(ValueError, match="dañado"):
        await files.upload(gw, uid, 2, b"c")
    assert not gw.db.execute("SELECT 1 FROM td_objects").fetchone()
    assert gw.upload_status(uid)["repair"] == 1
    await files.upload(gw, uid, 1, b"b")
    key = gw.db.execute("SELECT key FROM td_objects").fetchone()[0]
    assert b"".join([part async for part in gw.chunks(key, 0, 3)]) == b"abc"
    assert len(gw.remote.parts) == 1


@pytest.mark.asyncio
async def test_disk_full(gw, monkeypatch):

    uid = files.create_session(gw.db, {"uri": "tgvault://my/space", "size": 1})[
        "session_id"
    ]
    with monkeypatch.context() as patch:
        patch.setattr(
            "drive.gateway.shutil.disk_usage", lambda path: SimpleNamespace(free=0)
        )
        with pytest.raises(web.HTTPInsufficientStorage):
            await files.upload(gw, uid, 0, b"x")
    assert not list(gw.spool.iterdir())
    assert gw.upload_status(uid)["received"] == 0
    await files.upload(gw, uid, 0, b"x")
    assert gw.upload_status(uid)["complete"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["standard", "enhanced", "maximum"])
async def test_last_block_above_old_limit(gw, mode):
    recipient = "" if mode == "standard" else "b" * 64
    db = gw.db
    set_meta(db, "mode", mode)
    set_meta(db, "recipient", recipient)
    size = BLOCK * 10000 + 1
    uid = files.create_session(
        db, {"uri": "tgvault://my/big", "size": size}, recipient
    )["session_id"]
    key = db.execute("SELECT key FROM td_uploads WHERE id=?", (uid,)).fetchone()[0]
    extra = overhead(uid) if recipient else 0
    with db:
        db.execute(
            """WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<10000)
            INSERT INTO td_parts(key,num,size,digest,message,document)
            SELECT ?,i,?,?,i,i+1 FROM seq""",
            (key, BLOCK + extra, "f" * 64),
        )
        db.execute("INSERT INTO td_progress VALUES(?,10000)", (key,))
    last = b"!" + bytes(extra)
    await files.upload(gw, uid, 10000, last, bool(recipient))
    await files.upload(gw, uid, 10000, last, bool(recipient))
    assert gw.upload_status(uid) == {"complete": True}
    assert db.execute("SELECT size FROM entries WHERE name='big'").fetchone()[0] == size
    start = 10000 * (BLOCK + extra)
    assert await anext(gw.chunks(key, start, start + len(last))) == last
    home = "tgvault://my/"
    with db:
        files.create(db, "0", "folder")
        files.change(
            gw,
            "POST file/move",
            {"uris": [home + "big"], "dst": home + "folder", "copy": True},
        )
        files.change(
            gw, "POST file/rename", {"uri": home + "folder/big", "new_name": "renamed"}
        )
        files.change(
            gw, "POST file/move", {"uris": [home + "folder/renamed"], "dst": home}
        )
        files.change(gw, "DELETE file", {"uris": [home + "renamed"]})
        files.change(gw, "POST file/restore", {"uris": ["tgvault://trash/renamed"]})
        found = files.listing(db, {"uri": home + "?name=renamed"})["files"]
        assert len(found) == 1 and found[0]["size"] == size
        files.change(
            gw, "DELETE file", {"uris": [home + "big"], "skip_soft_delete": True}
        )
        assert db.execute("SELECT count(*) FROM td_parts").fetchone()[0] == 10001
        db.execute("DELETE FROM td_parts WHERE key=? AND num=1", (key,))
    with pytest.raises(OSError):
        await anext(gw.chunks(key, start, start + len(last)))
    with db:
        files.change(gw, "DELETE file", {"uris": [home + "renamed"]})
        files.change(gw, "DELETE file/trash", {})
    assert not db.execute("SELECT 1 FROM td_parts").fetchone()
    assert db.execute("SELECT count(*) FROM td_retired").fetchone()[0] == 9999


class LostReply:
    def __init__(self, crash):
        self.crash = crash
        self.sent = []
        self.saved = []

    async def upload_file(self, file, **kwargs):
        return file

    async def __call__(self, request):
        assert isinstance(request.peer, types.InputPeerSelf)
        self.sent.append(request.random_id)
        self.body = request.media.file.getvalue()
        doc = types.Document(
            77,
            0,
            b"",
            None,
            request.media.mime_type,
            len(self.body),
            1,
            request.media.attributes,
        )
        msg = types.Message(
            55,
            types.PeerUser(42),
            media=types.MessageMediaDocument(document=doc),
            out=True,
        )
        if self.crash is not ConnectionError or len(self.sent) > 1:
            self.saved.append(msg)
        if len(self.sent) == 1:
            raise self.crash()
        return types.Updates([types.UpdateNewMessage(msg, 1, 1)], [], [], None, 1)

    async def get_messages(self, peer, **kwargs):
        return self.saved[0] if "ids" in kwargs else self.saved

    async def download_media(self, msg, file):
        return self.body


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", [TimeoutError, asyncio.CancelledError])
async def test_lost_telegram_reply(tmp_path, crash):
    client = LostReply(crash)
    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        set_meta(db, "mode", "standard")
        gw = Gateway(tmp_path, db, telegram.Telegram(client, 42, db))
        await gw.put("data/file", None, 1, b"payload")
        if crash is asyncio.CancelledError:
            with pytest.raises(crash):
                await upload_one(gw)
        else:
            assert await upload_one(gw)
        assert list(gw.spool.iterdir())
    with closing(open_db(tmp_path)) as db:
        with db:
            db.execute("UPDATE td_parts SET retry=0")
        gw = Gateway(tmp_path, db, telegram.Telegram(client, 42, db))
        assert await upload_one(gw)
        assert len(client.sent) == 1
        assert tuple(
            db.execute("SELECT message,document FROM td_parts").fetchone()
        ) == (55, 77)
        assert not list(gw.spool.iterdir())


@pytest.mark.asyncio
async def test_retry_uses_same_message_id(gw):
    client = LostReply(ConnectionError)
    gw.remote = telegram.Telegram(client, 42, gw.db)
    await gw.put("data/file", None, 1, b"payload")
    assert await upload_one(gw)
    with gw.db:
        gw.db.execute("UPDATE td_parts SET retry=0")
    assert await upload_one(gw)
    assert len(client.sent) == 2 and client.sent[0] == client.sent[1]
    assert len(client.saved) == 1
    assert not gw.db.execute("SELECT 1 FROM td_outbox").fetchone()
    assert not list(gw.spool.iterdir())


@pytest.mark.asyncio
async def test_cancel_after_lost_reply(gw, monkeypatch):
    from unittest.mock import AsyncMock

    client = LostReply(TimeoutError)
    gw.remote = telegram.Telegram(client, 42, gw.db)
    monkeypatch.setattr(files, "BLOCK", 1)
    uid = files.create_session(gw.db, {"uri": "tgvault://my/cancel", "size": 2})[
        "session_id"
    ]
    await files.upload(gw, uid, 0, b"x")
    assert await upload_one(gw)
    with gw.db:
        files.change(gw, "DELETE file/upload", {"id": uid})
        gw.db.execute("UPDATE td_outbox SET started=0")
    client.delete_messages = AsyncMock()
    monkeypatch.setattr(telegram.asyncio, "sleep", AsyncMock())
    await gw.remote.purge()
    client.delete_messages.assert_awaited_once_with("me", [55])
    assert not gw.db.execute("SELECT 1 FROM td_outbox").fetchone()
