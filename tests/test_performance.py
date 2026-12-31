import sqlite3
import threading
import zipfile
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from drive.catalog import OLD_TABLES, configure, import_tree, open_db, set_meta
from drive.files import listing
from drive.gateway import Gateway
from drive.telegram import upload_one
from drive.tgvault import UI, WEB


@pytest.mark.parametrize("operation", ["import", "list", "search", "nested"])
def test_query_count_is_bounded(tmp_path, operation):
    with closing(open_db(tmp_path)) as db, closing(sqlite3.connect(":memory:")) as src:
        src.row_factory = sqlite3.Row
        src.executescript(OLD_TABLES)
        src.executemany(
            "INSERT INTO FSitems(Id,ParentId,Name,IsFolder) VALUES(?,'0','demo',1)",
            [(str(i),) for i in range(10, 40)],
        )
        src.execute(
            "INSERT INTO FSitems(Id,ParentId,Name,IsFolder) VALUES('50','10','demo',1)"
        )
        src.executemany(
            "INSERT INTO FSitems(Id,ParentId,Name,IsFolder) VALUES(?,'10',?,1)",
            [(str(i), f"n{i}") for i in range(60, 80)],
        )
        queries = []
        db.set_trace_callback(
            lambda q: queries.append(q) if q.startswith("SELECT") else None
        )
        import_tree(db, src)
        configure(db, "http://localhost")
        if operation != "import":
            queries.clear()
            query = {"search": "?name=demo", "nested": "demo?name=n"}.get(operation, "")
            rows = listing(db, {"uri": "tgvault://my/" + query})["files"]
            paths = {r["path"] for r in rows}
            assert len(paths) == len(rows)
            assert ("tgvault://my/demo/demo" in paths) == (operation == "search")
        assert len(queries) < 10


@pytest.mark.asyncio
async def test_ranges_reuse_only_one_verified_remote_part(tmp_path):
    with closing(open_db(tmp_path)) as db:
        remote = AsyncMock()
        gw = Gateway(tmp_path, db, remote)
        for i in range(2):
            await gw.put(str(i), None, 1, b"abcdef")
            remote.send.return_value = (i + 1, 2)
            assert await upload_one(gw)
        remote.download.side_effect = lambda p: remote.send.call_args_list[
            p["message"] - 1
        ].args[0]
        for key in ["0", "0", "1", "0"]:
            assert await anext(gw.chunks(key, 1, 3)) == b"bc"
        assert remote.download.await_count == 3
        gw.retire("0")
        assert not [x async for x in gw.chunks("0", 1, 3)]


@pytest.mark.asyncio
async def test_zip_read_off_loop(tmp_path, monkeypatch):
    with closing(open_db(tmp_path)) as db, zipfile.ZipFile(WEB) as z:
        set_meta(db, "password", "1")
        ui = UI(SimpleNamespace(db=db), z)
        main = threading.get_ident()
        read = z.read

        def checked(name):
            assert threading.get_ident() != main
            return read(name)

        monkeypatch.setattr(z, "read", checked)
        name = next(n for n in z.namelist() if n.endswith(".css"))
        req = SimpleNamespace(match_info={"name": name})
        assert (await ui.static(req)).body == read(name)


def test_trash_batches_original_folders(tmp_path):
    from drive.catalog import create
    from drive.files import change

    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        gw = SimpleNamespace(db=db)
        removed = []
        for i in range(30):
            parent = create(db, "0", f"D{i}")["Id"]
            create(db, parent, f"x{i}")
            removed.append(f"tgvault://my/D{i}/x{i}")
        change(gw, "DELETE file", {"uris": removed})
        change(gw, "DELETE file", {"uris": ["tgvault://my/D1"]})
        change(
            gw, "DELETE file", {"uris": ["tgvault://my/D2"], "skip_soft_delete": True}
        )
        queries = []
        db.set_trace_callback(queries.append)
        rows = listing(db, {"uri": "tgvault://trash/"})["files"]
        restore = {r["name"]: r["metadata"]["sys:restore_uri"] for r in rows}
        assert restore["x0"] == removed[0]
        assert restore["x1"] == "tgvault://my/x1"
        assert restore["x2"] == "tgvault://my/x2"
        assert len(queries) < 10
