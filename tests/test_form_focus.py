import secrets
from contextlib import closing

import pytest

from drive.catalog import open_db, set_meta
from drive.tgvault import running, setup

playwright = pytest.importorskip("playwright.async_api")


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["chrome", "firefox"])
async def test_single_input_focus(tmp_path, monkeypatch, unused_tcp_port, engine):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", url[7:])
    password = secrets.token_hex(18)
    await setup(tmp_path, "user", password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db, db:
        set_meta(db, "language", "es-ES")
        async with running(root, db, None), playwright.async_playwright() as pw:
            browser = await (
                pw.chromium.launch(channel="chrome")
                if engine == "chrome"
                else pw.firefox.launch()
            )
            page = await browser.new_page(locale="es-ES", color_scheme="dark")
            page.set_default_timeout(10000)
            await page.goto(url)
            user = page.locator("#username")
            await user.fill("user")
            await user.press("Enter")
            field = page.locator("#password")
            await field.focus()
            await playwright.expect(field).to_have_css("outline-style", "none")
            await playwright.expect(
                page.locator(".MuiOutlinedInput-root:has(#password) fieldset")
            ).to_have_css("border-top-width", "2px")
            assert await field.get_attribute("autocomplete") == "current-password"
            # Un contenedor adicional y una clase generada distinta no deben
            # reintroducir el contorno interior del campo.
            await field.evaluate("""input => {
                const form = input.closest('.MuiFormControl-root');
                const wrapper = document.createElement('div');
                wrapper.className = 'css-other';
                form.before(wrapper);
                wrapper.append(form);
            }""")
            await field.focus()
            await playwright.expect(field).to_have_css("outline-style", "none")
            await field.fill(password)
            await field.press("Enter")
            await page.wait_for_url("**/home**")
            await browser.close()
