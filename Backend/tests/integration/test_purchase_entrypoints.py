"""Purchase checks against a disposable PostgreSQL instance and real HTTP/Socket.IO handlers."""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid


@unittest.skipUnless(os.getenv("PLAYRUSH_TEST_POSTGRES") == "1", "local PostgreSQL required")
class PurchaseEntrypoints(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import httpx
        from app.core.security import issue_user_token
        from app.domains.users.models import User
        from app.domains.wallet.economy_config import PREMIUM_PASS_PRICE_GEMS
        from app.infrastructure.database import Base, SessionLocal, engine, register_models

        register_models()
        Base.metadata.create_all(engine)
        self.db = SessionLocal
        self.user_model = User
        self.premium_price = PREMIUM_PASS_PRICE_GEMS
        with SessionLocal.begin() as db:
            user = User(email=f"{uuid.uuid4().hex}@test.invalid", is_verified=True,
                        coins=200, gems=PREMIUM_PASS_PRICE_GEMS + 8, level=0)
            db.add(user)
            db.flush()
            self.uid, self.token = user.id, issue_user_token(user)

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(self.port), "--lifespan", "off", "--log-level", "error"],
            cwd=Path(__file__).resolve().parents[2], env={**os.environ, "REDIS_URL": ""},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        def stop_server():
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        self.addCleanup(stop_server)
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}",
                                      headers={"Authorization": f"Bearer {self.token}"}, trust_env=False)
        self.addAsyncCleanup(self.http.aclose)
        for trial in range(80):
            try:
                (await self.http.get("/health")).raise_for_status()
                break
            except (httpx.RequestError, httpx.HTTPStatusError):
                if trial == 79 or server.poll() is not None:
                    raise
                await asyncio.sleep(.1)

    async def store_connection(self):
        from websockets import connect
        client = await connect(f"ws://127.0.0.1:{self.port}/socket.io/?EIO=4&transport=websocket")
        self.addAsyncCleanup(client.close)
        self.assertTrue((await client.recv()).startswith("0"))
        await client.send("40")
        self.assertTrue((await client.recv()).startswith("40"))
        return client

    async def store_buy(self, client, item_id, request_id, token=None):
        action = {"token": self.token if token is None else token,
                  "itemId": item_id, "requestId": request_id}
        await client.send("42" + json.dumps(["purchase_item", action]))
        async with asyncio.timeout(5):
            while True:
                raw = await client.recv()
                if raw == "2":
                    await client.send("3")
                if raw.startswith("42"):
                    event, data = json.loads(raw[2:])
                    if event == "purchase_result":
                        self.assertEqual((data["itemId"], data["requestId"]), (item_id, request_id))
                        return data

    async def test_store_replay_auth_and_declines(self):
        from app.domains.games.models import StoreReceipt
        from app.domains.wallet.cosmetics import get_owned_cosmetics

        ws = await self.store_connection()
        request_id = uuid.uuid4().hex  # shape used by LAN HTTP browsers
        rejected = await self.store_buy(ws, "avatar_16", request_id, token="")
        self.assertFalse(rejected["ok"])
        self.assertTrue(rejected["retryable"])
        absent = await self.store_buy(ws, "absent_demo_catalog_item", uuid.uuid4().hex)
        self.assertFalse(absent["ok"])
        result = await self.store_buy(ws, "avatar_16", request_id)
        self.assertTrue(result["ok"])
        self.assertEqual(result["wallet"]["coins"], 50)
        self.assertEqual(result, await self.store_buy(ws, "avatar_16", request_id))
        self.assertFalse((await self.store_buy(ws, "avatar_16", uuid.uuid4().hex))["ok"])
        self.assertFalse((await self.store_buy(ws, "avatar_17", uuid.uuid4().hex))["ok"])
        self.assertEqual(get_owned_cosmetics(self.uid), ["avatar_16"])
        with self.db() as db:
            self.assertEqual(db.get(self.user_model, self.uid).coins, 50)
            self.assertEqual(db.query(StoreReceipt).filter_by(user_id=self.uid).count(), 1)

    async def test_premium_http_acceptance_on_both_platform_paths(self):
        from app.domains.games.models import PremiumReceipt
        from app.domains.wallet.period_keys import season_key
        request = {"requestId": uuid.uuid4().hex, "season": season_key()}
        for prefix in ("/progression", "/api/v1/progression"):
            response = await self.http.post(f"{prefix}/pass/buy-premium", json=request)
            response.raise_for_status()
            self.assertEqual(response.json(), {"ok": True, "gems_left": 8, "price": self.premium_price})
        with self.db() as db:
            self.assertEqual(db.get(self.user_model, self.uid).gems, 8)
            self.assertEqual(db.query(PremiumReceipt).filter_by(user_id=self.uid).count(), 1)

    async def test_missing_commit_rolls_back_grant_and_debit_then_same_request_can_retry(self):
        from sqlalchemy import text
        from app.domains.games.models import StoreReceipt
        from app.domains.wallet.purchase_service import purchase
        from app.domains.wallet.store_catalog import find_item

        item = find_item("avatar_16")
        request_id = uuid.uuid4().hex
        with self.db() as db:
            def unavailable():
                db.flush()
                raise RuntimeError("fixture database commit interrupted")
            with patch.object(db, "commit", side_effect=unavailable):
                result = purchase(db, self.uid, item, request_id)
            self.assertFalse(result["ok"])
            self.assertTrue(result["retryable"])
        with self.db() as db:
            self.assertEqual(db.get(self.user_model, self.uid).coins, 200)
            self.assertEqual(db.query(StoreReceipt).filter_by(user_id=self.uid).count(), 0)
            self.assertEqual(db.execute(text(
                "SELECT count(*) FROM player_cosmetics WHERE user_id=:uid"), {"uid": self.uid}).scalar(), 0)
            self.assertTrue(purchase(db, self.uid, item, request_id)["ok"])
