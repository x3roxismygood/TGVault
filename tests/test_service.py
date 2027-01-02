import asyncio
import os
import sys
from unittest.mock import Mock

import pytest
from test_network import request

from drive import service
from drive.wizard import Wizard


@pytest.mark.asyncio
async def test_docker_setup_restricts_http_to_local_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("TD_INSTALLATION", "docker")
    monkeypatch.setenv("TD_LISTEN", "0.0.0.0:5212")
    monkeypatch.setenv("TD_SITE", "http://127.0.0.1:5212")
    monkeypatch.setenv("TD_SETUP_LOCAL", "1")
    monkeypatch.delenv("TD_TRUSTED_PROXIES", raising=False)
    wizard = Wizard(tmp_path)
    host = "127.0.0.1:5212"
    peer = "172.20.0.1"
    origin = "http://" + host
    local = request(peer, host=host, Origin=origin)
    assert wizard.network.check(local) == (True, False)
    for req in (
        request(peer, host=host, Origin="http://other.test"),
        request(peer, host=host, **{"X-Forwarded-For": "127.0.0.1"}),
        request(peer, host="localhost:5000"),
        request("203.0.113.12", host=host),
        request(peer),
    ):
        assert (await wizard.guard(req, wizard.static)).status == 403
    monkeypatch.setenv("TD_SETUP_LOCAL", "0")
    assert (await wizard.guard(local, wizard.static)).status == 403
    monkeypatch.setenv("TD_TRUSTED_PROXIES", peer)
    monkeypatch.setenv("TD_SITE", "https://drive.test")
    remote = Wizard(tmp_path)
    proxy = {"X-Forwarded-For": "203.0.113.12", "X-Forwarded-Proto": "https"}
    assert remote.network.check(request(peer, host="drive.test", **proxy)) == (
        False,
        True,
    )


@pytest.mark.asyncio
async def test_service_waits_for_listener_and_closes_server(monkeypatch):
    status = []
    ready = asyncio.Event()
    closed = asyncio.Event()

    def report(started):
        status.append(started)
        if started:
            ready.set()

    async def serve():
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    monkeypatch.setattr(service, "listening", lambda pid: pid == os.getpid())
    probe = Mock(return_value="setup")
    monkeypatch.setattr(service, "probe", probe)
    task = asyncio.create_task(service.run(serve(), report))
    await asyncio.wait_for(ready.wait(), timeout=5)
    probe.assert_called_once()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set() and status[-1]


@pytest.mark.asyncio
async def test_port_in_use_does_not_report_running(monkeypatch):
    async def busy():
        raise OSError("Puerto ocupado")

    monkeypatch.setattr(service, "listening", lambda pid: False)
    report = Mock()
    with pytest.raises(OSError, match="ocupado"):
        await service.run(busy(), report)
    assert not any(c.args[0] for c in report.call_args_list)


@pytest.mark.skipif(sys.platform != "win32", reason="Requiere Windows")
def test_service_handles_windows_shutdown(monkeypatch):
    import servicemanager
    import win32service as scm

    done = []

    async def serve(argv):
        assert argv == ["serve"]
        try:
            await asyncio.Event().wait()
        finally:
            done.append("closed")

    monkeypatch.setattr("drive.__main__.main", serve)
    monkeypatch.setattr(service, "listening", lambda pid: True)
    monkeypatch.setattr(service, "probe", lambda: "setup")
    servicemanager.Debugging(True)
    try:
        servicemanager.PrepareToHostSingle(service.TGVault)
        host = service.TGVault([service.NAME])
        states = []

        def report(state, **kwargs):
            states.append(state)
            if state == scm.SERVICE_RUNNING:
                host.ServiceCtrlHandlerEx(scm.SERVICE_CONTROL_SHUTDOWN, 0, None)

        monkeypatch.setattr(host, "ReportServiceStatus", report)
        host.SvcRun()
        assert done == ["closed"]
        assert states[-2:] == [scm.SERVICE_RUNNING, scm.SERVICE_STOP_PENDING]
    finally:
        servicemanager.Debugging(False)


@pytest.mark.skipif(sys.platform != "win32", reason="Requiere Windows")
def test_shortcut_validates_owner_before_authorizing(tmp_path, monkeypatch):
    import win32service as scm

    from drive import bootstrap

    monkeypatch.delenv("TD_LISTEN", raising=False)
    monkeypatch.setattr(
        service,
        "status",
        lambda: {"CurrentState": scm.SERVICE_RUNNING, "ProcessId": 10},
    )
    monkeypatch.setattr(service, "listening", lambda pid: False)
    browser = Mock()
    monkeypatch.setattr(os, "startfile", browser)
    with pytest.raises(OSError, match="puerto"):
        service.open_app(tmp_path)
    browser.assert_not_called()
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(service, "listening", lambda pid: pid == 10)
    monkeypatch.setattr(service, "probe", lambda: "setup")
    monkeypatch.setattr(service.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    service.open_app(tmp_path)
    url = browser.call_args.args[0]
    assert url.startswith(service.URL + "/setup#")
    ticket = url.split("#")[1]
    assert bootstrap.consume(tmp_path, ticket)
    assert not bootstrap.consume(tmp_path, ticket)
    monkeypatch.setattr(service, "probe", lambda: "ready")
    monkeypatch.setattr(service.ctypes.windll.shell32, "IsUserAnAdmin", lambda: False)
    service.open_app(tmp_path)
    browser.assert_called_with(service.URL)
