import secrets
from contextlib import asynccontextmanager, closing

import pytest
from aiohttp import ClientSession, CookieJar
from test_indexes import Saved

from drive.catalog import create, meta, open_db
from drive.files import resolve
from drive.indexes import active_root
from drive.telegram import Telegram, bind, sync_index
from drive.tgvault import running, setup


@asynccontextmanager
async def online(home, client, site, password):
    root = active_root(home)
    with closing(open_db(root)) as db:
        bind(db, 42)
        remote = Telegram(client, 42, db)
        async with (
            running(root, db, remote) as (_, gw),
            ClientSession(
                cookie_jar=CookieJar(unsafe=True),
                base_url=site,
                headers={"Origin": site, "X-TGV-Preference": "1"},
            ) as http,
        ):
            credentials = {"username": "admin", "password": password}
            login = await http.post("/api/v4/session/token", json=credentials)
            token = (await login.json())["data"]["token"]["access_token"]
            http.headers["Authorization"] = "Bearer " + token
            await http.get("/api/v4/user/setting")
            yield http, gw


@pytest.mark.asyncio
async def test_switch_rename_and_delete(tmp_path, monkeypatch, unused_tcp_port):
    address = f"127.0.0.1:{unused_tcp_port}"
    site = "http://" + address
    monkeypatch.setenv("TD_LISTEN", address)
    pw = secrets.token_urlsafe(27)
    await setup(tmp_path, "admin", pw, site)
    saved = Saved()
    route = "/api/ui/privacy/catalogs"
    async with online(tmp_path, saved, site, pw) as (http, gw):
        with gw.db:
            create(gw.db, "0", "Carpeta privada")
        await sync_index(gw)
        primary = meta(gw.db, "index_id")
        assert (
            await http.post(
                route, json={"action": "create", "name": "A", "password": "incorrect"}
            )
        ).status == 403
        assert (
            await http.post(
                route, json={"action": "rename", "name": "Anterior", "password": pw}
            )
        ).status == 200
        assert saved.items[1].file.name == "Anterior.db.tgv" and len(saved.items) == 1
        assert (
            await http.post(
                route, json={"action": "create", "name": "anterior", "password": pw}
            )
        ).status == 409
        copy = await http.post(route, json={"action": "download", "password": pw})
        assert (await copy.read()).startswith(b"SQLite format 3")
        response = await http.post(
            route,
            json={"action": "create", "password": pw, "name": "Nueva", "sync": True},
        )
        assert response.status == 200 and gw.changed.is_set()
        assert (await http.get("/api/v4/user/me")).status == 503
    async with online(tmp_path, saved, site, pw) as (http, gw):
        assert meta(gw.db, "index_id") != primary
        assert not gw.db.execute(
            "SELECT id FROM entries WHERE name='Carpeta privada'"
        ).fetchone()
        with gw.db:
            create(gw.db, "0", "Solo nueva")
        await sync_index(gw)
        assert len(saved.items) == 2 and saved.items[2].file.name == "Nueva.db.tgv"
        response = await http.get(route)
        assert len((await response.json())["local"]) == 2
        response = await http.post(
            route, json={"action": "switch", "password": pw, "id": primary}
        )
        assert response.status == 200 and gw.changed.is_set()
    async with online(tmp_path, saved, site, pw) as (http, gw):
        assert meta(gw.db, "index_id") == primary
        resolve(gw.db, "tgvault://my/Carpeta privada")
        assert not gw.db.execute(
            "SELECT id FROM entries WHERE name='Solo nueva'"
        ).fetchone()
        items = await (await http.post(route, json={"action": "search"})).json()
        selected = next(item for item in items if item["message"] == 2)
        args = {
            "action": "delete",
            "password": pw,
            "record": selected,
            "confirmation": "",
        }
        assert (await http.post(route, json=args)).status == 403
        saved.delete_messages.assert_not_awaited()
        args["confirmation"] = selected["name"]
        assert (await http.post(route, json=args)).status == 200
        saved.delete_messages.assert_awaited_once_with("me", [2])
