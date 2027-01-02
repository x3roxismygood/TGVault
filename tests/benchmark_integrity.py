"""Ejecutar desde la raíz con python -m tests.benchmark_integrity."""

import asyncio
import hashlib
import tempfile
import time
import tracemalloc
from contextlib import asynccontextmanager, closing
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from telethon import functions, types

from drive.catalog import BLOCK, open_db, set_meta
from drive.gateway import Gateway
from drive.telegram import PACKET, Telegram, upload_one


class Client:
    def __init__(self):
        self.payload = b"x" * BLOCK
        digest = hashlib.sha256(self.payload[:PACKET]).digest()
        self.spans = [
            types.FileHash(i, PACKET, digest) for i in range(0, BLOCK, PACKET)
        ]
        self.documents = {}
        self.calls = 0
        self.first = None

    async def __call__(self, request):
        await asyncio.sleep(0.002)
        if isinstance(request, functions.upload.SaveBigFilePartRequest):
            if self.first is None:
                self.first = time.perf_counter()
            assert request.bytes == self.payload[:PACKET]
            return True
        if isinstance(request, functions.messages.SendMediaRequest):
            i = len(self.documents) + 1
            doc = types.Document(
                i, 1, b"r", None, "application/octet-stream", BLOCK, 1, []
            )
            self.documents[i] = doc
            return types.UpdateShortSentMessage(
                i, 1, 1, None, out=True, media=types.MessageMediaDocument(document=doc)
            )
        assert isinstance(request, functions.upload.GetFileHashesRequest)
        self.calls += 1
        i = request.offset // PACKET
        return self.spans[i : i + 8]

    async def get_messages(self, peer, ids):
        await asyncio.sleep(0.002)
        doc = self.documents[ids]
        return SimpleNamespace(chat_id=7, document=doc, media=doc, file=doc)

    @asynccontextmanager
    async def iter_download(self, media, *, offset, request_size, **kwargs):
        async def chunks():
            for i in range(offset, media.size, request_size):
                await asyncio.sleep(0.002)
                yield self.payload[i : i + request_size]

        yield chunks()


async def measure(enabled):
    client = Client()
    with tempfile.TemporaryDirectory() as tmp, closing(open_db(Path(tmp))) as db:
        with db:
            set_meta(db, "mode", "standard")
            set_meta(db, "verify_upload", int(enabled))
            set_meta(db, "verify_download", int(enabled))
        remote = Telegram(client, 7, db)
        gw = Gateway(Path(tmp), db, remote)
        for key in ["one", "two"]:
            await gw.put(key, None, 1, client.payload)
        for direction in ("subida", "descarga"):
            remote.hash_cache.clear()
            client.calls = 0
            client.first = None
            stamps = []
            tracemalloc.start()
            cpu = time.process_time()
            start = time.perf_counter()
            for key in ["one", "two"]:
                if direction == "subida":
                    assert await upload_one(gw)
                    assert not db.execute(
                        "SELECT 1 FROM td_parts WHERE key=? AND local IS NOT NULL",
                        (key,),
                    ).fetchone()
                else:
                    n = 0
                    async for window in gw.chunks(key, 0, BLOCK):
                        if client.first is None:
                            client.first = time.perf_counter()
                        n += len(window)
                    assert n == BLOCK
                stamps.append(time.perf_counter())
            elapsed = stamps[-1] - start
            cpu = time.process_time() - cpu
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            assert not remote.paused_until
            yield (
                direction,
                (
                    64 / elapsed,
                    1000 * (client.first - start),
                    1000 * (stamps[1] - stamps[0]),
                    client.calls,
                    peak / 1024**2,
                    1000 * cpu,
                ),
            )


async def main():
    samples = {}
    for enabled in (False, True, True, False, True, False):
        async for direction, row in measure(enabled):
            samples.setdefault((direction, enabled), []).append(row)
    print(
        "dirección activa MiB/s primer_byte_ms intervalo_ms peticiones_hash pico_MiB CPU_ms"
    )
    for (direction, enabled), rows in samples.items():
        print(direction, enabled, *[round(median(column), 2) for column in zip(*rows)])


if __name__ == "__main__":
    asyncio.run(main())
