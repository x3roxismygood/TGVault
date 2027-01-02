import asyncio
import json
import secrets
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import unquote

import aiohttp
import pytest
from aiohttp import web

from drive import __version__, about
from drive.catalog import open_db, set_meta
from drive.tgvault import running, setup


def test_project_links():
    assert all(url.startswith(about.REPO) for url in about.LINKS.values())
    for key in ("changes", "security", "contribute"):
        assert (about.ROOT / about.LINKS[key].split("/blob/main/")[1]).is_file()
    anchor = unquote(about.LINKS["installation"].split("#")[1])
    readme = (about.ROOT / "README.md").read_text(encoding="utf-8")
    assert "## " + anchor.replace("-", " ") in readme.lower()
    assert all(file.is_file() for file in about.LICENSES.values())


@pytest.mark.parametrize(
    "local,remote,state",
    [
        ("0.1.0", "v0.1.0", "current"),
        ("0.1.0+build.2", "0.1.0", "current"),
        ("0.10.0", "v0.9.9", "ahead"),
        ("1.0.0-rc.2", "v0.9.0", "preview"),
        ("1.0.0-beta.2", "v1.0.0", "available"),
        ("1.0.0-dev", "v1.0.0", "available"),
        ("1.0.1", "v1.10.0", "available"),
    ],
)
def test_version(local, remote, state):
    assert about.compare(local, remote) == state


@pytest.mark.parametrize(
    "tag",
    ["v1", "v1.0.0-beta.1", "v01.1.1", "1.1.1/../../", "v0.1.1\n", "1.1.1+build_2"],
)
def test_reject_nonstable_tag(tag):
    with pytest.raises(ValueError):
        about.compare("0.1.0", tag)


@pytest.mark.asyncio
async def test_auto_update_and_offline(tmp_path, monkeypatch):
    latest = AsyncMock(side_effect=asyncio.TimeoutError)
    monkeypatch.setattr(about.About, "latest", latest)
    with closing(open_db(tmp_path)) as db:
        with db:
            set_meta(db, "auto_update", "1")
        about_page = about.About(SimpleNamespace(db=db))
        await about_page.start()
        await about_page.start()
        await asyncio.sleep(0)
        assert about_page.update["state"] == "offline"
        latest.assert_awaited_once()
        await about_page.close()
        assert about_page.task is None


@pytest.mark.asyncio
async def test_releases(tmp_path, monkeypatch, unused_tcp_port):
    calls = []
    status = 200
    release = {
        "tag_name": "v9.0.0",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-01-02T00:00:00Z",
        "html_url": "https://example.org/",
        "body": "<script>test</script>",
        "assets": [
            {
                "name": "TGVault-v9.0.0.zip",
                "browser_download_url": "https://example.org/",
            }
        ],
    }

    async def latest(req):
        assert not req.query and not req.cookies and "Authorization" not in req.headers
        calls.append(req.headers.get("If-None-Match"))
        if status != 200:
            return web.Response(status=status)
        return web.json_response(release, headers={"ETag": '"1"'})

    app = web.Application()
    app.router.add_get("/latest", latest)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        monkeypatch.setattr(
            about, "LATEST", f"http://127.0.0.1:{unused_tcp_port}/latest"
        )
        with closing(open_db(tmp_path)) as db:
            service = about.About(SimpleNamespace(db=db))
            service.install = "manual"
            await service.start()
            assert calls == []
            await asyncio.gather(service.check(), service.check())
            assert calls == [None] and service.update["state"] == "available"
            assert service.update["download"].startswith(
                about.REPO + "/releases/download/"
            )
            assert "example.org" not in json.dumps(service.update)
            for status, expected in [
                (304, "available"),
                (429, "limited"),
                (503, "error"),
                (404, "empty"),
            ]:
                service.next_check = 0
                await service.check()
                assert service.update["state"] == expected
            assert calls[1] == '"1"'
            status = 200
            release["prerelease"] = True
            service.next_check = 0
            await service.check()
            assert service.update["state"] == "error"
            await service.close()
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_private_diagnostics(tmp_path, monkeypatch, unused_tcp_port):
    addr = f"127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", addr)
    url = "http://" + addr
    password = secrets.token_hex(18)
    username = "hidden-user"
    await setup(tmp_path, username, password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        with db:
            set_meta(db, "index_error", password)
            set_meta(db, "owner", "123456789012345")
        async with (
            running(root, db, None),
            aiohttp.ClientSession(base_url=url) as client,
        ):
            path = "/api/v4/site/about"
            assert (await (await client.get(path)).json())["code"] == 401
            response = await client.post(
                "/api/v4/session/token",
                json={"username": username, "password": password},
            )
            token = (await response.json())["data"]["token"]["access_token"]
            client.headers["Authorization"] = "Bearer " + token
            info = await client.get(path)
            assert info.headers["Cache-Control"] == "no-store"
            payload = (await info.json())["data"]
            assert payload["diagnostics"]["version"] == __version__
            assert payload["update"]["state"] == "pending"
            monkeypatch.setattr(
                about.About, "latest", AsyncMock(return_value={"state": "empty"})
            )
            for enabled in (True, False):
                reply = await client.put(path, json={"auto_update": enabled})
                assert (await reply.json())["data"]["automatic"] is enabled
            for value in (
                username,
                password,
                token,
                "123456789012345",
                str(root),
                "127.0.0.1",
            ):
                assert value not in json.dumps(payload)
            assert (await (await client.put(path, json={"auto_update": "no"})).json())[
                "code"
            ] == 400
            assert (
                await (await client.get(path + "?license=../telegram.json")).json()
            )["code"] == 400
            assert (
                "GNU GENERAL PUBLIC LICENSE"
                in (await (await client.get(path + "?license=project")).json())["data"][
                    "text"
                ]
            )
