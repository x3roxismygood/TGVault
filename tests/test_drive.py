import os
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from cryptography.exceptions import InvalidTag
from telethon import errors

from drive.catalog import SCHEMA, configure, meta, sync
from drive.gateway import Gateway, authorized, byte_range
from drive.telegram import Telegram, authenticate, bind, upload_one


@pytest.fixture
def db(tmp_path):
    con = sqlite3.connect(tmp_path / "td.db")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.executescript("""
        ATTACH ':memory:' AS cr;
        CREATE TABLE cr.storage_policies(id,name,type,server,bucket_name,is_private,access_key,secret_key,
           dir_name_rule,file_name_rule,max_size,settings);
        INSERT INTO cr.storage_policies(id,secret_key) VALUES(1,'local');
        CREATE TABLE cr.groups(id,max_storage);
        CREATE TABLE cr.users(id,storage);
        CREATE TABLE cr.settings(created_at,updated_at,name UNIQUE,value);
        CREATE TABLE cr.entities(id INTEGER PRIMARY KEY,created_at,updated_at,type,source,size,
            storage_policy_entities,created_by,upload_session_id);
        CREATE TABLE cr.files(id INTEGER PRIMARY KEY,created_at,updated_at,type,name,size,
            file_children,owner_id,primary_entity);
        INSERT INTO cr.files(id,type,name,owner_id) VALUES(1,1,'',1);
        CREATE TABLE cr.file_entities(file_id,entity_id);
    """)
    (tmp_path / "master.key").write_bytes(os.urandom(32))
    yield con
    con.close()


def test_import_and_sync(db):
    for i in [3, 4]:
        db.execute(
            """INSERT INTO FSitems(Id,ParentId,Name,IsFolder,Size,MessageId,Note)
            VALUES(?,'0','file.txt',0,10,?,'preserve')""",
            (str(i), i << 20),
        )
    db.commit()
    configure(db, "http://localhost")
    sync(db)
    assert (
        db.execute("SELECT count(DISTINCT name) FROM cr.files WHERE type=0").fetchone()[
            0
        ]
        == 2
    )
    assert (
        db.execute("SELECT count(*) FROM FSitems WHERE Name='file.txt'").fetchone()[0]
        == 2
    )
    assert [
        r[0] for r in db.execute("SELECT message FROM td_parts ORDER BY message")
    ] == [3, 4]
    db.execute("UPDATE cr.files SET name='renamed.txt' WHERE name='file.txt'")
    sync(db)
    assert (
        db.execute("SELECT Note FROM FSitems WHERE Name='renamed.txt'").fetchone()[0]
        == "preserve"
    )


def test_invalid_tree_rolls_back(db):
    db.execute("INSERT INTO FSitems(Id,ParentId,IsFolder) VALUES('cycle','cycle',1)")
    db.commit()
    with pytest.raises(ValueError):
        configure(db, "http://localhost")
    assert not meta(db, "initialized")
    assert db.execute("SELECT count(*) FROM cr.files").fetchone()[0] == 1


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


def test_no_unsigned_request():
    assert not authorized(SimpleNamespace(query={}, headers={}), "key")


@pytest.mark.asyncio
async def test_multipart_restart_and_corruption(db, tmp_path):
    remote = AsyncMock()
    gw = Gateway(tmp_path, db, remote)
    key = "data/obj"
    db.execute("INSERT INTO td_uploads VALUES('id',?,unixepoch())", (key,))
    b = await gw.put(key, "id", 2, b"world")
    a = await gw.put(key, "id", 1, b"hello")
    assert not db.execute("SELECT * FROM td_objects").fetchone()
    with pytest.raises(web.HTTPBadRequest):
        gw.complete(key, "id", b"<bad/>")
    parts = "".join(
        f"<Part><PartNumber>{i}</PartNumber><ETag>{p.headers['ETag']}</ETag></Part>"
        for i, p in enumerate((a, b), 1)
    )
    gw.complete(key, "id", f"<Parts>{parts}</Parts>".encode())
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
    stored[1] = stored[2]
    with pytest.raises(InvalidTag):
        await anext(gw.chunks(key, 0, 5))
    gw.retire(key)
    assert db.execute("SELECT count(*) FROM td_retired").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_flood_wait_keeps_queue(db, tmp_path):
    client = AsyncMock()
    client.send_file.side_effect = errors.FloodWaitError(None, capture=45)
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
    monkeypatch.setattr("builtins.input", lambda _: "123")
    monkeypatch.setattr("getpass.getpass", lambda _: "test")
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
