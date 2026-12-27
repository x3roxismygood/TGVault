import asyncio
import os
import secrets
import subprocess
import tempfile
from contextlib import asynccontextmanager, closing
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from .catalog import configure, copy_index, open_db
from .gateway import Gateway


@asynccontextmanager
async def server(root, initializing=False):
    binary = os.environ.get("CLOUDREVE_BIN", "cloudreve")
    bind = (
        "127.0.0.1:15214"
        if initializing
        else os.environ.get("TD_LISTEN", "127.0.0.1:5212")
    )
    url = "http://127.0.0.1:" + bind.rsplit(":", 1)[1]
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("CR_", "TG_", "TD_"))
    }
    env["CR_CONF_System__Listen"] = bind
    process = await asyncio.create_subprocess_exec(
        binary,
        "server",
        "-w",
        "-c",
        "data/conf.ini",
        cwd=root,
        env=env,
        stdout=subprocess.DEVNULL if initializing else None,
    )
    try:
        async with ClientSession(timeout=ClientTimeout(total=10)) as client:
            for _ in range(120):
                if process.returncode is not None:
                    raise RuntimeError(
                        "Cloudreve no ha arrancado. Revisa el puerto y la configuración"
                    )
                try:
                    async with client.get(url + "/api/v4/site/ping") as res:
                        if (await res.json()).get("data") != "4.20.0":
                            raise RuntimeError("Se requiere Cloudreve 4.20.0")
                    break
                except (ClientError, TimeoutError):
                    await asyncio.sleep(0.25)
            else:
                raise RuntimeError("Cloudreve no responde")
        yield url, process
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 10)
            except TimeoutError:
                process.kill()
                await process.wait()


async def setup(home, email, password, site, source=None):
    target = home / "instance"
    if target.exists():
        raise ValueError("Ya existe una instancia. Se ha conservado")
    u = urlsplit(site)
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or u.username
        or u.password
        or u.query
        or u.fragment
        or u.path not in ("", "/")
        or any(c.isspace() for c in site)
    ):
        raise ValueError(
            "Indica la URL pública con protocolo, sin rutas ni credenciales"
        )
    if len(password) < 12:
        raise ValueError("La contraseña debe tener al menos 12 caracteres")
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        root = Path(tmp) / "init"
        (root / "data").mkdir(parents=True)
        if source:
            copy_index(source, root)
        (root / "master.key").write_bytes(secrets.token_bytes(32))
        (root / "data/conf.ini").write_text(
            "[System]\nMode = master\nListen = 127.0.0.1:5212\nSessionSecret = "
            + secrets.token_hex(32)
            + "\nHashIDSalt = "
            + secrets.token_hex(32)
            + "\n[Database]\nType = sqlite\nDBFile = data/cloudreve.db\n",
            encoding="utf-8",
        )
        async with server(root, True) as (url, _), ClientSession() as client:

            async def api(method, path, **kwargs):
                async with client.request(
                    method, url + "/api/v4/" + path, **kwargs
                ) as result:
                    data = await result.json()
                    if data["code"] != 0:
                        raise ValueError(
                            f"Cloudreve rechazó {path} (código {data['code']})"
                        )
                    return data["data"]

            credentials = {"email": email, "password": password, "language": "es"}
            await api("POST", "user", json=credentials)
            auth = await api("POST", "session/token", json=credentials)
            await api(
                "GET",
                "file",
                params={"uri": "cloudreve://my/"},
                headers={"Authorization": "Bearer " + auth["token"]["access_token"]},
            )
        with closing(open_db(root)) as db:
            configure(db, site.rstrip("/"))
        root.rename(target)


@asynccontextmanager
async def running(root, db, remote):
    gateway = Gateway(root, db, remote)
    runner = web.AppRunner(gateway.app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 15213).start()
        async with server(root) as (url, process):
            yield url, process, gateway
    finally:
        await runner.cleanup()
