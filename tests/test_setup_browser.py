import asyncio
import secrets
from contextlib import closing, suppress
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientSession, web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from drive import __main__ as cli
from drive import bootstrap
from drive.catalog import create, meta, open_db, set_meta
from drive.gateway import Gateway
from drive.telegram import Telegram, bind, sync_index

playwright = pytest.importorskip("playwright.async_api")

from test_browser import browser_port
from test_indexes import make_home
from test_setup import FakeTelegram


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "engine,mode",
    [
        ("chrome", "standard"),
        ("firefox", "standard"),
        ("chrome", "enhanced"),
        ("firefox", "maximum"),
    ],
)
async def test_setup_to_explorer(
    tmp_path, monkeypatch, unused_tcp_port_factory, engine, mode
):
    client = FakeTelegram()
    key = None
    if mode == "maximum":
        key = Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
    elif mode == "enhanced":
        key = secrets.token_urlsafe(24)
    if mode == "standard" and engine == "firefox":
        root = await make_home(tmp_path / "previous")
        with closing(open_db(root)) as db:
            bind(db, client.me.id)
            with db:
                set_meta(db, "index_name", "Viajes.db.tgv")
                create(db, "0", "Rutas")
            await sync_index(Gateway(root, db, Telegram(client, client.me.id, db)))
        root.rename(root.parent / "offline")
    for restore in [engine == "firefox"] if mode == "standard" else [False, True]:
        client.two_factor = restore
        client.authorized = False
        home = tmp_path / ("recovered" if restore else "new")
        monkeypatch.setenv("TD_KEY_DIR", str(home / "keys"))
        port = browser_port(unused_tcp_port_factory)
        await wizard(home, monkeypatch, port, engine, client, mode, key, restore)
        with closing(open_db(home / "instance")) as db:
            assert meta(db, "mode") == mode
            if not restore:
                identity = meta(db, "index_id"), meta(db, "recipient")
            elif mode != "standard":
                assert identity == (meta(db, "index_id"), meta(db, "recipient"))
        home.rename(home.with_suffix(".offline"))


