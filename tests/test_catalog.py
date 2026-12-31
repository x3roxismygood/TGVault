import sqlite3
from contextlib import closing

import pytest

from drive.catalog import copy_index, open_db


@pytest.mark.asyncio
async def test_detect_tdrive_before_account_setup(tmp_path, monkeypatch, capsys):
    from drive import __main__ as cli

    source = tmp_path / "T-Drive_FileSystem.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute(
            "CREATE TABLE FSitems(Id, ParentId, Name, MessageId, IsFolder, Size)"
        )
        db.execute("INSERT INTO FSitems VALUES('3','0','foto.jpg',23<<20,0,42)")
    original = source.read_bytes()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TD_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(cli.sys, "argv", ["drive", "init"])

    def username(prompt):
        notice = capsys.readouterr().out
        assert source.name in notice and "tgvault.db" in notice
        return "prueba"

    monkeypatch.setattr("builtins.input", username)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "clave de prueba")
    await cli.main()
    root = tmp_path / "state" / "instance"
    assert (root / "tgvault.db").is_file()
    assert source.read_bytes() == original
    with closing(open_db(root)) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name IN ('FSitems','td_map')"
        ).fetchone()
        assert (
            db.execute(
                "SELECT message FROM entries JOIN td_parts ON source=key WHERE name='foto.jpg'"
            ).fetchone()[0]
            == 23
        )


def test_upgrade_keeps_account_and_queue(tmp_path):
    source = tmp_path / "T-Drive_FileSystem.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript("""
            CREATE TABLE td_meta(name TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO td_meta VALUES('initialized','1'),('username','prueba'),('mode','standard');
            CREATE TABLE FSitems(Id,ParentId,Name,IsFolder,Size,TimeCreation,TimeUpdate,Note);
            INSERT INTO FSitems VALUES('0','-1','Home',1,0,1,1,NULL),('3','0','a',0,4,1,2,'nota');
            CREATE TABLE td_map(item,source,original_name,display_name);
            INSERT INTO td_map VALUES('0',NULL,NULL,''),('3','key','a','a (2)');
            CREATE TABLE td_uploads(id TEXT PRIMARY KEY,key TEXT NOT NULL,touched INTEGER NOT NULL);
            INSERT INTO td_uploads VALUES('part','key',1);
        """)
    original = source.read_bytes()
    with closing(open_db(tmp_path)) as db:
        assert (tmp_path / "tgvault.db").exists()
        assert (
            db.execute("SELECT value FROM td_meta WHERE name='username'").fetchone()[0]
            == "prueba"
        )
        assert db.execute("SELECT key FROM td_uploads").fetchone()[0] == "key"
        assert tuple(
            db.execute("SELECT name,source,note FROM entries WHERE id='3'").fetchone()
        ) == ("a (2)", "key", "nota")
        with db:
            db.execute("UPDATE entries SET name='nuevo' WHERE id='3'")
    assert source.read_bytes() == original
    with closing(open_db(tmp_path)) as db:
        assert (
            db.execute("SELECT name FROM entries WHERE id='3'").fetchone()[0] == "nuevo"
        )


def test_failed_conversion_keeps_source_and_no_partial_database(tmp_path):
    source = tmp_path / "T-Drive_FileSystem.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE FSitems(Id,ParentId,Name,MessageId,IsFolder)")
        db.execute("INSERT INTO FSitems VALUES('2','0','archivo',42,0)")
    original = source.read_bytes()
    with pytest.raises(ValueError, match="Referencia"):
        copy_index(source, tmp_path)
    assert not (tmp_path / "tgvault.db").exists()
    assert source.read_bytes() == original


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
