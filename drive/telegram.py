import asyncio
import hashlib
import io
import json
import secrets
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import qrcode
from telethon import TelegramClient, errors, functions, helpers, types

from .backup import (
    DISK_THRESHOLD,
    SQLITE,
    decrypt_index,
    empty_index,
    file_hash,
    index_marker,
    install_index,
    read_master_key,
    recovery_header,
    snapshot,
)
from .catalog import DB_NAME, OLD_DB, meta, set_meta
from .console import prompt
from .database import DB_ERRORS
from .gateway import sha
from .indexes import (
    DEFAULT,
    compatible,
    describe,
    filename,
    referenced_elsewhere,
    remember,
    unchanged,
)
from .integrity import Mismatch, Unavailable, compare, file_hashes
from .transfers import current_download

PACKET = 512 * 1024
UPLOAD_REQUESTS = 4
BACKUP_NAMES = (DB_NAME + ".tgv", OLD_DB + ".tgv")
WAITS = (errors.FloodWaitError, errors.FloodPremiumWaitError, errors.SlowModeWaitError)
AUTH_ERRORS = (errors.UnauthorizedError, errors.AuthKeyError, errors.AuthKeyNotFound)
EXPIRED = (
    errors.FileReferenceExpiredError,
    errors.FilerefUpgradeNeededError,
    errors.FileReferenceInvalidError,
)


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


async def recover_index(root, db, client, owner):
    messages = await client.get_messages(
        "me", search="TGVault", filter=types.InputMessagesFilterDocument, limit=None
    )
    copies = [msg for msg in messages if compatible(msg, owner)]
    if not copies:
        return
    print("Bases de datos de TGVault en Mensajes guardados")
    for i, msg in enumerate(copies, 1):
        date = (msg.edit_date or msg.date).astimezone()
        print(f"{i}. {msg.file.name} - {date:%d/%m/%Y %H:%M} - mensaje {msg.id}")
    choice = 1
    if len(copies) > 1:
        answer = (
            await prompt("Número de copia o NUEVA para empezar de cero > ")
        ).strip()
        if answer == "NUEVA":
            return
        if not answer.isdecimal() or not 1 <= int(answer) <= len(copies):
            raise TelegramInputError("Restauración cancelada")
        choice = int(answer)
    msg = copies[choice - 1]
    if msg.file.name == OLD_DB + ".tgv":
        print(f"Si restauras esta copia, se convertirá a {DB_NAME}.")
    payload = None
    length = 0
    archive = root / "restore.tgv"
    print("Detén la instalación anterior antes de restaurar la base de datos.")
    while True:
        answer = (
            await prompt(
                "RESTAURAR para recuperar la copia, NUEVA para empezar de cero o Intro para cancelar > "
            )
        ).strip()
        if answer == "NUEVA":
            return
        if not answer:
            raise TelegramInputError("Restauración cancelada")
        try:
            if answer in ("RESTAURAR", "WEB"):
                if not empty_index(db):
                    raise TelegramInputError("No se pudo preparar la restauración")
                if msg.document.size >= DISK_THRESHOLD:
                    await client.download_media(msg, file=str(archive))
                    if archive.stat().st_size != msg.document.size:
                        raise TelegramInputError(
                            "Descarga de la base de datos incompleta"
                        )
                    digest = await asyncio.to_thread(file_hash, archive)
                    with archive.open("rb") as f:
                        if f.read(len(SQLITE)) == SQLITE:
                            key, plain = None, archive
                            break
                else:
                    payload = await client.download_media(msg, file=bytes)
                    if not payload or len(payload) != msg.document.size:
                        raise TelegramInputError("No se pudo preparar la restauración")
                    digest = sha(payload)
                    if payload.startswith(SQLITE):
                        key, plain = None, payload
                        break
                    archive.write_bytes(payload)
                with db:
                    set_meta(
                        db,
                        "restore_pending",
                        json.dumps(
                            [
                                msg.id,
                                msg.raw_text,
                                int((msg.edit_date or msg.date).timestamp()),
                                digest,
                            ]
                        ),
                    )
                print("Abre Ajustes → Preferencias para recuperar la base de datos.")
                return
            path = Path(answer.strip("\"'")).expanduser()
            key = await read_master_key(path)
        except OSError:
            print(
                "No se pudo leer la clave de recuperación. Comprueba la ruta y el archivo."
            )
            continue
        except ValueError as exc:
            raise TelegramInputError(str(exc)) from None
        if payload is None:
            if msg.document.size >= DISK_THRESHOLD:
                await client.download_media(msg, file=str(archive))
                if archive.stat().st_size != msg.document.size:
                    raise TelegramInputError("Descarga de la base de datos incompleta")
                digest = await asyncio.to_thread(file_hash, archive)
                payload, length = await asyncio.to_thread(recovery_header, archive)
            else:
                payload = await client.download_media(msg, file=bytes)
                if not payload or len(payload) != msg.document.size:
                    raise TelegramInputError("Descarga de la base de datos incompleta")
                digest = sha(payload)
        try:
            plain = decrypt_index(payload, key)
            break
        except ValueError as exc:
            print(exc)
    try:
        install_index(root, db, plain, key, msg, digest, archive=archive, length=length)
        remember(db, msg)
        if plain is archive or length:
            archive.unlink(missing_ok=True)
    except ValueError as exc:
        raise TelegramInputError(str(exc)) from None
    except (*DB_ERRORS, OSError):
        raise TelegramInputError(
            "No se pudo instalar la base de datos. Revisa el disco y los permisos"
        ) from None
    print("Base de datos restaurada. Recarga la página si ya está abierta.", flush=True)


