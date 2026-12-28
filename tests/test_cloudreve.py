import os
import re
import secrets
from contextlib import closing
from pathlib import Path

import pytest
from aiohttp import ClientSession

from drive.catalog import BLOCK, open_db, sync
from drive.cloudreve import running, setup
from drive.telegram import upload_one


class MemoryRemote:
    def __init__(self):
        self.payloads = {}

    async def send(self, payload, local):
        msg = len(self.payloads) + 100000
        self.payloads[msg] = payload
        return msg, msg + 1

    async def download(self, part):
        return self.payloads[part["message"]]


@pytest.mark.asyncio
async def test_bundled_ui(tmp_path, monkeypatch):
    site = "http://127.0.0.1:15215"
    monkeypatch.setenv("TD_LISTEN", "127.0.0.1:15215")
    email, password = "integration@example.org", secrets.token_hex(16)
    source = os.environ.get("TEST_INDEX")
    await setup(tmp_path, email, password, site, Path(source) if source else None)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        sync(db)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert (
            db.execute("SELECT count(*) FROM td_map").fetchone()[0]
            == db.execute("SELECT count(*)-1 FROM FSitems").fetchone()[0]
        )
        remote = MemoryRemote()
        async with running(root, db, remote) as (url, gw), ClientSession() as client:
            async with client.get(site) as res:
                html = await res.text()
                assert res.status == 200 and "TelegramDrive" in html
                resources = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
                assert any(x.endswith(".js") for x in resources)
                for path in resources:
                    async with client.get(site + path) as resource:
                        assert (
                            resource.status == 200 and len(await resource.read()) > 100
                        )
            async with client.get(site + "/api/v4/file") as res:
                assert (await res.json())["code"] == 401

            async def api(method, path, **kwargs):
                async with client.request(
                    method, url + "/api/v4/" + path, **kwargs
                ) as result:
                    data = await result.json()
                    assert data["code"] == 0, (path, data["code"], data["msg"])
                    return data.get("data")

            creds = {"email": email, "password": password}
            auth = await api("POST", "session/token", json=creds)
            client.headers["Authorization"] = "Bearer " + auth["token"]["access_token"]
            async with client.post(
                url + "/api/v4/user", json={**creds, "email": "other@example.org"}
            ) as res:
                assert (await res.json())["code"] != 0
            await api("GET", "file", params={"uri": "cloudreve://my/"})
            for size in (117, BLOCK + 31):
                uri = "cloudreve://my/integration-" + str(size) + ".bin"
                body = os.urandom(size)
                upload = await api(
                    "PUT", "file/upload", json={"uri": uri, "size": size}
                )
                assert upload["storage_policy"]["type"] == "local"
                for index, offset in enumerate(range(0, size, BLOCK)):
                    await api(
                        "POST",
                        "file/upload/" + upload["session_id"] + "/" + str(index),
                        data=body[offset : offset + BLOCK],
                    )
                sync(db)
                assert (
                    db.execute(
                        "SELECT Size FROM FSitems WHERE Name=?", (uri.split("/")[-1],)
                    ).fetchone()[0]
                    == size
                )
                result = await api(
                    "POST", "file/url", json={"uris": [uri], "download": True}
                )
                address = result["urls"][0]["url"]
                assert address.startswith(site + "/")
                async with client.get(address) as res:
                    assert res.status == 200 and await res.read() == body
                while await upload_one(gw):
                    pass
                assert not any(gw.spool.iterdir())
                sync(db)
                assert (
                    db.execute(
                        "SELECT MessageId FROM FSitems WHERE Name=?",
                        (uri.split("/")[-1],),
                    ).fetchone()[0]
                    > 0
                )
                async with client.get(address) as res:
                    assert res.status == 200 and await res.read() == body
                async with client.get(address, headers={"Range": "bytes=-40"}) as res:
                    assert res.status == 206 and await res.read() == body[-40:]
                new_name = f"datos-{size}.bin"
                await api(
                    "POST", "file/rename", json={"uri": uri, "new_name": new_name}
                )
                sync(db)
                assert (
                    db.execute(
                        "SELECT Size FROM FSitems WHERE Name=?", (new_name,)
                    ).fetchone()[0]
                    == size
                )
                await api(
                    "DELETE",
                    "file",
                    json={
                        "uris": ["cloudreve://my/" + new_name],
                        "skip_soft_delete": True,
                    },
                )
                sync(db)
                assert not db.execute(
                    "SELECT 1 FROM FSitems WHERE Name=?", (new_name,)
                ).fetchone()
