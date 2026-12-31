import asyncio
import base64
import secrets
import time
from contextlib import closing
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiohttp import ClientSession, CookieJar
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.twofactor.totp import TOTP

from drive.backup import decrypt_index, snapshot
from drive.catalog import meta, open_db, set_meta
from drive.gateway import Gateway, master_path
from drive.privacy import key_proof
from drive.telegram import upload_one
from drive.tgvault import running, setup


@pytest_asyncio.fixture
async def account(tmp_path, monkeypatch, unused_tcp_port):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    password = secrets.token_hex(18)
    await setup(tmp_path, "user@example.org", password, url)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        async with (
            running(root, db, None) as (_, gw),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            response = await client.post(
                "/api/v4/session/token",
                json={"email": "user@example.org", "password": password},
            )
            client.headers["Authorization"] = (
                "Bearer " + (await response.json())["data"]["token"]["access_token"]
            )
            await client.get("/api/v4/user/setting")
            client.headers["X-TGV-Preference"] = "1"
            yield client, gw, password


@pytest.mark.asyncio
async def test_standard(account):
    client, gw, _ = account
    settings = await (await client.get("/api/ui/privacy")).json()
    assert settings["mode"] == "standard"
    assert (
        await client.put(
            "/api/ui/privacy", json={"recipient": "a" * 64, "previous": ""}
        )
    ).status == 403
    response = await client.put(
        "/api/v4/file/upload", json={"uri": "tgvault://my/test", "size": 3}
    )
    uid = (await response.json())["data"]["session_id"]
    assert (
        await (await client.post(f"/api/v4/file/upload/{uid}/0", data=b"abc")).json()
    )["code"] == 0
    assert next(gw.spool.iterdir()).read_bytes() == b"abc"


@pytest.mark.asyncio
async def test_origin(account):
    client, _, _ = account
    for headers in (
        {"Host": "other.test"},
        {"Origin": "https://other.test"},
        {"Origin": "null"},
    ):
        assert (await client.get("/api/v4/user/me", headers=headers)).status == 403


def test_pre_modes_database(tmp_path):
    with closing(open_db(tmp_path)) as db:
        db.execute("INSERT INTO td_meta VALUES('initialized','1')")
        db.commit()
    with closing(open_db(tmp_path)) as db:
        assert meta(db, "mode") == "inherited"


@pytest.mark.asyncio
async def test_one_export_and_rotation(account):
    client, gw, password = account
    db = gw.db
    root = gw.spool.parent
    original = master_path(root, db).read_bytes()
    with db:
        set_meta(db, "mode", "inherited")
        set_meta(db, "owner", "42")
    await gw.put("data/old", None, 1, b"old")
    gw.remote = AsyncMock()
    gw.remote.send.return_value = (1, 2)
    assert await upload_one(gw)
    gw.remote.download.return_value = gw.remote.send.call_args.args[0]
    path = "/api/ui/privacy/"
    signer = Ed25519PrivateKey.generate()
    writer = signer.public_key().public_bytes_raw().hex()

    async def challenge(action, key, old=None, generation=None):
        public = key.public_key().public_bytes_raw() if key else b""
        previous = old.public_key().public_bytes_raw() if old else b""
        res = await client.post(
            path + "challenge",
            json={
                "mode": "enhanced" if key else "standard",
                "password": password,
                "action": action,
                "public": public.hex(),
                "current": previous.hex(),
                "signer": writer,
                "generation": generation,
            },
        )
        assert res.status == 200
        proof = await res.json()
        body = {"ticket": proof["ticket"]}
        for name, secret in (("current", old), ("next", key)):
            if secret:
                body[name] = secret.sign(
                    (name + "/" + proof["challenge"]).encode()
                ).hex()
        return body, proof["challenge"].encode()

    async def finish(body):
        return await client.post(path + "finish", json=body)

    old = None
    for _ in range(2):
        key = Ed25519PrivateKey.generate()
        plan, _ = await challenge("prepare", key, old)
        first, second = await asyncio.gather(finish(plan), finish(plan))
        assert sorted([first.status, second.status]) == [200, 403]
        pending = await (first if first.status == 200 else second).json()
        master = bytes.fromhex(pending["master"])
        assert master != original
        confirm, message = await challenge("activate", key, old, pending["generation"])
        confirm["master"] = key_proof(master, message)

        async def export():
            return (
                await client.post(
                    path + "master.key",
                    json={"password": password, "passphrase": secrets.token_hex(18)},
                )
            ).status

        statuses = await asyncio.gather(export(), finish(confirm), export())
        assert statuses[0] == statuses[2] == 403 and statuses[1].status == 200
        assert await export() == 403
        assert meta(db, "mode") == "enhanced"
        assert b"".join([b async for b in gw.chunks("data/old", 0, 3)]) == b"old"
        _, archive = snapshot(root, gw.cipher, None)
        assert decrypt_index(archive, master).startswith(b"SQLite")
        with pytest.raises(ValueError):
            decrypt_index(archive, original)
        assert (
            await client.post(
                "/api/v4/file/create",
                json={"type": "file", "uri": "tgvault://my/blank.txt"},
            )
        ).status == 403
        attempt, _ = await challenge("activate", None, key)
        assert (await finish({"ticket": attempt["ticket"]})).status == 403
        assert (await finish(attempt)).status == 403
        old = key
    exit_mode, _ = await challenge("activate", None, key)
    assert (await finish(exit_mode)).status == 200
    assert await export() == 403
    original_key = master_path(root, db)
    assert original_key.read_bytes() == master


@pytest.mark.asyncio
async def test_sessions_totp_and_password(account):
    client, gw, password = account
    path = "/api/ui/privacy/"

    async def login(code=""):
        return await (
            await client.post(
                "/api/v4/session/token",
                json={"email": "user@example.org", "password": password, "code": code},
            )
        ).json()

    await login()
    sessions = (await (await client.get(path[:-1])).json())["sessions"]
    assert len(sessions) == 2
    other = next(s["sid"] for s in sessions if not s["current"])
    assert (await client.post(path + "revoke", json={"sid": other})).status == 200
    assert len((await (await client.get(path[:-1])).json())["sessions"]) == 1
    secret = (
        await (await client.post(path + "enroll", json={"password": password})).json()
    )["secret"]
    totp = TOTP(base64.b32decode(secret), 6, hashes.SHA1(), 30)
    otp = totp.generate(int(time.time())).decode()
    response = await client.post(
        path + "enable", json={"password": password, "code": otp}
    )
    codes = (await response.json())["codes"]
    assert (await login())["code"] != 0
    assert (await login(otp))["code"] != 0
    assert (await login(codes[0]))["code"] == 0
    assert (await login(codes[0]))["code"] != 0
    new = secrets.token_hex(18)
    assert (
        await client.post(
            path + "password",
            json={"password": password, "new_password": new, "code": codes[1]},
        )
    ).status == 200
    assert gw.db.execute("SELECT count(*) FROM td_sessions").fetchone()[0] == 1
    assert (await (await client.get("/api/v4/user/me")).json())["code"] == 401
    assert (await login(codes[2]))["code"] != 0
    password = new
    assert (await login(codes[2]))["code"] == 0


@pytest.mark.asyncio
async def test_migrate_private_object(tmp_path):
    (tmp_path / "master.key").write_bytes(secrets.token_bytes(32))
    key = "data/old"
    recipient = "b" * 64
    frame = secrets.token_bytes(1149)
    with closing(open_db(tmp_path)) as db:
        gw = Gateway(tmp_path, db, None)
        await gw.put(key, None, 1, frame)
        with db:
            set_meta(db, "initialized", 1)
            set_meta(db, "recipient", recipient)
            db.execute(
                "INSERT INTO td_private VALUES(?,?,1)",
                (key, "v1.1." + recipient + "." + "c" * 32),
            )
            db.execute("DROP TABLE td_formats")
    with closing(open_db(tmp_path)) as db:
        assert meta(db, "mode") == "inherited"
        assert meta(db, "recipient") == recipient
        gw = Gateway(tmp_path, db, None)
        with db:
            gw.rotate(secrets.token_hex(16), secrets.token_bytes(32))
            set_meta(db, "mode", "enhanced")
        gw.load_key()
        assert (
            b"".join([chunk async for chunk in gw.chunks(key, 0, len(frame))]) == frame
        )
        assert next(gw.spool.iterdir()).read_bytes() != frame


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [True, False])
async def test_require_https(tmp_path, monkeypatch, unused_tcp_port, proxy):
    url = f"http://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("TD_LISTEN", f"127.0.0.1:{unused_tcp_port}")
    monkeypatch.setenv("TD_TRUSTED_PROXIES", "127.0.0.1" if proxy else "")
    public = ("https" if proxy else "http") + "://drive.example.org"
    await setup(tmp_path, "user@example.org", secrets.token_hex(18), public)
    root = tmp_path / "instance"
    with closing(open_db(root)) as db:
        with db:
            set_meta(db, "mode", "maximum")
        async with (
            running(root, db, None),
            ClientSession(url, headers={"Host": "drive.example.org"}) as client,
        ):
            for path in ("/api/ui/privacy", "/api/v4/file", "/content/a", "/private/a"):
                assert (await client.get(path)).status == 403
            response = await client.get("/", headers={"X-Forwarded-Proto": "https"})
            assert ("Strict-Transport-Security" in response.headers) == proxy
            response = await client.get(
                "/api/v4/file", headers={"X-Forwarded-Proto": "https"}
            )
            assert response.status == (200 if proxy else 403)


