import secrets
import time
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors

from drive.backup import restore_index
from drive.catalog import create, meta, move, open_db, set_meta
from drive.files import resolve
from drive.gateway import Gateway
from drive.telegram import Telegram, bind, sync_index, upload_one
from drive.tgvault import setup


@pytest.mark.asyncio
async def test_saved_index(tmp_path):
    await setup(tmp_path, "one@example.org", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    client = AsyncMock()
    client.get_messages.return_value = []
    msg = SimpleNamespace(id=27, chat_id=42, document=SimpleNamespace(id=71))
    copies = []

    async def send(peer, file, *, caption, **kwargs):
        assert peer == "me"
        msg.raw_text = caption
        msg.file = SimpleNamespace(name=file.name)
        msg.document.size = len(file.getvalue())
        copies.append(file.getvalue())
        return msg

    async def edit(peer, message, *, file, **kwargs):
        assert message == msg.id
        return await send(peer, file, caption=msg.raw_text)

    client.send_file.side_effect = send
    client.edit_message.side_effect = edit
    with closing(open_db(root)) as db:
        bind(db, 42)
        gw = Gateway(root, db, Telegram(client, 42, db))
        with db:
            db.execute("INSERT INTO td_sessions VALUES('access','refresh',0,0)")
            set_meta(db, "pins", '[{"uri":"tgvault://my/Prueba"}]')
            set_meta(db, "recipient", "a" * 64)
            folder = create(db, "0", "Prueba")
        await sync_index(gw)
        assert len(copies) == 1
        assert b"SQLite format" not in copies[0]
        archive = tmp_path / "index.tgv"
        archive.write_bytes(copies[0])
        key = root / "master.key"
        preview = tmp_path / "preview"
        preview.mkdir()
        restore_index(preview, archive, key)
        with closing(open_db(preview)) as saved:
            assert not saved.execute("SELECT 1 FROM td_sessions").fetchone()
            for name in ("password", "salt", "email"):
                assert not meta(saved, name)
            for name in ("recipient", "pins"):
                assert meta(saved, name) == meta(db, name)
        client.get_messages.return_value = msg
        with db:
            db.execute("DELETE FROM td_sessions")
        await sync_index(gw)
        assert len(copies) == 1
        with db:
            set_meta(db, "index_sync", 0)
            move(db, folder, "0", "Nueva")
        await sync_index(gw)
        assert len(copies) == 1
        with db:
            set_meta(db, "index_sync", 1)
        await gw.put("data/file", None, 1, b"test")
        with db:
            create(db, folder["Id"], "archivo.txt", "data/file", 4)
        await sync_index(gw)
        assert len(copies) == 1
        gw.remote.send = AsyncMock(return_value=(61, 93))
        assert await upload_one(gw)
        await sync_index(gw)
        client.send_file.assert_awaited_once()
        client.edit_message.assert_awaited_once()
        assert len(copies) == 2
        caption = msg.raw_text
        msg.raw_text = "Otro documento"
        with db:
            create(db, "0", "Otra")
        with pytest.raises(ValueError):
            await sync_index(gw)
        client.edit_message.assert_awaited_once()
        msg.raw_text = caption

    archive.write_bytes(copies[-1])
    home = tmp_path / "restored"
    home.mkdir()
    args = home, "new@example.org", secrets.token_hex(18), "http://localhost"
    wrong = tmp_path / "wrong.key"
    wrong.write_bytes(secrets.token_bytes(32))
    with pytest.raises(ValueError, match="clave"):
        await setup(*args, restore=archive, master_key=wrong)
    assert not (home / "instance").exists()
    await setup(*args, restore=archive, master_key=key)
    with closing(open_db(home / "instance")) as db:
        assert meta(db, "owner") == "42"
        assert meta(db, "email") == "new@example.org"
        assert not db.execute("SELECT 1 FROM td_sessions").fetchone()
        assert resolve(db, "tgvault://my/Nueva/archivo.txt")
        assert db.execute("SELECT message FROM td_parts").fetchone()[0] == 61
        assert (home / "instance/master.key").read_bytes() == key.read_bytes()
        gw = Gateway(home / "instance", db, Telegram(client, 42, db))
        client.get_messages.return_value = [msg]
        client.download_media.return_value = b"otra copia"
        with pytest.raises(ValueError, match="distinta"):
            await sync_index(gw)
        client.edit_message.assert_awaited_once()
        client.download_media.return_value = copies[-1]
        await sync_index(gw)
        assert meta(db, "index_message") == str(msg.id)
        client.send_file.assert_awaited_once()
    with pytest.raises(ValueError, match="Ya existe"):
        await setup(*args, restore=archive, master_key=key)


@pytest.mark.asyncio
async def test_index_retry_after_flood_wait(tmp_path):
    await setup(tmp_path, "one@example.org", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    client = AsyncMock()
    client.get_messages.return_value = []
    client.send_file.side_effect = errors.FloodWaitError(request=None, capture=15)
    with closing(open_db(root)) as db:
        bind(db, 42)
        gw = Gateway(root, db, Telegram(client, 42, db))
        with pytest.raises(errors.FloodWaitError):
            await sync_index(gw)
        assert int(meta(db, "wait_until")) > time.time()
        assert not meta(db, "index_digest")
        await sync_index(gw)
        client.send_file.assert_awaited_once()
        with db:
            set_meta(db, "wait_until", 0)
        client.send_file.side_effect = None
        client.send_file.return_value.id = 42
        client.send_file.return_value.document.size = len(
            client.send_file.call_args.args[1].getvalue()
        )
        await sync_index(gw)
        assert client.send_file.await_count == 2
        assert meta(db, "index_digest")
