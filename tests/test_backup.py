import asyncio
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from telethon import errors

from drive import __main__ as cli
from drive import backup, telegram
from drive.backup import restore_index, snapshot
from drive.catalog import (
    DB_NAME,
    OLD_DB,
    OLD_TABLES,
    create,
    meta,
    move,
    open_db,
    set_meta,
)
from drive.files import resolve
from drive.gateway import Gateway
from drive.telegram import Telegram, bind, sync_index, upload_one
from drive.tgvault import setup


@pytest.mark.asyncio
async def test_failed_encryption_preserves_catalog(tmp_path, monkeypatch):
    await setup(tmp_path, "prueba", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    path = root / DB_NAME

    def busy(source, target):
        assert target == path
        raise PermissionError

    with closing(open_db(root)) as db:
        gw = Gateway(root, db, None)
        original = path.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(type(path), "replace", busy)
            with pytest.raises(PermissionError):
                db.encrypt()
        assert path.read_bytes() == original
        assert meta(db, "mode") == "standard"
        gw.clean()
        db.encrypt()
        assert meta(db, "username") == "prueba"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["enhanced", "maximum"])
async def test_local_encryption_after_upgrade(tmp_path, mode):
    await setup(tmp_path, "prueba", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    path = root / DB_NAME
    with closing(open_db(root)) as db, db:
        set_meta(db, "mode", mode)
        create(db, "0", "Carpeta confidencial")
        db.execute("INSERT INTO td_uploads VALUES('part','key',unixepoch())")
    assert path.read_bytes().startswith(backup.SQLITE)
    with closing(open_db(root)) as db:
        assert resolve(db, "tgvault://my/Carpeta%20confidencial")
        assert db.execute("SELECT key FROM td_uploads").fetchone()[0] == "key"
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        with db:
            create(db, "0", "Otra carpeta")
    encrypted = path.read_bytes()
    assert not encrypted.startswith(backup.SQLITE)
    assert b"Carpeta confidencial" not in encrypted and b"Otra carpeta" not in encrypted
    with closing(sqlite3.connect(path)) as plain, pytest.raises(sqlite3.DatabaseError):
        plain.execute("SELECT name FROM entries").fetchall()
    cli.status(root)
    with closing(open_db(root)) as db:
        assert resolve(db, "tgvault://my/Otra%20carpeta")
    (root / "local.key").write_bytes(b"invalid")
    with pytest.raises(ValueError, match="clave local"):
        open_db(root)
    (root / "local.key").unlink()
    with pytest.raises(ValueError, match="clave local"):
        open_db(root)
    assert path.read_bytes() == encrypted and not (root / "local.key").exists()


@pytest_asyncio.fixture
async def login(tmp_path, monkeypatch):
    source = tmp_path / "old"
    source.mkdir()
    await setup(source, "old", secrets.token_hex(18), "http://localhost")
    old = source / "instance"
    marker = secrets.token_hex(16)
    with closing(open_db(old)) as db:
        bind(db, 42)
        with db:
            set_meta(db, "index_id", marker)
            create(db, "0", "Recuperada")
        _, plain = snapshot(old, None)
        key = secrets.token_bytes(32)
        (old / "master.key").write_bytes(key)
        nonce = secrets.token_bytes(12)
        payload = (
            backup.HEADER + nonce + AESGCM(key).encrypt(nonce, plain, backup.HEADER)
        )
    await setup(tmp_path, "new", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    (root / "telegram.json").write_text("{}")
    client = AsyncMock()
    client.get_me.return_value = SimpleNamespace(id=42, bot=False)
    client.get_messages.return_value = [
        SimpleNamespace(
            chat_id=42,
            id=123,
            file=SimpleNamespace(name=DB_NAME + ".tgv"),
            raw_text="TGVault \xb7 " + marker,
            document=SimpleNamespace(size=len(payload)),
            date=datetime.now(UTC),
            edit_date=None,
        )
    ]
    client.download_media.return_value = payload
    monkeypatch.setattr(telegram, "TelegramClient", lambda *a, **kw: client)
    monkeypatch.setattr(
        telegram, "prompt", AsyncMock(return_value=str(old / "master.key"))
    )
    return root, client, old / "master.key"


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [True, False])
async def test_restore_on_first_login(login, monkeypatch, start):
    root, client, key = login
    with closing(open_db(root)) as db:
        gw = Gateway(root, db, None)
        before = meta(db, "password")
        telegram.prompt.side_effect = [str(root / "master.key"), f'"{key}"']
        if start:
            monkeypatch.setattr(
                cli, "worker", AsyncMock(side_effect=asyncio.CancelledError)
            )
            with pytest.raises(asyncio.CancelledError):
                await cli.reconnect(root, gw, True)
        else:
            async with telegram.connect(root, db, "login", qr=True):
                pass
            gw = Gateway(root, db, None)
        assert resolve(db, "tgvault://my/Recuperada")
        assert meta(db, "password") == before and meta(db, "username") == "new"
        assert meta(db, "index_message") == "123"
        assert not (root / "master.key").exists()
        assert not snapshot(root, meta(db, "index_digest"))
        async with telegram.connect(root, db, "login") as remote:
            gw.remote = remote
            await sync_index(gw)
        client.get_messages.assert_awaited_once()
        client.download_media.assert_awaited_once()
        client.send_file.assert_not_awaited()
        client.edit_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_restore_encrypted_key(login, tmp_path, monkeypatch):
    root, client, key = login
    phrase = " una contraseña con espacios "
    exported = tmp_path / "master.key"
    raw = key.read_bytes()
    encrypted = backup.encrypt_key(raw, phrase)
    exported.write_bytes(encrypted)
    damaged = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
    with pytest.raises(ValueError):
        backup.decrypt_key(damaged, phrase)
    ask = AsyncMock(side_effect=["incorrecta", phrase])
    monkeypatch.setattr(backup, "prompt", ask)
    telegram.prompt.side_effect = [str(tmp_path / "missing.key"), str(exported)]
    with closing(open_db(root)) as db:
        async with telegram.connect(root, db, "login"):
            assert resolve(db, "tgvault://my/Recuperada")
            assert not (root / "master.key").exists()
    assert ask.await_count == 2
    assert all(call.kwargs["secret"] for call in ask.await_args_list)
    assert exported.read_bytes() == encrypted
    archive = tmp_path / "index.tgv"
    archive.write_bytes(client.download_media.return_value)
    home = tmp_path / "manual"
    home.mkdir()
    args = home, "new", secrets.token_hex(16), "http://localhost"
    ask.side_effect = ["incorrecta", ""]
    with pytest.raises(ValueError, match="cancelada"):
        await setup(*args, restore=archive, master_key=exported)
    assert not (home / "instance").exists()
    ask.side_effect = [phrase]
    await setup(*args, restore=archive, master_key=exported)
    assert not (home / "instance/master.key").exists()


@pytest.mark.asyncio
async def test_cancel_restore(login):
    root, client, _ = login
    telegram.prompt.return_value = ""
    with closing(open_db(root)) as db:
        with pytest.raises(telegram.TelegramInputError, match="cancelada"):
            async with telegram.connect(root, db, "login"):
                pytest.fail("No debe iniciar la sincronización")
        assert not meta(db, "owner") and not meta(db, "index_id")
        assert not (root / "master.key").exists()
        client.send_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_local_changes_during_restore(login):
    root, client, _ = login
    with closing(open_db(root)) as db:

        async def download(*args, **kwargs):
            with db:
                create(db, "0", "Local")
            return client.download_media.return_value

        client.download_media.side_effect = download
        with pytest.raises(telegram.TelegramInputError, match="local"):
            async with telegram.connect(root, db, "login"):
                pytest.fail("No debe sustituir los cambios locales")
        assert resolve(db, "tgvault://my/Local")
        assert not (root / "master.key").exists()


@pytest.mark.asyncio
async def test_multiple_saved_indexes(login):
    root, client, key = login
    msg = client.get_messages.return_value[0]
    client.get_messages.return_value = [
        SimpleNamespace(**{**vars(msg), "id": 789}),
        msg,
    ]
    telegram.prompt.side_effect = ["2", str(key)]
    with closing(open_db(root)) as db:
        async with telegram.connect(root, db, "login"):
            assert meta(db, "index_message") == "123"
            client.download_media.assert_awaited_once_with(msg, file=bytes)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["none", "local", "new", "wrong_account", "wrong_marker"]
)
async def test_login_without_restore(login, scenario):
    root, client, _ = login
    msg = client.get_messages.return_value[0]
    with closing(open_db(root)) as db:
        if scenario == "local":
            with db:
                create(db, "0", "Local")
        if scenario == "none":
            msg.file.name = "otro.tgv"
        if scenario == "new":
            telegram.prompt.return_value = "NUEVA"
        if scenario == "wrong_account":
            client.get_me.return_value.id = msg.chat_id = 43
        if scenario == "wrong_marker":
            msg.raw_text = "TGVault - " + secrets.token_hex(16)
        if scenario.startswith("wrong"):
            with pytest.raises(telegram.TelegramInputError, match="no corresponde"):
                async with telegram.connect(root, db, "login"):
                    pytest.fail("No debe aceptar el índice")
            assert not meta(db, "owner")
        else:
            async with telegram.connect(root, db, "login"):
                assert meta(db, "owner") == "42"
            client.download_media.assert_not_awaited()
        if scenario == "local":
            client.get_messages.assert_not_awaited()
            assert resolve(db, "tgvault://my/Local")
        assert not meta(db, "index_id")
        assert not (root / "master.key").exists()


