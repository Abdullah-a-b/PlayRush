import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
import uuid


@unittest.skipUnless(os.getenv("PLAYRUSH_TEST_POSTGRES") == "1", "dedicated PostgreSQL required")
class LiveQueueRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_disconnect_match_and_resume(self):
        from websockets import connect
        from app.core.security import issue_user_token
        from app.domains.users.models import User
        from app.infrastructure.database import Base, SessionLocal, engine, register_models

        register_models()
        Base.metadata.create_all(engine)
        with SessionLocal.begin() as db:
            users = [User(email=uuid.uuid4().hex + "@test.invalid", is_verified=True) for _ in range(2)]
            db.add_all(users)
            db.flush()
            tokens = [issue_user_token(user) for user in users]

        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            port = port_probe.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--lifespan", "off", "--log-level", "warning"],
            cwd=Path(__file__).resolve().parents[2], env={**os.environ, "REDIS_URL": ""},
        )
        def stop_server():
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        self.addCleanup(stop_server)

        async def client():
            ws = await connect(f"ws://127.0.0.1:{port}/socket.io/?EIO=4&transport=websocket")
            self.addAsyncCleanup(ws.close)
            self.assertTrue((await ws.recv()).startswith("0"))
            await ws.send("40")
            self.assertTrue((await ws.recv()).startswith("40"))
            return ws

        for attempt in range(100):
            try:
                first = await client()
                break
            except OSError:
                if server.poll() is not None or attempt == 99:
                    raise
                await asyncio.sleep(.1)
        async def event(ws, name, data):
            await ws.send("42" + json.dumps([name, data]))

        async def receive(ws, name):
            while True:
                packet = await ws.recv()
                if packet == "2":
                    await ws.send("3")
                if packet.startswith("42"):
                    label, data = json.loads(packet[2:])
                    if label == "quick_play_error":
                        self.fail(data.get("msg"))
                    if label == name:
                        return data

        async def search(ws, index, rid):
            await event(ws, "quick_play_search", {"token": tokens[index], "game_mode": "huroof", "requestId": rid})

        await search(first, 0, "cancel")
        await asyncio.wait_for(receive(first, "quick_play_started"), 5)
        await event(first, "cancel_quick_play", {"requestId": "cancel"})
        await asyncio.wait_for(receive(first, "quick_play_cancelled"), 5)
        await search(first, 0, "drop")
        await asyncio.wait_for(receive(first, "quick_play_started"), 5)
        await first.close()
        second = await client()
        started = time.monotonic()
        await search(second, 1, "second")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(receive(second, "match_found"), 11)
        first = await client()
        await search(first, 0, "return")
        pair = await asyncio.wait_for(asyncio.gather(
            receive(first, "match_found"), receive(second, "match_found")), 8)
        self.assertEqual(pair[0]["room_code"], pair[1]["room_code"])
        self.assertEqual([p["requestId"] for p in pair], ["return", "second"])
        print(f"Live local queue: first participant waited {time.monotonic()-started:.2f}s")
        await first.close()
        first = await client()
        await search(first, 0, "resume")
        resumed = await asyncio.wait_for(receive(first, "match_found"), 5)
        self.assertEqual(resumed["room_code"], pair[0]["room_code"])
        self.assertEqual(resumed["requestId"], "resume")
