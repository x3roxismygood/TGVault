import hashlib
import io
import json
import re
import secrets
import tarfile
import zipfile
from contextlib import closing
from unittest.mock import Mock
from urllib.parse import urljoin

import png
import pytest
from aiohttp import ClientSession, CookieJar

from drive.browser import file_details, read_asset
from drive.catalog import LEGACY_SCHEME, create, meta, node, open_db, set_meta
from drive.files import change, client_scheme, describe, listing, resolve, uri_for
from drive.gateway import Gateway
from drive.tgvault import WEB, credentials, profile_photo, running, setup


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
                (".db", ".session", ".key", ".exe", ".go", "/go.mod")
            )


def test_pdf_reads_from_unlocked_tab():
    path = "assets/pdfjs/pdf.mjs"
    with zipfile.ZipFile(WEB) as ui:
        pdf = read_asset(ui, path, "assets/test/")
        assert pdf.count(b"window.parent.fetch(url, createFetchOptions(") == 2
    with pytest.raises(ValueError, match="PDF"):
        read_asset(Mock(read=Mock(return_value=b"")), path, "assets/test/")


def test_transfer_panel():
    with zipfile.ZipFile(WEB) as ui:
        entry = re.search(rb'src="/(assets/index-[^"]+\.js)"', ui.read("index.html"))[
            1
        ].decode()
        frame = next(
            p for p in ui.namelist() if p.startswith("assets/FrameManagerBundle-")
        )
        assert b"window.tgvDownload(" in read_asset(ui, entry, "assets/test/")
        assert b"window.tgvTransfers.rows(" in read_asset(ui, frame, "assets/test/")
        for path, anchor in (
            (entry, b"else window.location.assign(s.urls[0].url)"),
            (frame, b"const A=n.filter(gn[v]).sort(id[_])"),
        ):
            with pytest.raises(ValueError, match="transferencia"):
                read_asset(
                    Mock(
                        read=Mock(
                            return_value=ui.read(path).replace(anchor, b"missing")
                        )
                    ),
                    path,
                    "assets/test/",
                )


def test_details_bundle():
    with zipfile.ZipFile(WEB) as ui:
        entry = re.search(rb'src="/(assets/index-[^"]+\.js)"', ui.read("index.html"))[
            1
        ].decode()
        original = ui.read(entry)
        script = read_asset(ui, entry, "assets/test/")
        assert script.count(b't("tgvault.created")') == 1
        assert script.count(b't("tgvault.modified")') == 1
        assert b't("tgvault.protection")' in script
        assert b"l.jsx(OSe,{target:e})" not in script
        assert b't("application:fileManager.storageUsed")' not in script
        for anchor in (
            b'l.jsx(Hr,{title:t("fileManager.parentFolder")',
            b'l.jsx(Hr,{title:t("application:fileManager.createdAt")',
            b'l.jsx(Hr,{title:t("application:fileManager.storageUsed")',
            b'onClick:v,underline:"hover",children:t("fileManager.calculate")',
            b"l.jsx(OSe,{target:e})",
            b"v=m.useMemo(()=>Aj(t),[t])",
            b"d.map(x=>l.jsx(Du,",
        ):
            assert anchor in original
            changed = original.replace(anchor, b"missing", 1)
            with pytest.raises(ValueError, match="detalles"):
                file_details(changed)


def test_original_distribution():
    # Pin both the official static export and the source of the matching UI.
    assert hashlib.sha256(WEB.read_bytes()).hexdigest() == (
        "94e7948f7ec1687cec1b5fcae2445c863ae433993b8044e434a97768f9658212"
    )
    assert hashlib.sha256(WEB.with_name("source.tar.gz").read_bytes()).hexdigest() == (
        "032aad5b8cc17966a4d8c588f5b677f2680d0796c81b8107660bfbff2e01aa3f"
    )
    with zipfile.ZipFile(WEB) as ui:
        assert json.loads(ui.read("version.json")) == {
            "name": f"{LEGACY_SCHEME}-frontend",
            "version": "4.20.0",
        }


