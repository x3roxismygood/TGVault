import asyncio
import gc
import tracemalloc
from contextlib import closing
from types import SimpleNamespace

import pytest
from aiohttp import web

from drive.catalog import open_db
from drive.gateway import Gateway


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [False, True])
async def test_paused_readers_do_not_pin_whole_blocks(local, tmp_path, monkeypatch):
    with closing(open_db(tmp_path)) as db:
        gw = Gateway(tmp_path, db, None)
        size = 2 * 1024**2
        await gw.put("large", None, 1, b"x" * size)
        if not local:
            path = gw.spool / db.execute("SELECT local FROM td_parts").fetchone()[0]

            async def download(part):
                return path.read_bytes()

            gw.remote = SimpleNamespace(download=download)
            with db:
                db.execute("UPDATE td_parts SET local=NULL,message=1")
        release = asyncio.Event()
        paused = asyncio.Event()
        lengths = {}

        async def write(response, data):
            lengths[response] = lengths.get(response, 0) + len(data)
            if len(lengths) == 6:
                paused.set()
            await release.wait()
            assert data == b"x" * len(data)

        async def prepare(response, req):
            pass

        monkeypatch.setattr(web.StreamResponse, "prepare", prepare)
        monkeypatch.setattr(web.StreamResponse, "write", write)
        req = SimpleNamespace(method="GET", headers={}, transport=None)
        tracemalloc.start()
        tasks = [asyncio.create_task(gw.read(req, "large")) for _ in range(6)]
        try:
            await asyncio.wait_for(paused.wait(), 5)
            gc.collect()
            retained = tracemalloc.get_traced_memory()[0]
            assert retained < 3 * size
            assert max(lengths.values()) <= 256 * 1024
            async with asyncio.timeout(3):
                async with gw.slots:
                    await gw.put("other", None, 1, b"ok")
                assert await anext(gw.chunks("other", 0, 2)) == b"ok"
        finally:
            tracemalloc.stop()
            release.set()
            await asyncio.gather(*tasks)
        assert list(lengths.values()) == [size] * 6


@pytest.mark.asyncio
async def test_download_limit_never_queues_a_new_reader(tmp_path, monkeypatch):
    with closing(open_db(tmp_path)) as db:
        gw = Gateway(tmp_path, db, None)
        await gw.put("a", None, 1, b"a")
        monkeypatch.setattr(gw, "max_readers", 3, raising=False)
        streams = [gw.chunks("a", 0, 1) for _ in range(4)]
        try:
            for stream in streams[:3]:
                assert await anext(stream) == b"a"
            with pytest.raises(web.HTTPServiceUnavailable):
                await asyncio.wait_for(anext(streams[3]), 1)
            await streams[0].aclose()
            assert await anext(gw.chunks("a", 0, 1)) == b"a"
        finally:
            for stream in streams:
                await stream.aclose()


@pytest.mark.asyncio
async def test_interrupted_large_range_closes_temporary_file(tmp_path):
    with closing(open_db(tmp_path)) as db:
        gw = Gateway(tmp_path, db, None)
        blob = bytes(range(256)) * 4096
        await gw.put("range", None, 1, blob)
        before = set(gw.spool.iterdir())
        reader = gw.chunks("range", 117, len(blob) - 13)
        assert await anext(reader) == blob[117 : 117 + 256 * 1024]
        await reader.aclose()
        assert gw.readers == 0 and set(gw.spool.iterdir()) == before
        assert (
            b"".join([data async for data in gw.chunks("range", 117, len(blob) - 13)])
            == blob[117:-13]
        )


@pytest.mark.asyncio
async def test_seek_cancels_previous_range(tmp_path, monkeypatch):
    from aiohttp import ClientConnectionResetError
    from aiohttp.test_utils import make_mocked_request

    async def disconnect(response, data):
        raise ClientConnectionResetError("Cannot write to closing transport")

    with closing(open_db(tmp_path)) as db:
        gw = Gateway(tmp_path, db, None)
        await gw.put("video", None, 1, bytes(1024**2))
        before = set(gw.spool.iterdir())
        monkeypatch.setattr(web.StreamResponse, "write", disconnect)
        req = make_mocked_request("GET", "/video", headers={"Range": "bytes=0-"})
        res = await gw.read(req, "video")
        assert res.status == 206 and not res.keep_alive
        assert gw.readers == 0 and set(gw.spool.iterdir()) == before
