import base64
import secrets
import socket
import ssl
import sys
import time
from contextlib import closing
from ipaddress import ip_address
from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiohttp import (
    ClientConnectorCertificateError,
    ClientSession,
    CookieJar,
    TCPConnector,
    web,
)
from aiohttp.test_utils import make_mocked_request
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.twofactor.totp import TOTP

from drive import __main__, tgvault
from drive.catalog import meta, open_db, set_meta
from drive.network import LOCAL, Network, client_ip, networks

PATH = "/api/ui/privacy/network"


@pytest_asyncio.fixture
async def installation(tmp_path, monkeypatch, unused_tcp_port):
    monkeypatch.delenv("TD_LISTEN", raising=False)
    monkeypatch.delenv("TD_TRUSTED_PROXIES", raising=False)
    monkeypatch.setattr(tgvault, "DEFAULT_PORT", unused_tcp_port)
    monkeypatch.setenv("TD_HOME", str(tmp_path))
    url = f"http://127.0.0.1:{unused_tcp_port}"
    password = secrets.token_hex(18)
    await tgvault.setup(tmp_path, "user", password, url)
    return tmp_path / "instance", url, password


async def login(client, password):
    response = await client.post(
        "/api/v4/session/token", json={"username": "user", "password": password}
    )
    token = (await response.json())["data"]["token"]["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    await client.get("/api/v4/user/setting")
    client.headers["X-TGV-Preference"] = "1"


@pytest.mark.asyncio
async def test_change_access(installation, monkeypatch):
    root, url, password = installation
    with closing(open_db(root)) as db:
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            change = {"mode": "lan", "password": password}
            assert (await client.post(PATH, json=change)).status == 401
            await login(client, password)
            settings = await (await client.get("/api/ui/privacy")).json()
            assert settings["network"]["mode"] == "local"
            assert (
                await client.post(PATH, json={**change, "password": "bad"})
            ).status == 403
            port = int(url.rsplit(":", 1)[1])
            with socket.socket() as busy:
                busy.bind(("127.0.0.2", port))
                busy.listen()
                assert (await client.post(PATH, json=change)).status == 409
                assert not meta(db, "network")
            async with ClientSession(url) as fresh:
                assert (await fresh.get("/")).status == 200
            assert (await client.post(PATH, json=change)).status == 200
            custom = {**change, "mode": "custom", "ranges": "10.0.0.1\n192.168.0.0/16"}
            assert (
                await client.post(PATH, json={**custom, "ranges": "0.0.0.0/0"})
            ).status == 400
            assert (await client.post(PATH, json=custom)).status == 200
            assert (
                await client.post(PATH, json={**change, "mode": "local"})
            ).status == 200
            assert (await client.post(PATH, json=custom)).status == 200
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            await login(client, password)
            settings = await (await client.get("/api/ui/privacy")).json()
            assert settings["network"]["mode"] == "custom"
            assert settings["network"]["ranges"] == custom["ranges"]
    monkeypatch.setattr(sys, "argv", ["drive", "network-reset"])
    await __main__.main()
    with closing(open_db(root)) as db:
        assert not meta(db, "network")


@pytest.mark.asyncio
async def test_listen_override(installation, monkeypatch):
    root, url, password = installation
    monkeypatch.setenv("TD_LISTEN", url[7:])
    with closing(open_db(root)) as db:
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            await login(client, password)
            settings = await (await client.get("/api/ui/privacy")).json()
            assert settings["network"]["locked"] == "networkEnv"
            assert (
                await client.post(PATH, json={"mode": "lan", "password": password})
            ).status == 403


@pytest.mark.parametrize(
    "entry",
    [
        "",
        "abc",
        "8.8.8.8",
        "192.168.1.1/24",
        "10.0.0.0/7",
        "172.16.0.0/11",
        "100.64.0.0/9",
        "0.0.0.0/0",
        "127.1",
        "10.0.0.1/255.0.0.0",
        "::/0",
        "::ffff:10.0.0.1",
        "2001:db8::1",
    ],
)
def test_invalid_ranges(entry):
    with pytest.raises(ValueError):
        networks("custom", entry)


def test_client_address():
    lan = networks("lan", "")
    for ip in ("10.0.0.1", "172.16.0.0", "172.31.255.255", "192.168.1.2"):
        assert any(ip_address(ip) in subnet for subnet in lan)
    for ip in ("172.15.255.255", "172.32.0.0", "192.169.1.2", "100.64.0.1", "8.8.8.8"):
        assert not any(ip_address(ip) in subnet for subnet in lan)
    assert ip_address("100.127.255.255") in networks("custom", "100.64.0.0/10")[0]
    assert client_ip("::ffff:192.168.1.1") == ip_address("192.168.1.1")
    assert client_ip("::1").is_loopback


@pytest.mark.asyncio
async def test_factor(installation):
    root, url, password = installation
    with closing(open_db(root)) as db:
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            await login(client, password)
            auth = {"password": password}
            res = await client.post("/api/ui/privacy/enroll", json=auth)
            otp = TOTP(
                base64.b32decode((await res.json())["secret"]), 6, hashes.SHA1(), 30
            )
            now = int(time.time())
            first = otp.generate(now).decode()
            res = await client.post(
                "/api/ui/privacy/enable", json={**auth, "code": first}
            )
            assert res.status == 200
            change = {**auth, "mode": "lan"}
            assert (await client.post(PATH, json=change)).status == 403
            assert (
                await client.post(PATH, json={**change, "code": first})
            ).status == 403
            assert not meta(db, "network")
            change["code"] = otp.generate(now + 30).decode()
            assert (await client.post(PATH, json=change)).status == 200


def request(peer, destination="192.168.1.20", host="192.168.1.20:5212", **headers):
    transport = Mock()
    transport.get_extra_info.return_value = (destination, 5212)
    return make_mocked_request(
        "GET", "/", headers={"Host": host, **headers}, transport=transport
    ).clone(remote=peer)


@pytest.mark.asyncio
async def test_host_and_client(installation, monkeypatch):
    root, _, _ = installation
    monkeypatch.setenv("TD_TRUSTED_PROXIES", "192.168.1.9")
    with closing(open_db(root)) as db:
        set_meta(db, "site", "https://drive.test")
        access = Network(db, "127.0.0.1", 5212)
        with pytest.raises(web.HTTPForbidden):
            access.check(request("192.168.1.3"))
        access.allowed = networks("custom", "192.168.1.3")
        assert access.check(request("192.168.1.3")) == (False, False)
        assert access.check(request("::ffff:192.168.1.3")) == (False, False)
        assert access.check(request("::1", "::1", "[::1]:5212")) == (True, False)
        proxy = {
            "X-Forwarded-Proto": "https",
            "X-Forwarded-For": "8.8.8.8, 192.168.1.3",
        }
        proxied = request("192.168.1.9", host="drive.test", **proxy)
        assert access.check(proxied) == (False, True)
        assert (await access.settings(proxied))["locked"] == "networkLocal"
        assert not proxied[LOCAL]
        for req in (
            request("192.168.1.4", **proxy),
            request("192.168.1.3", host="drive.test", **proxy),
            request("192.168.1.3", host="192.168.1.21:5212"),
            request("192.168.1.3", host="192.168.1.20:5213"),
            request("192.168.1.3", host="localhost:5212"),
            request("192.168.1.3", Origin="http://other.test"),
            request(
                "192.168.1.9",
                host="drive.test",
                **{**proxy, "X-Forwarded-For": "192.168.1.3, 8.8.8.8"},
            ),
            request(
                "192.168.1.9", host="drive.test", **{**proxy, "X-Forwarded-For": "bad"}
            ),
            request(
                "192.168.1.9",
                host="drive.test",
                **{**proxy, "X-Forwarded-For": "127.0.0.1"},
            ),
            request("192.168.1.9", host="drive.test", **{"X-Forwarded-Proto": "https"}),
            request("2001:db8::1", "::1", "[::1]:5212"),
        ):
            with pytest.raises(web.HTTPForbidden):
                access.check(req)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["enhanced", "maximum"])
