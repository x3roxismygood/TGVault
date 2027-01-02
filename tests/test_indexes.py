import hashlib
import secrets
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from drive import indexes
from drive.catalog import create, meta, open_db, set_meta
from drive.files import change, resolve
from drive.gateway import Gateway
from drive.telegram import Telegram, bind, sync_index, upload_one
from drive.tgvault import setup


@pytest.mark.parametrize(
    "name",
    [
        "",
        "  ",
        "..",
        "aux",
        "PRN.db.tgv",
        "a\\b",
        "a/b",
        "a\nb",
        "a:",
        ".db.tgv",
        "x" * 256,
    ],
)
def test_bad_names(name):
    with pytest.raises(ValueError):
        indexes.filename(name)


def test_logical_name():
    assert indexes.filename("  Pruebaña.db.tgv.db.tgv ") == "Pruebaña.db.tgv"
    assert indexes.filename("日本語.tgv") == "日本語.db.tgv"


class Saved:
    def __init__(self):
        self.items = {}
        self.documents = {}
        self.delete_messages = AsyncMock()

    async def get_messages(self, peer, *, ids=None, search="", **kwargs):
        assert peer == "me"
        if ids:
            return self.items.get(ids)
        return [m for m in self.items.values() if search in m.raw_text]

    async def send_file(self, peer, file, *, caption, **kwargs):
        return await self.edit_message(
            peer, len(self.items) + 1, text=caption, file=file
        )

    async def edit_message(self, peer, message, *, text, file, **kwargs):
        payload = Path(file).read_bytes() if isinstance(file, str) else file.getvalue()
        doc = len(self.documents) + 1
        self.documents[doc] = payload
        self.items[message] = SimpleNamespace(
            chat_id=42,
            id=message,
            raw_text=text,
            file=SimpleNamespace(
                name=Path(file).name if isinstance(file, str) else file.name
            ),
            document=SimpleNamespace(id=doc, size=len(payload)),
            date=datetime.now(UTC),
            edit_date=None,
        )
        return self.items[message]

    async def download_media(self, msg, *, file, progress_callback=None):
        data = self.documents[getattr(msg, "document", msg).id]
        if file is bytes:
            return data
        Path(file).write_bytes(data)
        if progress_callback:
            await progress_callback(len(data), len(data))
        return file


async def make_home(home):
    home.mkdir()
    await setup(home, "ana", secrets.token_hex(16), "http://localhost")
    return home / "instance"


@pytest.mark.asyncio
async def test_loss_of_machine(tmp_path):
    saved = Saved()
    data = b"contenido"
    for i, name in enumerate(["Personal", "Trabajo"]):
        root = await make_home(tmp_path / str(i))
        with closing(open_db(root)) as db:
            bind(db, 42)
            remote = Telegram(saved, 42, db)
            remote.send = AsyncMock(return_value=(900 + i, 800 + i))
            remote.sent_document = SimpleNamespace(
                id=800 + i, file_reference=b"ref", size=len(data)
            )
            saved.documents[800 + i] = data
            gw = Gateway(root, db, remote)
            await gw.put("data/file", None, 1, data)
            with db:
                set_meta(db, "index_name", indexes.filename(name))
                set_meta(db, "pins", '[{"uri":"tgvault://my/Uno"}]')
                folder = create(db, "0", "Uno")
                create(db, folder["id"], name, "data/file", len(data))
                create(db, "0", "Borrar")
                change(gw, "DELETE file", {"uris": ["tgvault://my/Borrar"]})
            await upload_one(gw)
            await sync_index(gw)
            assert saved.documents[saved.items[i + 1].document.id].startswith(
                b"SQLite format 3"
            )
        root.rename(root.parent / "offline")
    assert len(saved.items) == 2
    assert saved.items[1].file.name == "Personal.db.tgv"
    root = await make_home(tmp_path / "new")
    found = await indexes.discover(saved, 42)
    assert [m.id for m in found] == [2, 1]
    with closing(open_db(root)) as db:
        bind(db, 42)
        await indexes.download(root, db, saved, found[1])
        assert meta(db, "index_name") == "Personal.db.tgv"
        assert meta(db, "index_message") == "1"
        assert meta(db, "pins") == '[{"uri":"tgvault://my/Uno"}]'
        assert db.execute("SELECT count(*) FROM td_trash").fetchone()[0] == 1
        resolve(db, "tgvault://my/Uno/Personal")
        remote = Telegram(saved, 42, db)
        remote.download = AsyncMock(
            side_effect=lambda part: saved.documents[part["document"]]
        )
        gw = Gateway(root, db, remote)
        restored = b"".join(
            [part async for part in gw.chunks("data/file", 0, len(data))]
        )
        assert hashlib.sha256(restored).digest() == hashlib.sha256(data).digest()
        assert remote.download.await_args.args[0]["message"] == 900
        with db:
            create(db, "0", "Otro")
        saved.items[1].document.id = 5000
        with pytest.raises(ValueError):
            await sync_index(gw)
        assert len(saved.documents) == 4
        assert not (root / "master.key").exists()


@pytest.mark.asyncio
async def test_remote_edit_during_upload(tmp_path):
    class Concurrent(Saved):
        async def upload_file(self, file, **kwargs):
            self.items[1].document.id += 50
            return file

    client = Concurrent()
    root = await make_home(tmp_path / "db")
    with closing(open_db(root)) as db:
        bind(db, 42)
        gw = Gateway(root, db, Telegram(client, 42, db))
        await sync_index(gw)
        assert not meta(db, "index_dirty")
        with db:
            create(db, "0", "Cambio")
        assert meta(db, "index_dirty")
        with pytest.raises(ValueError, match="cambiado"):
            await sync_index(gw)
        assert len(client.documents) == 1 and meta(db, "index_dirty")


@pytest.mark.asyncio
async def test_purge_protects_other_catalog(tmp_path):
    root = await make_home(tmp_path / "db")
    saved = Saved()
    saved.items[10] = SimpleNamespace(
        id=10, chat_id=42, document=SimpleNamespace(id=5), raw_text=""
    )
    marker = secrets.token_hex(16)
    other = root.parent / "catalogs" / marker
    other.mkdir(parents=True)
    with closing(open_db(other)) as db, db:
        bind(db, 42)
        set_meta(db, "index_id", marker)
        db.execute(
            "INSERT INTO td_parts(key,num,size,message,document) VALUES('key',1,12,10,5)"
        )
    with closing(open_db(root)) as db:
        bind(db, 42)
        with db:
            db.execute("INSERT INTO td_retired VALUES(10,5,0)")
        with pytest.raises(ValueError, match="purga"):
            await Telegram(saved, 42, db).purge()
        saved.delete_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_index_reply_lost(tmp_path):
    class Lost(Saved):
        async def send_file(self, *args, **kwargs):
            await super().send_file(*args, **kwargs)
            raise TimeoutError

    client = Lost()
    root = await make_home(tmp_path / "db")
    with closing(open_db(root)) as db:
        bind(db, 42)
        gw = Gateway(root, db, Telegram(client, 42, db))
        with pytest.raises(TimeoutError):
            await sync_index(gw)
        assert not meta(db, "index_message") and meta(db, "index_sending")
        await sync_index(gw)
        assert meta(db, "index_message") == "1" and not meta(db, "index_sending")
        assert list(client.items) == [1]
