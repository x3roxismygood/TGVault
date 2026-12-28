import secrets
import tarfile
import zipfile
from contextlib import closing

import pytest
from aiohttp import ClientSession

from drive.catalog import create, node, open_db
from drive.cloudreve import WEB, credentials, running, setup
from drive.files import change, listing, resolve
from drive.gateway import Gateway


def test_only_frontend_is_distributed():
    with (
        zipfile.ZipFile(WEB) as ui,
        tarfile.open(WEB.with_name("source.tar.gz")) as src,
    ):
        assert ui.testzip() is None
        assert {"index.html", "version.json"} <= set(ui.namelist())
        assert any(p.startswith("locales/es-ES/") for p in ui.namelist())
        sources = src.getnames()
        assert any(p.endswith("/src/App.tsx") for p in sources)
        for path in [*ui.namelist(), *sources]:
            assert not path.endswith(
                (".db", ".session", ".key", ".exe", ".go", "/cloudreve", "/go.mod")
            )


@pytest.mark.asyncio
async def test_rotate_and_logout(tmp_path, monkeypatch):
    site = "http://127.0.0.1:15216"
    monkeypatch.setenv("TD_LISTEN", "127.0.0.1:15216")
    email, password = "user@example.org", secrets.token_urlsafe(24)
    await setup(tmp_path, email, password, site)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with running(root, db, None), ClientSession() as c:

            async def request(method, path, **kwargs):
                async with c.request(
                    method, site + "/api/v4/" + path, **kwargs
                ) as result:
                    return await result.json()

            bad = await request(
                "POST", "session/token", json={"email": email, "password": "invalid"}
            )
            assert bad["code"] == 40069
            login = await request(
                "POST", "session/token", json={"email": email, "password": password}
            )
            token = login["data"]["token"]
            c.headers["Authorization"] = "Bearer " + token["access_token"]
            assert (await request("GET", "user/me"))["code"] == 0
            refresh = {"refresh_token": token["refresh_token"]}
            new = await request("POST", "session/token/refresh", json=refresh)
            assert new["code"] == 0
            assert (await request("GET", "user/me"))["code"] == 401
            assert (await request("POST", "session/token/refresh", json=refresh))[
                "code"
            ] == 401
            c.headers["Authorization"] = "Bearer " + new["data"]["access_token"]
            assert (await request("GET", "user/me"))["code"] == 0
            await request(
                "DELETE",
                "session/token",
                json={"refresh_token": new["data"]["refresh_token"]},
            )
            assert (await request("GET", "user/me"))["code"] == 401


@pytest.mark.asyncio
async def test_folders_search_restore_and_copy(tmp_path):
    await setup(tmp_path, "user@example.org", secrets.token_hex(20), "http://localhost")
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        gw = Gateway(root, db, None)
        folder = create(db, "0", "Música y fotos")
        uri = "cloudreve://my/M%C3%BAsica%20y%20fotos"
        assert resolve(db, uri) == folder["Id"]
        create(db, "0", "Copia")
        await gw.put("data/sample", None, 1, b"test")
        create(db, folder["Id"], "Tema.mp3", "data/sample", 4)
        assert (
            listing(db, {"uri": "cloudreve://my/?category=audio"})["files"][0]["name"]
            == "Tema.mp3"
        )
        change(
            gw,
            "POST file/move",
            {"uris": [uri], "dst": "cloudreve://my/Copia", "copy": True},
        )
        change(gw, "DELETE file", {"uris": [uri]})
        assert resolve(db, uri.replace("my/", "trash/")) == folder["Id"]
        change(gw, "POST file/restore", {"uris": [uri.replace("my/", "trash/")]})
        assert resolve(db, uri) == folder["Id"]
        change(gw, "DELETE file", {"uris": [uri], "skip_soft_delete": True})
        other = resolve(db, uri.replace("my/", "my/Copia/") + "/Tema.mp3")
        assert node(db, other)["source"] == "data/sample"
        assert b"".join([x async for x in gw.chunks("data/sample", 0, 4)]) == b"test"


@pytest.mark.asyncio
async def test_existing_index_keeps_renames(tmp_path):
    await setup(tmp_path, "user@example.org", secrets.token_hex(20), "http://localhost")
    with closing(open_db(tmp_path / "instance")) as db:
        db.execute("DELETE FROM td_meta WHERE name='password'")
        db.execute("UPDATE FSitems SET Name='Nuevo nombre',ParentId='-1' WHERE Id='1'")
        credentials(db, "new@example.org", secrets.token_hex(20), "http://localhost")
        assert resolve(db, "cloudreve://my/Nuevo%20nombre") == "1"