async def test_no_remote_http(installation, mode):
    root, url, _ = installation
    with closing(open_db(root)) as db:
        with db:
            set_meta(db, "mode", mode)
            set_meta(db, "site", "http://drive.test")
        async with tgvault.running(root, db, None), ClientSession(url) as client:
            assert (await client.get("/")).status == 200
            headers = {"Host": "drive.test", "X-Forwarded-Proto": "https"}
            assert (await client.get("/", headers=headers)).status == 403
            assert (
                await client.post("/api/v4/session/token", headers=headers)
            ).status == 403


@pytest.mark.asyncio
async def test_proxy_cannot_change_access(installation, monkeypatch):
    root, url, password = installation
    monkeypatch.setenv("TD_TRUSTED_PROXIES", "127.0.0.1")
    headers = {
        "Origin": "https://drive.test",
        "Host": "drive.test",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-For": "10.0.0.3",
    }
    with closing(open_db(root)) as db:
        with db:
            set_meta(db, "site", "https://drive.test")
            set_meta(db, "network", '["lan",""]')
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url,
                cookie_jar=CookieJar(unsafe=True, treat_as_secure_origin=url),
                headers=headers,
            ) as client,
        ):
            await login(client, password)
            change = {"mode": "local", "password": password}
            assert (await client.post(PATH, json=change)).status == 403
            assert meta(db, "network") == '["lan",""]'
            assert (
                await client.get("/", headers={"X-Forwarded-For": "8.8.8.8"})
            ).status == 403


@pytest.mark.asyncio
async def test_local_ipv6_host(installation, monkeypatch):
    root, _, _ = installation
    monkeypatch.setenv("TD_LISTEN", "[::]:5212")
    with closing(open_db(root)) as db:
        access = Network(db, "::", 5212)
        assert access.check(request("fd00::2", "fd00::1", "[fd00::1]:5212")) == (
            False,
            False,
        )
        with pytest.raises(web.HTTPForbidden):
            access.check(request("fd00::2", "fd00::1", "[fd00::3]:5212"))