def test_bookmarks_survive_upgrade(tmp_path):
    pins = [
        {"name": "Música", "uri": "tgvault://my/M%C3%BAsica?category=audio"},
        {"name": "Papelera", "uri": "telegramdrive://trash/"},
        {"name": "Web", "uri": "https://my/example"},
        {"name": "Local", "uri": f"{LEGACY_SCHEME}://my/Local"},
    ]
    with closing(open_db(tmp_path)) as db, db:
        set_meta(db, "pins", json.dumps(pins))
    pins[1]["uri"] = "tgvault://trash/"
    pins[3]["uri"] = "tgvault://my/Local"
    for _ in range(2):
        with closing(open_db(tmp_path)) as db:
            assert json.loads(meta(db, "pins")) == pins


@pytest.mark.asyncio
async def test_default_scheme(tmp_path):
    await setup(tmp_path, "user", secrets.token_hex(18), "http://localhost")
    with closing(open_db(tmp_path / "instance")) as db:
        assert client_scheme("") == "tgvault"
        assert uri_for(db, "0") == "tgvault://my/"
        assert describe(db, "0")["path"] == "tgvault://my/"
        assert listing(db, {})["parent"]["path"] == "tgvault://my/"


@pytest.mark.parametrize("scheme", ["tgvault", "telegramdrive", LEGACY_SCHEME])
@pytest.mark.asyncio
async def test_cached_explorer_tree_and_trash(tmp_path, scheme):
    await setup(tmp_path, "test", secrets.token_hex(18), "http://localhost")
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        gw = Gateway(root, db, None)
        uri = f"{scheme}://my/"
        create(db, "0", "Prueba")
        files = listing(db, {"uri": uri})
        assert files["parent"]["path"] == uri
        assert all(f["path"].startswith(uri) for f in files["files"])
        change(gw, "PUT file/pin", {"uri": uri + "Prueba"})
        assert json.loads(meta(db, "pins"))[0]["uri"] == "tgvault://my/Prueba"
        renamed = change(
            gw, "POST file/rename", {"uri": uri + "Prueba", "new_name": "Nueva"}
        )
        assert renamed["path"] == uri + "Nueva"
        change(gw, "DELETE file", {"uris": [renamed["path"]]})
        trash = f"{scheme}://trash/"
        removed = listing(db, {"uri": trash})
        assert removed["parent"]["path"] == trash
        assert removed["files"][0]["path"] == trash + "Nueva"
        assert removed["files"][0]["metadata"]["sys:restore_uri"] == uri + "Nueva"


