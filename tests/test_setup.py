import asyncio
import json
import secrets
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from aiohttp import ClientSession, CookieJar, web
from telethon import errors
from test_indexes import Saved, make_home

from drive import bootstrap, link
from drive.catalog import meta, open_db
from drive.gateway import Gateway
from drive.telegram import Telegram, bind, sync_index
from drive.wizard import Wizard


class FakeTelegram(Saved):
    def __init__(self):
        super().__init__()
        self.me = SimpleNamespace(
            id=42, first_name="Prueba", phone=None, premium=False, bot=False
        )
        self.connected = self.authorized = self.two_factor = False
        self.scanned = asyncio.Event()
        self.qr_count = 0

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    def is_connected(self):
        return self.connected

    async def is_user_authorized(self):
        return self.authorized

    async def get_me(self):
        return self.me if self.authorized else None

    async def log_out(self):
        self.authorized = False
        return True

    async def send_code_request(self, phone):
        return SimpleNamespace(phone_code_hash="fixture")

    async def qr_login(self):
        self.qr_count += 1

        async def wait():
            await self.scanned.wait()
            if self.two_factor:
                raise errors.SessionPasswordNeededError(None)
            self.authorized = True

        return SimpleNamespace(url="TGVault - QR de prueba", wait=wait)

    async def sign_in(
        self, *, phone=None, code=None, phone_code_hash=None, password=None
    ):
        if password is None:
            if code == "00000":
                raise errors.PhoneCodeExpiredError(None)
            if code != "12345":
                raise errors.PhoneCodeInvalidError(None)
            if self.two_factor:
                raise errors.SessionPasswordNeededError(None)
        elif password != "test":
            raise errors.PasswordHashInvalidError(None)
        self.authorized = True
        return self.me


@pytest_asyncio.fixture
async def first_run(tmp_path, monkeypatch, unused_tcp_port):
    address = f"127.0.0.1:{unused_tcp_port}"
    url = "http://" + address
    monkeypatch.setenv("TD_LISTEN", address)
    monkeypatch.setenv("TD_SITE", url)
    client = FakeTelegram()
    monkeypatch.setattr(link, "TelegramClient", lambda *a, **kw: client)
    wizard = Wizard(tmp_path)
    runner = web.AppRunner(wizard.app())
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    try:
        async with ClientSession(
            base_url=url,
            cookie_jar=CookieJar(unsafe=True),
            headers={"Origin": url, "X-TGV-Setup": "1"},
        ) as http:
            yield wizard, client, http
    finally:
        await runner.cleanup()
        await wizard.close()


def ticket(wizard):
    return urlsplit(bootstrap.issue(wizard.home)).fragment


async def register(wizard, http):
    token = ticket(wizard)
    assert (await http.post("/setup/claim", json={"ticket": token})).status == 200
    pw = secrets.token_urlsafe(16)
    user = {
        "username": "admin",
        "password": pw,
        "repeat": pw,
        "language": "es-ES",
        "theme": "auto",
    }
    assert (await http.post("/setup/admin", json=user)).status == 200
    return user


@pytest.mark.asyncio
async def test_ticket_and_origin(first_run):
    wizard, _, http = first_run
    assert (await http.get("/api/v4/file")).status == 404
    assert (await http.post("/setup/admin", json={})).status == 401
    token = ticket(wizard)
    path = wizard.home / "setup-ticket.json"
    assert token not in path.read_text()
    path.write_text(json.dumps({"digest": bootstrap.digest(token), "expires": 1}))
    assert (await http.post("/setup/claim", json={"ticket": token})).status == 403
    token = ticket(wizard)
    for headers in (
        {"Host": "example.org"},
        {"Origin": "https://example.org"},
        {"X-TGV-Setup": "0"},
    ):
        assert (
            await http.post("/setup/claim", json={"ticket": token}, headers=headers)
        ).status == 403
    first, second = await asyncio.gather(
        *(http.post("/setup/claim", json={"ticket": token}) for _ in range(2))
    )
    assert sorted([first.status, second.status]) == [200, 403]
    assert "HttpOnly" in (
        first.headers.get("Set-Cookie") or second.headers["Set-Cookie"]
    )
    assert "no-store" in first.headers["Cache-Control"]


