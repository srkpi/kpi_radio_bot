import asyncio
import logging
from typing import Optional

import aiohttp
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi import Request, APIRouter
from starlette.background import BackgroundTask

from app.bot.player.streamer import ffmpeg_streamer

ICECAST_URL = "http://localhost:8001/stream"
HEADERS = {"User-Agent": "FastAPI-Proxy"}

# A live stream never ends, so there must be NO total timeout: the default of
# ClientSession is total=300, which silently cut every listener off after
# 5 minutes (the browser then just stops loading until the page is reloaded).
# Only the connection to icecast is limited.
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=5)

# How long to wait for the mount to show up after (re)starting ffmpeg
MOUNT_WAIT_SECONDS = 10
MOUNT_POLL_SECONDS = 1

logger = logging.getLogger(__name__)
stream_router = APIRouter(prefix="/stream", tags=["Stream webhook"])


async def _close(
    resp: Optional[aiohttp.ClientResponse], session: aiohttp.ClientSession
) -> None:
    """Idempotent, so it can be called from several places."""
    if resp is not None:
        # close(), not release(): the stream never reaches its end, and the
        # connection must not go back to a pool
        resp.close()
    if not session.closed:
        # shield: closing must finish even if the request is being cancelled
        # because the listener went away
        await asyncio.shield(session.close())


async def _open_upstream(
    session: aiohttp.ClientSession,
) -> Optional[aiohttp.ClientResponse]:
    """Connects to icecast, starting ffmpeg if the mount is not there."""
    resp = await _try_get(session)
    if resp is not None:
        return resp

    await ffmpeg_streamer.start()

    waited = 0.0
    while waited < MOUNT_WAIT_SECONDS:
        await asyncio.sleep(MOUNT_POLL_SECONDS)
        waited += MOUNT_POLL_SECONDS
        resp = await _try_get(session)
        if resp is not None:
            return resp
    return None


async def _try_get(session: aiohttp.ClientSession) -> Optional[aiohttp.ClientResponse]:
    try:
        resp = await session.get(ICECAST_URL, headers=HEADERS)
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        logger.warning("icecast is not reachable: %s", e)
        return None

    if resp.status != 200:
        resp.close()
        return None
    return resp


@stream_router.get("")
async def proxy_icecast_stream(request: Request):
    session = aiohttp.ClientSession(timeout=STREAM_TIMEOUT)
    resp: Optional[aiohttp.ClientResponse] = None

    try:
        resp = await _open_upstream(session)
        if resp is None:
            await _close(resp, session)
            return JSONResponse(
                status_code=503,
                content={"error": "Failed to connect to Icecast"},
            )
    except BaseException:
        # includes the listener leaving while we wait for the mount
        await _close(resp, session)
        raise

    upstream = resp

    async def stream_generator():
        try:
            async for chunk in upstream.content.iter_any():
                yield chunk
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            # Icecast dropped us (source restarted, listener queue overflow, ...)
            logger.warning("icecast stream interrupted: %s", e)
        finally:
            await _close(upstream, session)

    return StreamingResponse(
        stream_generator(),
        media_type="application/ogg",
        # a live stream must not be cached or buffered by a proxy in between
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        # when the response is never started or the generator is never closed
        background=BackgroundTask(_close, upstream, session),
    )
