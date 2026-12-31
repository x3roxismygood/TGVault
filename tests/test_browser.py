import secrets
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio

from drive.backup import decrypt_key
from drive.catalog import create, open_db, set_meta
from drive.tgvault import running, setup

playwright = pytest.importorskip("playwright.async_api")


@pytest_asyncio.fixture
async def site(tmp_path, monkeypatch, unused_tcp_port, language):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    email, password = "user@example.org", secrets.token_hex(18)
    await setup(tmp_path, email, password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with running(root, db, None) as (_, gw):
            await gw.put("data/sample", None, 1, b"test")
            with db:
                set_meta(db, "language", language)
                create(db, "0", "Prueba.txt", "data/sample", 4)
                create(db, "0", "Carpeta")
            yield url, email, password


@pytest.mark.asyncio
@pytest.mark.parametrize("width,language", [(1360, "es-ES"), (390, "en-US")])
async def test_settings_and_explorer(site, width, language, tmp_path):
    url, email, password = site
    mobile = width < 600
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page(
            viewport={"width": width, "height": 844},
            is_mobile=mobile,
            has_touch=mobile,
            locale=language,
        )
        response = await page.request.get(f"{url}/locales/{language}/application.json")
        labels = await response.json()
        settings = labels["setting"]
        files = labels["fileManager"]
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "request",
            lambda r: errors.append(r.url) if "/file/thumb" in r.url else None,
        )
        await page.add_init_script("""
            document.addEventListener("securitypolicyviolation", e =>
                console.error("CSP", e.violatedDirective));
        """)
        page.on(
            "console",
            lambda m: errors.append(m.text) if m.text.startswith("CSP") else None,
        )
        await page.goto(url)
        await page.fill("#email", email)
        await page.press("#email", "Enter")
        await page.fill("#password", password)
        assert not await page.locator(
            ".MuiFormControl-root:has(#password) a"
        ).is_visible()
        await page.press("#password", "Enter")
        item = page.get_by_text("Prueba.txt", exact=True).first
        await item.wait_for()
        await page.locator('header img[src*="/user/avatar/owner"]').click()
        await page.get_by_role("menuitem", name=labels["login"]["logout"]).wait_for()
        assert not await page.get_by_role(
            "menuitem", name=labels["navbar"]["myProfile"]
        ).is_visible()

        await page.goto(url + "/settings")
        await page.locator('input[maxlength="255"]').wait_for()
        for title in (
            settings["avatar"],
            labels["login"]["email"],
            settings["regTime"],
            settings["profilePage"],
        ):
            assert not await page.get_by_text(title, exact=True).is_visible()
        if mobile:
            await page.get_by_role("tab", name=labels["navbar"]["showMore"]).click()
        assert not await page.get_by_text(settings["security"], exact=True).is_visible()
        await page.get_by_text(settings["preference"], exact=True).click()
        await page.locator("tgv-privacy").wait_for()
        for key in ("themeColor", "versionRetention"):
            assert not await page.get_by_text(settings[key], exact=True).is_visible()
        for key in ("language", "timeZone", "darkMode"):
            assert await page.get_by_text(settings[key], exact=True).is_visible()
        for mode in ("light", "system", "dark"):
            assert await page.locator(
                f'.MuiContainer-root button[value="{mode}"]'
            ).is_visible()

        for path in ("/shares", "/downloads", "/tasks", "/connect", "/session/signup"):
            await page.evaluate("path => history.pushState({}, '', path)", path)
            await page.wait_for_url(url + "/home")
            await item.wait_for()
        await page.evaluate("history.replaceState({}, '', '/settings?tab=security')")
        await page.wait_for_url(url + "/settings")
        await page.locator('input[maxlength="255"]').wait_for()
        await page.goto(url + "/tasks")
        await page.wait_for_url(url + "/home")
        await item.wait_for()

        if not mobile:
            await page.get_by_role("button", name=files["view"], exact=True).click()
            await page.locator('#viewOption [value="grid"]').wait_for()
            assert not await page.get_by_text(
                files["thumbnails"], exact=True
            ).is_visible()
            await page.keyboard.press("Escape")
        await item.click(button="right")
        organize = page.get_by_role("menuitem", name=files["organize"])
        await organize.wait_for()
        assert not await page.get_by_text(files["moreActions"], exact=True).is_visible()
        if not mobile:
            async with page.expect_download() as download:
                await page.get_by_role(
                    "menuitem", name=files["download"], exact=True
                ).click()
            assert (await (await download.value).path()).read_bytes() == b"test"
        else:
            await page.keyboard.press("Escape")
        await page.goto(url + "/home")
        await item.wait_for()
        await (
            page.locator("[data-rect-id]")
            .filter(has_text="Carpeta")
            .first.click(button="right")
        )
        if mobile:
            await organize.click()
        else:
            await organize.hover()
        await page.get_by_text(files["folderColor"], exact=True).wait_for()
        for label in (files["pin"], files["customizeIcon"]):
            assert await page.get_by_role("menuitem", name=label).is_visible()
        scheme = "cloudreve" if mobile else "telegramdrive"
        await page.goto(f"{url}/home?path={scheme}://my/Carpeta")
        await page.get_by_text("Carpeta", exact=True).first.wait_for()
        assert parse_qs(urlsplit(page.url).query)["path"] == ["tgvault://my/Carpeta"]

        await page.goto(url + "/settings?tab=preference")
        backup = page.get_by_role(
            "checkbox", name="Sincronizar la base de datos en Mensajes guardados"
        )
        await playwright.expect(backup).to_be_enabled()
        assert await backup.is_checked()
        async with page.expect_response("**/api/ui/privacy") as saved:
            await backup.uncheck()
        assert (await saved.value).ok
        await page.reload()
        await playwright.expect(backup).to_be_enabled()
        assert not await backup.is_checked()
        await page.get_by_role("button", name="Descargar master.key").click(
            timeout=5000
        )
        await page.get_by_label("Contraseña web", exact=True).fill(password)
        phrase = secrets.token_hex(16)
        await page.get_by_label("Contraseña de recuperación", exact=True).fill(
            phrase, timeout=5000
        )
        repeat = page.get_by_label("Repetir contraseña de recuperación", exact=True)
        await repeat.fill(phrase + "x")
        await page.get_by_role("button", name="Confirmar descarga").click()
        await page.get_by_text(
            "Las contraseñas de recuperación no coinciden."
        ).wait_for()
        await repeat.fill(phrase)
        async with page.expect_download() as exported:
            await page.get_by_role("button", name="Confirmar descarga").click()
        key = await exported.value
        assert key.suggested_filename == "master.key"
        encrypted = (await key.path()).read_bytes()
        assert (
            decrypt_key(encrypted, phrase)
            == (tmp_path / "instance/master.key").read_bytes()
        )
        assert not errors
        await browser.close()
