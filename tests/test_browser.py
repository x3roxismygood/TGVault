import asyncio
import base64
import secrets
import time
import zipfile
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.twofactor.totp import TOTP

from drive import tgvault
from drive.catalog import DB_NAME, LEGACY_SCHEME, create, meta, open_db, set_meta
from drive.files import change
from drive.gateway import Gateway
from drive.telegram import bind, sync_index, upload_one
from drive.tgvault import running, setup

playwright = pytest.importorskip("playwright.async_api")


def ssh_key(path):
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
    )


def browser_port(unused_tcp_port_factory):
    # Windows puede asignar puertos libres que Chrome bloquea antes de conectar.
    blocked = {
        1719,
        1720,
        1723,
        2049,
        3659,
        4045,
        4190,
        5060,
        5061,
        6000,
        6566,
        *range(6665, 6670),
        6697,
        10080,
    }
    while True:
        port = unused_tcp_port_factory()
        if port >= 1024 and port not in blocked:
            return port


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["chrome", "firefox"])
@pytest.mark.parametrize("legacy", [True, False])
async def test_reload_after_update(
    tmp_path, monkeypatch, unused_tcp_port_factory, engine, legacy
):
    port = browser_port(unused_tcp_port_factory)
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{port}")
    await setup(tmp_path, "user", secrets.token_hex(18), url)
    root = tmp_path / "instance"
    async with playwright.async_playwright() as pw:
        browser = await (
            pw.chromium.launch(channel="chrome")
            if engine == "chrome"
            else pw.firefox.launch()
        )
        page = await browser.new_page(locale="es-ES")
        page.set_default_timeout(15000)
        paths = []
        page.on("request", lambda req: paths.append(urlsplit(req.url).path))
        with closing(open_db(root)) as db:
            with monkeypatch.context() as previous:
                if legacy:
                    with zipfile.ZipFile(tgvault.WEB) as archive:
                        previous.setattr(
                            tgvault,
                            "WORKER",
                            b'self.addEventListener("install", e => e.waitUntil(self.skipWaiting()));'
                            b'self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));'
                            + archive.read("sw.js"),
                        )
                async with running(root, db, None):
                    await page.goto(url)
                    await page.locator("#username").wait_for()
                    await page.wait_for_function(
                        "() => !!navigator.serviceWorker.controller"
                    )
                    await page.evaluate("""async () => {
                        localStorage.setItem("test", "1");
                        await caches.open("other");
                        await caches.open("workbox-precache-v2-" + location.origin + "/other/");
                    }""")
                    await page.reload()
                    await page.locator("#username").wait_for()
                    if legacy:
                        assert await page.evaluate(
                            "async () => !!(await caches.match('/index.html', {ignoreSearch:true}))"
                        )
            monkeypatch.setattr(
                tgvault,
                "SIDEBAR",
                tgvault.SIDEBAR + '<meta name="test-version" content="2">',
            )
            monkeypatch.setattr(
                tgvault,
                "CLIENT",
                tgvault.CLIENT + b"\ndocument.body.dataset.build = '2';",
            )
            async with running(root, db, None):
                await page.reload(wait_until="commit")
                await page.locator('meta[name="test-version"]').wait_for(
                    state="attached"
                )
                await page.locator('body[data-build="2"]').wait_for(state="attached")
                await page.locator("#username").wait_for()
                assert "/api/ui/refresh" not in paths
                await page.wait_for_function(
                    "() => !!navigator.serviceWorker.controller"
                )
                assert await page.evaluate("()=>localStorage.getItem('test')") == "1"
                assert set(await page.evaluate("() => caches.keys()")) == {
                    "other",
                    f"workbox-precache-v2-{url}/other/",
                }
        await browser.close()


@pytest_asyncio.fixture
async def site(tmp_path, monkeypatch, unused_tcp_port_factory, language):
    port = browser_port(unused_tcp_port_factory)
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{port}")
    username, password = "user", secrets.token_hex(18)
    await setup(tmp_path, username, password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with running(root, db, None) as (_, gw):
            await gw.put("data/sample", None, 1, b"test")
            with db:
                set_meta(db, "language", language)
                create(db, "0", "Prueba.txt", "data/sample", 4)
                create(db, "0", "Carpeta")
            yield url, username, password


@pytest.mark.asyncio
async def test_transfer_controls(tmp_path, unused_tcp_port_factory, monkeypatch):
    port = browser_port(unused_tcp_port_factory)
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{port}")
    monkeypatch.setattr("drive.files.BLOCK", 1024)
    password = secrets.token_hex(18)
    await setup(tmp_path, "user", password, url)
    root = tmp_path / "instance"
    source = tmp_path / "vídeo de prueba.bin"
    content = secrets.token_bytes(2049)
    source.write_bytes(content)
    remote = AsyncMock(sending=None)
    remote.send.side_effect = [(1, 21), (2, 22), (3, 23)]
    accept, release = asyncio.Event(), asyncio.Event()

    async def download(part):
        await release.wait()
        return remote.send.call_args_list[part["message"] - 1].args[0]

    remote.download.side_effect = download
    with closing(open_db(root)) as db:
        async with (
            running(root, db, remote) as (_, gw),
            playwright.async_playwright() as pw,
        ):
            put = gw.put

            async def hold(*args):
                await accept.wait()
                return await put(*args)

            monkeypatch.setattr(gw, "put", hold)
            browser = await pw.chromium.launch(channel="chrome")
            page = await browser.new_page(locale="es-ES")
            page.set_default_timeout(12000)
            await page.goto(url)
            await page.fill("#username", "user")
            await page.press("#username", "Enter")
            await page.fill("#password", password)
            await page.press("#password", "Enter")
            await page.get_by_text("Mis archivos", exact=True).first.wait_for()
            await page.evaluate("()=>navigator.serviceWorker.ready.then(()=>true)")
            await page.get_by_role("button", name="Nuevo", exact=True).click()
            async with page.expect_file_chooser() as picker:
                await page.get_by_text("Subir archivos", exact=True).click()
            await (await picker.value).set_files(source)
            row = page.locator('.tgv-transfer[data-direction="upload"]')
            await row.get_by_role("button", name="Pausar").click()
            accept.set()
            await playwright.expect(row).to_have_attribute("data-state", "paused")
            await row.get_by_role("button", name="Reanudar").click()
            await row.get_by_text("Subido", exact=True).wait_for()
            assert await row.get_attribute("data-confirmed") == "0"
            assert await row.get_attribute("data-percent") != "100"
            while await upload_one(gw):
                pass
            await playwright.expect(row).to_have_attribute("data-state", "completed")
            assert await row.get_attribute("data-confirmed") == str(len(content))
            await page.keyboard.press("Escape")
            await (
                page.locator("[data-rect-id]")
                .filter(has_text=source.name)
                .first.click(button="right")
            )
            await page.get_by_text("Descargar", exact=True).first.click()
            await page.get_by_role("button", name="Transferencias").first.click()
            downloads = page.locator('.tgv-transfer[data-direction="download"]')
            row = downloads.first
            await playwright.expect(row).to_have_attribute("data-state", "downloading")
            await row.get_by_role("button", name="Cancelar").click()
            await playwright.expect(row).to_have_attribute("data-state", "cancelled")
            assert await row.get_attribute("data-percent") != "100"
            release.set()
            async with page.expect_download() as downloaded:
                await row.get_by_role("button", name="Reintentar").click()
            assert (await (await downloaded.value).path()).read_bytes() == content
            await playwright.expect(downloads).to_have_count(2)
            await playwright.expect(downloads.last).to_have_attribute(
                "data-state", "cancelled"
            )
            await playwright.expect(row).to_have_attribute("data-state", "delivered")
            assert await row.get_attribute("data-browser") == str(len(content))
            assert not await page.locator("iframe[src*='?transfer=']").count()
            await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["es-ES"])
