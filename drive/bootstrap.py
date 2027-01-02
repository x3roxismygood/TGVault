"""Autorización local o de despliegue para el primer registro."""

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

TICKET_TTL = 900


def atomic(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(content)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def ticket(home, token):
    atomic(
        home / "setup-ticket.json",
        json.dumps(
            {
                "digest": digest(token),
                "expires": int(time.time()) + TICKET_TTL,
            }
        ).encode(),
    )


def issue(home):
    home = Path(home)
    port = os.getenv("TD_LISTEN", "127.0.0.1:5212").rsplit(":", 1)[1]
    url = f"http://127.0.0.1:{int(port)}"
    if (home / "instance").exists():
        return url
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    ticket(home, token)
    return url + "/setup#" + token


def provision(home):
    configured = os.getenv("TD_SETUP_SECRET_FILE")
    if not configured or (home / "instance").exists():
        return
    path = Path(configured)
    if os.getenv("TD_INSTALLATION") == "docker" and not path.exists():
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as out:
            out.write(secrets.token_urlsafe(32))
    token = path.read_text(encoding="utf-8").strip()
    if not 32 <= len(token) <= 256:
        raise ValueError(
            "La autorización de instalación debe tener entre 32 y 256 caracteres"
        )
    if (home / "setup-used").is_file() and hmac.compare_digest(
        (home / "setup-used").read_text(encoding="ascii"), digest(token)
    ):
        return
    pending = home / "setup-ticket.json"
    if pending.exists() and json.loads(pending.read_bytes())["digest"] == digest(token):
        return
    ticket(home, token)


def consume(home, token):
    path = home / "setup-ticket.json"
    if not isinstance(token, str) or not path.is_file() or (home / "instance").exists():
        return False
    saved = json.loads(path.read_bytes())
    used = home / "setup-used"
    if used.is_file() and used.read_text(encoding="ascii") == saved["digest"]:
        return False
    if saved["expires"] <= time.time() or not hmac.compare_digest(
        saved["digest"], digest(token)
    ):
        return False
    atomic(home / "setup-used", saved["digest"].encode("ascii"))
    path.unlink(missing_ok=True)
    return True
