import asyncio
import io
import json
import sys
import time
from contextlib import asynccontextmanager

import qrcode
from telethon import TelegramClient, errors

from .catalog import meta, set_meta
from .console import prompt

WAITS = (errors.FloodWaitError, errors.FloodPremiumWaitError, errors.SlowModeWaitError)
AUTH_ERRORS = (errors.UnauthorizedError, errors.AuthKeyError, errors.AuthKeyNotFound)


class TelegramInputError(ValueError):
    """Mensaje de TGVault apto para la consola, sin datos de la cuenta."""


class LoginRequired(TelegramInputError):
    """Falta la sesión de Telegram o la vinculación local."""


async def authenticate(client, qr=False):
    if await client.is_user_authorized():
        return
    try:
        if qr:
            for _ in range(3):
                login = await client.qr_login()
                code = qrcode.QRCode(border=2)
                code.add_data(login.url)
                code.print_ascii(out=sys.stdout, invert=True)
                print(
                    "Escanea en Telegram → Ajustes → Dispositivos → Vincular dispositivo"
                )
                try:
                    await login.wait()
                    return
                except TimeoutError:
                    print("QR caducado")
            raise TelegramInputError("Vuelve a iniciar la vinculación")
        phone = (await prompt("Teléfono con prefijo internacional > ")).strip()
        sent = await client.send_code_request(phone)
        for _ in range(3):
            try:
                await client.sign_in(
                    phone=phone,
                    code=(await prompt("Código de Telegram > ", secret=True)).strip(),
                    phone_code_hash=sent.phone_code_hash,
                )
                return
            except errors.PhoneCodeInvalidError:
                print("Código incorrecto")
            except errors.PhoneCodeExpiredError:
                raise TelegramInputError(
                    "Código caducado. Ejecuta login de nuevo"
                ) from None
        raise TelegramInputError("Demasiados intentos")
    except errors.SessionPasswordNeededError:
        for _ in range(3):
            try:
                await client.sign_in(
                    password=(
                        await prompt("Contraseña 2FA de Telegram > ", secret=True)
                    )
                )
                return
            except errors.PasswordHashInvalidError:
                print("Contraseña incorrecta")
        raise TelegramInputError("Demasiados intentos de segundo factor")


def bind(db, account):
    owner = meta(db, "owner")
    if owner and owner != str(account):
        raise TelegramInputError(
            "La cuenta no coincide con la vinculada a esta instalación. Ejecuta logout"
        )
    if not owner:
        with db:
            set_meta(db, "owner", account)


def cooldown(db, exc):
    seconds = max(1, int(exc.seconds)) + 1
    with db:
        set_meta(
            db,
            "wait_until",
            max(int(meta(db, "wait_until", 0)), int(time.time()) + seconds),
        )
    print(f"Telegram solicita una pausa de {seconds} s", flush=True)


@asynccontextmanager
async def connect(root, db, action, qr=False):
    config = root / "telegram.json"
    if not config.exists():
        if action != "login":
            raise LoginRequired("Primero ejecuta login")
        try:
            api_id = int((await prompt("Telegram API ID > ")).strip())
        except ValueError:
            raise TelegramInputError(
                "El API ID debe ser un número entero positivo"
            ) from None
        api_hash = (await prompt("Telegram API hash > ", secret=True)).strip()
        if (
            api_id <= 0
            or len(api_hash) != 32
            or not all(c in "0123456789abcdefABCDEF" for c in api_hash)
        ):
            raise TelegramInputError("API ID o hash incorrecto")
        config.write_text(json.dumps({"api_id": api_id, "api_hash": api_hash}))
    credentials = json.loads(config.read_text())
    client = TelegramClient(
        str(root / "telegram"),
        **credentials,
        device_model="TGVault",
        flood_sleep_threshold=0,
        request_retries=2,
        raise_last_call_error=True,
        receive_updates=action == "login" and qr,
    )
    try:
        wait = int(meta(db, "wait_until", 0)) - time.time()
        if wait > 0:
            if action != "serve":
                raise TelegramInputError(
                    "Hay una pausa activa. Consulta status antes de reconectar"
                )
            print(
                f"Reconexión aplazada {int(wait) + 1} segundos por Telegram", flush=True
            )
            await asyncio.sleep(wait)
        await client.connect()
        if action == "logout":
            if not await client.log_out():
                raise TelegramInputError(
                    "No se pudo cerrar la sesión. Revisa Dispositivos en Telegram"
                )
            yield None
            return
        if action == "login":
            await authenticate(client, qr)
        me = await client.get_me()
        if not me or me.bot:
            raise LoginRequired("Se necesita una sesión de usuario. Ejecuta login")
        if not meta(db, "owner"):
            if action != "login":
                raise LoginRequired("Vincula la cuenta mediante login")
            if db.execute("SELECT 1 FROM td_parts WHERE legacy=1 LIMIT 1").fetchone():
                print(
                    "Se ha importado un índice de T-Drive. Debes usar la cuenta original."
                )
                suffix = (me.phone or "")[-4:]
                if (
                    await prompt(f"¿Vincular la cuenta terminada en {suffix}? [s/N] ")
                ).strip().lower() != "s":
                    await client.log_out()
                    raise TelegramInputError("Vinculación cancelada")
        bind(db, me.id)
        yield Telegram(client, me.id, db)
    except WAITS as exc:
        cooldown(db, exc)
        raise
    except errors.ApiIdInvalidError:
        config.unlink(missing_ok=True)
        raise TelegramInputError(
            "Credenciales API rechazadas. Ejecuta login para corregirlas"
        ) from None
    finally:
        await client.disconnect()


