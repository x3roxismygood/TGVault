"""Comprueba la imagen administrativa sin registrar servicios ni modificar Windows."""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


async def startup():
    import servicemanager
    import win32service as scm
    from aiohttp import ClientSession, CookieJar

    from drive import bootstrap, service

    home = Path(os.environ["TD_HOME"])
    out = Path(__file__).resolve().parents[1] / ".work/WIN-x64"
    if home.exists() or home.resolve().parent.parent != out.resolve():
        raise ValueError("Se necesita un directorio de prueba nuevo")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        service.PORT = sock.getsockname()[1]
    os.environ["TD_LISTEN"] = f"127.0.0.1:{service.PORT}"
    url = "http://" + os.environ["TD_LISTEN"]
    headers = {"Origin": url, "X-TGV-Setup": "1"}
    loop = asyncio.get_running_loop()
    servicemanager.Debugging(True)
    servicemanager.PrepareToHostSingle(service.TGVault)
    host = service.TGVault([service.NAME])
    for first in (True, False):
        ready = asyncio.Event()

        def report(state, ready=ready, **kwargs):
            if state == scm.SERVICE_RUNNING:
                loop.call_soon_threadsafe(ready.set)

        host.ReportServiceStatus = report
        task = asyncio.create_task(asyncio.to_thread(host.SvcRun))
        task.add_done_callback(lambda task, ready=ready: ready.set())
        try:
            await asyncio.wait_for(ready.wait(), timeout=20)
            if task.done():
                task.result()
            async with ClientSession(
                base_url=url, cookie_jar=CookieJar(unsafe=True)
            ) as http:
                for path in (
                    "/setup",
                    "/setup/style.css",
                    "/setup/app.js",
                    "/brand/light.svg",
                ):
                    async with http.get(path, allow_redirects=False) as res:
                        assert res.status == 200 and await res.read(), path
                async with http.post("/setup/state", json={}, headers=headers) as res:
                    assert (await res.json())["stage"] == (
                        "ticket" if first else "login"
                    )
                if first:
                    token = urlsplit(bootstrap.issue(home)).fragment
                    async with http.post(
                        "/setup/claim", json={"ticket": token}, headers=headers
                    ) as res:
                        assert res.status == 200
                    password = secrets.token_urlsafe(24)
                    user = {
                        "username": "prueba",
                        "password": password,
                        "repeat": password,
                        "language": "es-ES",
                        "theme": "auto",
                    }
                    async with http.post(
                        "/setup/admin", json=user, headers=headers
                    ) as res:
                        assert res.status == 200
        finally:
            if not task.done():
                host.SvcStop()
            await task
    servicemanager.Debugging(False)


def verify():
    from build import OUT, ROOT, package_files, sha

    msi = OUT / "TGVault-x64.msi"
    assert sha(msi) == (OUT / "SHA256SUMS").read_text().split()[0]
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        root = Path(directory)
        subprocess.run(
            ["msiexec.exe", "/a", msi, "/qn", "/norestart", f"TARGETDIR={root}"],
            check=True,
            timeout=180,
        )
        app = root / "PFiles64/TGVault"
        manifest = {}
        for line in (OUT / "files.sha256").read_text(encoding="utf-8").splitlines():
            digest, path = line.split("  ", 1)
            manifest[path] = digest
        files = {
            f.relative_to(app).as_posix(): sha(f) for f in app.rglob("*") if f.is_file()
        }
        assert files == manifest, "El contenido no coincide con la compilación"
        source = {path: sha(ROOT / path) for path in package_files()}
        assert source == {
            path: digest
            for path, digest in files.items()
            if not path.startswith("runtime/")
        }, "El instalador no coincide con los archivos del proyecto"
        assert not any(
            p.endswith((".key", ".session", ".db", ".pem", ".tgv", ".log", ".pyc"))
            or Path(p).name in {"telegram.json", "setup-ticket.json", ".env"}
            for p in files
        )
        print(f"{len(files)} archivos comprobados")
        env = {k: v for k, v in os.environ.items() if not k.startswith("TD_")}
        env.update(
            TD_HOME=str(root / "state"),
            TD_KEY_DIR=str(root / "keys"),
            TD_INSTALLATION="windows",
        )
        subprocess.run(
            [
                app / "runtime/python.exe",
                "-I",
                "-B",
                Path(__file__).resolve(),
                "--startup",
            ],
            cwd=app,
            env=env,
            timeout=90,
            check=True,
        )
        print("Asistente, administrador y reinicio comprobados con el Python del MSI")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Ejecuta la verificación sin -O")
    if sys.argv[1:] == ["--startup"]:
        asyncio.run(startup())
    else:
        verify()