@asynccontextmanager
async def connect(root, db, action, qr=False):
    shared = root.parent.parent / "instance" if root.parent.name == "catalogs" else root
    config = shared / "telegram.json"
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
        str(shared / "telegram"),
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
                    "Se ha importado una base de datos de T-Drive. Debes usar la cuenta original."
                )
                suffix = (me.phone or "")[-4:]
                if (
                    await prompt(f"¿Vincular la cuenta terminada en {suffix}? [s/N] ")
                ).strip().lower() != "s":
                    await client.log_out()
                    raise TelegramInputError("Vinculación cancelada")
            elif empty_index(db) and not meta(db, "restore_pending"):
                await recover_index(root, db, client, me.id)
        bind(db, me.id)
        remote = Telegram(client, me.id, db)
        remote.premium = (
            bool(me.premium) if getattr(me, "premium", None) is not None else None
        )
        yield remote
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


def meta_for_part(db, part):
    row = db.execute(
        "SELECT mode FROM td_formats WHERE key=?", (part["key"],)
    ).fetchone()
    if not row:
        raise ValueError("Formato desconocido")
    return row[0]


class Telegram:
    def __init__(self, client, owner, db):
        self.client, self.owner, self.db = client, owner, db
        self.lock = asyncio.Lock()
        self.sending = None
        self.upload_requests = UPLOAD_REQUESTS
        self.downloads = asyncio.Semaphore(2)
        self.requests = asyncio.Lock()
        self.next_read = self.spacing = 0.0
        self.paused_until = 0
        self.sent_document = None
        self.hash_cache = {}

    @asynccontextmanager
    async def transfer(self, *, reading=False):
        async with self.downloads if reading else self.lock:
            if time.time() < int(meta(self.db, "wait_until", 0)):
                raise TimeoutError("Pausa de Telegram")
            try:
                yield
            except WAITS as exc:
                self.pause(exc)
                raise

    def pause(self, exc):
        cooldown(self.db, exc)
        self.paused_until = int(meta(self.db, "wait_until"))

    async def find_sent(self, pending):
        local = pending["local"]
        messages = await self.client.get_messages(
            "me", search=local, limit=5, filter=types.InputMessagesFilterDocument
        )
        for msg in messages:
            if (
                msg.chat_id == self.owner
                and msg.document
                and msg.file
                and msg.file.name == local + ".td"
                and msg.document.size == pending["size"]
            ):
                payload = await self.client.download_media(msg, file=bytes)
                if not payload or sha(payload) != pending["digest"]:
                    raise OSError("El bloque recuperado no coincide")
                return msg.id, msg.document.id

    def check_wait(self):
        if self.paused_until > time.time():
            raise TimeoutError("Pausa de Telegram")

    async def upload(self, payload, local):
        name = local + ".td"
        if len(payload) <= 10 * 1024**2:
            stream = io.BytesIO(payload)
            stream.name = name
            return await self.client.upload_file(stream, part_size_kb=512)

        file_id = helpers.generate_random_long()
        count = (len(payload) + PACKET - 1) // PACKET
        missing = set(range(count))
        accepted = 0

        async def submit():
            nonlocal accepted, wait
            for index in pending:
                if wait:
                    return
                self.check_wait()
                packet = payload[index * PACKET : (index + 1) * PACKET]
                try:
                    ok = await self.client(
                        functions.upload.SaveBigFilePartRequest(
                            file_id, index, count, packet
                        )
                    )
                except WAITS as exc:
                    self.pause(exc)
                    wait = exc
                    return
                if not ok:
                    raise OSError("Telegram rechazó una parte")
                missing.remove(index)
                accepted += len(packet)
                self.sending = (local, accepted)

        # Una pausa corta no invalida las partes ya aceptadas con este file_id.
        for attempt in range(3):
            wait = None
            pending = iter(sorted(missing))
            jobs = [asyncio.create_task(submit()) for _ in range(self.upload_requests)]
            try:
                await asyncio.gather(*jobs)
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
            if not wait:
                break
            self.upload_requests = max(1, self.upload_requests // 2)
            if attempt == 2 or self.paused_until - time.time() > 30:
                raise TimeoutError("Pausa de Telegram") from wait
            while (delay := self.paused_until - time.time()) > 0:
                await asyncio.sleep(delay)
        return types.InputFileBig(file_id, count, name)

    async def send(self, payload, local):
        async with self.transfer():
            pending = self.db.execute(
                "SELECT * FROM td_outbox WHERE local=?", (local,)
            ).fetchone()
            if pending:
                saved = await self.find_sent(pending)
                if saved:
                    return saved
            self.sending = (local, 0)
            try:
                uploaded = await self.upload(payload, local)
            finally:
                self.sending = None
            self.check_wait()
            media = types.InputMediaUploadedDocument(
                uploaded,
                "application/octet-stream",
                [types.DocumentAttributeFilename(local + ".td")],
                force_file=True,
            )
            # El identificador de Telegram debe sobrevivir incluso a un cierre
            # entre la entrega del mensaje y la confirmación en SQLite.
            request_id = int.from_bytes(
                hashlib.sha256(local.encode()).digest()[:8], "little", signed=True
            )
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO td_outbox VALUES(?,?,?,unixepoch())",
                    (local, len(payload), sha(payload)),
                )
            result = await self.client(
                functions.messages.SendMediaRequest(
                    types.InputPeerSelf(), media, "", random_id=request_id, silent=True
                )
            )
            if isinstance(result, types.UpdateShortSentMessage):
                doc = getattr(result.media, "document", None)
                if doc and doc.size == len(payload):
                    self.sent_document = doc
                    return result.id, doc.id
            for update in getattr(result, "updates", ()):
                if isinstance(update, types.UpdateNewMessage):
                    msg = update.message
                    if (
                        msg.chat_id == self.owner
                        and msg.document
                        and msg.file
                        and msg.file.name == local + ".td"
                        and msg.document.size == len(payload)
                    ):
                        self.sent_document = msg.document
                        return msg.id, msg.document.id
            raise OSError("Telegram no confirmó el bloque")

    async def save_index(self, payload):
        async with self.transfer():
            marker = meta(self.db, "index_id")
            caption = "TGVault - " + marker
            message = meta(self.db, "index_message")
            name = filename(meta(self.db, "index_name", DEFAULT))
            if message:
                msg = await self.client.get_messages("me", ids=int(message))
                if not msg or msg.id != int(message):
                    raise TelegramInputError("No se encuentra la copia vinculada")
            else:
                # Tras restaurar la base de datos o perder la respuesta del primer envío.
                matches = await self.client.get_messages("me", search=marker, limit=2)
                if len(matches) > 1:
                    raise TelegramInputError(
                        "Hay varias copias de la base de datos en Telegram"
                    )
                msg = matches[0] if matches else None
            if meta(self.db, "index_sync", "1") != "1":
                return
            if isinstance(payload, Path):
                file = str(payload)
                size = payload.stat().st_size
            else:
                file = io.BytesIO(payload)
                file.name = name
                size = len(payload)
            if msg:
                if (
                    msg.chat_id != self.owner
                    or index_marker(msg.raw_text) != marker
                    or not msg.document
                    or not compatible(msg, self.owner)
                    or (
                        meta(self.db, "index_document")
                        and str(msg.document.id) != meta(self.db, "index_document")
                    )
                    or (
                        meta(self.db, "index_remote_name")
                        and msg.file.name != meta(self.db, "index_remote_name")
                    )
                ):
                    raise TelegramInputError(
                        "El mensaje de la base de datos ha cambiado"
                    )
                restored = meta(self.db, "index_restore")
                if not message and not restored:
                    restored = meta(self.db, "index_sending")
                if not restored and not meta(self.db, "index_document"):
                    stamp = int(meta(self.db, "index_time", 0))
                    date = getattr(msg, "edit_date", None) or getattr(msg, "date", None)
                    if not message or (stamp and date and date.timestamp() > stamp):
                        raise TelegramInputError(
                            "Se necesita confirmar la copia de Telegram"
                        )
                if restored:
                    if msg.document.size < DISK_THRESHOLD:
                        current = sha(
                            await self.client.download_media(msg, file=bytes) or b""
                        )
                    else:
                        with tempfile.TemporaryFile() as original:
                            await self.client.download_media(msg, file=original)
                            original.seek(0)
                            current = hashlib.file_digest(
                                original, "sha256"
                            ).hexdigest()
                    if current != restored:
                        raise TelegramInputError(
                            "La copia de Telegram es distinta de la restaurada"
                        )
                    with self.db:
                        set_meta(self.db, "index_message", msg.id)
                    if meta(self.db, "index_sync", "1") != "1":
                        return
                # La subida puede tardar. Comprueba de nuevo el documento justo antes de editarlo.
                if getattr(type(self.client), "upload_file", None):
                    record = describe(msg)
                    file = await self.client.upload_file(
                        file, file_name=name, file_size=size
                    )
                    await unchanged(self.client, self.owner, record)
                saved = await self.client.edit_message(
                    "me", msg.id, text=caption, file=file, force_document=True
                )
            else:
                # Si se pierde la respuesta, solo se puede retomar el adjunto que enviamos.
                digest = (
                    await asyncio.to_thread(file_hash, payload)
                    if isinstance(payload, Path)
                    else sha(payload)
                )
                with self.db:
                    set_meta(self.db, "index_sending", digest)
                saved = await self.client.send_file(
                    "me", file, caption=caption, force_document=True, silent=True
                )
            if not saved or not saved.document or saved.document.size != size:
                raise OSError("Telegram no confirmó la base de datos")
            if msg and msg.id != saved.id:
                raise TelegramInputError("El mensaje de la copia ha cambiado")
            with self.db:
                set_meta(self.db, "index_remote_name", name)
                set_meta(self.db, "index_size", size)
                if isinstance(getattr(saved.document, "id", None), int):
                    set_meta(self.db, "index_document", saved.document.id)
            return saved.id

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
            or msg.document.size
            != part["size"] + (28 if meta_for_part(self.db, part) == "inherited" else 0)
        ):
            raise Mismatch()
        return msg

    @asynccontextmanager
    async def read_request(self):
        async with self.requests:
            while True:
                delay = max(
                    self.paused_until - time.time(), self.next_read - time.monotonic()
                )
                if delay <= 0:
                    break
                await asyncio.sleep(delay)
            self.next_read = time.monotonic() + self.spacing
            yield

    async def check_upload(self, message, document, payload, digest):
        async with self.transfer(reading=True):
            doc, self.sent_document = self.sent_document, None
            for attempt in range(2):
                msg = None
                if not doc or doc.id != document or not doc.file_reference:
                    msg = await self.client.get_messages("me", ids=message)
                    if not msg or msg.chat_id != self.owner or not msg.document:
                        raise FileNotFoundError("Mensaje ausente en Mensajes guardados")
                    doc = msg.document
                if doc.id != document or doc.size != len(payload):
                    raise Mismatch()
                try:
                    spans = await file_hashes(self, doc, 0, len(payload))
                    if spans:
                        await asyncio.to_thread(compare, spans, payload)
                        self.remember(doc, spans, digest)
                        return "sha256"
                    # Cuando faltan intervalos, se compara el documento con la copia local.
                    async with self.read_request():
                        saved = await self.client.download_media(msg or doc, file=bytes)
                    if saved != payload:
                        raise Mismatch()
                    return "bytes"
                except EXPIRED:
                    if attempt:
                        raise
                    doc = None

    def remember(self, doc, spans, digest):
        if len(self.hash_cache) >= 16:
            self.hash_cache.pop(next(iter(self.hash_cache)))
        self.hash_cache[doc.id] = (time.monotonic() + 120, spans, digest)

    async def check_part(self, gw, part):
        async with self.transfer(reading=True):
            for attempt in range(2):
                msg = await self.resolve(part)
                try:
                    spans = await file_hashes(self, msg.document, 0, msg.document.size)
                    break
                except EXPIRED:
                    if attempt:
                        raise
            if len(spans) == 1 and msg.document.size == part["size"]:
                if spans[0].hash.hex() != part["digest"]:
                    raise Mismatch()
                return
            cached = self.hash_cache.get(msg.document.id)
            if (
                cached
                and cached[0] > time.monotonic()
                and cached[2] == part["digest"]
                and spans
                and cached[1] == spans
            ):
                return
        payload = await self.download(part, hashes=spans)
        await gw.verify(part, payload)
        if spans:
            self.remember(msg.document, spans, part["digest"])

    async def download(self, part, *, hashes=None):
        async with self.transfer(reading=True):
            progress = current_download.get()
            target = bytearray()
            check = hashes is not None or meta(self.db, "verify_download", "1") == "1"
            for attempt in range(3):
                self.check_wait()
                doc = None
                try:
                    msg = await self.resolve(part)
                    doc = getattr(msg, "document", None)
                    spans = ()
                    if check and doc:
                        cached = self.hash_cache.get(doc.id)
                        if hashes is not None:
                            spans = hashes
                        elif cached and cached[0] > time.monotonic():
                            spans = cached[1]
                        else:
                            spans = await file_hashes(self, doc, 0, msg.file.size)
                    if msg.file.size <= PACKET:
                        async with self.read_request():
                            result = await self.client.download_media(msg, file=bytes)
                        if not result or len(result) != msg.file.size:
                            raise OSError("Documento incompleto")
                        if progress:
                            progress.receiving(part["size"] - progress.overhead)
                    else:
                        await self.read_document(msg, target, progress)
                        result = target
                    if spans:
                        await asyncio.to_thread(compare, spans, result)
                    return result
                except Mismatch:
                    if doc is None:
                        raise
                    self.hash_cache.pop(doc.id, None)
                    if attempt:
                        raise
                    target.clear()
                    hashes = None
                    if progress:
                        progress.received = max(
                            0, progress.received - (part["size"] - progress.overhead)
                        )
                except (
                    *EXPIRED,
                    ConnectionError,
                    TimeoutError,
                    errors.TimedOutError,
                ):
                    if attempt == 2:
                        raise
                    self.check_wait()
                    if progress:
                        progress.state = "retrying"
                    await asyncio.sleep(0.5 * 2**attempt)
                    if progress:
                        progress.state = "downloading"

    async def read_document(self, msg, target, progress):
        size = msg.file.size
        # Tras un corte solo se repite la petición incompleta. La referencia
        # se renueva volviendo a resolver el mismo mensaje y documento.
        for attempt in range(3):
            offset = len(target)
            try:
                async with self.client.iter_download(
                    msg.media,
                    offset=offset,
                    limit=(size - offset + PACKET - 1) // PACKET,
                    stride=PACKET,
                    request_size=PACKET,
                ) as stream:
                    chunks = aiter(stream)
                    while offset < size:
                        async with self.read_request():
                            packet = await anext(chunks, None)
                        if not packet or len(packet) != min(PACKET, size - offset):
                            raise OSError("Documento incompleto")
                        target.extend(packet)
                        if progress:
                            progress.receiving(
                                len(packet) - (progress.overhead if not offset else 0)
                            )
                        offset += len(packet)
                return
            except WAITS as exc:
                if attempt == 2:
                    raise
                self.pause(exc)
                self.spacing = min(1.0, max(0.125, self.spacing * 1.5))
                if progress:
                    progress.state = "retrying"
                while (delay := self.paused_until - time.time()) > 0:
                    await asyncio.sleep(delay)
                if progress:
                    progress.state = "downloading"

    async def legacy(self, part, start, end, *, manual=False):
        async with self.transfer(reading=True):
            msg = await self.resolve(part)
        if (manual or meta(self.db, "verify_download", "1") == "1") and getattr(
            msg, "document", None
        ):
            while start < end:
                # T-Drive guardaba documentos enteros. Solo amplía el rango a
                # los segmentos necesarios para comprobar la siguiente ventana.
                for attempt in range(2):
                    try:
                        async with self.transfer(reading=True):
                            if attempt:
                                msg = await self.resolve(part)
                            stop = min(start + PACKET, end)
                            spans = await file_hashes(self, msg.document, start, stop)
                        if spans:
                            first = spans[0].offset
                            last = spans[-1].offset + spans[-1].limit
                            body = bytearray()
                            async for chunk in self.legacy_bytes(msg, first, last):
                                body.extend(chunk)
                            await asyncio.to_thread(compare, spans, body, first)
                            stop = min(last, end)
                            yield bytes(body[start - first : stop - first])
                            del body
                            start = stop
                        elif manual:
                            raise Unavailable()
                        else:
                            async for chunk in self.legacy_bytes(msg, start, stop):
                                start += len(chunk)
                                yield chunk
                        break
                    except (Mismatch, *EXPIRED):
                        if attempt:
                            raise
            return
        if manual:
            raise Unavailable()
        async for chunk in self.legacy_bytes(msg, start, end):
            yield chunk

    async def legacy_bytes(self, msg, start, end):
        block = PACKET
        offset = start // block * block
        async with self.client.iter_download(
            msg.media, offset=offset, request_size=block
        ) as stream:
            iterator = aiter(stream)
            while offset < end:
                async with self.transfer(reading=True), self.read_request():
                    data = await anext(iterator, None)
                if not data:
                    raise OSError("Documento incompleto")
                yield bytes(data[max(0, start - offset) : end - offset])
                offset += len(data)

    async def purge(self):
        # Una cancelación también puede llegar mientras falta la confirmación.
        while (
            pending
            := self.db.execute("""SELECT * FROM td_outbox o WHERE started<unixepoch()-604800
            AND NOT EXISTS (SELECT 1 FROM td_parts p WHERE p.local=o.local) LIMIT 1""").fetchone()
        ):
            async with self.transfer():
                saved = await self.find_sent(pending)
            with self.db:
                if saved:
                    self.db.execute(
                        "INSERT OR IGNORE INTO td_retired VALUES(?,?,?)",
                        (*saved, pending["started"]),
                    )
                self.db.execute(
                    "DELETE FROM td_outbox WHERE local=?", (pending["local"],)
                )
        count = 0
        while row := self.db.execute(
            "SELECT * FROM td_retired WHERE removed<unixepoch()-604800 LIMIT 1"
        ).fetchone():
            count += 1
            async with self.transfer():
                msg = await self.client.get_messages("me", ids=row["message"])
                if msg:
                    if (
                        msg.chat_id != self.owner
                        or not msg.document
                        or msg.document.id != row["document"]
                        or index_marker(getattr(msg, "raw_text", None))
                        or referenced_elsewhere(self.db, msg.id)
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
        print(f"Bloques retirados procesados: {count}")


async def upload_one(gw):
    db = gw.db
    if int(meta(db, "wait_until", 0)) > time.time():
        return False
    part = db.execute("""SELECT * FROM td_parts WHERE local IS NOT NULL AND retry<=unixepoch()
                          ORDER BY retry LIMIT 1""").fetchone()
    if not part:
        return False
    path = gw.spool / part["local"]
    try:
        try:
            payload = await asyncio.to_thread(path.read_bytes)
            await gw.verify(part, payload)
        except (FileNotFoundError, ValueError):
            with db:
                db.execute(
                    "UPDATE td_parts SET error='Corrupt',retry=? WHERE local=?",
                    (2**63 - 1, part["local"]),
                )
            return True
        # En Estándar la base de datos basta para representar un archivo vacío.
        if not payload:
            with db:
                db.execute(
                    "UPDATE td_parts SET local=NULL WHERE local=?", (part["local"],)
                )
            path.unlink(missing_ok=True)
            return True
        check = meta(db, "verify_upload", "1") == "1" or part["message"] is not None
        if part["message"] is not None:
            message, document = part["message"], part["document"]
        else:
            message, document = await gw.remote.send(payload, part["local"])
        if check and isinstance(gw.remote, Telegram):
            # Una interrupción durante la verificación solo debe repetir la lectura.
            with db:
                db.execute("DELETE FROM td_outbox WHERE local=?", (part["local"],))
                changed = db.execute(
                    "UPDATE td_parts SET message=?,document=? WHERE local=?",
                    (message, document, part["local"]),
                ).rowcount
                if not changed:
                    db.execute(
                        "INSERT OR IGNORE INTO td_retired VALUES(?,?,unixepoch())",
                        (message, document),
                    )
            if not changed:
                path.unlink(missing_ok=True)
                return True
            method = await gw.remote.check_upload(
                message, document, payload, part["digest"]
            )
            gw.integrity.confirmed(part, document, method)
    except Exception as exc:
        delay = min(3600, 15 * 2 ** min(8, part["attempts"]))
        retry = max(int(time.time()) + delay, int(meta(db, "wait_until", 0)))
        if isinstance(exc, Mismatch) and part["attempts"] >= 2:
            retry = 2**63 - 1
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
        db.execute("DELETE FROM td_outbox WHERE local=?", (part["local"],))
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


async def sync_index(gw):
    async with gw.policy_lock:
        if not meta(gw.db, "restore_pending"):
            await save_snapshot(gw)


async def save_snapshot(gw):
    db = gw.db
    if (
        meta(db, "index_sync", "1") != "1"
        or int(meta(db, "wait_until", 0)) > time.time()
    ):
        return
    if not meta(db, "index_id"):
        with db:
            set_meta(db, "index_id", secrets.token_hex(16))
    revision = meta(db, "index_dirty")
    with tempfile.TemporaryDirectory(dir=gw.spool.parent) as tmp:
        target = Path(tmp) / filename(meta(db, "index_name", DEFAULT))
        copy = await asyncio.to_thread(
            snapshot, gw.spool.parent, meta(db, "index_digest"), target
        )
        if not copy:
            if (
                revision
                and not db.execute(
                    "SELECT 1 FROM td_parts WHERE local IS NOT NULL LIMIT 1"
                ).fetchone()
            ):
                with db:
                    db.execute(
                        "DELETE FROM td_meta WHERE name='index_dirty' AND value=?",
                        (revision,),
                    )
            return
        digest, payload = copy
        message = await gw.remote.save_index(payload)
    if message:
        with db:
            set_meta(db, "index_message", message)
            set_meta(db, "index_digest", digest)
            set_meta(db, "index_mode", meta(db, "mode", "standard"))
            set_meta(db, "index_time", int(time.time()))
            db.execute(
                "DELETE FROM td_meta WHERE name='index_dirty' AND value=?", (revision,)
            )
            db.execute(
                "DELETE FROM td_meta WHERE name IN ('index_restore','index_error','index_sending')"
            )


async def worker(gw):
    last = -1
    retry = 0
    while gw.remote.client.is_connected():
        gw.queued.clear()
        sent = await upload_one(gw)
        if (
            not sent
            and time.monotonic() >= retry
            and last != gw.db.total_changes
            and time.time() >= int(meta(gw.db, "wait_until", 0))
        ):
            changes = gw.db.total_changes
            try:
                await sync_index(gw)
            except AUTH_ERRORS:
                raise
            except TelegramInputError as exc:
                with gw.db:
                    set_meta(gw.db, "index_error", exc)
                print(f"Base de datos sin sincronizar. {exc}.", flush=True)
                last = gw.db.total_changes
                retry = time.monotonic() + 60
            except (OSError, *DB_ERRORS, errors.RPCError, ValueError) as exc:
                if not isinstance(exc, DB_ERRORS):
                    with gw.db:
                        set_meta(
                            gw.db,
                            "index_error",
                            "offline"
                            if isinstance(exc, (OSError, errors.RPCError))
                            else "conflictDB",
                        )
                print(
                    f"Copia pendiente ({type(exc).__name__}). Se reintentará automáticamente.",
                    flush=True,
                )
                retry = time.monotonic() + 60
            else:
                last = changes
                retry = time.monotonic() + 30
        if not sent:
            try:
                await asyncio.wait_for(gw.queued.wait(), 1)
            except TimeoutError:
                pass
