import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from telethon import errors

from drive.catalog import (
    OLD_TABLES,
    OUTBOX_SCHEMA,
    SCHEMA,
    UPLOAD_SCHEMA,
    configure,
    create,
    import_tree,
    meta,
    move,
    node,
)
from drive.files import describe
from drive.gateway import Gateway, byte_range
from drive.telegram import Telegram, authenticate, bind, upload_one


@pytest.fixture
def db(tmp_path):
    con = sqlite3.connect(tmp_path / "td.db")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA + UPLOAD_SCHEMA + OUTBOX_SCHEMA)
    con.execute("PRAGMA foreign_keys=ON")
    yield con
    con.close()


@pytest.fixture
def tdrive():
    src = sqlite3.connect(":memory:")
    src.row_factory = sqlite3.Row
    src.executescript(OLD_TABLES)
    yield src
    src.close()


def test_protection_is_not_a_tag(db):
    configure(db, "http://localhost")
    db.execute("INSERT INTO td_objects VALUES('key',4,'etag',0)")
    db.execute("INSERT INTO td_formats VALUES('key','maximum',NULL)")
    db.execute(
        "INSERT INTO td_private VALUES('key',?,4)",
        ("v1.4." + "a" * 64 + "." + "b" * 32,),
    )
    folder = create(db, "0", "Carpeta")
    item = create(db, folder["id"], "Prueba", "key", 4)
    db.execute(
        "INSERT INTO td_metadata VALUES(?,?)", (item["id"], '{"tag:Máxima":"#123456"}')
    )
    for extended in (False, True):
        attrs = describe(db, item["id"], extended)["metadata"]
        assert attrs["tgv:mode"] == "maximum"
        assert attrs["tgv:recipient"] == "a" * 64
        assert {k: v for k, v in attrs.items() if k.startswith("tag:")} == {
            "tag:Máxima": "#123456"
        }
    assert describe(db, folder["id"], True)["size"] == 4


def test_import_and_sync(db, tdrive):
    for i in [3, 4]:
        tdrive.execute(
            """INSERT INTO FSitems(Id,ParentId,Name,IsFolder,Size,MessageId,Note)
            VALUES(?,'0','file.txt',0,10,?,'preserve')""",
            (str(i), i << 20),
        )
    with db:
        import_tree(db, tdrive)
    configure(db, "http://localhost")
    attrs = describe(db, "3")["metadata"]
    assert attrs["tgv:mode"] == "import"
    assert not any(key.startswith("tag:") for key in attrs)
    assert (
        db.execute(
            "SELECT count(DISTINCT name) FROM entries WHERE source IS NOT NULL"
        ).fetchone()[0]
        == 2
    )
    assert (
        db.execute(
            "SELECT count(*) FROM entries WHERE original_name='file.txt'"
        ).fetchone()[0]
        == 2
    )
    assert [
        r[0] for r in db.execute("SELECT message FROM td_parts ORDER BY message")
    ] == [3, 4]
    move(db, node(db, "3"), "0", "renamed.txt")
    assert (
        db.execute("SELECT note FROM entries WHERE name='renamed.txt'").fetchone()[0]
        == "preserve"
    )


def test_invalid_tree_rolls_back(db, tdrive):
    tdrive.execute(
        "INSERT INTO FSitems(Id,ParentId,IsFolder) VALUES('cycle','cycle',1)"
    )
    with pytest.raises(ValueError), db:
        import_tree(db, tdrive)
    assert not meta(db, "initialized")
    assert db.execute("SELECT count(*) FROM entries").fetchone()[0] == 0


@pytest.mark.parametrize(
    "header,expected",
    [
        ("bytes=2-4", (2, 5)),
        ("bytes=-3", (7, 10)),
        ("bytes=8-", (8, 10)),
        ("bytes=0-100", (0, 10)),
        (None, (0, 10)),
    ],
)
def test_ranges(header, expected):
    assert byte_range(header, 10) == expected


@pytest.mark.parametrize(
    "header", ["bytes=10-", "bytes=5-3", "bytes=-0", "bytes=0-1,4-6", "abc"]
)
def test_invalid_ranges(header):
    with pytest.raises(web.HTTPRequestRangeNotSatisfiable):
        byte_range(header, 10)