async def test_resume_upload(site, tmp_path, monkeypatch):
    monkeypatch.setattr("drive.files.BLOCK", 1024)
    url, username, password = site
    source = tmp_path / "reanudada.bin"
    source.write_bytes(secrets.token_bytes(10 * 1024 + 1))
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page(locale="es-ES")
        page.set_default_timeout(12000)
        sent = []

        def record(req):
            if req.method == "POST" and "/file/upload/" in req.url:
                sent.append(int(req.url.split("/")[-1]))

        page.on("request", record)
        await page.goto(url)
        await page.fill("#username", username)
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        await page.press("#password", "Enter")

        async def submit():
            await page.get_by_text("Prueba.txt", exact=True).first.wait_for()
            await page.get_by_role("button", name="Nuevo", exact=True).click()
            async with page.expect_file_chooser() as picker:
                await page.get_by_text("Subir archivos", exact=True).click()
            await (await picker.value).set_files(source)

        async with page.expect_response("**/file/upload/*/6") as last:
            await submit()
        assert (await (await last.value).json())["data"]["full"]
        await page.reload()
        root = tmp_path / "instance"
        with closing(open_db(root)) as db:
            remote = AsyncMock()
            remote.send.side_effect = [(i, i + 100) for i in range(1, 9)]
            gw = Gateway(root, db, remote)
            while await upload_one(gw):
                pass
            await submit()
            await page.get_by_text("Subido", exact=True).first.wait_for()
            assert sent == list(range(11))
            assert (
                db.execute(
                    "SELECT size FROM entries WHERE name='reanudada.bin'"
                ).fetchone()[0]
                == source.stat().st_size
            )
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["enhanced", "maximum"])
async def test_resume_private_after_restart(
    tmp_path, unused_tcp_port_factory, monkeypatch, mode
):
    port = browser_port(unused_tcp_port_factory)
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{port}")
    password, phrase = secrets.token_hex(18), secrets.token_hex(18)
    await setup(tmp_path, "user", password, url)
    root = tmp_path / "instance"
    source = tmp_path / "privado.bin"
    marker = secrets.token_bytes(64)
    source.write_bytes(marker + bytes(32 * 1024**2) + marker)
    saved = tmp_path / "id_ed25519"
    if mode == "maximum":
        ssh_key(saved)
    sent = []

    def record(req):
        if req.method == "POST" and "/file/upload/" in req.url:
            sent.append(int(req.url.split("/")[-1]))

    remote = AsyncMock()
    remote.send.return_value = (21, 43)
    async with playwright.async_playwright() as pw:
        for restart in (False, True):
            with closing(open_db(root)) as db:
                async with running(root, db, remote) as (_, gw):
                    if restart:
                        assert await upload_one(gw)
                        remote.download.return_value = remote.send.call_args.args[0]
                        assert marker not in remote.download.return_value
                    else:
                        monkeypatch.setattr(
                            gw,
                            "queue_full",
                            lambda db=db: bool(
                                db.execute(
                                    "SELECT 1 FROM td_parts WHERE local IS NOT NULL"
                                ).fetchone()
                            ),
                        )
                    browser = await pw.chromium.launch_persistent_context(
                        tmp_path / "profile", channel="chrome", locale="es-ES"
                    )
                    try:
                        page = browser.pages[0]
                        page.set_default_timeout(20000)
                        page.on("request", record)
                        if restart:
                            # Simula el paso de media hora en el cliente y en la renovación.
                            now = time.time() + 1801
                            monkeypatch.setattr(
                                tgvault,
                                "time",
                                SimpleNamespace(
                                    time=lambda now=now: now, monotonic=time.monotonic
                                ),
                            )
                            await page.clock.set_fixed_time(now)
                            async with page.expect_response(
                                "**/session/token/refresh"
                            ) as refreshed:
                                await page.goto(url)
                            assert (await (await refreshed.value).json())["code"] == 0
                        else:
                            await page.goto(url)
                            await page.fill("#username", "user")
                            await page.press("#username", "Enter")
                            await page.fill("#password", password)
                            await page.press("#password", "Enter")
                        await page.get_by_text(
                            "Mis archivos", exact=True
                        ).first.wait_for()
                        await page.evaluate(
                            "()=>navigator.serviceWorker.ready.then(()=>true)"
                        )
                        await page.goto(url + "/settings?tab=preference")
                        form = page.locator("#security-mode")
                        await page.locator(f'[data-mode="{mode}"]').click()
                        if mode == "maximum":
                            await form.locator("[name=key]").set_input_files(saved)
                        else:
                            await form.locator("[name=pass]").fill(phrase)
                            if not restart:
                                await form.locator("[name=repeat]").fill(phrase)
                        if restart:
                            await form.locator("#open").click()
                        else:
                            await form.locator("[name=password]").fill(password)
                            await form.locator("#activate").click()
                        await playwright.expect(
                            page.locator(".option.on")
                        ).to_contain_text("Desbloqueado", timeout=12000)
                        await page.get_by_text("Mis archivos", exact=True).first.click()
                        await page.get_by_role(
                            "button", name="Nuevo", exact=True
                        ).click()
                        async with page.expect_file_chooser() as picker:
                            await page.get_by_text("Subir archivos", exact=True).click()
                        async with page.expect_response(
                            "**/file/upload/*/" + str(int(restart))
                        ) as ack:
                            await (await picker.value).set_files(source)
                        response = await ack.value
                        assert response.ok
                        uid = urlsplit(response.url).path.split("/")[-2]
                        assert gw.upload_status(uid)["complete" if restart else "full"]
                        if restart:
                            await page.get_by_text(
                                "Subido", exact=True
                            ).first.wait_for()
                            await page.keyboard.press("Escape")
                            await (
                                page.locator("[data-rect-id]")
                                .filter(has_text=source.name)
                                .first.click(button="right")
                            )
                            async with page.expect_download() as downloaded:
                                await page.get_by_text(
                                    "Descargar", exact=True
                                ).first.click()
                            assert (
                                await (await downloaded.value).path()
                            ).read_bytes() == source.read_bytes()
                        else:
                            assert not db.execute("SELECT 1 FROM td_objects").fetchone()
                            with db:
                                db.execute("UPDATE td_uploads SET touched=0")
                                db.execute("UPDATE td_sessions SET deadline=0")
                            gw.clean()
                    finally:
                        await browser.close()
    assert sent == [0, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("width,language", [(1360, "es-ES"), (390, "en-US")])
async def test_settings_and_explorer(site, width, language, tmp_path):
    url, username, password = site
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
        await page.locator("#username").wait_for(timeout=4000)
        logo = await page.locator('img[src^="/brand/"]').bounding_box()
        assert logo["width"] >= 180
        assert abs(logo["x"] + logo["width"] / 2 - width / 2) <= 1
        assert await page.locator("#username").get_attribute("type") == "text"
        await page.fill("#username", username)
        assert not await page.get_by_text("Powered by", exact=True).count()
        assert not await page.locator("small").count()
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        assert not await page.locator(
            ".MuiFormControl-root:has(#password) a"
        ).is_visible()
        await page.press("#password", "Enter")
        item = page.locator("main").get_by_text("Prueba.txt", exact=True).first
        await item.wait_for()
        if mobile:
            bar = await page.locator("header").bounding_box()
            assert bar["y"] + bar["height"] == 844
            await (
                page.locator("header")
                .get_by_role("button", name=labels["tgvault"]["menu"], exact=True)
                .tap()
            )
            menu = page.locator('.MuiPopover-paper:has(img[src^="/brand/"])')
            await menu.wait_for()
            await playwright.expect(menu).to_have_css("opacity", "1")
            bounds = await menu.bounding_box()
            assert bounds["y"] + bounds["height"] <= bar["y"]
            await page.keyboard.press("Escape")
            upload = page.locator(".tgv-upload")
            await upload.wait_for()
            box = await upload.bounding_box()
            assert box["height"] >= 44 and box["y"] + box["height"] < bar["y"]
            async with page.expect_file_chooser() as picker:
                await upload.tap()
            source = tmp_path / "Movil.txt"
            source.write_bytes(b"test")
            await (await picker.value).set_files(source)
            await page.get_by_text(
                labels["uploader"]["uploaded"], exact=True
            ).first.wait_for()
            await page.keyboard.press("Escape")
            await (
                page.locator("main")
                .get_by_text("Movil.txt", exact=True)
                .first.wait_for()
            )
        else:
            assert not await page.locator(".tgv-upload").is_visible()
        await page.locator('header img[src*="/user/avatar/owner"]').click()
        await page.get_by_role("menuitem", name=labels["login"]["logout"]).wait_for()
        assert not await page.get_by_role(
            "menuitem", name=labels["navbar"]["myProfile"]
        ).is_visible()

        await page.goto(url + "/settings")
        await page.locator('input[maxlength="255"]').wait_for()
        for title in (
            settings["uid"],
            settings["group"],
            labels["login"]["email"],
            settings["regTime"],
            settings["profilePage"],
        ):
            assert not await page.get_by_text(title, exact=True).is_visible()
        await page.get_by_text(settings["avatar"], exact=True).wait_for()
        avatar = page.locator(
            '.MuiContainer-root .MuiAvatar-root:has(img[src*="avatar/owner"])'
        )
        assert (
            await avatar.evaluate("el => getComputedStyle(el).backgroundColor")
            == "rgba(0, 0, 0, 0)"
        )
        nick = page.locator('input[maxlength="255"]')
        hint = page.get_by_text(settings["nickNameDes"], exact=True)
        assert (await hint.bounding_box())["x"] == (await nick.bounding_box())["x"]
        for field in (nick, hint):
            assert await field.evaluate("el => getComputedStyle(el).textAlign") in (
                "left",
                "start",
            )
        await page.locator('input[accept="image/*"]').set_input_files(
            "Design/icono-app-192.png"
        )
        await page.locator('[role="dialog"] img[alt="Avatar"]').wait_for()
        await page.wait_for_function(
            """document.querySelector('[role="dialog"] canvas')?.width > 0"""
        )
        async with page.expect_response("**/user/setting/avatar") as uploaded:
            await page.locator(
                '[role="dialog"] button.MuiButton-contained'
            ).last.click()
        assert (await (await uploaded.value).json())["code"] == 0
        await page.locator('[role="dialog"]').wait_for(state="hidden")
        if mobile:
            await page.get_by_role("tab", name=labels["navbar"]["showMore"]).click()
        assert not await page.get_by_text(settings["security"], exact=True).is_visible()
        await page.get_by_text(settings["preference"], exact=True).click()
        await page.locator("tgv-privacy").wait_for()
        await playwright.expect(page.locator("tgv-privacy .option.on")).to_have_css(
            "border-top-color", "rgb(25, 157, 227)"
        )
        for key in ("themeColor", "versionRetention"):
            assert not await page.get_by_text(settings[key], exact=True).is_visible()
        for key in ("language", "timeZone", "darkMode"):
            assert await page.get_by_text(settings[key], exact=True).is_visible()
        for mode in ("light", "system", "dark"):
            assert await page.locator(
                f'.MuiContainer-root button[value="{mode}"]'
            ).is_visible()

        if mobile:
            # La pestaña de preferencias se abre desde el menú de desbordamiento.
            await page.wait_for_function(
                "() => !document.getAnimations().some(a => a instanceof CSSTransition)"
            )
        for path in ("/shares", "/downloads", "/tasks", "/connect", "/session/signup"):
            await page.evaluate("path => history.pushState({}, '', path)", path)
            await page.wait_for_url(url + "/home")
            await item.wait_for()
            await page.evaluate(
                "history.replaceState({}, '', '/settings?tab=security')"
            )
            await page.wait_for_url(url + "/settings")
            await nick.wait_for()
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
            page.locator("main")
            .get_by_text("Carpeta", exact=True)
            .first.click(button="right")
        )
        if mobile:
            await organize.click()
        else:
            await organize.hover()
        await page.get_by_text(files["folderColor"], exact=True).wait_for()
        for label in (files["pin"], files["customizeIcon"]):
            assert await page.get_by_role("menuitem", name=label).is_visible()
        scheme = LEGACY_SCHEME if mobile else "telegramdrive"
        await page.goto(f"{url}/home?path={scheme}://my/Carpeta")
        await page.get_by_text("Carpeta", exact=True).first.wait_for()
        assert parse_qs(urlsplit(page.url).query)["path"] == ["tgvault://my/Carpeta"]
        async with page.expect_file_chooser() as picker:
            await page.locator(".tgv-empty-upload").click()
        await (await picker.value).set_files([])

        await page.goto(url + "/settings?tab=preference")
        await page.locator('[data-label="networkTitle"]').click()
        await playwright.expect(page.locator("#network-locked")).to_have_text(
            labels["tgvault"]["networkEnv"]
        )
        assert not await page.locator("#network").is_visible()
        backup = page.get_by_role("checkbox", name=labels["tgvault"]["sync"])
        await playwright.expect(backup).to_be_enabled()
        assert await backup.is_checked()
        async with page.expect_response("**/api/ui/privacy") as saved:
            await backup.uncheck()
        assert (await saved.value).ok
        await page.reload()
        await playwright.expect(backup).to_be_enabled()
        assert not await backup.is_checked()
        assert not await page.locator("#server-key").count()
        assert not await page.get_by_text("Modo actual", exact=False).count()
        assert not await page.locator("#old").is_visible()
        for mode, method in (("enhanced", "password"), ("maximum", "ssh")):
            await page.locator(f'[data-mode="{mode}"]').click()
            back = page.locator("#back")
            await playwright.expect(back).to_have_css("padding", "8px 12px")
            await playwright.expect(back).to_have_css("border-top-width", "1px")
            assert (await back.bounding_box())["height"] >= 44
            await playwright.expect(page.locator("#security-mode")).to_contain_text(
                labels["tgvault"]["httpsRequired"]
            )
            await page.locator("#old").click()
            assert (
                await page.locator("#security-mode [name=method]").input_value()
                == method
            )
            await back.click()

        other = "en-US" if language == "es-ES" else "es-ES"
        messages = await page.request.get(f"{url}/locales/{other}/application.json")
        translated = (await messages.json())["tgvault"]
        await page.locator(".MuiSelect-select[role=combobox]").first.click()
        async with page.expect_response("**/user/setting") as changed:
            await page.locator(f'[role=option][data-value="{other}"]').click()
        assert (await (await changed.value).json())["code"] == 0
        heading = page.locator("tgv-privacy h2:visible")
        await playwright.expect(heading).to_have_text(translated["title"])
        await playwright.expect(
            page.locator("#change-password [name=next]")
        ).to_have_attribute("placeholder", translated["newPassword"])
        await page.reload()
        await playwright.expect(heading).to_have_text(translated["title"])
        assert not errors
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language,width", [("es-ES", 1280), ("en-US", 390)])
async def test_file_details(site, tmp_path, language, width):
    url, username, password = site
    root = tmp_path / "instance"
    with closing(open_db(root)) as db, db:
        gw = Gateway(root, db, None)
        await gw.put("data/private", None, 1, b"test")
        db.execute("UPDATE td_formats SET mode='enhanced' WHERE key='data/private'")
        db.execute(
            "INSERT INTO td_private VALUES('data/private',?,4)",
            ("v2.4." + "a" * 64 + "." + "b" * 32,),
        )
        tagged = create(db, "0", "Notas.txt", "data/private", 4)
        db.execute(
            "INSERT INTO td_metadata VALUES(?,?)",
            (tagged["id"], '{"tag:Personal":"#123456"}'),
        )
        folder = create(db, "0", "Origen")
        create(db, folder["id"], "Borrado.txt", "data/sample", 4)
        change(gw, "DELETE file", {"uris": ["tgvault://my/Origen/Borrado.txt"]})

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page(
            locale=language,
            viewport={"width": width, "height": 844},
            has_touch=width < 600,
            is_mobile=width < 600,
        )
        labels = await (
            await page.request.get(f"{url}/locales/{language}/application.json")
        ).json()
        files, text = labels["fileManager"], labels["tgvault"]
        await page.goto(url)
        await page.fill("#username", username)
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        await page.press("#password", "Enter")
        panel = page.locator('[role="tabpanel"]:visible')
        for name in ("Prueba.txt", "Notas.txt", "Carpeta", "Borrado.txt"):
            if name != "Prueba.txt":
                await page.goto(
                    url
                    + (
                        "/home?path=tgvault://trash/"
                        if name == "Borrado.txt"
                        else "/home"
                    )
                )
            row = page.locator("main").get_by_text(name, exact=True).first
            if name == "Notas.txt":
                badge = page.locator("main [data-tgv-key]")
                await playwright.expect(badge).to_have_text(
                    text["enhanced"] + ": aaaaaaaa"
                )
                await playwright.expect(
                    badge.locator(".MuiChip-label")
                ).to_have_attribute("data-tgv-state", text["locked"])
            await row.click(button="right")
            async with page.expect_response("**/file/info?*") as info:
                await page.get_by_role(
                    "menuitem", name=files["viewDetails"], exact=True
                ).click()
            assert (await info.value).ok
            await panel.get_by_text(text["modified"], exact=True).wait_for()
            lines = [line for line in (await panel.inner_text()).splitlines() if line]
            expected = [files["type"], files["folder"]]
            if name == "Borrado.txt":
                expected.append(files["originalLocation"])
                assert "Origen" in lines
            expected.append(files["size"])
            if name != "Carpeta":
                expected.append(text["protection"])
                assert (
                    text["enhanced"] + ": aaaaaaaa"
                    if name == "Notas.txt"
                    else text["standard"]
                ) in lines
            expected += [text["created"], text["modified"]]
            if name == "Notas.txt":
                assert lines[-2:] == [files["tags"], "Personal"]
                lines = lines[:-2]
            assert lines[1::2] == expected
            assert await panel.evaluate("el => el.scrollWidth <= el.clientWidth")
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "language,scheme,width", [("es-ES", "dark", 1280), ("en-US", "light", 390)]
)
async def test_delete_dialog(site, language, scheme, width):
    url, username, password = site
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page(
            locale=language,
            color_scheme=scheme,
            viewport={"width": width, "height": 844},
            has_touch=width < 600,
            is_mobile=width < 600,
        )
        page.set_default_timeout(10000)
        await page.goto(url)
        await page.fill("#username", username)
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        await page.press("#password", "Enter")
        await (
            page.locator("main")
            .get_by_text("Prueba.txt", exact=True)
            .first.click(button="right")
        )
        labels = await (
            await page.request.get(f"{url}/locales/{language}/application.json")
        ).json()
        await page.get_by_role(
            "menuitem", name=labels["fileManager"]["delete"], exact=True
        ).click()
        dialog = page.get_by_role("dialog")
        alert = dialog.locator(".MuiAlert-message")
        await alert.wait_for()
        assert "0 " not in await alert.inner_text()
        await dialog.locator(".MuiAccordionSummary-root").click()
        boxes = dialog.get_by_role("checkbox")
        for i, option in enumerate(("skipSoftDelete", "unlinkOnly")):
            help_button = dialog.get_by_role(
                "button", name=labels["modals"][option], exact=True
            )
            size = await help_button.bounding_box()
            assert min(size["height"], size["width"]) >= 44
            if width < 600:
                await help_button.tap()
            else:
                await help_button.hover()
            # Al cambiar de opción la ayuda anterior aún puede estar desapareciendo.
            await playwright.expect(page.get_by_role("tooltip")).to_have_text(
                [labels["modals"][option + "Des"]]
            )
            await playwright.expect(page.locator(".tgv-delete-tip")).to_have_css(
                "opacity", "1"
            )
            assert not await boxes.nth(i).is_checked()
            if i == 0:
                await boxes.first.check()
        assert await dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["es-ES"])