@pytest.mark.asyncio
async def test_https_setup(installation, monkeypatch, unused_tcp_port_factory):
    from drive import network

    root, url, password = installation
    monkeypatch.setenv("TD_KEY_DIR", str(root.parent / "keys"))
    port = unused_tcp_port_factory()
    monkeypatch.setattr(network, "HTTPS_PORT", port)
    secure = f"https://127.0.0.1:{port}"
    path = "/api/ui/privacy/tls"
    ca = "/api/ui/privacy/ca"
    config = {"setup": "auto", "password": password, "mode": "enhanced", "local": False}
    with closing(open_db(root)) as db:
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            assert (await client.get(ca)).status == 401
            await login(client, password)
            assert (
                await client.post(path, json={**config, "password": "bad"})
            ).status == 403
            assert (
                await client.post(path, json={**config, "local": True})
            ).status == 403
            with socket.socket() as busy:
                busy.bind(("127.0.0.1", port))
                busy.listen()
                assert (await client.post(path, json=config)).status == 409
                assert not meta(db, "tls")
            assert (await client.post(path, json=config)).status == 200
            cert = await (await client.get(ca)).read()
            assert cert.startswith(b"-----BEGIN CERTIFICATE-----")
            assert b"PRIVATE KEY" not in cert
            trust = ssl.create_default_context(cadata=cert.decode())
            async with ClientSession(secure) as remote:
                response = await remote.get("/", ssl=trust)
                assert response.status == 200
                # En localhost HSTS también cambiaría el puerto HTTP de administración.
                assert "Strict-Transport-Security" not in response.headers
                with pytest.raises(ClientConnectorCertificateError):
                    await remote.get("/")
            assert (
                await client.post(path, json={**config, "setup": "manual"})
            ).status == 400
            assert meta(db, "tls") == "auto"
            with socket.socket() as other:
                other.bind(("127.0.0.2", port))
                other.listen()
                assert (
                    await client.post(PATH, json={"mode": "lan", "password": password})
                ).status == 409
                assert not meta(db, "network")
            assert (
                await client.post(PATH, json={"mode": "lan", "password": password})
            ).status == 200
            assert (
                await client.post(PATH, json={"mode": "local", "password": password})
            ).status == 200
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                secure,
                connector=TCPConnector(ssl=trust),
                cookie_jar=CookieJar(unsafe=True),
                headers={"Origin": secure},
            ) as client,
            ClientSession(url) as plain,
        ):
            await login(client, password)
            assert (
                await client.post(path, json={**config, "local": True})
            ).status == 200
            assert await (await client.get(ca)).read() == cert
            with db:
                set_meta(db, "mode", "enhanced")
            assert (await plain.get("/api/v4/user/me")).status == 403
            redirect = await plain.get(
                "/", headers={"Accept": "text/html"}, allow_redirects=False
            )
            assert redirect.status == 307
            assert redirect.headers["Location"] == f"https://localhost:{port}/"
            assert (
                await client.post(path, json={**config, "setup": "", "mode": "maximum"})
            ).status == 409
            assert (await client.get("/")).status == 200
            with db:
                set_meta(db, "mode", "maximum")
            assert (await plain.get("/")).status == 200


@pytest.mark.asyncio
async def test_manual_certificate(installation, monkeypatch, unused_tcp_port_factory):
    from datetime import UTC, datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from drive import network, tls

    root, url, password = installation
    port = unused_tcp_port_factory()
    monkeypatch.setattr(network, "HTTPS_PORT", port)
    folder = root / "tls"
    folder.mkdir()
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    cert = (
        tls.certificate("localhost", key, datetime.now(UTC), 1)
        .issuer_name(name)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]),
            False,
        )
        .sign(key, hashes.SHA256())
    )
    (folder / "cert.pem").write_bytes(cert.public_bytes(tls.PEM))
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            tls.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    trust = ssl.create_default_context(cafile=str(folder / "cert.pem"))
    with closing(open_db(root)) as db:
        async with (
            tgvault.running(root, db, None),
            ClientSession(
                url, cookie_jar=CookieJar(unsafe=True), headers={"Origin": url}
            ) as client,
        ):
            await login(client, password)
            config = {
                "setup": "manual",
                "mode": "maximum",
                "local": False,
                "password": password,
            }
            path = "/api/ui/privacy/tls"
            assert (await client.post(path, json=config)).status == 200
            assert (await client.get("/api/ui/privacy/ca")).status == 403
            async with ClientSession(f"https://127.0.0.1:{port}") as remote:
                assert (await remote.get("/", ssl=trust)).status == 200
            assert (await client.post(path, json={**config, "setup": ""})).status == 200
            assert not meta(db, "tls")