async def wizard(home, monkeypatch, port, engine, client, mode, key, restore):
    address = f"127.0.0.1:{port}"
    url = "http://" + address
    monkeypatch.setenv("TD_LISTEN", address)
    monkeypatch.setenv("TD_SITE", url)
    monkeypatch.setenv("TD_HOME", str(home))
    monkeypatch.delenv("TD_SETUP_SECRET_FILE", raising=False)
    monkeypatch.setattr("drive.link.TelegramClient", lambda *a, **kw: client)
    monkeypatch.setattr("drive.telegram.TelegramClient", lambda *a, **kw: client)
    first = bootstrap.issue(home)
    ready = asyncio.Event()
    start = web.TCPSite.start

    async def listen(site):
        await start(site)
        ready.set()

    server = asyncio.create_task(cli.main(["serve"]))
    server.add_done_callback(lambda task: ready.set())
    try:
        with monkeypatch.context() as startup:
            startup.setattr(web.TCPSite, "start", listen)
            await asyncio.wait_for(ready.wait(), timeout=20)
            if server.done():
                server.result()
        async with (
            ClientSession() as session,
            session.get(url + "/api/v4/site/ping") as res,
        ):
            assert (await res.json())["setup"]

        async with playwright.async_playwright() as pw:
            browser = await (
                pw.chromium.launch(channel="chrome")
                if engine == "chrome"
                else pw.firefox.launch()
            )
            page = await browser.new_page(
                locale="es-ES",
                color_scheme="dark" if restore else "light",
                viewport={"width": 390, "height": 844}
                if restore
                else {"width": 1366, "height": 768},
            )
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(exc.name))
            requests = []
            page.on("request", lambda req: requests.append(urlsplit(req.url)))
            form = page.locator("#wizard")
            dialog = page.locator("dialog[open]")

            async def capture(step):
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
                if await dialog.count():
                    assert await dialog.evaluate(
                        "box => box.scrollWidth <= box.clientWidth"
                    )
                await page.screenshot(
                    path=home.parent / f"{engine}-{home.name}-{step}.png",
                    full_page=True,
                    animations="disabled",
                )

            await page.goto(first)
            await form.locator("select[name=language]").wait_for()
            assert page.url == url + "/setup"
            assert not any(req.fragment or req.query for req in requests)
            await capture("01-welcome")
            await form.locator("button.primary").click()
            await form.locator("input[name=username]").wait_for()
            await capture("02-admin")
            await form.locator("input[name=username]").fill("ana")
            password = secrets.token_urlsafe(24)
            await form.locator("input[name=password]").fill(password)
            await form.locator("input[name=repeat]").fill(password)
            await form.locator("button.primary").click()
            await form.locator("input[name=api_id]").wait_for()
            await page.reload()
            await form.locator("input[name=api_id]").wait_for()
            await capture("03-api")
            await form.locator("input[name=api_id]").fill("1234")
            await form.locator("input[name=api_hash]").fill(secrets.token_hex(16))
            await form.locator("button.primary").click()
            await form.locator("[data-do=qr]").wait_for()
            await capture("04-link")
            if restore:
                await form.locator("[data-do=phoneForm]").click()
                await capture("04-phone")
                await form.locator("[name=number]").fill("900000000")
                await form.locator("button.primary").click()
                code = form.locator("[name=code]")
                await code.fill("123")
                await form.locator("button.primary").click()
                await page.locator("main > [role=alert]:not(:empty)").wait_for()
                await code.clear()
                await capture("04-error")
                await code.fill("12345")
                await form.locator("button.primary").click()
                await form.locator("[name=password]").wait_for()
                await capture("04-factor")
                await form.locator("[name=password]").fill("test")
                await form.locator("button.primary").click()
            else:
                await form.locator("[data-do=qr]").click()
                await form.locator("img.qr").wait_for()
                await capture("04-qr")
                client.scanned.set()
            await form.locator("[data-do=search]").click()
            await dialog.wait_for()
            await capture("05-recover" if restore else "05-new")
            if restore:
                assert "Viajes.db.tgv" in await dialog.inner_text()
                await dialog.locator("[data-do=newForm]").click()
                assert not await dialog.locator("[name=delete]").is_checked()
                await capture("05-keep")
                await dialog.locator("[data-do=close]").click()
                await form.locator("[data-do=search]").click()
            else:
                await dialog.locator("[name=name]").fill("Viajes")
            await dialog.locator("button.primary").click()
            if mode != "standard":
                if not restore:
                    await form.locator(f"[name=mode][value={mode}]").check()
                    await capture("06-security")
                else:
                    await form.locator("[name=pass],[name=file]").first.wait_for()
                    await capture("05-unlock")
                if mode == "enhanced":
                    await form.locator("[name=pass]").fill(key)
                    if not restore:
                        await form.locator("[name=repeat]").fill(key)
                else:
                    await form.locator("[name=file]").set_input_files(
                        {
                            "buffer": key,
                            "name": "prueba",
                            "mimeType": "application/octet-stream",
                        }
                    )
                if restore:
                    await form.locator("button.primary").click()
            await form.locator("[name=index_sync]").wait_for()
            if mode == "standard" or restore:
                await capture("06-security")
            await form.locator("[name=verify_upload]").check()
            await form.locator("[name=verify_download]").uncheck()
            await form.locator("button.primary").click()
            await form.locator("[data-do=security]").wait_for()
            await capture("07-summary")
            await form.locator("button.primary").click()
            await page.wait_for_url("**/home**", timeout=30000)
            folder = "Rutas" if restore and mode == "standard" else "Documentos nuevos"
            await page.get_by_text(folder, exact=True).last.wait_for()
            await capture("08-home")
            assert not errors
            assert len(client.items) == 1
            assert client.items[1].file.name == "Viajes.db.tgv"
            client.delete_messages.assert_not_called()
            await browser.close()
    finally:
        server.cancel()
        with suppress(asyncio.CancelledError):
            await server