@pytest.mark.asyncio
async def test_saved_index(tmp_path):
    await setup(tmp_path, "one", secrets.token_hex(18), "http://localhost")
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

    async def edit(peer, message, *, text, file, **kwargs):
        assert message == msg.id
        return await send(peer, file, caption=text)

    client.send_file.side_effect = send
    client.edit_message.side_effect = edit
    with closing(open_db(root)) as db:
        bind(db, 42)
        gw = Gateway(root, db, Telegram(client, 42, db))
        with db:
            db.execute("INSERT INTO td_sessions VALUES('access','refresh',0,0)")
            set_meta(db, "pins", '[{"uri":"tgvault://my/Prueba"}]')
            folder = create(db, "0", "Prueba")
        await sync_index(gw)
        assert len(copies) == 1
        assert msg.raw_text == "TGVault - " + meta(db, "index_id")
        msg.raw_text = "TGVault \xb7 " + meta(db, "index_id")
        assert copies[0].startswith(backup.SQLITE)
        archive = tmp_path / "index.tgv"
        archive.write_bytes(copies[0])
        preview = tmp_path / "preview"
        preview.mkdir()
        await restore_index(preview, archive)
        with closing(open_db(preview)) as saved:
            assert not saved.execute("SELECT 1 FROM td_sessions").fetchone()
            for name in ("password", "salt", "username"):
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
        gw.remote.sent_document = SimpleNamespace(id=93, file_reference=b"ref", size=4)
        client.download_media.return_value = b"test"
        assert await upload_one(gw)
        assert not db.execute(
            "SELECT 1 FROM td_parts WHERE local IS NOT NULL"
        ).fetchone()
        await sync_index(gw)
        client.send_file.assert_awaited_once()
        client.edit_message.assert_awaited_once()
        assert len(copies) == 2
        assert msg.raw_text == "TGVault - " + meta(db, "index_id")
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
    args = home, "new", secrets.token_hex(18), "http://localhost"
    wrong = tmp_path / "wrong.key"
    wrong.write_bytes(secrets.token_bytes(32))
    with pytest.raises(ValueError, match="clave"):
        await setup(*args, restore=archive, master_key=wrong)
    assert not (home / "instance").exists()
    await setup(*args, restore=archive)
    with closing(open_db(home / "instance")) as db:
        assert meta(db, "owner") == "42"
        assert meta(db, "username") == "new"
        assert not db.execute("SELECT 1 FROM td_sessions").fetchone()
        assert resolve(db, "tgvault://my/Nueva/archivo.txt")
        assert db.execute("SELECT message FROM td_parts").fetchone()[0] == 61
        assert not (home / "instance/master.key").exists()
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
        await setup(*args, restore=archive)