@pytest.mark.asyncio
async def test_multipart_restart_and_corruption(db, tmp_path):
    remote = AsyncMock()
    gw = Gateway(tmp_path, db, remote)
    key = "data/obj"
    db.execute("INSERT INTO td_uploads VALUES('id',?,unixepoch())", (key,))
    await gw.put(key, "id", 2, b"world")
    await gw.put(key, "id", 1, b"hello")
    assert not db.execute("SELECT * FROM td_objects").fetchone()
    with pytest.raises(ValueError):
        gw.complete(key, "id", 11)
    with db:
        gw.complete(key, "id", 10)
    assert b"".join([x async for x in gw.chunks(key, 3, 7)]) == b"lowo"
    stored = {}

    async def send(payload, local):
        n = len(stored) + 1
        stored[n] = payload
        return n, n + 20

    remote.send.side_effect = send
    remote.download.side_effect = lambda part: stored[part["message"]]
    for _ in range(2):
        gw = Gateway(tmp_path, db, remote)
        assert await upload_one(gw)
    assert not any(gw.spool.iterdir())
    assert b"".join([x async for x in gw.chunks(key, 0, 10)]) == b"helloworld"
    assert sorted(stored.values()) == [b"hello", b"world"]
    first = db.execute(
        "SELECT message FROM td_parts WHERE key=? AND num=1", (key,)
    ).fetchone()[0]
    stored[first] = b"wrong"
    with pytest.raises(ValueError, match="Bloque dañado"):
        await anext(gw.chunks(key, 0, 5))
    gw.retire(key)
    assert db.execute("SELECT count(*) FROM td_retired").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_flood_wait_keeps_queue(db, tmp_path):
    client = AsyncMock()
    client.upload_file.side_effect = errors.FloodWaitError(None, capture=45)
    gw = Gateway(tmp_path, db, Telegram(client, 1, db))
    await gw.put("data/file", None, 1, b"pending")
    await upload_one(gw)
    assert int(meta(db, "wait_until")) >= int(time.time()) + 45
    assert not await upload_one(gw)
    assert len(list(gw.spool.iterdir())) == 1
    assert db.execute("SELECT attempts FROM td_parts").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_2fa_and_account_lock(db, monkeypatch):
    client = AsyncMock()
    client.is_user_authorized.return_value = False
    client.sign_in.side_effect = [
        errors.PhoneCodeInvalidError(None),
        errors.SessionPasswordNeededError(None),
        errors.PasswordHashInvalidError(None),
        None,
    ]
    monkeypatch.setattr("drive.telegram.prompt", AsyncMock(return_value="123"))
    await authenticate(client)
    assert client.sign_in.await_count == 4
    bind(db, 111)
    with pytest.raises(ValueError):
        bind(db, 222)
    assert meta(db, "owner") == "111"


@pytest.mark.asyncio
async def test_wrong_chat_and_wrong_size(db):
    client = AsyncMock()
    service = Telegram(client, 15, db)
    client.get_messages.return_value = SimpleNamespace(
        chat_id=16, file=SimpleNamespace(size=6)
    )
    with pytest.raises(FileNotFoundError):
        await service.resolve({"message": 8, "legacy": True, "size": 6})
    client.get_messages.return_value.chat_id = 15
    with pytest.raises(IOError):
        await service.resolve({"message": 8, "legacy": True, "size": 5})


@pytest.mark.asyncio
async def test_paused_legacy_releases_telegram(db):
    from contextlib import asynccontextmanager

    async def data():
        yield b"abc"
        yield b"def"

    @asynccontextmanager
    async def stream(*args, **kwargs):
        yield data()

    remote = Telegram(SimpleNamespace(iter_download=stream), 1, db)
    remote.resolve = AsyncMock(return_value=SimpleNamespace(media=1))
    chunks = remote.legacy({}, 1, 5)
    try:
        assert await anext(chunks) == b"bc"
        assert not remote.lock.locked()
        assert await anext(chunks) == b"de"
    finally:
        await chunks.aclose()


@pytest.mark.asyncio
async def test_paused_write_leaves_slots_available(db, tmp_path, monkeypatch):
    import asyncio

    from drive.catalog import create
    from drive.tgvault import UI

    configure(db, "http://localhost")
    gw = Gateway(tmp_path, db, None)
    await gw.put("data/a", None, 1, b"a")
    item = create(db, "0", "a", "data/a", 1)["Id"]
    db.execute("INSERT INTO td_sessions VALUES('a','b',0,unixepoch()+60)")
    db.execute("INSERT INTO td_session_ids VALUES('a','s')")
    request = SimpleNamespace(match_info={"token": "t"}, headers={}, method="GET")
    ui = SimpleNamespace(
        gw=gw, db=db, links={"t": (time.time() + 30, item, "data/a", False, "s")}
    )
    paused = asyncio.Event()
    release = asyncio.Event()

    async def write(response, chunk):
        paused.set()
        await release.wait()

    monkeypatch.setattr(web.StreamResponse, "prepare", AsyncMock())
    monkeypatch.setattr(web.StreamResponse, "write", write)
    task = asyncio.create_task(UI.download(ui, request))
    try:
        await asyncio.wait_for(paused.wait(), 2)
        async with gw.slots:
            assert not gw.slots.locked()
    finally:
        release.set()
        await task
