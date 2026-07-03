#!/usr/bin/env python3
"""WebSocket proxy for TeslaMate streaming.

TeslaMate v4.0.1 enters a crash/restart loop when the upstream streaming
websocket drops (which happens routinely). This proxy sits between
TeslaMate and the streaming upstream:

  - keeps the client (TeslaMate) connection alive across upstream drops
  - buffers the last subscribe message and replays it on reconnect
  - reconnects upstream with exponential backoff

Point TeslaMate at it via docker-compose:
    TESLA_WSS_HOST=ws://<host-running-this-proxy>:4443
    TESLA_WSS_TLS_ACCEPT_INVALID_CERTS=true
    TESLA_WSS_USE_VIN=true

Config (env vars):
    WSS_UPSTREAM_URL  optional - upstream streaming endpoint
                      (default wss://streaming.myteslamate.com/streaming/,
                       the MyTeslaMate community relay; point it elsewhere
                       if you run your own telemetry relay)
    WSS_LOCAL_PORT    optional - listen port (default 4443)
"""

import asyncio
import os
import ssl
import logging
import websockets
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect

UPSTREAM_URL = os.environ.get("WSS_UPSTREAM_URL", "wss://streaming.myteslamate.com/streaming/")
LOCAL_PORT = int(os.environ.get("WSS_LOCAL_PORT", "4443"))
INITIAL_BACKOFF = 10
MAX_BACKOFF = 120

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
log = logging.getLogger("wss-proxy")


async def handle_client(client_ws):
    log.info("TeslaMate client connected")
    last_subscribe = None
    upstream_ws = None
    backoff = INITIAL_BACKOFF
    running = True

    async def connect_upstream():
        nonlocal upstream_ws, backoff
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        log.info(f"Connecting to upstream: {UPSTREAM_URL}")
        ws = await connect(UPSTREAM_URL, ssl=ssl_ctx, close_timeout=5, open_timeout=15)
        upstream_ws = ws
        backoff = INITIAL_BACKOFF
        log.info("Upstream connected")
        if last_subscribe:
            log.info(f"Replaying subscribe: {last_subscribe[:80]}...")
            await ws.send(last_subscribe)
        return ws

    async def upstream_loop():
        nonlocal upstream_ws, backoff, running
        while running:
            try:
                ws = await connect_upstream()
                async for msg in ws:
                    log.info(f"<< upstream: {msg[:120]}")
                    try:
                        await client_ws.send(msg)
                    except websockets.ConnectionClosed:
                        log.info("Client gone while forwarding upstream data")
                        running = False
                        return
            except websockets.ConnectionClosed as e:
                log.warning(f"Upstream closed: code={e.code} reason={e.reason}")
            except Exception as e:
                log.warning(f"Upstream error: {type(e).__name__}: {e}")
            upstream_ws = None
            if running:
                log.info(f"Upstream reconnecting in {backoff}s...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.5, MAX_BACKOFF)

    async def client_loop():
        nonlocal last_subscribe, running
        try:
            async for msg in client_ws:
                log.info(f"<< client: {msg[:120]}")
                if "subscribe" in msg:
                    last_subscribe = msg
                if upstream_ws:
                    try:
                        await upstream_ws.send(msg)
                        log.info(f">> upstream: {msg[:80]}")
                    except websockets.ConnectionClosed:
                        log.warning("Upstream down when forwarding client msg")
                else:
                    log.warning("No upstream, buffered subscribe will replay on connect")
        except websockets.ConnectionClosed:
            log.info("Client disconnected")
        finally:
            running = False

    up_task = asyncio.create_task(upstream_loop())
    cl_task = asyncio.create_task(client_loop())

    done, pending = await asyncio.wait(
        [up_task, cl_task], return_when=asyncio.FIRST_COMPLETED
    )
    for t in pending:
        t.cancel()
    if upstream_ws:
        await upstream_ws.close()
    log.info("Session ended")


async def main():
    log.info(f"WSS proxy starting on :{LOCAL_PORT}")
    async with serve(handle_client, "0.0.0.0", LOCAL_PORT):
        log.info(f"Listening on ws://0.0.0.0:{LOCAL_PORT}")
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())
