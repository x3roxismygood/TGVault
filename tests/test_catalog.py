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