@pytest.mark.asyncio
@pytest.mark.parametrize("qr", [True, False])
async def test_setup_standard(first_run, qr):
    wizard, client, http = first_run
    user = await register(wizard, http)
    assert meta(wizard.db, "password") != user["password"]
    http.cookie_jar.clear()
    assert (await http.post("/setup/claim", json={"ticket": "bad"})).status == 403
    assert (await http.post("/setup/login", json=user)).status == 200
    api_hash = secrets.token_hex(16)
    res = await http.post("/setup/api", json={"api_id": 1234, "api_hash": api_hash})
    assert res.status == 200 and api_hash not in await res.text()
    client.two_factor = True
    if qr:
        await http.post("/setup/qr", json={})
        await asyncio.sleep(0.1)
        assert wizard.link.qr
        client.scanned.set()
        await wizard.link.task
    else:
        await http.post("/setup/phone", json={"phone": "+34900000000"})
        bad = await http.post("/setup/code", json={"code": "123"})
        assert (await bad.json())["error"] == "invalidCode"
        await http.post("/setup/code", json={"code": "12345"})
    assert wizard.link.stage == "password"
    assert (await http.post("/setup/password", json={"password": "test"})).status == 200
    assert not client.items
    await http.post("/setup/search", json={})
    assert not client.items
    res = await http.post("/setup/new", json={"name": "Clases"})
    assert (await res.json())["stage"] == "security"
    preferences = {
        "mode": "standard",
        "index_sync": True,
        "verify_upload": True,
        "verify_download": False,
        "auto_update": False,
    }
    assert (await http.post("/setup/preferences", json=preferences)).status == 200
    result = await http.post("/setup/finish", json={})
    assert result.status == 200
    assert (await result.json())["session"]["token"]["access_token"]
    assert client.documents[1].startswith(b"SQLite format 3")
    assert client.items[1].file.name == "Clases.db.tgv"
    assert not meta(wizard.db, "setup_stage")
    assert (await http.post("/setup/finish", json={})).status == 410
    with pytest.raises(ValueError):
        Wizard(wizard.home)
    with closing(open_db(wizard.root)) as db:
        assert meta(db, "verify_download") == "0"


async def existing(first_run):
    wizard, client, http = first_run
    root = await make_home(wizard.home / "original")
    with closing(open_db(root)) as db:
        bind(db, 42)
        await sync_index(Gateway(root, db, Telegram(client, 42, db)))
    root.rename(root.parent / "offline")
    user = await register(wizard, http)
    client.authorized = True
    await http.post(
        "/setup/api", json={"api_id": 1234, "api_hash": secrets.token_hex(16)}
    )
    return user


