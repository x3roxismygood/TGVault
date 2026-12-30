import sqlite3
from contextlib import closing

import pytest

from drive.catalog import copy_index


def test_rejected_index_closes_connection(tmp_path, monkeypatch):
    src = tmp_path / "source.db"
    with closing(sqlite3.connect(src)) as db:
        db.execute("CREATE TABLE td_meta(id)")
    opened = []
    connect = sqlite3.connect

    def track(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", track)
    with pytest.raises(ValueError, match="directorio completo"):
        copy_index(src, tmp_path)
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_prefix_is_literal(tmp_path):
    src = tmp_path / "source.db"
    with closing(sqlite3.connect(src)) as db:
        db.execute("CREATE TABLE tdOther(id)")
        db.execute("CREATE TABLE FSitems(Id, ParentId, Name, MessageId, IsFolder)")
    copy_index(src, tmp_path)


@pytest.mark.parametrize(
    "base,folder,expected",
    [
        ("x" * 251 + ".txt", False, "x" * 247 + " (2).txt"),
        ("v.1", True, "v.1 (2)"),
        ("a" * 300 + ".txt", False, "a" * 251 + ".txt"),
    ],
)
def test_unique_for_files_and_folders(tmp_path, base, folder, expected):
    from drive.catalog import configure, create, open_db, unique

    with closing(open_db(tmp_path)) as db:
        configure(db, "http://localhost")
        if len(base) <= 255:
            create(db, "0", base, None if folder else "key")
        assert unique(db, "0", base, **({"folder": True} if folder else {})) == expected
