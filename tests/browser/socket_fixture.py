"""Small local-only fixture: the real Socket.IO ASGI transport, no user data."""
import asyncio
import sys
from pathlib import Path

import socketio
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

FRONTEND = Path(__file__).resolve().parents[2] / "FrontEnd"

sio = socketio.AsyncServer(async_mode="asgi", ping_interval=2, ping_timeout=2)
app = FastAPI()
app.mount("/socket.io", socketio.ASGIApp(sio))


@app.get("/js/config.js")
async def config(request: Request):
    source = (FRONTEND / "js" / "config.js").read_text(encoding="utf-8")
    source = source.replace("http://127.0.0.1:8000", str(request.base_url).rstrip("/"))
    return Response(source, media_type="application/javascript")


@app.get("/auth/me")
async def user():
    return {"player_name": "QA", "player_id": 1, "avatar": "avatar_1.svg"}


@sio.on("quick_play_search")
async def search(sid, data):
    await sio.emit("qa_search_received", data["requestId"], to=sid)


app.mount("/", StaticFiles(directory=FRONTEND, html=True))


if __name__ == "__main__":
    async def with_transport_conditions(scope, receive, send):
        cookies = dict(scope.get("headers", [])).get(b"cookie", b"")
        if scope.get("path") == "/socket.io/":
            if scope["type"] == "websocket":
                if b"qa_transport_hang=1" in cookies:
                    # Leave the upgrade unanswered beyond the test's connect
                    # deadline, but bound fixture shutdown even if no close arrives.
                    try:
                        async with asyncio.timeout(7):
                            while (await receive())["type"] != "websocket.disconnect":
                                pass
                    except TimeoutError:
                        await send({"type": "websocket.close", "code": 1008})
                    return
                if b"qa_transport_block=1" in cookies:
                    await send({"type": "websocket.close", "code": 1008})
                    return
            elif (scope["type"] == "http"
                  and b"qa_transport_no_polling=1" in cookies):
                await Response(status_code=503)(scope, receive, send)
                return
        await app(scope, receive, send)

    uvicorn.run(with_transport_conditions, host="127.0.0.1", port=int(sys.argv[1]),
                log_level="warning", timeout_graceful_shutdown=9)