@pytest.mark.asyncio
@pytest.mark.parametrize("delete", [True, False])
async def test_replace_only_selected_copy(first_run, delete, monkeypatch):
    wizard, client, http = first_run
    await existing(first_run)
    original = client.items[1]
    resp = await http.post("/setup/search", json={})
    record = (await resp.json())["databases"][0]
    assert record["name"] == "tgvault.db.tgv"
    await http.post("/setup/cancel", json={})
    assert list(client.items) == [1] and not meta(wizard.db, "index_id")
    assert (await http.post("/setup/new", json={"name": "TGVault.db"})).status == 409
    args = {"name": "Nueva", "delete": delete, "message": 1}
    if delete:
        assert (await http.post("/setup/new", json=args)).status == 403
        args["confirmation"] = record["name"]
    assert (await http.post("/setup/new", json=args)).status == 200
    prefs = {
        "mode": "standard",
        "index_sync": True,
        "verify_upload": True,
        "verify_download": True,
        "auto_update": False,
    }
    assert (await http.post("/setup/preferences", json=prefs)).status == 200
    assert list(client.items) == [1]
    client.delete_messages.assert_not_awaited()
    if delete:
        assert (await http.post("/setup/finish", json={})).status == 403
        with monkeypatch.context() as m:

            async def fail(*args, **kwargs):
                raise OSError()

            m.setattr(client, "send_file", fail)
            assert (
                await http.post("/setup/finish", json={"confirm": record["name"]})
            ).status == 503
            client.delete_messages.assert_not_awaited()
    assert (
        await http.post("/setup/finish", json={"confirm": record["name"]})
    ).status == 200
    assert client.items[1] is original
    assert client.items[2].file.name == "Nueva.db.tgv"
    if delete:
        client.delete_messages.assert_awaited_once_with("me", [1])
    else:
        client.delete_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_interrupted_setup_and_search(first_run, monkeypatch):
    wizard, client, http = first_run
    user = await existing(first_run)
    with monkeypatch.context() as m:

        async def offline(*args, **kwargs):
            raise OSError()

        m.setattr(client, "get_messages", offline)
        assert (await http.post("/setup/search", json={})).status == 503
        assert (await http.post("/setup/new", json={"name": "Otra"})).status == 409
    assert (await http.post("/setup/search", json={})).status == 200
    original = client.documents[1]
    client.documents[1] = b"x" * len(original)
    assert (await http.post("/setup/restore", json={"message": 1})).status == 400
    assert not meta(wizard.db, "index_id")
    client.documents[1] = original
    assert (await http.post("/setup/restore", json={"message": 1})).status == 200
    await wizard.close()
    wizard.__init__(wizard.home)
    assert (await (await http.post("/setup/state", json={})).json()) == {
        "stage": "login"
    }
    assert (
        await http.post("/setup/claim", json={"ticket": ticket(wizard)})
    ).status == 403
    assert (await http.post("/setup/login", json=user)).status == 200
    response = await http.post("/setup/resume", json={})
    assert (await response.json())["stage"] == "security"
    assert meta(wizard.db, "index_message") == "1"


@pytest.mark.asyncio
async def test_renew_qr_and_expired_code(first_run, monkeypatch):
    wizard, client, http = first_run
    await register(wizard, http)
    res = await http.post("/setup/api", json={"api_id": 1, "api_hash": "bad"})
    assert (await res.json())["error"] == "badApi"
    await http.post(
        "/setup/api", json={"api_id": 1234, "api_hash": secrets.token_hex(16)}
    )
    login = client.qr_login

    async def expire():
        raise TimeoutError

    async def replacement():
        qr = await login()
        if client.qr_count == 1:
            qr.wait = expire
        return qr

    monkeypatch.setattr(client, "qr_login", replacement)
    await http.post("/setup/qr", json={})
    async with asyncio.timeout(3):
        while client.qr_count < 2:
            await asyncio.sleep(0.01)
    await http.post("/setup/cancel", json={})
    assert not wizard.link.qr
    await http.post("/setup/phone", json={"phone": "+34900000000"})
    res = await http.post("/setup/code", json={"code": "00000"})
    assert (await res.json())["error"] == "expiredCode"
    assert wizard.link.stage == "link" and not wizard.link.pending


def test_docker_ticket(tmp_path, monkeypatch):
    initial = tmp_path / "initial.txt"
    monkeypatch.setenv("TD_INSTALLATION", "docker")
    monkeypatch.setenv("TD_SETUP_SECRET_FILE", str(initial))
    bootstrap.provision(tmp_path)
    token = initial.read_text()
    path = tmp_path / "setup-ticket.json"
    original = path.read_bytes()
    expired = json.loads(original)
    expired["expires"] = 0
    path.write_text(json.dumps(expired))
    bootstrap.provision(tmp_path)
    assert not bootstrap.consume(tmp_path, token)
    path.write_bytes(original)
    assert bootstrap.consume(tmp_path, token)
    path.write_bytes(original)
    bootstrap.provision(tmp_path)
    assert not bootstrap.consume(tmp_path, token)
    (tmp_path / "instance").mkdir()
    assert not urlsplit(bootstrap.issue(tmp_path)).fragment