@pytest.mark.parametrize(
    "engine,mode",
    [("chrome", "enhanced"), ("firefox", "enhanced"), ("chrome", "maximum")],
)
async def test_protected_download(
    site, engine, mode, tmp_path, unused_tcp_port_factory, monkeypatch
):
    url, username, password = site
    async with playwright.async_playwright() as pw:
        browser = await (
            pw.chromium.launch(channel="chrome")
            if engine == "chrome"
            else pw.firefox.launch()
        )
        context = await browser.new_context(locale="es-ES")
        page = await context.new_page()
        page.set_default_timeout(15000)
        await page.goto(url)
        await page.fill("#username", username)
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        await page.press("#password", "Enter")
        await page.get_by_text("Prueba.txt", exact=True).first.wait_for()
        await page.evaluate("()=>navigator.serviceWorker.ready.then(()=>true)")
        await page.goto(url + "/settings?tab=preference")
        form = page.locator("#security-mode")
        await page.locator(".option.on").filter(has_text="Estándar").wait_for()
        await page.locator(f'[data-mode="{mode}"]').click()
        phrase = secrets.token_hex(18)
        saved = tmp_path / "id_ed25519"
        if mode == "maximum":
            ssh_key(saved)
            await form.locator("[name=key]").set_input_files(saved)
        else:
            assert not await form.locator("[name=key]").is_visible()
            await form.locator("[name=pass]").fill(phrase)
            await form.locator("[name=repeat]").fill(phrase)
        await form.locator("[name=password]").fill(password)
        await form.locator("#activate").click()
        await playwright.expect(page.locator(".option.on")).to_contain_text(
            "Desbloqueado", timeout=12000
        )
        assert b"Prueba.txt" not in (tmp_path / "instance" / DB_NAME).read_bytes()
        await page.reload()
        await page.locator("#tgv-warning").wait_for()
        await page.locator(".option.on").filter(has_text="Bloqueado").wait_for()
        await page.locator(f'[data-mode="{mode}"]').click()
        if mode == "maximum":
            await form.locator("[name=key]").set_input_files(saved)
        else:
            await form.locator("[name=pass]").fill(phrase + "x")
            await form.locator("#open").click()
            await playwright.expect(form.locator("output")).not_to_be_empty(
                timeout=10000
            )
            await form.locator("[name=pass]").fill(phrase)
        await form.locator("#open").click()
        await playwright.expect(page.locator(".option.on")).to_contain_text(
            "Desbloqueado", timeout=12000
        )
        await page.get_by_text("Mis archivos", exact=True).first.click()
        await page.get_by_text("Prueba.txt", exact=True).first.wait_for()
        await page.get_by_role("button", name="Nuevo", exact=True).click()
        source = tmp_path / "Prueba.bin"
        source.write_bytes(b"abc" + bytes(32 * 1024**2) + b"fin")
        changes = []
        if mode == "enhanced":
            updater = await context.new_page()
            await updater.goto(url + "/home")
            await updater.get_by_text("Prueba.txt", exact=True).first.wait_for()
            await page.bring_to_front()
            upload = tgvault.upload
            read = Gateway.read

            async def update_worker(stage):
                monkeypatch.setattr(
                    tgvault, "WORKER", tgvault.WORKER + b"\n// " + stage.encode()
                )
                # La instalación espera a que se libere el bloqueo de la transferencia.
                async with asyncio.timeout(15):
                    await updater.evaluate("""async () => {
                        const reg = await navigator.serviceWorker.ready;
                        await new Promise((resolve, reject) => {
                            reg.addEventListener("updatefound", () => resolve(), { once: true });
                            reg.update().catch(reject);
                        });
                    }""")
                changes.append(stage)

            async def during_upload(gw, uid, index, body, sealed):
                if not changes and sealed and index == 0:
                    await update_worker("upload")
                return await upload(gw, uid, index, body, sealed)

            async def during_download(gw, req, key, headers, *, progress=None):
                if (
                    changes == ["upload"]
                    and req.method == "GET"
                    and "X-TGV-Context" in headers
                ):
                    await update_worker("download")
                return await read(gw, req, key, headers, progress=progress)

            monkeypatch.setattr(tgvault, "upload", during_upload)
            monkeypatch.setattr(Gateway, "read", during_download)
            await page.evaluate(
                "window.updates = 0; navigator.serviceWorker.addEventListener('controllerchange', () => window.updates++)"
            )
        async with page.expect_file_chooser() as picker:
            await page.get_by_text("Subir archivos", exact=True).click()
        await (await picker.value).set_files(source)
        await page.get_by_text("Subido", exact=True).first.wait_for(timeout=40000)
        await page.keyboard.press("Escape")
        await (
            page.locator("[data-rect-id]")
            .filter(has_text="Prueba.bin")
            .first.click(button="right")
        )
        if mode == "enhanced":
            await page.wait_for_function("() => window.updates === 1")
        async with page.expect_download() as download:
            await page.get_by_text("Descargar", exact=True).first.click()
        assert (await (await download.value).path()).read_bytes() == source.read_bytes()
        if mode == "enhanced":
            assert changes == ["upload", "download"]
            await page.wait_for_function("() => window.updates === 2")
            assert not await page.locator("#tgv-warning").count()
        if mode == "maximum":
            await page.goto(url + "/settings?tab=preference")
            await page.locator('[data-mode="maximum"]').click()
            await form.locator("[name=key]").set_input_files(saved)
            await form.locator("#open").click()
            await page.locator(".option.on").filter(has_text="Desbloqueado").wait_for()
            await page.locator('[data-mode="maximum"]').click()
            await form.locator("#replace-key").click()
            saved = tmp_path / "other_ed25519"
            ssh_key(saved)
            await form.locator("[name=key]").set_input_files(saved)
            await form.locator("[value=all]").check()
            assert not await form.locator("[name=password]").is_visible()
            await form.locator("#stage").click()
            await form.locator("[name=password]").fill(password, timeout=35000)
            async with page.expect_response(
                "**/privacy/finish", timeout=35000
            ) as migrated:
                await form.locator("#activate").click()
            assert (await migrated.value).ok
            await (
                page.locator("#result")
                .filter(has_text="Migración local terminada")
                .wait_for()
            )
            await page.get_by_text("Mis archivos", exact=True).first.click()
            await (
                page.locator("[data-rect-id]")
                .filter(has_text="Prueba.bin")
                .first.click(button="right")
            )
            async with page.expect_download() as downloaded:
                await page.get_by_text("Descargar", exact=True).first.click()
            assert (
                await (await downloaded.value).path()
            ).read_bytes() == source.read_bytes()
        await page.close()
        root = tmp_path / "instance"
        archive = tmp_path / "index.tgv"
        with closing(open_db(root)) as source_db:
            bind(source_db, 42)
            remote = AsyncMock()
            remote.send.side_effect = [(1, 11), (2, 12), (3, 13)]
            if engine == "chrome":
                monkeypatch.setattr("drive.backup.DISK_THRESHOLD", 0)

            async def save(payload):
                if isinstance(payload, bytes):
                    archive.write_bytes(payload)
                else:
                    archive.write_bytes(payload.read_bytes())
                return 4

            remote.save_index.side_effect = save
            gw = Gateway(root, source_db, remote)
            while await upload_one(gw):
                pass
            await sync_index(gw)
            if engine == "chrome":
                from drive.backup import recovery_header

                header, length = recovery_header(archive)
                assert length and len(header) < 4096
            assert b"Prueba.bin" not in archive.read_bytes()
            await sync_index(gw)
            remote.save_index.assert_awaited_once()
        home = tmp_path / "new"
        home.mkdir()
        port = browser_port(unused_tcp_port_factory)
        monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{port}")
        url = f"http://127.0.0.1:{port}"
        await setup(home, username, password, url, restore=archive)
        with closing(open_db(home / "instance")) as db:
            bind(db, 42)
            async with running(home / "instance", db, None):
                page = await browser.new_page(locale="es-ES")
                await page.goto(url)
                await page.fill("#username", username)
                await page.press("#username", "Enter")
                await page.fill("#password", password)
                await page.press("#password", "Enter")
                await page.wait_for_url("**/home**")
                await page.evaluate("()=>navigator.serviceWorker.ready.then(()=>true)")
                await page.goto(url + "/settings?tab=preference")
                form = page.locator("#security-mode")
                await form.locator("#restore").wait_for()
                if mode == "maximum":
                    await form.locator("[name=key]").set_input_files(saved)
                else:
                    await form.locator("[name=pass]").fill(phrase)
                async with page.expect_response(
                    lambda r: (
                        r.url.endswith("/privacy/restore")
                        and r.request.post_data_buffer is not None
                    ),
                    timeout=10000,
                ) as installed:
                    await form.locator("#restore").click()
                assert (await installed.value).ok
                await (
                    page.locator(".option.on")
                    .filter(has_text="Bloqueado")
                    .wait_for(timeout=10000)
                )
                assert meta(db, "mode") == mode
                assert not meta(db, "restore_pending")
                assert b"Prueba.bin" not in (home / "instance" / DB_NAME).read_bytes()
                assert {r[0] for r in db.execute("SELECT mode FROM td_formats")} == {
                    "standard",
                    mode,
                }
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["es-ES"])
async def test_two_factor_login(site):
    url, username, password = site
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page()
        page.set_default_timeout(10000)

        async def login(password, code=None):
            await page.goto(url)
            await page.fill("#username", username)
            await page.press("#username", "Enter")
            await page.fill("#password", password)
            if code:
                await page.fill("#tgv-code", code)
            await page.press("#password", "Enter")
            await page.wait_for_url("**/home**")
            await page.goto(url + "/settings?tab=preference")
            await page.locator(".option.on").filter(has_text="Estándar").wait_for()

        await login(password)
        change = page.locator("#change-password")
        form = page.locator("#two-factor")
        summary = page.locator("summary").filter(has_text="Cambiar contraseña")
        assert await summary.is_visible()
        assert not await change.is_visible() and not await form.is_visible()
        await page.get_by_text("Verificación en dos pasos", exact=True).click()
        assert not await change.is_visible()
        copy = form.get_by_role("button", name="Copiar códigos")
        download = form.get_by_role("button", name="Descargar .txt")
        regenerate = form.get_by_role(
            "button", name="Regenerar códigos de recuperación"
        )
        assert not await regenerate.is_visible()
        assert not await copy.is_visible() and not await download.is_visible()
        await form.locator("[name=password]").fill(password)
        await form.locator("[value=enroll]").click()
        await form.locator("[value=enable]").wait_for()
        qr = form.locator("img")
        assert await qr.count() == 1
        await qr.evaluate("img => img.decode()")
        manual = form.locator("details")
        assert not await manual.locator("code").is_visible()
        await manual.locator("summary").click()
        secret = await manual.locator("code").inner_text()
        code = TOTP(base64.b32decode(secret), 6, hashes.SHA1(), 30).generate(
            int(time.time())
        )
        await form.locator("[name=code]").fill(code.decode())
        await form.locator("[name=code]").press("Enter")
        await form.locator("[value=disable]").wait_for()
        assert not await qr.is_visible()
        assert not await qr.get_attribute("src")
        assert not await manual.locator("code").text_content()
        assert await copy.is_visible() and await download.is_visible()
        text = await form.locator("#recovery output").inner_text()
        codes = text.splitlines()
        assert len(codes) == 10
        await page.evaluate(
            "() => { navigator.clipboard.writeText = async s => { window.copied = s } }"
        )
        await copy.click()
        assert await page.evaluate("window.copied") == text
        await page.evaluate(
            "() => { navigator.clipboard.writeText = async () => { throw new DOMException() } }"
        )
        await copy.click()
        assert (await page.evaluate("getSelection().toString()")).splitlines() == codes
        async with page.expect_download() as saved:
            await download.click()
        file = await saved.value
        assert file.suggested_filename.endswith(".txt")
        assert (await file.path()).read_text(encoding="utf-8") == text
        assert await regenerate.is_visible()
        await regenerate.click()
        assert not await form.locator("[value=disable]").is_visible()
        await form.get_by_role("button", name="Cancelar").click()
        assert await form.locator("#recovery output").inner_text() == text
        await regenerate.click()
        await form.locator("[name=password]").fill(password)
        next_code = TOTP(base64.b32decode(secret), 6, hashes.SHA1(), 30).generate(
            int(time.time()) + 30
        )
        await form.locator("[name=code]").fill(next_code.decode())
        await form.locator("[name=code]").press("Enter")
        await form.locator("[value=disable]").wait_for()
        fresh = (await form.locator("#recovery output").inner_text()).splitlines()
        assert len(fresh) == 10 and set(fresh).isdisjoint(codes)
        assert await copy.is_visible() and await download.is_visible()
        codes = fresh
        new = secrets.token_hex(16)
        await summary.click()
        await change.locator("[name=password]").fill(password)
        await change.locator("[name=code]").fill(codes[0])
        await change.locator("[name=next]").fill(new)
        await change.locator("[name=repeat]").fill(new)
        async with page.expect_navigation():
            await change.locator("[name=repeat]").press("Enter")
        await page.get_by_text("Verificación en dos pasos", exact=True).click()
        await form.locator("[value=disable]").wait_for()
        assert not await copy.is_visible() and not await download.is_visible()
        await page.close()
        page = await browser.new_page()
        page.set_default_timeout(10000)
        await login(new, codes[1])
        form = page.locator("#two-factor")
        await page.get_by_text("Verificación en dos pasos", exact=True).click()
        await form.locator("[name=password]").fill(new)
        await form.locator("[name=code]").fill(codes[2])
        await form.locator("[value=disable]").click()
        await form.locator("[value=enroll]").wait_for()
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["es-ES"])
async def test_change_modes(site, tmp_path):
    url, username, password = site
    root = tmp_path / "instance"
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page(locale="es-ES", color_scheme="dark")
        page.set_default_timeout(12000)
        await page.goto(url)
        await page.fill("#username", username)
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        await page.press("#password", "Enter")
        await page.wait_for_url("**/home**")
        await page.evaluate("()=>navigator.serviceWorker.ready.then(()=>true)")
        await page.goto(url + "/settings?tab=preference")
        form = page.locator("#security-mode")
        await page.locator(".option.on").filter(has_text="Estándar").wait_for()
        for i, mode in enumerate(("maximum", "enhanced", "maximum", "standard")):
            card = page.locator(f'.option:has([data-mode="{mode}"])')
            assert ("HTTPS (SSL/TLS)" in await card.inner_text()) == (
                mode != "standard"
            )
            await page.locator(f'[data-mode="{mode}"]').click()
            if mode == "maximum":
                saved = tmp_path / f"ssh-{i}"
                ssh_key(saved)
                await form.locator("[name=key]").set_input_files(saved)
            elif mode == "enhanced":
                phrase = secrets.token_hex(18)
                await form.locator("[name=pass]").fill(phrase)
                await form.locator("[name=repeat]").fill(phrase)
            else:
                await page.locator("dialog[open]").wait_for()
                await playwright.expect(page.locator("dialog[open]")).to_have_css(
                    "background-color", "rgb(32, 36, 43)", timeout=1200
                )
                await page.keyboard.press("Escape")
                await page.locator("dialog[open]").wait_for(state="detached")
                await page.locator('[data-mode="standard"]').click()
                assert not await form.locator("[name=key]").is_visible()
            await form.locator("[name=password]").fill(password)
            async with page.expect_response("**/privacy/finish") as response:
                await form.locator("#activate").click()
            assert (await response.value).ok

            await (
                page.locator(".option.on")
                .filter(
                    has_text={
                        "enhanced": "Aumentada",
                        "maximum": "Máxima",
                        "standard": "Estándar",
                    }[mode]
                )
                .wait_for()
            )
        assert not list(root.glob("master*.key"))
        assert not await page.locator("#download-master").count()
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["es-ES"])
async def test_passkey(site, tmp_path, unused_tcp_port_factory, monkeypatch):
    url, username, password = site
    url = url.replace("127.0.0.1", "localhost")
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        page = await browser.new_page(locale="es-ES")
        page.set_default_timeout(12000)
        cdp = await page.context.new_cdp_session(page)
        created = []
        cdp.on(
            "WebAuthn.credentialAdded",
            lambda event: created.append(event["credential"]["credentialId"]),
        )
        await cdp.send("WebAuthn.enable")
        await cdp.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "ctap2Version": "ctap2_1",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                    "hasPrf": True,
                }
            },
        )
        await page.goto(url)
        await page.fill("#username", username)
        await page.press("#username", "Enter")
        await page.fill("#password", password)
        await page.press("#password", "Enter")
        await page.wait_for_url("**/home**")
        await page.evaluate("()=>navigator.serviceWorker.ready.then(()=>true)")
        await page.goto(url + "/settings?tab=preference")
        form = page.locator("#security-mode")
        await page.locator(".option.on").filter(has_text="Estándar").wait_for()
        await page.locator('[data-mode="maximum"]').click()
        await form.locator("[name=method]").select_option("passkey")
        create_key = form.get_by_role("radio", name="Crear una llave nueva")
        existing = form.get_by_role("radio", name="Usar una que ya tengo")
        await playwright.expect(create_key).to_be_checked()
        await form.get_by_role("button", name="Usar una que ya tengo").hover()
        await playwright.expect(form.get_by_role("tooltip")).to_contain_text(
            "No se creará otra"
        )
        assert await create_key.is_checked()
        await form.locator("[name=password]").fill(password)
        await form.locator("#activate").click()
        await playwright.expect(page.locator(".option.on")).to_contain_text(
            "Desbloqueado", timeout=10000
        )
        assert len(created) == 1
        await page.locator('[data-mode="maximum"]').click()
        await form.locator("#replace-key").click()
        await form.locator("[name=method]").select_option("passkey")
        await playwright.expect(create_key).to_be_checked()
        await existing.check()
        await form.locator("[name=password]").fill(password)
        await form.locator("#activate").click()
        await playwright.expect(form.locator("output")).to_have_text(
            "Ya estás usando esta clave."
        )
        assert len(created) == 1
        await form.locator("#cancel").click()
        await page.reload()
        await page.locator(".option.on").filter(has_text="Bloqueado").wait_for()
        await page.locator('[data-mode="maximum"]').click()
        await playwright.expect(form.locator("#passkey-choice")).to_be_hidden()
        assert not await form.locator("[name=key]").is_visible()
        await form.locator("#open").click()
        await playwright.expect(page.locator(".option.on")).to_contain_text(
            "Desbloqueado"
        )
        root = tmp_path / "instance"
        archive = tmp_path / "copy.tgv"
        with closing(open_db(root)) as source:
            bind(source, 42)
            remote = AsyncMock()
            remote.send.return_value = (1, 11)
            remote.save_index.return_value = 4
            gw = Gateway(root, source, remote)
            await upload_one(gw)
            await sync_index(gw)
            archive.write_bytes(remote.save_index.call_args.args[0])
        home = tmp_path / "restored"
        home.mkdir()
        port = browser_port(unused_tcp_port_factory)
        monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{port}")
        url = f"http://localhost:{port}"
        await setup(home, username, password, url, restore=archive)
        with closing(open_db(home / "instance")) as db:
            bind(db, 42)
            async with running(home / "instance", db, None):
                await page.goto(url)
                await page.fill("#username", username)
                await page.press("#username", "Enter")
                await page.fill("#password", password)
                await page.press("#password", "Enter")
                await page.wait_for_url("**/home**")
                await page.evaluate("()=>navigator.serviceWorker.ready.then(()=>true)")
                await page.goto(url + "/settings?tab=preference")
                await playwright.expect(form.locator("#passkey-choice")).to_be_hidden()
                await form.locator("#restore").click()
                await page.locator(".option.on").filter(has_text="Bloqueado").wait_for()
                assert meta(db, "key_method") == "passkey"
                assert not meta(db, "restore_pending")
                assert b"Prueba.txt" not in (home / "instance" / DB_NAME).read_bytes()
        await browser.close()