@pytest.mark.asyncio
async def test_ui_routes_and_avatar(tmp_path, monkeypatch, unused_tcp_port):
    site = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    await setup(tmp_path, "user", secrets.token_hex(18), site)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with running(root, db, None), ClientSession(site) as client:
            for path in (
                "/shares",
                "/downloads/",
                "/tasks?type=all",
                "/connect",
                "/session/signup",
                "/session/reset",
                "/profile/owner",
            ):
                async with client.get(path, allow_redirects=False) as res:
                    assert res.status == 302, path
                    assert res.headers["Location"] == "/home"
            async with client.get("/settings?tab=security") as res:
                assert res.url.path_qs == "/settings"
            async with client.get("/settings?tab=preference") as res:
                assert not res.history
            async with client.get("/api/v4/user/avatar/owner?nocache=1") as res:
                assert res.status == 200
                assert res.content_type == "image/png"
                assert (await res.read()).startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_rotate_and_logout(tmp_path, monkeypatch, unused_tcp_port):
    site = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    username, password = "user", secrets.token_urlsafe(24)
    await setup(tmp_path, username, password, site)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with running(root, db, None), ClientSession() as c:

            async def request(method, path, **kwargs):
                async with c.request(
                    method, site + "/api/v4/" + path, **kwargs
                ) as result:
                    return await result.json()

            bad = await request(
                "POST",
                "session/token",
                json={"username": username, "password": "invalid"},
            )
            assert bad["code"] == 40069
            login = await request(
                "POST",
                "session/token",
                json={"username": username, "password": password},
            )
            token = login["data"]["token"]
            c.headers["Authorization"] = "Bearer " + token["access_token"]
            assert (await request("GET", "user/me"))["code"] == 0
            uri = "tgvault://my/video"
            await request("POST", "file/create", json={"type": "file", "uri": uri})
            links = await request("POST", "file/url", json={"uris": [uri]})
            link = urljoin(site, links["data"]["urls"][0]["url"])
            assert (await c.get(link)).status == 200
            db.execute("UPDATE td_sessions SET expires=0")
            assert (await c.get(link)).status == 404
            db.execute("UPDATE td_sessions SET expires=unixepoch()+600,deadline=0")
            assert (await c.get(link)).status == 200
            refresh = {"refresh_token": token["refresh_token"]}
            new = await request("POST", "session/token/refresh", json=refresh)
            assert new["code"] == 0
            assert (await c.get(link)).status == 200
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
            assert (await c.get(link)).status == 404


