import os
import secrets
from contextlib import closing
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, CookieJar

from drive import backup
from drive.catalog import open_db
from drive.privacy import OVERHEAD
from drive.telegram import upload_one
from drive.tgvault import running, setup


@pytest.mark.asyncio
async def test_download_master_key(tmp_path, monkeypatch, unused_tcp_port):
    site = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    email, password = "user@example.org", secrets.token_hex(18)
    await setup(tmp_path, email, password, site)
    root = tmp_path / "instance"
    url = site + "/api/ui/privacy/master.key"
    phrase = "copia ñ " + secrets.token_hex(16)
    headers = {"X-TGV-Preference": "1", "Origin": site}
    with closing(open_db(root)) as db:
        async with (
            running(root, db, None),
            ClientSession(cookie_jar=CookieJar(unsafe=True)) as client,
        ):

            async def download(secret, recovery=phrase, **options):
                return await client.post(
                    url,
                    headers={**headers, **options},
                    json={"password": secret, "passphrase": recovery},
                )

            assert (await download(password)).status == 401
            async with client.post(
                site + "/api/v4/session/token",
                json={"email": email, "password": password},
            ) as res:
                token = (await res.json())["data"]["token"]["access_token"]
            await client.get(
                site + "/api/v4/user/setting",
                headers={"Authorization": "Bearer " + token},
            )
            assert (await client.get(url, headers=headers)).status in (404, 405)
            assert (await client.post(url, json={"password": password})).status == 401
            assert (
                await download(password, Origin="https://example.org")
            ).status == 403
            assert (
                await download(password, Origin="http://drive.test", Host="drive.test")
            ).status == 403
            assert (await download("incorrecta")).status == 403
            assert (
                await client.post(url, headers=headers, json={"password": password})
            ).status == 400
            assert (await download(password, "corta")).status == 400
            async with await download(password) as res:
                assert (
                    res.status == 200 and res.content_type == "application/octet-stream"
                )
                assert res.content_disposition.filename == "master.key"
                assert "no-store" in res.headers["Cache-Control"]
                encrypted = await res.read()
                raw = (root / "master.key").read_bytes()
                assert raw not in encrypted and phrase.encode() not in encrypted
                assert backup.decrypt_key(encrypted, phrase) == raw
            async with await download(password) as res:
                assert await res.read() != encrypted
            with db:
                db.execute("DELETE FROM td_sessions")
            assert (await download(password)).status == 401


@pytest.mark.asyncio
async def test_private_upload_and_remote_read(tmp_path, monkeypatch, unused_tcp_port):
    site = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    email, password = "example@example.org", secrets.token_hex(18)
    await setup(tmp_path, email, password, site)
    root = tmp_path / "instance"
    remote = AsyncMock()
    with closing(open_db(root)) as db:
        async with (
            running(root, db, remote) as (_, gw),
            ClientSession(cookie_jar=CookieJar(unsafe=True)) as client,
        ):

            async def api(method, path, **options):
                async with client.request(
                    method, site + "/api/v4/" + path, **options
                ) as response:
                    return await response.json()

            privacy = site + "/api/ui/privacy"
            headers = {"X-TGV-Preference": "1"}
            assert (await client.get(privacy, headers=headers)).status == 401
            session = await api(
                "POST", "session/token", json={"email": email, "password": password}
            )
            client.headers["Authorization"] = (
                "Bearer " + session["data"]["token"]["access_token"]
            )
            await api("GET", "user/setting")
            assert (await client.get(privacy)).status == 401
            assert (await (await client.get(privacy, headers=headers)).json())[
                "index_sync"
            ]
            for enabled in (False, True):
                async with client.put(
                    privacy, headers=headers, json={"index_sync": enabled}
                ) as res:
                    assert (await res.json())["index_sync"] is enabled
            assert (
                await client.put(privacy, headers=headers, json={"index_sync": "0"})
            ).status == 400
            recipient = secrets.token_hex(32)

            async def setting(old, new):
                async with client.put(
                    privacy, headers=headers, json={"previous": old, "recipient": new}
                ) as res:
                    return res.status

            assert await setting("", recipient) == 200
            assert await setting("", recipient) == 409
            uri = "cloudreve://my/private.bin"
            args = {"uri": uri, "size": 21}
            assert (await api("PUT", "file/upload", json=args))["code"] == 400
            info = await api(
                "PUT", "file/upload", json=args, headers={"X-TGV-Key": recipient}
            )
            token = info["data"]["session_id"]
            assert token.startswith(f"v1.21.{recipient}.")
            assert await setting(recipient, "") == 409
            part = "file/upload/" + token + "/0"
            frame = os.urandom(21 + OVERHEAD)
            sealed = {"X-TGV-Sealed": "1"}
            assert (await api("POST", part, data=frame))["code"] == 400
            assert (await api("POST", part, data=frame[:-1], headers=sealed))[
                "code"
            ] == 400
            assert (await api("POST", part, data=frame, headers=sealed))["code"] == 0
            assert (await api("GET", "user/capacity"))["data"]["used"] == 21
            remote.send.return_value = (1, 99)
            assert await upload_one(gw)
            remote.download.return_value = remote.send.call_args.args[0]
            assert remote.download.return_value != frame
            assert await setting(recipient, "") == 200
            info = await api("POST", "file/url", json={"uris": [uri], "download": True})
            url = info["data"]["urls"][0]["url"]
            assert url.startswith("/private/")
            assert (await client.get(site + url)).status == 403
            async with client.get(
                site + url, headers={**sealed, "Range": "bytes=0-5"}
            ) as res:
                assert res.status == 206
                assert res.headers["X-TGV-Context"] == token
                assert await res.read() == frame[:6]
            with db:
                db.execute("UPDATE td_sessions SET expires=0")
            assert (await client.get(site + url, headers=sealed)).status == 404
            with db:
                db.execute("UPDATE td_sessions SET expires=unixepoch()+5000")
            assert (
                await api("PUT", "file/content", params={"uri": uri}, data=b"edit")
            )["code"] == 400
            assert await setting("", recipient) == 200

            async def edit(headers, body=b""):
                return await api(
                    "PUT",
                    "file/content",
                    params={"uri": uri},
                    headers=headers,
                    data=body,
                )

            plan = (await edit({"X-TGV-Plan": "4"}))["data"]
            assert (await edit({"X-TGV-Context": plan}, os.urandom(4 + OVERHEAD)))[
                "code"
            ] == 0
            assert db.execute("SELECT context FROM td_private").fetchone()[0] == plan
            assert (await api("GET", "user/capacity"))["data"]["used"] == 4
            await api("DELETE", "file", json={"uris": [uri], "skip_soft_delete": True})
            assert not db.execute("SELECT 1 FROM td_private").fetchone()
