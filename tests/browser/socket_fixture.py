"""Small local-only fixture: the real Socket.IO ASGI transport, no user data."""
import sys
from pathlib import Path

import socketio
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

FRONTEND = Path(__file__).resolve().parents[2] / "FrontEnd"

sio = socketio.AsyncServer(async_mode="asgi")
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
    async def with_blocked_handshake(scope, receive, send):
        if (scope["type"] == "websocket"
                and any(name == b"cookie" and b"qa_transport_block=1" in value
                        for name, value in scope.get("headers", []))):
            await send({"type": "websocket.close", "code": 1008})
            return
        await app(scope, receive, send)

    uvicorn.run(with_blocked_handshake, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
