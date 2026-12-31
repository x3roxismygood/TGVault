import json
import zipfile
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from drive import tgvault
from drive.catalog import open_db, set_meta


@pytest.mark.asyncio
@pytest.mark.parametrize("trusted", [True, False])
async def test_login_limit_by_peer_or_configured_proxy(tmp_path, monkeypatch, trusted):
    monkeypatch.setenv("TD_TRUSTED_PROXIES", "192.0.2.1" if trusted else "")
    monkeypatch.setattr(tgvault, "derive", lambda password, salt: password)
    with closing(open_db(tmp_path)) as db, zipfile.ZipFile(tgvault.WEB) as archive:
        set_meta(db, "password", "valid")
        ui = tgvault.UI(SimpleNamespace(db=db), archive)

        async def attempt(peer, forwarded):
            req = SimpleNamespace(
                method="POST",
                match_info={"path": "session/token"},
                headers={"X-Forwarded-For": forwarded},
                remote=peer,
                content_length=40,
                json=AsyncMock(
                    return_value={"password": "bad", "email": "a@example.org"}
                ),
            )
            return json.loads((await ui.api(req)).body)["code"]

        for _ in range(8):
            assert await attempt("192.0.2.1", "192.0.2.2") == 40069
        assert await attempt("192.0.2.1", "192.0.2.3, 192.0.2.2") == 429
        assert await attempt("192.0.2.1", "192.0.2.3") == (40069 if trusted else 429)
        assert await attempt("192.0.2.4", "192.0.2.2") == 40069
