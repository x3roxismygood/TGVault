import asyncio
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
async def installation(tmp_path, monkeypatch, unused_tcp_port):
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    monkeypatch.setenv("TD_HOME", str(tmp_path))
    monkeypatch.setattr(cli.sys, "argv", ["drive", "start"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    await setup(
        tmp_path,
        "test@example.org",
        secrets.token_hex(18),
        f"http://127.0.0.1:{unused_tcp_port}",
    )
    return tmp_path / "instance"


@pytest.mark.asyncio
async def test_second_launch_identifies_running_installation(
    installation, capsys, unused_tcp_port
):
    with (
        portalocker.Lock(installation.parent / "drive.lock", timeout=0),
        closing(open_db(installation)) as db,
    ):
        async with running(installation, db, None):
            await cli.main()
            assert (
                f"ya está activo. Abre http://127.0.0.1:{unused_tcp_port}"
                in capsys.readouterr().out
            )
            with closing(open_db(installation.parent)) as other:
                set_meta(other, "instance", "other")
                other.commit()
            assert await cli.existing_server(installation.parent) is None
        with pytest.raises(ValueError, match="Otra operación"):
            await cli.main()


@pytest.mark.asyncio
async def test_same_title_does_not_hide_an_old_frontend(installation, unused_tcp_port):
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
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        assert await cli.existing_server(installation) == (
            f"http://127.0.0.1:{unused_tcp_port}",
            False,
        )
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_launcher_uses_one_connection_and_keeps_lock(installation, monkeypatch):
    remote = object()
    ready = asyncio.Event()

    async def work(gw):
        assert gw.remote is remote
        ready.set()
        await asyncio.Future()

    served = AsyncMock(side_effect=work)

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
    monkeypatch.setattr(cli, "worker", served)
    task = asyncio.create_task(cli.main())
    try:
        await asyncio.wait_for(ready.wait(), 2)
        served.assert_awaited_once()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with portalocker.Lock(installation.parent / "drive.lock", timeout=0):
        pass


@pytest.mark.asyncio
async def test_privacy_reset_needs_confirmation_and_exclusive_lock(
    installation, monkeypatch, capsys
):
    from drive.files import create_session

    with closing(open_db(installation)) as db, db:
        set_meta(db, "recipient", "a" * 64)
        db.execute("INSERT INTO td_objects VALUES('old',0,'etag',0)")
        db.execute("INSERT INTO td_private VALUES('old','context',0)")
        create_session(db, {"uri": "cloudreve://my/x", "size": 1}, "a" * 64)
    monkeypatch.setattr(cli.sys, "argv", ["drive", "privacy-reset"])
    with pytest.raises(SystemExit):
        await cli.main()
    monkeypatch.setattr(cli.sys, "argv", ["drive", "privacy-reset", "--confirm"])
    with (
        portalocker.Lock(installation.parent / "drive.lock", timeout=0),
        pytest.raises(portalocker.exceptions.AlreadyLocked),
    ):
        await cli.main()
    with closing(open_db(installation)) as db:
        assert meta(db, "recipient") == "a" * 64
    await cli.main()
    assert "clave original" in capsys.readouterr().out
    with closing(open_db(installation)) as db:
        assert meta(db, "recipient") == ""
        assert db.execute("SELECT context FROM td_private").fetchone()[0] == "context"
        assert not db.execute("SELECT 1 FROM td_pending").fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["start", "serve"])
@pytest.mark.parametrize("paused", [True, False])
async def test_offline_queue_starts_before_connect(
    installation, monkeypatch, action, paused
):
    import time

    from aiohttp import ClientSession

    from drive.files import create_session, upload

    monkeypatch.setattr(cli.sys, "argv", ["drive", action])
    with closing(open_db(installation)) as db, db:
        set_meta(db, "owner", "1")
        if paused:
            set_meta(db, "wait_until", int(time.time()) + 60)
    online = asyncio.get_running_loop().create_future()
    calls = []

    @asynccontextmanager
    async def offline(root, db, mode, qr):
        calls.append(mode)
        raise OSError("sin red")
        yield

    @asynccontextmanager
    async def ready(root, db, remote):
        async with running(root, db, remote) as (url, gw):
            online.set_result((url, gw))
            yield url, gw

    monkeypatch.setattr(cli, "connect", offline)
    monkeypatch.setattr(cli, "running", ready)
    task = asyncio.create_task(cli.main())
    try:
        await asyncio.sleep(0.1)
        if task.done():
            await task
        url, gw = await asyncio.wait_for(online, 2)
        async with ClientSession() as c:
            assert (await c.get(url + "/api/v4/site/ping")).status == 200
        assert calls == ([] if paused else ["serve"])
        db = gw.db
        with db:
            uid = create_session(db, {"uri": "cloudreve://my/local", "size": 1})[
                "session_id"
            ]
            await upload(gw, uid, 0, b"x")
            assert [
                x
                async for x in gw.chunks(
                    db.execute("SELECT key FROM td_objects").fetchone()[0], 0, 1
                )
            ] == [b"x"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_ipv6_listener(installation, monkeypatch, unused_tcp_port):
    import socket

    if not socket.has_ipv6:
        pytest.skip("IPv6 no disponible")
    with socket.socket(socket.AF_INET6) as sock:
        try:
            sock.bind(("::1", 0))
        except OSError:
            pytest.skip("Sin bucle local IPv6")
    address = f"[::1]:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", address)
    with closing(open_db(installation)) as db:
        with db:
            set_meta(db, "site", "http://" + address)
        async with running(installation, db, None):
            assert await cli.existing_server(installation) == (
                "http://" + address,
                True,
            )


@pytest.mark.parametrize(
    "bad",
    [
        "::1:5212",
        "[localhost]:80",
        "[::1]:-1",
        "localhost:",
        ":123",
        "host:65536",
        "127.0.0.1:0",
        "https://bad:80",
    ],
)
def test_invalid_listener(monkeypatch, bad):
    from drive.tgvault import listen_address

    monkeypatch.setenv("TD_LISTEN", bad)
    with pytest.raises(ValueError, match="TD_LISTEN"):
        listen_address()


@pytest.mark.asyncio
async def test_start_reconnects_and_prompts_after_logout(installation, monkeypatch):
    from types import SimpleNamespace

    from drive import telegram

    (installation / "telegram.json").write_text("{}")
    client = AsyncMock()
    client.connect.side_effect = [OSError("sin red"), None, None]
    client.get_me.side_effect = [None, SimpleNamespace(bot=False, id=1)]
    monkeypatch.setattr(telegram, "TelegramClient", lambda *a, **kw: client)
    authenticate = AsyncMock()
    monkeypatch.setattr(telegram, "authenticate", authenticate)

    def stop_after_link(gw):
        assert gw.remote.owner == 1
        raise asyncio.CancelledError

    monkeypatch.setattr(cli, "worker", AsyncMock(side_effect=stop_after_link))
    with closing(open_db(installation)) as db:
        with db:
            set_meta(db, "owner", "1")
        gw = SimpleNamespace(db=db, remote=None)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(cli.reconnect(installation, gw, True), 5)
        authenticate.assert_awaited_once()
        assert client.connect.await_count == 3
        assert gw.remote is None


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", [False, True])
async def test_interrupt_during_start(installation, secret):
    import os
    import signal
    import subprocess
    import sys

    env = {**os.environ, "PYTHONUTF8": "1"}
    options = {}
    if os.name == "nt":
        # El hijo tiene una consola exclusiva. El evento no alcanza a pytest ni al usuario.
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        options.update(creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
        script = """
import sys,ctypes,threading,os,runpy
from pathlib import Path
from drive import telegram
kernel=ctypes.windll.kernel32
assert kernel.GetConsoleWindow()
def echo():
    mode=ctypes.c_ulong()
    assert kernel.GetConsoleMode(kernel.GetStdHandle(-10),ctypes.byref(mode))
    return mode.value & 4
original_echo=echo()
read=telegram.prompt
async def prompt(label,*,secret=False):
    if os.environ["WAIT_FOR"] not in label:
        return "123"
    Path(os.environ["MARKER"]).touch()
    threading.Timer(.15,lambda: kernel.GenerateConsoleCtrlEvent(0,0)).start()
    return await read(label,secret=secret)
telegram.prompt=prompt
sys.argv=["drive","start"]
runpy.run_module("drive",run_name="__main__")
assert echo()==original_echo
"""
        marker = installation / "waiting"
        env.update(
            MARKER=str(marker),
            WAIT_FOR="Telegram API hash" if secret else "Telegram API ID",
        )
        command = [sys.executable, "-c", script]
    else:
        import pty
        import termios

        master, slave = pty.openpty()
        options.update(stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        command = [sys.executable, "-m", "drive", "start"]
    proc = await asyncio.to_thread(subprocess.Popen, command, env=env, **options)
    try:
        async with asyncio.timeout(8):
            if os.name == "nt":
                while not marker.exists():
                    assert proc.poll() is None
                    await asyncio.sleep(0.025)
            else:
                os.set_blocking(master, False)

                async def wait_for(prompt):
                    output = b""
                    while prompt not in output:
                        try:
                            output += os.read(master, 4096)
                        except BlockingIOError:
                            await asyncio.sleep(0.025)

                await wait_for(b"Telegram API ID")
                if secret:
                    os.write(master, b"123\n")
                    await wait_for(b"Telegram API hash")
                    assert not termios.tcgetattr(slave)[3] & termios.ECHO
                proc.send_signal(signal.SIGINT)
        await asyncio.to_thread(proc.wait, timeout=2)
        assert proc.returncode == 0
        if os.name != "nt":
            assert termios.tcgetattr(slave)[3] & termios.ECHO
        assert not (installation / "telegram.json").exists()
        with portalocker.Lock(installation.parent / "drive.lock", timeout=0):
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if os.name != "nt":
            os.close(slave)
            os.close(master)


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", [True, False])
async def test_reconnect_only_prints_safe_errors(
    installation, monkeypatch, capsys, mismatch
):
    from types import SimpleNamespace

    from drive.telegram import bind

    @asynccontextmanager
    async def broken(root, db, mode, qr):
        if mismatch:
            bind(db, 111)
            bind(db, 222)
        raise ValueError("dato privado de prueba")
        yield

    monkeypatch.setattr(cli, "connect", broken)
    with closing(open_db(installation)) as db:
        await cli.reconnect(installation, SimpleNamespace(db=db), False)
    message = capsys.readouterr().out
    assert (
        "dato privado" not in message and "111" not in message and "222" not in message
    )
    if mismatch:
        assert "La cuenta no coincide" in message and "logout" in message


@pytest.mark.asyncio
async def test_invalid_api_id_does_not_echo_input(installation, monkeypatch, capsys):
    from types import SimpleNamespace

    from drive import telegram

    monkeypatch.setattr(telegram, "prompt", AsyncMock(return_value="entrada-privada"))
    with closing(open_db(installation)) as db:
        await cli.reconnect(installation, SimpleNamespace(db=db), True)
    result = capsys.readouterr().out
    assert "API ID" in result and "entrada-privada" not in result
