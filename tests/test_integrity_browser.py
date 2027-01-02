import asyncio
import hashlib
import secrets
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types

from drive.catalog import create, open_db, set_meta
from drive.telegram import Telegram
from drive.tgvault import running, setup

playwright = pytest.importorskip("playwright.async_api")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "engine,width,scheme", [("chrome", 1366, "dark"), ("firefox", 390, "light")]
)
async def test_integrity_controls(
    tmp_path, monkeypatch, unused_tcp_port, engine, width, scheme
):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", url[7:])
    password = secrets.token_hex(18)
    await setup(tmp_path, "user", password, url)
    root = tmp_path / "instance"
    wait = asyncio.Event()
    frame = b"content"
    digest = hashlib.sha256(frame).digest()

    async def hashes(request):
        await wait.wait()
        return [types.FileHash(0, len(frame), digest)]

    doc = types.Document(
        33, 99, b"ref", None, "application/octet-stream", len(frame), 1, []
    )
    with closing(open_db(root)) as db:
        with db:
            set_meta(db, "language", "es-ES")
            db.execute(
                "INSERT INTO td_objects VALUES('test',?,?,0)",
                (len(frame), digest.hex()),
            )
            db.execute("INSERT INTO td_formats VALUES('test','standard',NULL)")
            db.execute(
                "INSERT INTO td_parts(key,num,size,message,document,digest) VALUES('test',1,?,47,33,?)",
                (len(frame), digest.hex()),
            )
            create(db, "0", "Prueba.txt", "test", len(frame))
        remote = Telegram(hashes, 7, db)
        remote.resolve = AsyncMock(return_value=SimpleNamespace(document=doc))
        async with running(root, db, remote), playwright.async_playwright() as pw:
            browser = await (
                pw.chromium.launch(channel="chrome")
                if engine == "chrome"
                else pw.firefox.launch()
            )
            page = await browser.new_page(
                color_scheme=scheme,
                locale="es-ES",
                viewport={"width": width, "height": 844},
                has_touch=width < 600,
            )
            page.set_default_timeout(12000)
            await page.goto(url)
            await page.fill("#username", "user")
            await page.press("#username", "Enter")
            await page.fill("#password", password)
            await page.press("#password", "Enter")
            row = page.locator("main").get_by_text("Prueba.txt", exact=True).first
            await row.click(button="right")
            await page.get_by_role("menuitem", name="Verificar integridad").click()
            dialog = page.locator("#tgv-verify")
            await dialog.get_by_text("Verificando integridad…").wait_for()
            await page.screenshot(path=tmp_path / "integrity-progress.png")
            wait.set()
            await dialog.get_by_text("Integridad verificada").wait_for()
            assert await dialog.evaluate("node => node.scrollWidth <= node.clientWidth")
            await page.screenshot(path=tmp_path / "integrity-result.png")
            await dialog.get_by_text("Cerrar", exact=True).click()
            await page.goto(url + "/settings?tab=preference")
            section = page.locator("#integrity")
            await section.locator("summary").click()
            upload = section.locator("[name=verify_upload]")
            download = section.locator("[name=verify_download]")
            await playwright.expect(upload).to_be_checked()
            await playwright.expect(download).to_be_checked()
            async with page.expect_response("**/file/integrity") as call:
                await upload.uncheck()
            assert (await call.value).ok
            await page.reload()
            await section.locator("summary").click()
            await playwright.expect(upload).to_be_enabled()
            await playwright.expect(upload).not_to_be_checked()
            await playwright.expect(download).to_be_checked()
            assert await section.evaluate(
                "node => node.scrollWidth <= node.clientWidth"
            )
            await section.screenshot(path=tmp_path / "integrity-preferences.png")
            await browser.close()
