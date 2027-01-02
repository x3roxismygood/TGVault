"""Servicio de Windows y acceso directo de la instalación MSI."""

import asyncio
import ctypes
import http.client
import json
import os
import socket
import sys
import time
from contextlib import closing
from pathlib import Path

NAME = "TGVault"
PORT = 5212
URL = f"http://127.0.0.1:{PORT}"


def home():
    # No confiar en el entorno heredado del proceso que solicita elevación.
    path = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 35, None, 0, path):
        raise OSError("No se encontró la carpeta de datos de Windows")
    root = Path(path.value) / NAME
    for key in list(os.environ):
        if key.startswith("TD_"):
            del os.environ[key]
    os.environ.update(
        TD_HOME=str(root / "state"),
        TD_KEY_DIR=str(root / "keys"),
        TD_INSTALLATION="windows",
    )
    return root / "state"


def listening(pid):
    # El lanzador sólo entrega la autorización al proceso registrado por el SCM.
    size = ctypes.c_ulong(0)
    table = ctypes.windll.iphlpapi.GetExtendedTcpTable
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        code = table(buf, ctypes.byref(size), False, socket.AF_INET, 3, 0)
        if code == 122:  # ERROR_INSUFFICIENT_BUFFER
            continue
        if code:
            raise ctypes.WinError(code)
        rows = (ctypes.c_ulong * 6 * ctypes.c_ulong.from_buffer(buf).value).from_buffer(
            buf, 4
        )
        return any(
            row[5] == pid
            and row[1] in (0, 0x0100007F)
            and socket.ntohs(row[2] & 0xFFFF) == PORT
            for row in rows
        )
    return False


def probe():
    with closing(http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)) as conn:
        conn.request("GET", "/api/v4/site/ping")
        res = conn.getresponse()
        if res.status in (307, 403):
            return "https"
        if res.status == 200:
            info = json.loads(res.read(4096))
            if info.get("setup") is True:
                return "setup"
            if info.get("code") == 0:
                return "ready"
        raise OSError("No se pudo comprobar el estado de TGVault")


async def run(server, report):
    task = asyncio.create_task(server)
    deadline = time.monotonic() + 120
    try:
        while not task.done():
            if await asyncio.to_thread(listening, os.getpid()):
                await asyncio.to_thread(probe)
                report(True)
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("El servicio no respondió durante el arranque")
            report(False)
            await asyncio.wait((task,), timeout=1)
        await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


if sys.platform == "win32":
    import pywintypes
    import servicemanager
    import win32api
    import win32service as scm
    import win32serviceutil

    class TGVault(win32serviceutil.ServiceFramework):
        _svc_name_ = NAME
        _svc_display_name_ = NAME

        def SvcStop(self):
            self.ReportServiceStatus(scm.SERVICE_STOP_PENDING, waitHint=30000)
            self.loop.call_soon_threadsafe(self.task.cancel)

        SvcShutdown = SvcStop

        def progress(self, ready):
            status = scm.SERVICE_RUNNING if ready else scm.SERVICE_START_PENDING
            self.ReportServiceStatus(status, waitHint=30000)

        async def serve(self):
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.current_task()
            self.progress(False)
            from .__main__ import main

            await run(main(["serve"]), self.progress)

        def SvcRun(self):
            try:
                asyncio.run(self.serve())
            except asyncio.CancelledError:
                return
            except (
                OSError,
                ImportError,
                RuntimeError,
                ValueError,
                http.client.HTTPException,
            ) as exc:
                # El registro de Windows no debe contener rutas ni credenciales.
                raise RuntimeError(f"TGVault: {type(exc).__name__}") from None


def status():
    manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
    try:
        handle = scm.OpenService(manager, NAME, scm.SERVICE_QUERY_STATUS)
        try:
            return scm.QueryServiceStatusEx(handle)
        finally:
            scm.CloseServiceHandle(handle)
    finally:
        scm.CloseServiceHandle(manager)


def open_app(root):
    elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    deadline = time.monotonic() + 60
    started = False
    while time.monotonic() < deadline:
        state = status()
        if state["CurrentState"] == scm.SERVICE_RUNNING:
            pid = state["ProcessId"]
            if not listening(pid):
                raise OSError("El puerto no pertenece al servicio")
            page = probe()
            if page == "setup":
                if not elevated:
                    break
                from .bootstrap import issue

                url = issue(root)
            elif page == "https":
                from .network import HTTPS_PORT

                url = f"https://localhost:{HTTPS_PORT}"
            else:
                url = URL
            if not listening(pid):
                raise OSError("El servicio se ha detenido")
            os.startfile(url)
            return
        if state["CurrentState"] == scm.SERVICE_STOPPED:
            if not elevated:
                break
            if started:
                raise OSError("El servicio se ha detenido")
            win32serviceutil.StartService(NAME)
            started = True
        time.sleep(0.25)
    else:
        raise TimeoutError("El servicio no responde")
    win32api.ShellExecute(
        0, "runas", sys.executable, "-I -m drive.service open", None, 0
    )


if __name__ == "__main__":
    root = home()
    if sys.argv[1:] == ["open"]:
        try:
            open_app(root)
        except (
            OSError,
            ValueError,
            ImportError,
            http.client.HTTPException,
            pywintypes.error,
        ):
            ctypes.windll.user32.MessageBoxW(
                None,
                "No se pudo abrir TGVault. Comprueba los permisos, que el puerto "
                "5212 esté libre o repara la instalación desde Windows.",
                NAME,
                16,
            )
    else:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(TGVault)
        servicemanager.StartServiceCtrlDispatcher()
