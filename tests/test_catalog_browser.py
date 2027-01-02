import asyncio
import secrets
from contextlib import closing, suppress

import pytest
from test_setup import FakeTelegram

from drive import __main__ as cli
from drive.catalog import create, meta, open_db, set_meta
from drive.indexes import active_root
from drive.telegram import bind, sync_index
from drive.tgvault import setup

playwright = pytest.importorskip("playwright.async_api")


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,width", [("chrome", 1366), ("firefox", 390)])
async def test_catalog_preferences(
    tmp_path, monkeypatch, unused_tcp_port, engine, width
):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", url[7:])
    password = secrets.token_urlsafe(16)
    await setup(tmp_path, "user", password, url)
    root = tmp_path / "instance"
    client = FakeTelegram()
    client.authorized = True
    monkeypatch.setenv("TD_HOME", str(tmp_path))
    monkeypatch.setattr("drive.telegram.TelegramClient", lambda *a, **kw: client)
    (root / "telegram.json").write_text("{}")
    with closing(open_db(root)) as db, db:
        bind(db, 42)
        set_meta(db, "language", "es-ES")
        create(db, "0", "Solo en la primera")
    ready = asyncio.Event()

    async def connected(gw):
        await sync_index(gw)
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cli, "worker", connected)
    server = asyncio.create_task(cli.main(["serve"]))
    try:
        await asyncio.wait_for(ready.wait(), 10)
        with closing(open_db(root)) as db:
            primary = meta(db, "index_id")
        async with playwright.async_playwright() as pw:
            browser = await (
                pw.chromium.launch(channel="chrome")
                if engine == "chrome"
                else pw.firefox.launch()
            )
            page = await browser.new_page(
                locale="es-ES",
                viewport={"width": width, "height": 920},
                color_scheme="dark" if width > 600 else "light",
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(10000)
            await page.goto(url)
            await page.fill("#username", "user")
            await page.press("#username", "Enter")
            await page.fill("#password", password)
            await page.press("#password", "Enter")
            await page.get_by_text("Documentos nuevos", exact=True).last.wait_for()
            await page.goto(url + "/settings?tab=preference")
            box = page.locator("#catalogs")
            name = box.locator("[name=dbName]")
            await playwright.expect(name).to_have_value("tgvault.db.tgv")
            await name.fill("Fotografía")
            await box.locator("[data-operation=rename]").click()
            dialog = box.locator("dialog")
            await dialog.locator("[name=password]").fill(password)
            await dialog.locator("[type=submit]").click()
            await playwright.expect(name).to_have_value("Fotografía.db.tgv")
            last = await box.locator("#index-time").inner_text()
            await playwright.expect(box.locator("#active-info")).to_contain_text(
                last.split(": ", 1)[1]
            )
            await box.locator("[data-operation=search]").click()
            await box.locator("#remote-db").select_option(index=1)
            await playwright.expect(
                box.locator("[data-operation=delete]")
            ).to_be_disabled()
            await box.evaluate("el=>el.scrollIntoView({block:'center'})")
            await page.screenshot(path=tmp_path / "bases.png")
            assert await box.evaluate("el=>el.scrollWidth<=el.clientWidth")
            await box.locator("[data-operation=create]").click()
            await dialog.locator("[name=newName]").fill("Universidad")
            await page.screenshot(path=tmp_path / "crear.png")
            await page.keyboard.press("Escape")
            await playwright.expect(dialog).not_to_be_visible()
            assert len(client.items) == 1 and active_root(tmp_path) == root
            for action in ("create", "switch"):
                if action == "switch":
                    await page.goto(url + "/settings?tab=preference")
                    await box.locator("#local-db").select_option(value=primary)
                await box.locator("[data-operation=" + action + "]").click()
                if action == "create":
                    await dialog.locator("[name=newName]").fill("Universidad")
                await dialog.locator("[name=password]").fill(password)
                ready.clear()
                async with page.expect_response("**/privacy/catalogs") as response:
                    await dialog.locator("[type=submit]").click()
                assert (await response.value).ok
                await asyncio.wait_for(ready.wait(), 10)
                await page.wait_for_url("**/home**")
                await page.get_by_text("Documentos nuevos", exact=True).last.wait_for()
                assert (active_root(tmp_path) == root) == (action == "switch")
                folder = page.get_by_text("Solo en la primera", exact=True)
                if action == "create":
                    await playwright.expect(folder).to_have_count(0)
                else:
                    await folder.last.wait_for()
            assert len(client.items) == 2
            assert not errors
            await browser.close()
    finally:
        server.cancel()
        with suppress(asyncio.CancelledError):
            await server
