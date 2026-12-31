import hashlib
import json
import os
import re
import secrets
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from aiohttp import ClientSession

from drive.catalog import BLOCK, LEGACY_SCHEME, open_db, sync
from drive.telegram import upload_one
from drive.tgvault import WEB, running, setup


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
async def test_bundled_ui(tmp_path, monkeypatch, unused_tcp_port):
    site = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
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
                assert res.headers["X-Frame-Options"] == "DENY"
                assert (
                    "frame-ancestors 'none'" in res.headers["Content-Security-Policy"]
                )
                assert res.headers["Referrer-Policy"] == "no-referrer"
                assert res.headers["X-Content-Type-Options"] == "nosniff"
                assert "'sha256-" in res.headers["Content-Security-Policy"]
                html = await res.text()
                assert 'media="print" onload=' not in html
                assert res.status == 200 and "<title>TGVault</title>" in html
                assert "Tus archivos en Telegram" in html
                assert 'customElements.define("tgvault-sidebar"' in html
                assert " / ∞" in html
                resources = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
                assert any(x.endswith(".js") for x in resources)
                with zipfile.ZipFile(WEB) as original:
                    entry = next(
                        p for p in resources if "/index-" in p and p.endswith(".js")
                    )
                    prefix = entry.rsplit("/", 1)[0]
                    assert prefix not in ("/assets", "/assets/tgvault-v1")
                    editor = next(
                        n
                        for n in original.namelist()
                        if re.fullmatch(r"assets/Editor-.*\.js", n)
                    )
                    editor = prefix + "/" + Path(editor).name
                    async with client.get(site + "/sw.js") as worker:
                        revision = hashlib.sha256(html.encode()).hexdigest()
                        script = await worker.text()
                        for path in [*resources, editor]:
                            assert f'url:"{path[1:]}"' in script
                        assert f'url:"index.html",revision:"{revision}"' in script
                        assert (
                            re.sub(
                                r'url:"index.html",revision:"[a-f0-9]+"',
                                f'url:"index.html",revision:"{revision}"',
                                original.read("sw.js")
                                .decode()
                                .replace('"assets/', f'"{prefix[1:]}/'),
                            )
                            == script.split("// End TGVault worker", 1)[1].lstrip()
                        )
                    for path in [
                        *resources,
                        editor,
                        "/version.json",
                        "/locales/es-ES/application.json",
                    ]:
                        async with client.get(site + path) as resource:
                            assert resource.status == 200
                            expected = original.read(
                                path.replace(prefix, "/assets")[1:]
                            )
                            content = await resource.read()
                            if path == entry:
                                assert f'="{LEGACY_SCHEME}://"'.encode() in expected
                                assert b'="tgvault://"' in content
                                assert b"Powered by" not in content
                                assert editor[1:].encode() in content
                            if path == editor:
                                assert f'"{LEGACY_SCHEME}:"'.encode() in expected
                                assert b'"tgvault:"' in content
                            if path in (entry, editor):
                                assert "immutable" in resource.headers["Cache-Control"]
                                assert (LEGACY_SCHEME + ":").encode() not in content
                            elif path == "/version.json":
                                assert json.loads(content)["name"] == "tgvault"
                            elif path.startswith("/locales/"):
                                assert b"TGVault" in content
                                assert b" - " in content
                            else:
                                assert content == expected
                            assert " \xb7 ".encode() not in content
                            assert " \u2022 ".encode() not in content
            async with client.get(site + "/api/ui/refresh") as res:
                assert res.status == 200 and res.headers["Cache-Control"] == "no-store"
                recovery = await res.text()
                assert "registration.unregister()" in recovery
                assert "localStorage" not in recovery
            async with client.get(site + "/manifest.json") as res:
                manifest = await res.json()
                assert res.headers["X-Content-Type-Options"] == "nosniff"
                assert manifest["short_name"] == manifest["name"] == "TGVault"
                assert manifest["theme_color"] == "#171A1F"
                assert manifest["description"] == "Tus archivos en Telegram"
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
            config = await api("GET", "site/config/basic")
            assert config["title"] == "TGVault"
            assert "<tgvault-sidebar " in config["custom_html"]["sidebar_bottom"]
            for key, tone in (("logo", "claro"), ("logo_light", "oscuro")):
                design = (
                    WEB.parents[2]
                    / "Design"
                    / f"horizontal-transparente-para-fondo-{tone}.svg"
                )
                async with client.get(site + config[key]) as logo:
                    svg = await logo.read()
                    assert b'viewBox="32 66 308 116"' in svg
                    assert (
                        svg.partition(b">")[2] == design.read_bytes().partition(b">")[2]
                    )
            auth = await api("POST", "session/token", json=creds)
            client.headers["Authorization"] = "Bearer " + auth["token"]["access_token"]
            async with client.post(
                url + "/api/v4/user", json={**creds, "email": "other@example.org"}
            ) as res:
                assert (await res.json())["code"] != 0
            await api("GET", "file", params={"uri": "tgvault://my/"})
            for size in (117, BLOCK + 31):
                usage = (await api("GET", "user/capacity"))["used"]
                uri = "tgvault://my/integration-" + str(size) + ".bin"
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
                assert (await api("GET", "user/capacity"))["used"] == usage + size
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
                assert address.startswith("/content/")
                address = site + address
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
                        "uris": ["tgvault://my/" + new_name],
                        "skip_soft_delete": True,
                    },
                )
                sync(db)
                assert not db.execute(
                    "SELECT 1 FROM FSitems WHERE Name=?", (new_name,)
                ).fetchone()
