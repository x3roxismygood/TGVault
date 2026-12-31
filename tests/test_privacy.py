import hmac
import os
import secrets
from contextlib import closing
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, CookieJar
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from drive import backup
from drive.catalog import open_db
from drive.gateway import sha
from drive.privacy import OVERHEAD, key_proof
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
            headers = {"X-TGV-Preference": "1", "Origin": site}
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
            kem = MLKEM768PrivateKey.generate()
            curve = X25519PrivateKey.generate()
            private = hpke.MLKEM768X25519PrivateKey(kem, curve)
            suite = hpke.Suite(
                hpke.KEM.MLKEM768_X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM
            )
            public = (
                kem.public_key().public_bytes_raw()
                + curve.public_key().public_bytes_raw()
            )
            recipient = sha(public)
            signer = Ed25519PrivateKey.generate()
            writer = signer.public_key().public_bytes_raw().hex()

            async def setting(old, new):
                challenge = await client.post(
                    privacy + "/challenge",
                    headers=headers,
                    json={
                        "action": "activate",
                        "mode": "maximum" if new else "standard",
                        "current": public.hex() if old else "",
                        "public": public.hex() if new else "",
                        "signer": writer,
                        "password": password,
                    },
                )
                if challenge.status != 200:
                    return challenge.status
                proof = await challenge.json()
                name = "current" if old else "next"
                message = (name + "/" + proof["challenge"]).encode()
                secret = suite.decrypt(bytes.fromhex(proof[name]), private, message)
                reply = {
                    "ticket": proof["ticket"],
                    name: hmac.digest(secret, message, "sha256").hex(),
                }
                if old:
                    reply["master"] = key_proof(
                        (root / "master.key").read_bytes(), proof["challenge"].encode()
                    )
                return (
                    await client.post(privacy + "/finish", headers=headers, json=reply)
                ).status

            def signed(plan, body):
                msg = f"TGVault/frame/{plan}/0/{len(body)}/{sha(body)}".encode()
                return {
                    "X-TGV-Signer": writer,
                    "X-TGV-Signature": signer.sign(msg).hex(),
                    "X-TGV-Sealed": "1",
                }

            assert await setting("", recipient) == 200
            assert await setting("", recipient) == 403
            assert (
                await client.put(
                    privacy,
                    headers=headers,
                    json={"previous": recipient, "recipient": ""},
                )
            ).status == 403
            uri = "cloudreve://my/private.bin"
            args = {"uri": uri, "size": 21}
            assert (await api("PUT", "file/upload", json=args))["code"] == 400
            info = await api(
                "PUT",
                "file/upload",
                json=args,
                headers={"X-TGV-Key": recipient, "X-TGV-Signer": writer},
            )
            token = info["data"]["session_id"]
            assert token.startswith(f"v1.21.{recipient}.")
            assert await setting(recipient, "") == 409
            part = "file/upload/" + token + "/0"
            frame = os.urandom(21 + OVERHEAD)
            sealed = {"X-TGV-Sealed": "1"}
            assert (
                await client.post(site + "/api/v4/" + part, data=frame)
            ).status == 403
            assert (
                await client.post(site + "/api/v4/" + part, data=frame, headers=sealed)
            ).status == 403
            assert (
                await api(
                    "POST", part, data=frame[:-1], headers=signed(token, frame[:-1])
                )
            )["code"] == 400
            assert (await api("POST", part, data=frame, headers=signed(token, frame)))[
                "code"
            ] == 0
            assert (await api("GET", "user/capacity"))["data"]["used"] == 21
            remote.send.return_value = (1, 99)
            assert await upload_one(gw)
            remote.download.return_value = remote.send.call_args.args[0]
            assert remote.download.return_value == frame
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
            edited = os.urandom(4 + OVERHEAD)
            assert (
                await edit({"X-TGV-Context": plan, **signed(plan, edited)}, edited)
            )["code"] == 0
            assert db.execute("SELECT context FROM td_private").fetchone()[0] == plan
            assert (await api("GET", "user/capacity"))["data"]["used"] == 4
            await api("DELETE", "file", json={"uris": [uri], "skip_soft_delete": True})
            assert not db.execute("SELECT 1 FROM td_private").fetchone()
