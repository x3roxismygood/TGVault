import secrets
from contextlib import asynccontextmanager, closing
from unittest.mock import AsyncMock

import portalocker
import pytest
import pytest_asyncio
from aiohttp import web

from drive import __main__ as cli
from drive.catalog import meta, open_db, set_meta
from drive.tgvault import running, setup


@pytest_asyncio.fixture
async def installation(tmp_path, monkeypatch):
    monkeypatch.setenv("TD_LISTEN", "127.0.0.1:15218")
    monkeypatch.setenv("TD_HOME", str(tmp_path))
    monkeypatch.setattr(cli.sys, "argv", ["drive", "start"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    await setup(
        tmp_path, "test@example.org", secrets.token_hex(18), "http://127.0.0.1:15218"
    )
    return tmp_path / "instance"


@pytest.mark.asyncio
async def test_second_launch_identifies_running_installation(installation, capsys):
    with (
        portalocker.Lock(installation.parent / "drive.lock", timeout=0),
        closing(open_db(installation)) as db,
    ):
        async with running(installation, db, None):
            await cli.main()
            assert (
                "ya está activo. Abre http://127.0.0.1:15218" in capsys.readouterr().out
            )
            with closing(open_db(installation.parent)) as other:
                set_meta(other, "instance", "other")
                other.commit()
            assert await cli.existing_server(installation.parent) is None
        with pytest.raises(ValueError, match="Otra operación"):
            await cli.main()


@pytest.mark.asyncio
async def test_same_title_does_not_hide_an_old_frontend(installation):
    with closing(open_db(installation)) as db:
        instance = meta(db, "instance")

    async def config(request):
        return web.json_response(
            {"data": {"title": "TGVault", "instance_id": instance}}
        )

    async def version(request):
        return web.json_response({"name": "tgvault-frontend", "version": "4.20.0"})

    app = web.Application()
    app.router.add_get("/api/v4/site/config/basic", config)
    app.router.add_get("/version.json", version)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 15218).start()
        assert await cli.existing_server(installation) == (
            "http://127.0.0.1:15218",
            False,
        )
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_launcher_uses_one_connection_and_keeps_lock(installation, monkeypatch):
    remote = object()
    served = AsyncMock()

    @asynccontextmanager
    async def connect(root, db, action, qr):
        assert action == "login"
        assert root == installation
        yield remote
        with (
            pytest.raises(portalocker.exceptions.AlreadyLocked),
            portalocker.Lock(root.parent / "drive.lock", timeout=0),
        ):
            pytest.fail("El bloqueo se soltó antes de cerrar Telegram")

    monkeypatch.setattr(cli, "connect", connect)
    monkeypatch.setattr(cli, "serve", served)
    await cli.main()
    served.assert_awaited_once()
    assert served.await_args.args[2] is remote
    with portalocker.Lock(installation.parent / "drive.lock", timeout=0):
        pass