@pytest.mark.asyncio
async def test_empty_standard(account):
    client, gw, _ = account
    gw.remote = AsyncMock()
    created = await client.post(
        "/api/v4/file/create", json={"uri": "tgvault://my/blank.txt", "type": "file"}
    )
    assert (await created.json())["code"] == 0
    await upload_one(gw)
    gw.remote.send.assert_not_awaited()
    assert not gw.db.execute(
        "SELECT 1 FROM td_parts WHERE local IS NOT NULL"
    ).fetchone()


@pytest.mark.asyncio
async def test_migration_requires_active_maximum_key(account):
    client, gw, _ = account
    response = await client.post("/api/ui/privacy/migrate", json={"target": "f" * 64})
    assert response.status == 403
    assert meta(gw.db, "mode") == "standard"


@pytest.mark.asyncio
async def test_migration_publishes_all_or_nothing(account):
    from aiohttp import web

    from drive.gateway import sha
    from drive.privacy import OVERHEAD, Preferences, context

    _, gw, _ = account
    db = gw.db
    public = secrets.token_bytes(1216)
    recipient = secrets.token_hex(32)
    with db:
        set_meta(db, "mode", "maximum")
        set_meta(db, "recipient", recipient)
    for key in ("first", "second"):
        await gw.put(key, None, 1, secrets.token_bytes(OVERHEAD + 1))
        with db:
            db.execute(
                "INSERT INTO td_private VALUES(?,?,1)", (key, context(1, recipient))
            )
            db.execute("INSERT INTO td_map(item,source) VALUES(?,?)", (key, key))
    prefs = Preferences(db)
    prefs.signers["sid", "signer"] = b"writer"
    plan = prefs.migration("sid", {"signer": "signer", "target": sha(public)})
    proof = {
        "migration": plan["id"],
        "mode": "maximum",
        "public": public,
        "signer": b"new",
    }
    for i, item in enumerate(plan["files"]):
        with pytest.raises(web.HTTPConflict), db:
            prefs.commit_migration(gw, "sid", proof)
        assert (
            db.execute("SELECT count(*) FROM td_map WHERE item=source").fetchone()[0]
            == 2
        )
        (gw.spool / str(i)).write_bytes(bytes(OVERHEAD + 1))
        with db:
            db.execute(
                "INSERT INTO temp.td_rekey VALUES(?,?,?,?,?,unixepoch())",
                (item["next"], 1, OVERHEAD + 1, "a" * 64, str(i)),
            )
    with db:
        prefs.commit_migration(gw, "sid", proof)
    assert (
        db.execute("SELECT count(*) FROM td_map WHERE item=source").fetchone()[0] == 0
    )
    assert {
        row[0].split(".")[2] for row in db.execute("SELECT context FROM td_private")
    } == {sha(public)}
