"""Wallet startup regressions against disposable loopback PostgreSQL."""

import asyncio
from datetime import date, timedelta
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from uuid import uuid4


@unittest.skipUnless(os.getenv("PLAYRUSH_TEST_POSTGRES") == "1", "local PostgreSQL required")
class WalletSchemaStartup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from app.infrastructure.database import engine

        if engine.url.host not in {"127.0.0.1", "::1", "localhost"}:
            self.skipTest("dedicated loopback database required")

        self.schema = "wallet_qa_" + uuid4().hex
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {self.schema}"))

        self.url = engine.url.update_query_dict({"options": f"-csearch_path={self.schema}"})
        self.bind = create_engine(self.url)
        self.db = sessionmaker(bind=self.bind)
        self.env = {**os.environ, "DATABASE_URL": self.url.render_as_string(hide_password=False),
                    "PYTHON_DOTENV_DISABLED": "1", "REDIS_URL": ""}
        self.cwd = Path(__file__).resolve().parents[2]

        def cleanup_schema():
            self.bind.dispose()
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {self.schema} CASCADE"))

        self.addCleanup(cleanup_schema)

    async def start(self):
        import httpx

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--lifespan", "off", "--log-level", "error"],
            cwd=self.cwd, env=self.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        def stop():
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        self.addCleanup(stop)
        http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False)
        self.addAsyncCleanup(http.aclose)
        for attempt in range(80):
            try:
                (await http.get("/health")).raise_for_status()
                return http
            except httpx.HTTPError:
                if attempt == 79 or server.poll() is not None:
                    raise
                await asyncio.sleep(.1)

    def users(self):
        from app.core.security import issue_user_token
        from app.domains.users.models import User
        from app.infrastructure.database import register_models
        register_models()
        with self.db.begin() as db:
            users = [User(email=f"{uuid4().hex}@test.invalid", player_name=f"Wallet QA {i}",
                          is_verified=True, coins=100, gems=3) for i in range(2)]
            db.add_all(users)
            db.flush()
            return [u.id for u in users], [issue_user_token(u) for u in users]

    async def profile(self, http, token):
        response = await http.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        return response.json()

    async def test_two_cold_imports_then_concurrent_daily_claim_exactly_once(self):
        from sqlalchemy import inspect, text
        # Separate worker processes import app.main with a fresh DB at the same time.
        imports = [await asyncio.create_subprocess_exec(
            sys.executable, "-c", "from app.main import app", cwd=self.cwd, env=self.env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        ) for _ in range(2)]
        answers = await asyncio.gather(*(p.communicate() for p in imports))
        for proc, (out, _) in zip(imports, answers):
            self.assertEqual(proc.returncode, 0, out.decode(errors="replace"))
        inspector = inspect(self.bind)
        self.assertTrue({"login_streak", "last_login_day"} <=
                        {c["name"] for c in inspector.get_columns("users")})
        self.assertTrue({"player_help_loadout", "player_help_loadout_v2"} <= set(inspector.get_table_names()))

        ids, tokens = self.users()
        http = await self.start()
        replies = await asyncio.gather(*(self.profile(http, tokens[0]) for _ in range(8)))
        awards = [r["login_streak_reward"] for r in replies if "login_streak_reward" in r]
        self.assertEqual([(a["streak"], a["coins"]) for a in awards], [(1, 5)])
        self.assertEqual([r["coins"] for r in replies], [105] * 8)
        with self.bind.connect() as conn:
            balances = conn.execute(text(
                "SELECT coins, gems, login_streak FROM users WHERE id IN (:a,:b) ORDER BY id"
            ), {"a": ids[0], "b": ids[1]}).all()
        self.assertEqual(balances, [(105, 3, 1), (100, 3, 0)])

    async def test_existing_wallet_streak_and_loadouts_survive_idempotent_bootstrap(self):
        from sqlalchemy import text
        from app.infrastructure.database import Base, register_models
        register_models()
        Base.metadata.create_all(bind=self.bind)
        ids, tokens = self.users()
        with self.bind.begin() as conn:
            conn.execute(text("ALTER TABLE users ADD COLUMN login_streak INTEGER DEFAULT 0"))
            conn.execute(text("ALTER TABLE users ADD COLUMN last_login_day VARCHAR DEFAULT ''"))
            conn.execute(text("UPDATE users SET login_streak=3, last_login_day=:y WHERE id=:a"),
                         {"y": (date.today() - timedelta(days=1)).isoformat(), "a": ids[0]})
            conn.execute(text("CREATE TABLE player_help_loadout(user_id INTEGER PRIMARY KEY, slots TEXT NOT NULL)"))
            conn.execute(text("""CREATE TABLE player_help_loadout_v2(user_id INTEGER NOT NULL,
                game VARCHAR(20) NOT NULL, slots TEXT NOT NULL, PRIMARY KEY(user_id, game))"""))
            conn.execute(text("INSERT INTO player_help_loadout VALUES (:a,:slots)"),
                         {"a": ids[0], "slots": '["legacy-huroof"]'})
            conn.execute(text("INSERT INTO player_help_loadout_v2 VALUES (:a,'bank',:slots)"),
                         {"a": ids[0], "slots": '["legacy-bank"]'})
        http = await self.start()
        first = await self.profile(http, tokens[0])
        self.assertEqual((first["coins"], first["gems"]), (120, 3))
        self.assertEqual((first["login_streak_reward"]["streak"], first["login_streak_reward"]["coins"]), (4, 20))
        self.assertNotIn("login_streak_reward", await self.profile(http, tokens[0]))
        legacy = await asyncio.create_subprocess_exec(
            sys.executable, "-c",
            "import sys; from app.main import app; "
            "from app.domains.wallet.loadout import get_loadout, get_loadout_for_game; "
            "uid=int(sys.argv[1]); assert get_loadout(uid)==['legacy-huroof']; "
            "assert get_loadout_for_game(uid,'bank',[])==['legacy-bank']",
            str(ids[0]), cwd=self.cwd, env=self.env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await legacy.communicate()
        self.assertEqual(legacy.returncode, 0, out.decode(errors="replace"))
        with self.bind.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT coins FROM users WHERE id=:id"), {"id": ids[1]}).scalar(), 100)

    async def test_old_schema_without_daily_columns_is_migrated_at_import(self):
        from sqlalchemy import inspect
        from app.infrastructure.database import Base, register_models
        register_models()
        Base.metadata.create_all(bind=self.bind)
        ids, tokens = self.users()
        self.assertNotIn("last_login_day", {c["name"] for c in inspect(self.bind).get_columns("users")})
        http = await self.start()
        profile = await self.profile(http, tokens[0])
        self.assertEqual(profile["login_streak_reward"]["coins"], 5)
        self.assertEqual(profile["coins"], 105)
        with self.db() as db:
            from app.domains.users.models import User
            self.assertEqual(db.get(User, ids[1]).coins, 100)

    async def test_unusable_schema_cannot_start_a_healthy_web_process(self):
        readonly = self.url.update_query_dict({
            "options": f"-csearch_path={self.schema} -cdefault_transaction_read_only=on",
        })
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "from app.main import app; print('APP_IMPORTED')",
            cwd=self.cwd, env={**self.env, "DATABASE_URL": readonly.render_as_string(hide_password=False)},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        message = out.decode(errors="replace")
        self.assertNotEqual(proc.returncode, 0, message)
        self.assertIn("ReadOnlySqlTransaction", message)
        self.assertNotIn("APP_IMPORTED", message)
