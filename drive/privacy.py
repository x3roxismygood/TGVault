"""Wire format for opaque blocks sealed by the browser. No client keys here."""

import asyncio
import hmac
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass

from aiohttp import web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, hpke
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .catalog import BLOCK, meta, set_meta
from .gateway import master_path, sha, write_block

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


@dataclass
class Migration:
    id: str
    signer: str
    target: str
    files: dict

    def sources(self):
        return {key: old for key, old, _ in self.files.values()}


class Preferences:
    """A settings visit authorizes these preferences for ten minutes."""

    def __init__(self, db):
        self.db = db
        self.grants = {}
        self.challenges = {}
        self.pending = None
        self.signers = {}
        self.plans = {}
        self.migrations = {}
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
                "method": meta(self.db, "key_method", ""),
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
        self.migrations = {k: v for k, v in self.migrations.items() if k in live}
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
        method = data.get("method", "")
        if method not in {
            "maximum": ("", "ssh", "passkey"),
            "enhanced": ("", "password"),
        }.get(mode, ("",)):
            raise web.HTTPBadRequest()
        if method == "password" and data.get("instance") != (
            meta(db, "index_id") or meta(db, "instance")
        ):
            raise web.HTTPConflict()
        if action == "prepare" and method:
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
            != {
                "enhanced": 1216 if method else 32,
                "maximum": 1216,
                "standard": 0,
                "inherited": 1216,
            }[mode]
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
            and (
                (mode == "enhanced" and not method)
                or (mode == "standard" and data.get("generation"))
            )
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
                method,
                data.get("instance"),
                data.get("migration"),
                data.get("fresh"),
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
            "method": method,
            "instance": data.get("instance"),
            "migration": data.get("migration"),
            "fresh": data.get("fresh") is True,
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
                method = proof["method"]
                if not meta(db, "index_id"):
                    set_meta(db, "index_id", meta(db, "instance"))
                if method == "password":
                    if proof["instance"] != meta(db, "index_id"):
                        raise web.HTTPConflict()
                    set_meta(db, "export_locked", 1)
                elif mode == "standard" and proof["fresh"] and not proof["generation"]:
                    # La clave exportable nueva nunca es la de la copia protegida anterior.
                    gw.rotate(secrets.token_hex(16), secrets.token_bytes(32))
                    db.execute("DELETE FROM td_meta WHERE name='export_locked'")
                elif mode == "enhanced" or (mode == "standard" and proof["generation"]):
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
                if proof["migration"]:
                    self.commit_migration(gw, sid, proof)
                set_meta(db, "key_method", method)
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
            self.migrations.clear()
            self.leases.clear()
            self.pending = None
        if public:
            self.signers[sid, proof["signer"].hex()] = proof["signer"]
        return {}

    def sources(self):
        return dict(
            self.db.execute(
                """SELECT p.key,p.context FROM td_private p JOIN td_formats f USING(key)
            WHERE f.mode='maximum' AND p.context LIKE ? AND EXISTS
            (SELECT 1 FROM td_map WHERE source=p.key)""",
                ("v1.%." + meta(self.db, "recipient", "") + ".%",),
            )
        )

    def migration(self, sid, data):
        target = data["target"]
        signer = data.get("signer")
        if (
            meta(self.db, "mode") != "maximum"
            or (sid, signer) not in self.signers
            or not re.fullmatch("[0-9a-f]{64}", target)
            or target == meta(self.db, "recipient")
        ):
            raise web.HTTPForbidden()
        sources = self.sources()
        plan = self.migrations.get(sid)
        if plan and plan.target == target and plan.sources() == sources:
            plan.signer = signer
        else:
            if plan:
                with self.db:
                    self.db.executemany(
                        "DELETE FROM temp.td_rekey WHERE token=?",
                        [(t,) for t in plan.files],
                    )
            plan = Migration(secrets.token_hex(16), signer, target, {})
            for key, old in sources.items():
                size = int(old.split(".")[1])
                plan.files[context(size, target)] = (key, old, size)
            self.migrations[sid] = plan
        staged = dict(
            self.db.execute(
                "SELECT token, CASE WHEN max(num)=count(*) THEN count(*) ELSE 0 END FROM temp.td_rekey GROUP BY token"
            )
        )
        return {
            "id": plan.id,
            "files": [
                {"old": old, "next": token, "done": staged.get(token, 0)}
                for token, (_, old, _) in plan.files.items()
            ],
        }

    async def migrate_block(self, req, gw, sid):
        plan = self.migrations.get(sid)
        token = req.headers.get("X-TGV-Context", "")
        if (
            not plan
            or plan.id != req.headers.get("X-TGV-Migration")
            or plan.signer != req.headers.get("X-TGV-Signer")
            or (sid, plan.signer) not in self.signers
            or token not in plan.files
        ):
            raise web.HTTPForbidden()
        key, old, size = plan.files[token]
        index = int(req.headers["X-TGV-Block"])
        count = max(1, (size + BLOCK - 1) // BLOCK)
        if not 0 <= index < count or protected(self.db, key) != old:
            raise web.HTTPConflict()
        expected = min(BLOCK, size - index * BLOCK) + OVERHEAD
        async with gw.slots:
            if not req.can_read_body:
                part = self.db.execute(
                    "SELECT * FROM td_parts WHERE key=? AND num=?", (key, index + 1)
                ).fetchone()
                if not part or part["size"] != expected:
                    raise web.HTTPConflict()
                try:
                    body = await gw.load_part(part, False)
                except OSError:
                    raise web.HTTPServiceUnavailable() from None
                self.require_access(req)
                return web.Response(body=body, headers={"Cache-Control": "no-store"})
            body = await req.read()
            if len(body) != expected:
                raise web.HTTPBadRequest()
            self.check_frame(req, sid, token, index, body)
            local = uuid.uuid4().hex
            try:
                await asyncio.to_thread(write_block, gw.spool / local, body)
            except OSError:
                raise web.HTTPInsufficientStorage() from None
            self.require_access(req)
            if self.migrations.get(sid) is not plan:
                raise web.HTTPConflict()
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO temp.td_rekey VALUES(?,?,?,?,?,unixepoch())",
                    (token, index + 1, len(body), sha(body), local),
                )
            # Una migración larga mantiene el permiso mientras la sesión web siga vigente.
            response = web.json_response({})
            access, until = self.grants[req.cookies["tgv_preference"]]
            if until - time.time() < 300:
                self.authorize(response, access, req[HTTPS])
            return response

    def commit_migration(self, gw, sid, proof):
        plan = self.migrations.get(sid)
        if (
            not plan
            or proof["migration"] != plan.id
            or proof["mode"] != "maximum"
            or sha(proof["public"]) != plan.target
            or (sid, plan.signer) not in self.signers
        ):
            raise web.HTTPForbidden()
        # Toda la sustitución forma parte de la misma transacción que el cambio de clave.
        if self.sources() != plan.sources():
            raise web.HTTPConflict()
        for token, (key, _, size) in plan.files.items():
            parts = self.db.execute(
                "SELECT * FROM temp.td_rekey WHERE token=? ORDER BY num", (token,)
            ).fetchall()
            count = max(1, (size + BLOCK - 1) // BLOCK)
            if len(parts) != count or any(
                p["num"] != i + 1
                or p["size"] != min(BLOCK, size - i * BLOCK) + OVERHEAD
                or not (gw.spool / p["local"]).is_file()
                or (gw.spool / p["local"]).stat().st_size != p["size"]
                for i, p in enumerate(parts)
            ):
                raise web.HTTPConflict()
            new = "data/" + uuid.uuid4().hex
            gw.publish(new, parts, sha("".join(p["digest"] for p in parts).encode()))
            self.db.execute("INSERT INTO td_private VALUES(?,?,?)", (new, token, size))
            self.db.execute(
                """UPDATE FSitems SET MessageId=0,RemoteId=NULL,RemoteUniqueId=NULL,IdInMessage=NULL
                WHERE Id IN (SELECT item FROM td_map WHERE source=?)""",
                (key,),
            )
            self.db.execute("UPDATE td_map SET source=? WHERE source=?", (new, key))
            self.db.execute("DELETE FROM temp.td_rekey WHERE token=?", (token,))
            gw.retire(key)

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
