import asyncio
import base64
import io
import json
import re
import time
from contextlib import suppress

import qrcode
from qrcode.image.pure import PyPNGImage
from telethon import TelegramClient, errors

from .bootstrap import atomic
from .catalog import meta
from .telegram import WAITS, cooldown


class Link:
    def __init__(self, root, db):
        self.root = root
        self.db = db
        self.path = root / "telegram.json"
        self.client = self.task = self.account = None
        self.pending = None
        self.qr = ""
        self.stage = "api" if not self.path.exists() else "link"
        self.error = None

    def state(self):
        return {
            "stage": self.stage,
            "qr": self.qr,
            "account": self.account.first_name if self.account else "",
            "suffix": (self.account.phone or "")[-4:] if self.account else "",
            "error": self.error,
            "wait": max(0, int(meta(self.db, "wait_until", 0)) - int(time.time())),
        }

    async def cancel(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None
        self.pending = None
        self.qr = ""
        self.error = None
        if not self.account:
            self.stage = "link" if self.path.is_file() else "api"

    async def close(self):
        await self.cancel()
        if self.client:
            await self.client.disconnect()
            self.client = None

    async def connect(self):
        if not self.client:
            cfg = json.loads(self.path.read_bytes())
            self.client = TelegramClient(
                str(self.root / "telegram"),
                **cfg,
                device_model="TGVault",
                flood_sleep_threshold=0,
                request_retries=1,
                connection_retries=1,
                raise_last_call_error=True,
            )
        if not self.client.is_connected():
            await self.client.connect()
        if await self.client.is_user_authorized():
            await self.confirm()

    async def confirm(self):
        me = await self.client.get_me()
        if not me or me.bot or str(me.id) != meta(self.db, "owner", str(me.id)):
            raise ValueError("Cuenta incorrecta")
        self.account = me
        self.qr = ""
        self.pending = None
        self.stage = "linked"

    async def scan(self):
        try:
            while True:
                login = await self.client.qr_login()
                image = io.BytesIO()
                qrcode.make(login.url, image_factory=PyPNGImage, box_size=5).save(image)
                self.qr = base64.b64encode(image.getvalue()).decode("ascii")
                try:
                    await login.wait()
                    await self.confirm()
                    return
                except TimeoutError:
                    self.qr = ""
        except errors.SessionPasswordNeededError:
            self.stage = "password"
        except WAITS as exc:
            cooldown(self.db, exc)
            self.stage = "link"
            self.error = "wait"
        except errors.ApiIdInvalidError:
            self.stage = "api"
            self.error = "badApi"
        except (OSError, ValueError, errors.RPCError):
            self.stage = "link"
            self.error = "offline"
        finally:
            self.qr = ""

    async def step(self, action, data):
        if action == "cancel":
            await self.cancel()
            return
        if self.state()["wait"]:
            self.error = "wait"
            return
        self.error = None
        if action == "api":
            api_id = str(data["api_id"])
            api_hash = data["api_hash"]
            if (
                not re.fullmatch("[1-9][0-9]{0,9}", api_id)
                or int(api_id) > 2147483647
                or not re.fullmatch("[0-9a-fA-F]{32}", api_hash)
            ):
                self.error = "badApi"
                return
            await self.close()
            atomic(
                self.path,
                json.dumps({"api_id": int(api_id), "api_hash": api_hash}).encode(),
            )
            self.stage = "link"
        if action in ("qr", "phone", "unlink"):
            await self.cancel()
        elif self.task and not self.task.done():
            raise ValueError("Vinculación en curso")
        await self.connect()
        if action == "unlink" and self.account:
            if meta(self.db, "owner") or not await self.client.log_out():
                raise ValueError("No se pudo desvincular")
            self.account = self.client = None
            self.stage = "link"
            return
        if self.account:
            return
        if action == "qr":
            self.stage = "qr"
            self.task = asyncio.create_task(self.scan())
        elif action == "phone":
            phone = data["phone"]
            if not re.fullmatch(r"\+[1-9][0-9]{6,14}", phone):
                raise ValueError("Número incorrecto")
            sent = await self.client.send_code_request(phone)
            self.pending = (phone, sent.phone_code_hash)
            self.stage = "code"
        elif action in ("code", "password"):
            if self.stage != action:
                raise ValueError("Paso incorrecto")
            try:
                if action == "code":
                    phone, code_hash = self.pending
                    await self.client.sign_in(
                        phone=phone, code=data["code"], phone_code_hash=code_hash
                    )
                else:
                    await self.client.sign_in(password=data["password"])
                await self.confirm()
            except errors.SessionPasswordNeededError:
                self.stage = "password"
            except errors.PhoneCodeExpiredError:
                self.pending = None
                self.stage = "link"
                self.error = "expiredCode"
            except (errors.PhoneCodeInvalidError, errors.PasswordHashInvalidError):
                self.error = "invalidCode"
