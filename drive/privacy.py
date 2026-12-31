"""Wire format for opaque blocks sealed by the browser. No client keys here."""

import hmac
import json
import re
import secrets
import time
import uuid

from aiohttp import web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, hpke
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .catalog import BLOCK, meta, set_meta
from .gateway import master_path, sha

# X-Wing ciphertext, AES-GCM IV and tag. One complete frame per Cloudreve part.
OVERHEAD = 1120 + 12 + 16
SAFE = web.RequestKey("safe", bool)
HTTPS = web.RequestKey("https", bool)
CONTEXT = re.compile(r"v[12]\.([0-9]+)\.([0-9a-f]{64})\.([0-9a-f]{32})")


def overhead(token):
    return 60 if token.startswith("v2.") else OVERHEAD


def context(size, recipient, mode="inherited"):
    version = "v2" if mode == "enhanced" else "v1"
    return f"{version}.{size}.{recipient}.{uuid.uuid4().hex}"


def protected(db, key):
    row = db.execute("SELECT context FROM td_private WHERE key=?", (key,)).fetchone()
    return row[0] if row else ""


def validate(db, token, length):
    match = CONTEXT.fullmatch(token)
    if (
        not match
        or match[2] != meta(db, "recipient", "")
        or token.startswith("v2.") != (meta(db, "mode") == "enhanced")
        or int(match[1]) != length - overhead(token)
        or length > BLOCK + overhead(token)
    ):
        raise ValueError("Bloque privado inválido o clave incorrecta")
    return int(match[1])


def seal(public, plain, info):
    key = hpke.MLKEM768X25519PublicKey(
        MLKEM768PublicKey.from_public_bytes(public[:1184]),
        X25519PublicKey.from_public_bytes(public[1184:]),
    )
    suite = hpke.Suite(
        hpke.KEM.MLKEM768_X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM
    )
    return suite.encrypt(plain, key, info)


def verify(public, signature, message):
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            bytes.fromhex(signature), message
        )
    except (ValueError, InvalidSignature, TypeError):
        raise web.HTTPForbidden() from None


def key_proof(master, challenge):
    key = HKDF(hashes.SHA256(), 32, None, b"TGVault/recovery").derive(master)
    return hmac.digest(key, challenge, "sha256").hex()


