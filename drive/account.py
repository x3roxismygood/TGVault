import base64
import io
import os
import secrets
import time

import qrcode
from aiohttp import web
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.twofactor.totp import TOTP
from qrcode.image.pure import PyPNGImage

from .catalog import meta, set_meta
from .gateway import sha


def otp(secret, code, after=-1):
    totp = TOTP(secret, 6, hashes.SHA1(), 30)
    step = int(time.time()) // 30
    for counter in (step, step - 1, step + 1):
        if counter > after and secrets.compare_digest(
            totp.generate(counter * 30), code.encode()
        ):
            return counter
    return None


def verify_factor(gw, code, *, require_totp=False):
    db = gw.db
    encrypted = meta(db, "totp")
    if not encrypted:
        return not require_totp
    if not code or not isinstance(code, str):
        return False
    if len(code) != 6:
        if require_totp:
            return False
        with db:
            return (
                db.execute(
                    "DELETE FROM td_codes WHERE digest=?", (sha(code.encode()),)
                ).rowcount
                == 1
            )
    key = (gw.spool.parent / "totp.key").read_bytes()
    blob = bytes.fromhex(encrypted)
    secret = AESGCM(key).decrypt(blob[:12], blob[12:], b"TGVault/TOTP")
    step = otp(secret, code, int(meta(db, "last_otp", -1)))
    if step is None:
        return False
    with db:
        set_meta(db, "last_otp", step)
    return True


def replace_codes(db):
    codes = [secrets.token_hex(12) for _ in range(10)]
    db.execute("DELETE FROM td_codes")
    db.executemany(
        "INSERT INTO td_codes VALUES(?)", [(sha(c.encode()),) for c in codes]
    )
    return codes


def factor(gw, enrollment, sid, action, code):
    db = gw.db
    if action == "disable":
        with db:
            db.execute("DELETE FROM td_meta WHERE name IN ('totp','last_otp')")
            db.execute("DELETE FROM td_codes")
        enrollment.clear()
        return {}
    if meta(db, "totp"):
        raise web.HTTPConflict()
    if action == "enroll":
        secret = secrets.token_bytes(20)
        totp = TOTP(secret, 6, hashes.SHA1(), 30)
        uri = totp.get_provisioning_uri(meta(db, "username"), "TGVault")
        image = io.BytesIO()
        qrcode.make(uri, box_size=4, image_factory=PyPNGImage).save(image)
        enrollment[sid] = (secret, time.time() + 300)
        return {
            "secret": base64.b32encode(secret).decode(),
            "qr": base64.b64encode(image.getvalue()).decode(),
        }
    secret, expires = enrollment.get(sid, (None, 0))
    if expires <= time.time():
        raise web.HTTPConflict()
    step = otp(secret, code)
    if step is None:
        raise web.HTTPForbidden()
    path = gw.spool.parent / "totp.key"
    if not path.exists():
        with path.open("xb") as file:
            file.write(secrets.token_bytes(32))
    nonce = os.urandom(12)
    encrypted = AESGCM(path.read_bytes()).encrypt(nonce, secret, b"TGVault/TOTP")
    with db:
        set_meta(db, "totp", (nonce + encrypted).hex())
        set_meta(db, "last_otp", step)
        codes = replace_codes(db)
        db.execute(
            "DELETE FROM td_sessions WHERE access NOT IN (SELECT access FROM td_session_ids WHERE sid=?)",
            (sid,),
        )
    enrollment.clear()
    return {"codes": codes}
