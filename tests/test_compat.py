import re
import secrets
import zipfile
from contextlib import closing
from unittest.mock import Mock

import pytest
from aiohttp import ClientSession, CookieJar

from drive.browser import read_asset
from drive.catalog import create, open_db
from drive.compat import WEB, adapt_menu, entry_script, settings
from drive.tgvault import running, setup
from tools.check_cloudreve import check


def test_settings_hooks():
    with zipfile.ZipFile(WEB) as ui:
        page = ui.read(next(n for n in ui.namelist() if n.startswith("assets/Pages-")))
    adapted = settings(page)
    assert adapted.count(b'value:"about"') == 1
    assert b'e.jsx("tgv-about"' in adapted
    assert b'e.jsx("tgv-privacy"' in adapted
    assert b'value:"security"' not in adapted
    assert (
        settings(page.replace(b"icon:e.jsx(Lt,{})", b"icon:e.jsx(Other,{})")).count(
            b'value:"about"'
        )
        == 1
    )
    with pytest.raises(ValueError, match="Preferencias"):
        settings(page.replace(b"setting.language", b"changed.language"))
    changed = settings(page.replace(b"application:setting.security", b"other"))
    assert b"tgv-privacy" in changed and b"tgv-about" not in changed


def test_optional_menu():
    with zipfile.ZipFile(WEB) as ui:
        content = ui.read(entry_script(ui.read("index.html")))
    changed = adapt_menu(content.replace(b"p.showDelete&&", b"p.canDelete&&"))
    assert b"tgvAboutCall" in changed and b"window.tgvVerify" not in changed
    with pytest.raises(ValueError, match="cliente HTTP"):
        adapt_menu(content.replace(b"function Ee(", b"function other("))


def test_login_hooks():
    with zipfile.ZipFile(WEB) as ui:
        name = entry_script(ui.read("index.html"))
        raw = ui.read(name)
        assert b'autoComplete:"current-password"' in read_asset(
            ui, name, "assets/test/"
        )
        for key in (b'id:"email"', b'"/session/prepare"', b"login.forgetPassword"):
            with pytest.raises(ValueError, match="acceso"):
                read_asset(
                    Mock(read=Mock(return_value=raw.replace(key, b"?"))),
                    name,
                    "assets/test/",
                )


def test_shell_requires_extension_and_entry():
    with zipfile.ZipFile(WEB) as ui:
        shell = ui.read("index.html")
        assert entry_script(shell) in ui.namelist()
    with pytest.raises(ValueError, match="siteScript"):
        entry_script(shell.replace(b"{siteScript}", b"{other}"))
    with pytest.raises(ValueError, match="módulo"):
        entry_script(re.sub(rb'<script [^>]+src="/assets/[^"]+\.js"', b"", shell))


def test_candidate(tmp_path):
    stable = check(WEB)
    assert stable["estado"] == "Pendiente de verificación"
    assert not stable["warnings"] and not stable["errors"]
    missing = tmp_path / "missing.zip"
    with zipfile.ZipFile(missing, "w") as archive:
        archive.writestr(
            "version.json", '{"name":"cloudreve-frontend","version":"5.0.0"}'
        )
    result = check(missing)
    assert result["estado"] == "Incompatible"
    assert "index.html" in result["errors"][0]


@pytest.mark.asyncio
async def test_api(tmp_path, monkeypatch, unused_tcp_port):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", url[7:])
    password = secrets.token_hex(18)
    await setup(tmp_path, "prueba", password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with (
            running(root, db, None) as (_, gw),
            ClientSession(base_url=url, cookie_jar=CookieJar(unsafe=True)) as client,
        ):
            await gw.put("document", None, 1, b"abcdef")
            with db:
                folder = create(db, "0", "Prueba")["id"]
                create(db, folder, "A.pdf", "document", 6)
                create(db, folder, "B")

            async def api(method, path, **kwargs):
                async with client.request(
                    method, "/api/v4/" + path, **kwargs
                ) as response:
                    assert response.status == 200
                    body = await response.json()
                    assert body["code"] == 0
                    return body["data"]

            private = "/api/ui/privacy"
            headers = {"X-TGV-Preference": "1"}
            assert (await client.get(private, headers=headers)).status == 401
            login = await api(
                "POST",
                "session/token",
                json={"username": "prueba", "password": password},
            )
            client.headers["Authorization"] = "Bearer " + login["token"]["access_token"]
            settings = await api("GET", "user/setting")
            assert settings["two_fa_enabled"] is False
            assert (await client.get(private)).status == 401
            response = await client.get(private, headers=headers)
            assert response.headers["Cache-Control"] == "no-store"
            assert (await response.json())["mode"] == "standard"
            page = await api(
                "GET",
                "file",
                params={"uri": "tgvault://my/Prueba", "page": 1, "page_size": 1},
            )
            assert page["pagination"] == {"page": 1, "page_size": 1, "total_items": 2}
            file = page["files"][0]
            assert file["path"] == "tgvault://my/Prueba/A.pdf"
            assert file["metadata"]["tgv:mode"] == "standard"
            link = (await api("POST", "file/url", json={"uris": [file["path"]]}))[
                "urls"
            ][0]["url"]
            async with client.get(link, headers={"Range": "bytes=1-3"}) as part:
                assert part.status == 206 and await part.read() == b"bcd"
                assert part.headers["Content-Range"] == "bytes 1-3/6"
            assert (
                await client.get(link, headers={"Range": "bytes=99-"})
            ).status == 416