class Telegram:
    def __init__(self, client, owner, db):
        self.client, self.owner, self.db = client, owner, db
        self.lock = asyncio.Lock()

    @asynccontextmanager
    async def transfer(self):
        async with self.lock:
            if time.time() < int(meta(self.db, "wait_until", 0)):
                raise TimeoutError("Pausa de Telegram")
            try:
                yield
            except WAITS as exc:
                cooldown(self.db, exc)
                raise

    async def send(self, payload, local):
        async with self.transfer():
            data = io.BytesIO(payload)
            data.name = local + ".td"
            msg = await self.client.send_file(
                "me",
                data,
                force_document=True,
                part_size_kb=512,
                allow_cache=False,
                silent=True,
            )
            if not msg or not msg.document or msg.document.size != len(payload):
                raise OSError("Telegram no confirmó el tamaño")
            return msg.id, msg.document.id

    async def resolve(self, part):
        msg = await self.client.get_messages("me", ids=part["message"])
        if not msg or msg.chat_id != self.owner or not msg.file:
            raise FileNotFoundError("Mensaje ausente en Mensajes guardados")
        if part["legacy"]:
            if msg.file.size != part["size"]:
                raise OSError("El archivo de T-Drive no coincide en tamaño")
        elif (
            not msg.document
            or msg.document.id != part["document"]
            or msg.document.size != part["size"] + 28
        ):
            raise OSError("El documento de Telegram ha cambiado")
        return msg

    async def download(self, part):
        async with self.transfer():
            msg = await self.resolve(part)
            return await self.client.download_media(msg, file=bytes)

    async def legacy(self, part, start, end):
        async with self.transfer():
            msg = await self.resolve(part)
        block = 512 * 1024
        offset = start // block * block
        async with self.client.iter_download(
            msg.media, offset=offset, request_size=block
        ) as stream:
            iterator = aiter(stream)
            while offset < end:
                async with self.transfer():
                    data = await anext(iterator, None)
                if not data:
                    raise OSError("Documento incompleto")
                yield bytes(data[max(0, start - offset) : end - offset])
                offset += len(data)

    async def purge(self):
        rows = self.db.execute(
            "SELECT * FROM td_retired WHERE removed<unixepoch()-604800"
        ).fetchall()
        for row in rows:
            async with self.transfer():
                msg = await self.client.get_messages("me", ids=row["message"])
                if msg:
                    if (
                        msg.chat_id != self.owner
                        or not msg.document
                        or msg.document.id != row["document"]
                        or self.db.execute(
                            "SELECT 1 FROM td_parts WHERE message=?", (msg.id,)
                        ).fetchone()
                    ):
                        raise ValueError(
                            "Se ha cancelado la purga por una referencia inesperada"
                        )
                    await self.client.delete_messages("me", [msg.id])
                with self.db:
                    self.db.execute(
                        "DELETE FROM td_retired WHERE message=?", (row["message"],)
                    )
            await asyncio.sleep(2)
        print(f"Bloques retirados procesados: {len(rows)}")


async def upload_one(gw):
    db = gw.db
    if int(meta(db, "wait_until", 0)) > time.time():
        return False
    part = db.execute("""SELECT * FROM td_parts WHERE local IS NOT NULL AND retry<=unixepoch()
                          ORDER BY rowid LIMIT 1""").fetchone()
    if not part:
        return False
    path = gw.spool / part["local"]
    try:
        payload = await asyncio.to_thread(path.read_bytes)
        gw.decrypt(part, payload)
        message, document = await gw.remote.send(payload, part["local"])
    except Exception as exc:
        delay = min(3600, 15 * 2 ** min(8, part["attempts"]))
        retry = max(int(time.time()) + delay, int(meta(db, "wait_until", 0)))
        with db:
            db.execute(
                """UPDATE td_parts SET attempts=attempts+1,retry=?,error=?
                WHERE local=?""",
                (retry, type(exc).__name__, part["local"]),
            )
        if isinstance(exc, AUTH_ERRORS):
            raise
        print(
            f"Envío pendiente ({type(exc).__name__}). Se reintentará automáticamente",
            flush=True,
        )
        return True
    with db:
        changed = db.execute(
            """UPDATE td_parts SET local=NULL,message=?,document=?,error=NULL,
            retry=0 WHERE local=?""",
            (message, document, part["local"]),
        ).rowcount
        if not changed:
            db.execute(
                "INSERT OR IGNORE INTO td_retired VALUES(?,?,unixepoch())",
                (message, document),
            )
    path.unlink(missing_ok=True)
    return True


async def worker(gw):
    while gw.remote.client.is_connected():
        sent = await upload_one(gw)
        await asyncio.sleep(2 if sent else 1)