@pytest.mark.asyncio
async def test_folders_search_restore_and_copy(tmp_path):
    await setup(tmp_path, "user", secrets.token_hex(20), "http://localhost")
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        gw = Gateway(root, db, None)
        folder = create(db, "0", "Música y fotos")
        uri = "tgvault://my/M%C3%BAsica%20y%20fotos"
        assert resolve(db, uri) == folder["Id"]
        create(db, "0", "Copia")
        await gw.put("data/sample", None, 1, b"test")
        create(db, folder["Id"], "Tema.mp3", "data/sample", 4)
        audio = listing(db, {"uri": "tgvault://my/?category=audio"})["files"][0]
        assert audio["name"] == "Tema.mp3"
        assert "thumb:disabled" in audio["metadata"]
        change(
            gw,
            "POST file/move",
            {"uris": [uri], "dst": "tgvault://my/Copia", "copy": True},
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
    await setup(tmp_path, "user", secrets.token_hex(20), "http://localhost")
    with closing(open_db(tmp_path / "instance")) as db:
        db.execute("DELETE FROM td_meta WHERE name='password'")
        db.execute("UPDATE entries SET name='Nuevo nombre' WHERE id='1'")
        credentials(db, "new", secrets.token_hex(20), "http://localhost")
        assert resolve(db, "tgvault://my/Nuevo%20nombre") == "1"


def test_session_upgrade(tmp_path):
    import sqlite3

    from drive.catalog import DB_NAME

    with closing(sqlite3.connect(tmp_path / DB_NAME)) as db, db:
        db.execute(
            "CREATE TABLE td_sessions(access TEXT PRIMARY KEY,refresh TEXT UNIQUE,deadline INTEGER,expires INTEGER)"
        )
        db.execute("INSERT INTO td_sessions VALUES('a','b',100,200)")
    with closing(open_db(tmp_path)) as db:
        assert db.execute("SELECT sid FROM td_session_ids WHERE access='a'").fetchone()[
            0
        ]


@pytest.mark.parametrize("with_sid", [True, False])
def test_previous_version_can_login_after_upgrade(tmp_path, with_sid):
    import sqlite3

    from drive.catalog import DB_NAME

    path = tmp_path / DB_NAME
    with closing(sqlite3.connect(path)) as db, db:
        extra = ",sid TEXT" if with_sid else ""
        db.execute(
            f"CREATE TABLE td_sessions(access TEXT PRIMARY KEY,refresh TEXT UNIQUE,deadline INTEGER,expires INTEGER{extra})"
        )
        db.execute(
            "INSERT INTO td_sessions(access,refresh,deadline,expires) VALUES('a','b',100,200)"
        )
        if with_sid:
            db.execute("UPDATE td_sessions SET sid='stable'")
            db.execute("CREATE UNIQUE INDEX td_sid ON td_sessions(sid)")
    with closing(open_db(tmp_path)):
        pass
    with closing(sqlite3.connect(path)) as old, old:
        old.execute("PRAGMA foreign_keys=ON")
        old.execute("INSERT INTO td_sessions VALUES('c','d',300,400)")
        assert old.execute("SELECT * FROM td_sessions WHERE access='a'").fetchone() == (
            "a",
            "b",
            100,
            200,
        )
    with closing(open_db(tmp_path)) as db:
        ids = dict(db.execute("SELECT access,sid FROM td_session_ids"))
        assert set(ids) == {"a", "c"} and ids["a"] != ids["c"]
        if with_sid:
            assert ids["a"] == "stable"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.fixture
def avatar_png():
    buf = io.BytesIO()
    writer = png.Writer(512, 512, greyscale=False, alpha=True)
    writer.write(buf, [bytes([25, 157, 227, 128]) * 512] * 512)
    return buf.getvalue()


def test_profile_photo(avatar_png):
    photo = profile_photo(avatar_png)
    width, height, rows, info = png.Reader(bytes=photo).read()
    assert width == height == 400
    assert info["alpha"] and next(iter(rows))[3] == 128
    with pytest.raises(ValueError):
        profile_photo(avatar_png[: len(avatar_png) // 2])


@pytest.mark.asyncio
async def test_username_upgrade_and_photo(
    tmp_path, monkeypatch, unused_tcp_port, avatar_png
):
    address = f"127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", address)
    site = "http://" + address
    password = secrets.token_urlsafe(24)
    await setup(tmp_path, "prueba", password, site)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db, db:
        db.execute("DELETE FROM td_meta WHERE name='username'")
        set_meta(db, "email", "prueba@example.org")
        set_meta(db, "nick", "Apodo")
        set_meta(db, "mode", "inherited")
    with closing(open_db(root)) as db:
        assert meta(db, "username") == "prueba"
        assert meta(db, "mode") == "standard"
        async with running(root, db, None), ClientSession(site) as c:
            path = "/api/v4/user/setting/avatar"
            avatar = "/api/v4/user/avatar/owner"
            original = await (await c.get(avatar)).read()
            assert (await (await c.put(path, data=original)).json())["code"] == 401

            async def login(name):
                return await (
                    await c.post(
                        "/api/v4/session/token",
                        json={"username": name, "password": password},
                    )
                ).json()

            assert (await login("prueba@example.org"))["code"] != 0
            info = (await login("PRUEBA"))["data"]
            assert info["user"]["nickname"] == "Apodo"
            c.headers["Authorization"] = "Bearer " + info["token"]["access_token"]
            headers = {"Content-Type": "image/png"}
            assert (await (await c.put(path, data=b"bad", headers=headers)).json())[
                "code"
            ] != 0
            assert (await (await c.put(path, data=avatar_png, headers=headers)).json())[
                "code"
            ] == 0
            saved = await (await c.get(avatar)).read()
            assert saved != original
        async with running(root, db, None), ClientSession(site) as c:
            assert await (await c.get(avatar)).read() == original
            c.headers["Authorization"] = "Bearer " + info["token"]["access_token"]
            assert await (await c.get(avatar)).read() == saved
            async with ClientSession(site, cookie_jar=CookieJar(unsafe=True)) as tab:
                login = await tab.post(
                    "/api/v4/session/token",
                    json={"username": "prueba", "password": password},
                )
                token = (await login.json())["data"]["token"]
                assert await (await tab.get(avatar)).read() == saved
                await tab.delete(
                    "/api/v4/session/token",
                    json={"refresh_token": token["refresh_token"]},
                )
                assert await (await tab.get(avatar)).read() == original