class Preferences:
    """A settings visit authorizes these preferences for ten minutes."""

    def __init__(self, db):
        self.db = db
        self.grants = {}
        self.challenges = {}
        self.pending = None
        self.signers = {}
        self.plans = {}
        self.enrollment = {}
        self.leases = {}
        self.attempts = {}

    def authorize(self, response, access, secure):
        now = time.time()
        self.grants = {k: v for k, v in self.grants.items() if v[1] > now}
        grant = secrets.token_urlsafe(32)
        self.grants[grant] = (access, now + 600)
        response.set_cookie(
            "tgv_preference",
            grant,
            httponly=True,
            secure=secure,
            samesite="Strict",
            max_age=600,
            path="/api/ui/privacy",
        )

    def require_access(self, request):
        grant = self.grants.get(request.cookies.get("tgv_preference"))
        if (
            request.headers.get("X-TGV-Preference") != "1"
            or not grant
            or grant[1] <= time.time()
            or not (
                row := self.db.execute(
                    "SELECT sid FROM td_sessions JOIN td_session_ids USING(access) WHERE access=? AND deadline>unixepoch() AND expires>unixepoch()",
                    (grant[0],),
                ).fetchone()
            )
        ):
            raise web.HTTPUnauthorized()
        return row[0]

    async def handle(self, request):
        sid = self.require_access(request)
        if request.method == "PUT":
            if not request.headers.get("Origin"):
                raise web.HTTPForbidden()
            if not request.get(SAFE):
                raise web.HTTPForbidden()
            if not request.content_length or request.content_length > 512:
                raise web.HTTPBadRequest()
            data = await request.json()
            if not isinstance(data, dict):
                raise web.HTTPBadRequest()
            if "index_sync" in data:
                if len(data) != 1 or not isinstance(data["index_sync"], bool):
                    raise web.HTTPBadRequest()
                if data["index_sync"] and meta(self.db, "reset_pending"):
                    raise web.HTTPConflict()
                with self.db:
                    set_meta(self.db, "index_sync", int(data["index_sync"]))
            else:
                raise web.HTTPForbidden()
        return web.json_response(
            {
                "mode": meta(self.db, "mode", "inherited"),
                "index_id": meta(self.db, "index_id") or meta(self.db, "instance"),
                "export": self.can_export(),
                "totp": bool(meta(self.db, "totp")),
                "reset": bool(meta(self.db, "reset_pending")),
                "restore": bool(meta(self.db, "restore_pending")),
                "sessions": [
                    dict(r)
                    for r in self.db.execute(
                        """SELECT sid, sid=? AS current,started,seen,expires
                FROM td_sessions JOIN td_session_ids USING(access) LEFT JOIN td_logins USING(sid)
                WHERE expires>unixepoch() ORDER BY seen DESC""",
                        (sid,),
                    )
                ],
                "recipient": meta(self.db, "recipient", ""),
                "index_sync": meta(self.db, "index_sync", "1") == "1",
                "index_time": int(meta(self.db, "index_time", 0)),
                "index_mode": meta(self.db, "index_mode", "inherited"),
                "pending_sync": not bool(meta(self.db, "index_digest")),
                "index_error": meta(self.db, "index_error", ""),
            },
            headers={"Cache-Control": "no-store"},
        )

    def lease(self, sid):
        live = {
            r[0]
            for r in self.db.execute(
                "SELECT sid FROM td_session_ids JOIN td_sessions USING(access) WHERE expires>unixepoch()"
            )
        }
        self.leases = {k: v for k, v in self.leases.items() if v in live}
        self.signers = {k: v for k, v in self.signers.items() if k[0] in live}
        self.plans = {
            k: v for k, v in self.plans.items() if k[0] in live and v[2] > time.time()
        }
        for token, owner in self.leases.items():
            if owner == sid:
                return token
        token = secrets.token_urlsafe(24)
        self.leases[token] = sid
        return token

    def can_export(self):
        return not (
            meta(self.db, "export_locked")
            or meta(self.db, "mode") in ("enhanced", "maximum")
            or (self.pending and self.pending["until"] > time.time())
        )

    def challenge(self, sid, data, origin):
        db = self.db
        action = data["action"]
        mode = data["mode"]
        if action not in ("prepare", "activate", "unlock") or mode not in (
            "enhanced",
            "maximum",
            "standard",
            "inherited",
        ):
            raise web.HTTPBadRequest()
        current = meta(db, "recipient", "")
        public = bytes.fromhex(data.get("public", ""))
        signer = bytes.fromhex(data.get("signer", ""))
        old = bytes.fromhex(data.get("current", ""))
        if (current and sha(old) != current) or (not current and old):
            raise web.HTTPForbidden()
        if mode == "inherited" and action != "unlock":
            raise web.HTTPForbidden()
        if action == "unlock" and (
            not current or old != public or mode != meta(db, "mode")
        ):
            raise web.HTTPForbidden()
        if (
            len(public)
            != {"enhanced": 32, "maximum": 1216, "standard": 0, "inherited": 1216}[mode]
            or len(signer) != 32
        ):
            raise web.HTTPBadRequest()
        if (
            action == "prepare"
            and mode != "enhanced"
            and not (
                mode == "standard"
                and (meta(db, "mode") == "maximum" or meta(db, "reset_pending"))
            )
        ):
            raise web.HTTPBadRequest()
        if (
            action == "activate"
            and (mode == "enhanced" or (mode == "standard" and data.get("generation")))
            and not self.prepared(sid, public, data.get("generation"))
        ):
            raise web.HTTPConflict()
        now = time.time()
        self.attempts = {k: v for k, v in self.attempts.items() if v[0] > now}
        deadline, count = self.attempts.get(sid, (now + 60, 0))
        if count >= 16:
            raise web.HTTPTooManyRequests()
        self.attempts[sid] = (deadline, count + 1)
        self.challenges = {k: v for k, v in self.challenges.items() if v["until"] > now}
        if len(self.challenges) >= 64:
            raise web.HTTPTooManyRequests()
        ticket = secrets.token_hex(32)
        challenge = json.dumps(
            [
                "TGVault/proof",
                ticket,
                meta(db, "instance"),
                sid,
                origin,
                meta(db, "revision", ""),
                action,
                meta(db, "mode"),
                current,
                mode,
                sha(public),
                signer.hex(),
                data.get("generation"),
            ],
            separators=(",", ":"),
        )
        reply = {"ticket": ticket, "challenge": challenge}
        proofs = {}
        for name, key in (
            ("current", old if current else None),
            ("next", public if action != "unlock" else None),
        ):
            if not key:
                continue
            message = (name + "/" + challenge).encode()
            if len(key) == 32:
                proofs[name] = (key, message, None)
            else:
                secret = secrets.token_bytes(32)
                reply[name] = seal(key, secret, message).hex()
                proofs[name] = (
                    key,
                    message,
                    hmac.digest(secret, message, "sha256").hex(),
                )
        self.challenges[ticket] = {
            "sid": sid,
            "until": now + 120,
            "action": action,
            "mode": mode,
            "public": public,
            "signer": signer,
            "proofs": proofs,
            "challenge": challenge.encode(),
            "generation": data.get("generation"),
            "origin": origin,
        }
        return reply

    def prepared(self, sid, public, generation):
        p = self.pending
        return (
            p
            and p["until"] > time.time()
            and meta(self.db, "preparing") == generation
            and (sid, public, generation) == (p["sid"], p["public"], p["generation"])
        )

    def finish(self, gw, sid, data, origin):
        proof = self.challenges.pop(data["ticket"], None)
        if (
            not proof
            or proof["sid"] != sid
            or proof["origin"] != origin
            or proof["until"] <= time.time()
        ):
            raise web.HTTPForbidden()
        for name, (key, message, expected) in proof["proofs"].items():
            if expected is None:
                verify(key, data.get(name, ""), message)
            elif not hmac.compare_digest(expected, data.get(name, "")):
                raise web.HTTPForbidden()
        db = self.db
        action, mode, public = proof["action"], proof["mode"], proof["public"]
        if action == "prepare":
            if (
                self.pending
                and self.pending["until"] > time.time()
                and self.pending["sid"] != sid
            ):
                raise web.HTTPConflict()
            if not meta(db, "index_id"):
                with db:
                    set_meta(db, "index_id", meta(db, "instance"))
            self.pending = {
                "sid": sid,
                "until": time.time() + 600,
                "public": public,
                "generation": secrets.token_hex(16),
                "key": secrets.token_bytes(32),
            }
            return {
                "generation": self.pending["generation"],
                "master": self.pending["key"].hex(),
            }
        if action == "activate":
            if (
                gw.editing
                or gw.receiving
                or db.execute("SELECT 1 FROM td_uploads LIMIT 1").fetchone()
            ):
                raise web.HTTPConflict()
            with db:
                if mode == "enhanced" or (mode == "standard" and proof["generation"]):
                    if not self.prepared(sid, public, proof["generation"]):
                        raise web.HTTPConflict()
                    master = self.pending["key"]
                    if not hmac.compare_digest(
                        key_proof(master, proof["challenge"]), data.get("master", "")
                    ):
                        raise web.HTTPForbidden()
                    gw.rotate(proof["generation"], master)
                    if mode == "enhanced":
                        set_meta(db, "export_locked", 1)
                elif (
                    mode == "standard"
                    and (meta(db, "mode") == "maximum" or meta(db, "reset_pending"))
                    and not hmac.compare_digest(
                        key_proof(
                            master_path(gw.spool.parent, db).read_bytes(),
                            proof["challenge"],
                        ),
                        data.get("master", ""),
                    )
                ):
                    raise web.HTTPForbidden()
                set_meta(db, "mode", mode)
                set_meta(db, "recipient", sha(public) if public else "")
                set_meta(db, "public", public.hex())
                set_meta(db, "revision", secrets.token_hex(16))
                db.execute(
                    "DELETE FROM td_meta WHERE name IN ('index_digest','reset_pending','preparing')"
                )
            gw.load_key()
            gw.clear_cache()
            self.signers.clear()
            self.challenges.clear()
            self.plans.clear()
            self.leases.clear()
            self.pending = None
        if public:
            self.signers[sid, proof["signer"].hex()] = proof["signer"]
        return {}

    def check_frame(self, req, sid, token, index, body):
        key = self.signers.get((sid, req.headers.get("X-TGV-Signer")))
        if (
            not key
            or not CONTEXT.fullmatch(token)
            or not self.db.execute(
                "SELECT 1 FROM td_session_ids JOIN td_sessions USING(access) WHERE sid=? AND expires>unixepoch()",
                (sid,),
            ).fetchone()
        ):
            raise web.HTTPForbidden()
        message = f"TGVault/frame/{token}/{index}/{len(body)}/{sha(body)}".encode()
        verify(key, req.headers.get("X-TGV-Signature", ""), message)
