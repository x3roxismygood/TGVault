from contextlib import closing

import pytest

from drive import files
from drive.catalog import configure, create, open_db, set_meta
from drive.gateway import Gateway
from drive.privacy import OVERHEAD

URI = "cloudreve://my/P"
BODY = {"uri": URI + "/x", "size": 1}


@pytest.fixture
def gw(tmp_path):
    (tmp_path / "master.key").write_bytes(bytes(32))
    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        create(db, "0", "P")
        db.commit()
        yield Gateway(tmp_path, db, None)


def check_empty(db):
    for table in ("td_pending", "td_staging", "td_uploads", "td_objects", "td_parts"):
        assert not db.execute("SELECT 1 FROM " + table).fetchone(), table


@pytest.mark.asyncio
async def test_replace_abandoned(gw, monkeypatch):
    monkeypatch.setattr(files, "BLOCK", 1)
    first = files.create_session(gw.db, {**BODY, "size": 2})["session_id"]
    await files.upload(gw, first, 0, b"a")
    with gw.db:
        gw.db.execute("UPDATE td_uploads SET touched=unixepoch()-301")
    second = files.create_session(gw.db, BODY)["session_id"]
    assert first != second
    with pytest.raises(ValueError):
        await files.upload(gw, first, 1, b"x")
    await files.upload(gw, second, 0, b"b")
    assert not gw.db.execute("SELECT 1 FROM td_staging").fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("permanent", [True, False])
async def test_missing_destination(gw, permanent):
    uid = files.create_session(gw.db, BODY)["session_id"]
    with gw.db:
        files.change(gw, "DELETE file", {"uris": [URI], "skip_soft_delete": permanent})
    with pytest.raises(ValueError):
        await files.upload(gw, uid, 0, b"a")
    check_empty(gw.db)


@pytest.mark.asyncio
async def test_create_conflict_releases_name(gw):
    uid = files.create_session(gw.db, BODY)["session_id"]
    with gw.db:
        create(gw.db, files.resolve(gw.db, URI), "x")
    with pytest.raises(ValueError):
        await files.upload(gw, uid, 0, b"a")
    check_empty(gw.db)


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False])
async def test_retry_after_commit(gw, private):
    recipient = "f" * 64 if private else ""
    set_meta(gw.db, "recipient", recipient)
    uid = files.create_session(gw.db, BODY, recipient)["session_id"]
    body = b"a" + bytes(OVERHEAD if private else 0)
    await files.upload(gw, uid, 0, body, private)
    before = list(gw.spool.iterdir())
    await files.upload(gw, uid, 0, body if not private else b"b" + body[1:], private)
    assert list(gw.spool.iterdir()) == before
    assert gw.db.execute("SELECT count(*) FROM td_objects").fetchone()[0] == 1
    with pytest.raises(ValueError):
        await files.upload(gw, uid, 1, body, private)
    if not private:
        with pytest.raises(ValueError):
            await files.upload(gw, uid, 0, b"b")


@pytest.mark.asyncio
async def test_active_upload_cannot_be_replaced(gw, monkeypatch):
    monkeypatch.setattr(files, "BLOCK", 1)
    body = {**BODY, "size": 2}
    uid = files.create_session(gw.db, body)["session_id"]
    await files.upload(gw, uid, 0, b"a")
    with pytest.raises(ValueError, match="activa"):
        files.create_session(gw.db, body)
    await files.upload(gw, uid, 1, b"b")
    key = gw.db.execute("SELECT key FROM td_objects").fetchone()[0]
    assert b"".join([data async for data in gw.chunks(key, 0, 2)]) == b"ab"


@pytest.mark.asyncio
async def test_explicit_resume_keeps_private_parts(gw, monkeypatch):
    monkeypatch.setattr(files, "BLOCK", 1)
    recipient = "f" * 64
    set_meta(gw.db, "recipient", recipient)
    body = {**BODY, "size": 2}
    uid = files.create_session(gw.db, body, recipient, client="one")["session_id"]
    await files.upload(gw, uid, 0, b"a" + bytes(OVERHEAD), True)
    resume = {**body, "session_id": uid}
    with pytest.raises(ValueError, match="activa"):
        files.create_session(gw.db, resume, recipient, client="two")
    with pytest.raises(ValueError, match="activa"):
        files.create_session(gw.db, body, recipient, client="one")
    assert (
        files.create_session(gw.db, resume, recipient, client="one")["session_id"]
        == uid
    )
    await files.upload(gw, uid, 1, b"b" + bytes(OVERHEAD), True)
    assert gw.db.execute("SELECT context FROM td_private").fetchone()[0] == uid


@pytest.mark.asyncio
async def test_slow_request_remains_active_until_save(gw):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from drive.tgvault import UI

    ui = SimpleNamespace(gw=gw, db=gw.db)

    def create_request():
        return SimpleNamespace(
            headers={}, can_read_body=True, json=AsyncMock(return_value=BODY)
        )

    uid = (await UI.files(ui, create_request(), "PUT file/upload", "one"))["session_id"]
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def read():
        waiting.set()
        await release.wait()
        return b"x"

    req = SimpleNamespace(headers={}, read=read)
    task = asyncio.create_task(
        UI.files(ui, req, "POST file/upload/" + uid + "/0", "one")
    )
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        with gw.db:
            gw.db.execute("UPDATE td_uploads SET touched=unixepoch()-3600")
        with pytest.raises(ValueError, match="activa"):
            await UI.files(ui, create_request(), "PUT file/upload", "two")
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.result() is None