@pytest.mark.asyncio
async def test_index_retry_after_flood_wait(tmp_path):
    await setup(tmp_path, "one", secrets.token_hex(18), "http://localhost")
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


@pytest.mark.asyncio
async def test_restore_in_browser_pending(login):
    root, client, _ = login
    telegram.prompt.return_value = "WEB"
    with closing(open_db(root)) as db:
        async with telegram.connect(root, db, "login") as remote:
            assert meta(db, "restore_pending")
            assert (
                root / "restore.tgv"
            ).read_bytes() == client.download_media.return_value
            assert meta(db, "owner") == "42"
            gw = Gateway(root, db, remote)
            await sync_index(gw)
            client.send_file.assert_not_awaited()
            client.edit_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_standard_without_server_key(tmp_path):
    await setup(tmp_path, "prueba", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    assert not list(root.glob("*.key"))
    with closing(open_db(root)) as db:
        bind(db, 42)
        with db:
            set_meta(db, "index_id", secrets.token_hex(16))
            create(db, "0", "Prueba")
            set_meta(db, "totp", "dato-privado")
        _, payload = snapshot(root, None)
    assert payload.startswith(b"SQLite format 3")
    assert b"dato-privado" not in payload
    archive = tmp_path / "copy.tgv"
    archive.write_bytes(payload)
    restored = tmp_path / "restored"
    restored.mkdir()
    await setup(
        restored, "nuevo", secrets.token_hex(18), "http://localhost", restore=archive
    )
    with closing(open_db(restored / "instance")) as db:
        assert resolve(db, "tgvault://my/Prueba")
        assert meta(db, "username") == "nuevo"
        assert not meta(db, "totp")
        assert not list((restored / "instance").glob("*.key"))


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", [False, True])
async def test_restore_standard_from_telegram(login, previous):
    root, client, key = login
    archive = client.download_media.return_value
    plain = backup.decrypt_index(archive, key.read_bytes())
    msg = client.get_messages.return_value[0]
    if previous:
        msg.file.name = OLD_DB + ".tgv"
        with closing(sqlite3.connect(":memory:")) as saved:
            saved.deserialize(plain)
            saved.executescript(
                OLD_TABLES
                + """
                INSERT INTO FSitems(Id,ParentId,Name,IsFolder,Size)
                    SELECT id,parent,name,folder,size FROM entries;
                INSERT INTO td_map(item,source,display_name) SELECT id,source,name FROM entries;
                DROP TABLE entries;
                PRAGMA user_version=0;
            """
            )
            plain = saved.serialize()
    client.download_media.return_value = plain
    msg.document.size = len(plain)
    telegram.prompt.return_value = "RESTAURAR"
    with closing(open_db(root)) as db:
        async with telegram.connect(root, db, "login") as remote:
            assert meta(db, "mode") == "standard"
            assert resolve(db, "tgvault://my/Recuperada")
            assert not (root / "master.key").exists()
            if previous:
                client.get_messages.return_value = msg

                async def edit(peer, message, *, file, **kwargs):
                    assert message == msg.id and file.name == "tgvault.db.tgv"
                    msg.document.size = len(file.getvalue())
                    return msg

                client.edit_message.side_effect = edit
                await sync_index(Gateway(root, db, remote))
                client.edit_message.assert_awaited_once()
                client.send_file.assert_not_awaited()
    telegram.prompt.assert_awaited_once()
