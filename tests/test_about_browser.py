import secrets
from contextlib import closing
from unittest.mock import AsyncMock

import pytest

from drive import __version__, about
from drive.catalog import open_db, set_meta
from drive.tgvault import running, setup

playwright = pytest.importorskip("playwright.async_api")


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,width", [("chrome", 1360), ("firefox", 390)])
async def test_about(tmp_path, monkeypatch, unused_tcp_port, engine, width):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", url[7:])
    latest = AsyncMock(return_value={"state": "current", "latest": __version__})
    monkeypatch.setattr(about.About, "latest", latest)
    password = secrets.token_hex(18)
    await setup(tmp_path, "prueba", password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db, db:
        set_meta(db, "language", "es-ES")
        async with running(root, db, None), playwright.async_playwright() as pw:
            browser = await (
                pw.chromium.launch(channel="chrome")
                if engine == "chrome"
                else pw.firefox.launch()
            )
            page = await browser.new_page(
                locale="es-ES",
                color_scheme="dark",
                viewport={"width": width, "height": 920},
            )
            page.set_default_timeout(10000)
            await page.add_init_script(
                'Object.defineProperty(navigator, "clipboard", {value:{writeText:async text=>window.copied=text}})'
            )
            await page.goto(url)
            await page.locator("#username").fill("prueba")
            await page.locator("#username").press("Enter")
            await page.locator("#password").fill(password)
            await page.locator("#password").press("Enter")
            await page.wait_for_url("**/home**")
            await page.goto(url + "/settings?tab=preference")

            async def visit(language):
                if width < 600:
                    response = await page.request.get(
                        url + "/locales/" + language + "/application.json"
                    )
                    more = (await response.json())["navbar"]["showMore"]
                    await page.get_by_role("tab", name=more).click()
                await page.get_by_text(
                    "Acerca de" if language == "es-ES" else "About", exact=True
                ).click()

            await visit("es-ES")
            await page.wait_for_url("**/settings?tab=about")
            panel = page.locator("tgv-about")
            await playwright.expect(panel.locator("strong")).to_contain_text(
                __version__
            )
            await playwright.expect(panel.locator("img.dark")).to_be_visible()
            assert await panel.locator("nav a").count() == 9
            assert await panel.evaluate("el=>el.scrollWidth<=el.clientWidth")
            await page.go_back()
            await page.locator("tgv-privacy").wait_for()
            await page.go_forward()
            await panel.wait_for()
            await page.reload()
            await panel.locator("strong").wait_for()
            latest.assert_not_called()
            await panel.get_by_role("button", name="Buscar actualizaciones").click()
            await panel.get_by_text("Estás utilizando la última versión.").wait_for()
            latest.assert_awaited_once()
            assert not await panel.get_by_text("Descargar actualización").is_visible()
            await panel.get_by_text("Información técnica").click()
            await panel.get_by_role(
                "button", name="Copiar información de diagnóstico"
            ).click()
            report = await page.evaluate("window.copied")
            assert (
                __version__ in report
                and "Cloudreve" in report
                and "Service worker" in report
            )
            assert (
                "prueba" not in report
                and "127.0.0.1" not in report
                and "tgvault." not in report
            )
            await panel.get_by_text("TGVault (GPL-3.0-only)").click()
            await panel.get_by_text(
                "GNU GENERAL PUBLIC LICENSE", exact=False
            ).first.wait_for()
            await page.emulate_media(color_scheme="light")
            await playwright.expect(panel.locator("img.light")).to_be_visible()
            await page.goto(url + "/settings?tab=preference")
            await page.locator(".MuiSelect-select[role=combobox]").first.click()
            async with page.expect_response("**/user/setting"):
                await page.locator('[role=option][data-value="en-US"]').click()
            await visit("en-US")
            await playwright.expect(panel.locator("strong")).to_contain_text(
                __version__
            )
            assert "Acerca de" not in await panel.inner_text()
            await browser.close()