@pytest.mark.asyncio
async def test_network_settings(tmp_path, monkeypatch, unused_tcp_port_factory):
    port = browser_port(unused_tcp_port_factory)
    monkeypatch.delenv("TD_LISTEN", raising=False)
    monkeypatch.setattr(tgvault, "DEFAULT_PORT", port)
    url = f"http://127.0.0.1:{port}"
    password = secrets.token_hex(18)
    await setup(tmp_path, "user", password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with running(root, db, None), playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome")
            page = await browser.new_page(
                locale="es-ES", viewport={"width": 390, "height": 844}
            )
            page.set_default_timeout(10000)
            await page.goto(url)
            await page.fill("#username", "user")
            await page.press("#username", "Enter")
            await page.fill("#password", password)
            await page.press("#password", "Enter")
            await page.wait_for_url("**/home**")
            await page.goto(url + "/settings?tab=preference")
            await page.locator('[data-label="networkTitle"]').click()
            form = page.locator("#network")
            await playwright.expect(form.locator('[value="local"]')).to_be_checked()
            await form.locator('[value="lan"]').check()
            await playwright.expect(form.locator("#network-warning")).to_contain_text(
                "sin cifrar"
            )
            await form.locator('[value="custom"]').check()
            await form.locator("#tailscale").click()
            await playwright.expect(form.locator("textarea")).to_have_value(
                "100.64.0.0/10"
            )
            assert await form.evaluate("el => el.scrollWidth <= el.clientWidth")
            for mode in ("custom", "local"):
                await form.locator(f'[value="{mode}"]').check()
                await form.locator('[name="password"]').fill(password)
                await form.locator(".primary").click()
                await playwright.expect(form.locator("output")).to_have_text(
                    "Acceso actualizado."
                )
                await page.reload()
                await page.locator('[data-label="networkTitle"]').click()
                await playwright.expect(
                    form.locator(f'[value="{mode}"]')
                ).to_be_checked()
            await browser.close()
