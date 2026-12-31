from contextlib import closing

import pytest

from drive.catalog import ROOT, configure, create, node, open_db
from drive.files import change, resolve
from drive.gateway import Gateway

HOME = "tgvault://my/"
BIN = "tgvault://trash/"


@pytest.fixture
def gw(tmp_path):
    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        create(db, ROOT, "P")
        yield Gateway(tmp_path, db, None)


@pytest.mark.parametrize("keep", [True, False])
def test_delete_folder_with_telegram_blocks(gw, keep):
    db = gw.db
    with db:
        db.execute("INSERT INTO td_objects VALUES('key',4,'etag',0)")
        db.execute(
            "INSERT INTO td_parts(key,num,size,message,document) VALUES('key',1,4,42,73)"
        )
        create(db, resolve(db, HOME + "P"), "file", "key", 4)
        change(gw, "DELETE file", {"uris": [HOME + "P"]})
        change(gw, "DELETE file", {"uris": [BIN + "P"], "unlink": keep})
    assert not db.execute("SELECT 1 FROM td_objects").fetchone()
    assert not db.execute("SELECT 1 FROM td_parts").fetchone()
    assert (
        bool(db.execute("SELECT 1 FROM td_retired WHERE message=42").fetchone()) != keep
    )


@pytest.mark.asyncio
async def test_keep_requires_completed_upload(gw):
    await gw.put("key", None, 1, b"test")
    with gw.db:
        create(gw.db, ROOT, "file", "key", 4)
    with pytest.raises(ValueError, match="Telegram"), gw.db:
        change(
            gw,
            "DELETE file",
            {"uris": [HOME + "file"], "skip_soft_delete": True, "unlink": True},
        )
    assert resolve(gw.db, HOME + "file")
    assert gw.db.execute("SELECT local FROM td_parts").fetchone()[0]


@pytest.mark.parametrize("copy", [True, False])
def test_move_out(gw, copy):
    change(gw, "DELETE file", {"uris": [HOME + "P"]})
    change(gw, "POST file/move", {"uris": [BIN + "P"], "dst": HOME, "copy": copy})
    assert gw.db.execute("SELECT count(*) FROM td_trash").fetchone()[0] == int(copy)
    change(gw, "DELETE file/trash", {})
    assert node(gw.db, resolve(gw.db, HOME + "P"))["removed"] is None


@pytest.mark.parametrize("copy", [True, False])
@pytest.mark.parametrize("dst", [BIN, BIN + "P"])
def test_trash_is_not_a_move_destination(gw, copy, dst):
    change(gw, "DELETE file", {"uris": [HOME + "P"]})
    create(gw.db, ROOT, "X")
    with pytest.raises(ValueError, match="papelera"):
        change(gw, "POST file/move", {"uris": [HOME + "X"], "dst": dst, "copy": copy})
    assert resolve(gw.db, HOME + "X")


@pytest.mark.parametrize("nested", [False, True])
def test_restore_checks_the_whole_path(gw, nested):
    p = resolve(gw.db, HOME + "P")
    parent = create(gw.db, p, "D")["Id"] if nested else p
    item = create(gw.db, parent, "C")["Id"]
    path = "P/D/C" if nested else "P/C"
    change(gw, "DELETE file", {"uris": [HOME + path, HOME + "P"]})
    change(gw, "POST file/restore", {"uris": [BIN + "C"]})
    change(gw, "DELETE file/trash", {})
    assert resolve(gw.db, HOME + "C") == item


def test_empty_ignores_stale_live_and_missing_items(gw):
    item = resolve(gw.db, HOME + "P")
    gw.db.executemany(
        "INSERT INTO td_trash VALUES(?, '0', 'P', 1)", [(item,), ("missing",)]
    )
    change(gw, "DELETE file/trash", {})
    assert resolve(gw.db, HOME + "P") == item
    assert not gw.db.execute("SELECT 1 FROM td_trash").fetchone()


def test_empty_nested_trash_only_once(gw):
    p = resolve(gw.db, HOME + "P")
    child = create(gw.db, p, "C")["Id"]
    change(gw, "DELETE file", {"uris": [HOME + "P"]})
    gw.db.execute("INSERT INTO td_trash VALUES(?,?, 'C', 1)", (child, p))
    change(gw, "DELETE file/trash", {})
    assert not gw.db.execute(
        "SELECT 1 FROM entries WHERE id IN (?,?)", (p, child)
    ).fetchone()
