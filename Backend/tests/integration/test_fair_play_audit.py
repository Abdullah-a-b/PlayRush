"""Review-only shortcut receipts over the actual API and disposable PostgreSQL."""
import os
import unittest
from uuid import uuid4


@unittest.skipUnless(os.getenv("PLAYRUSH_TEST_POSTGRES") == "1", "local PostgreSQL required")
class FairPlayAuditHTTP(unittest.TestCase):
    def test_authentication_audit_and_no_sanction(self):
        from fastapi.testclient import TestClient
        from app.core.security import issue_user_token
        from app.domains.users.models import User
        from app.infrastructure.database import Base, SessionLocal, engine, register_models
        from app.main import app

        self.assertIn(engine.url.host, ("127.0.0.1", "localhost", "::1"))
        register_models()
        Base.metadata.create_all(engine)
        with SessionLocal.begin() as db:
            player = User(email=f"{uuid4().hex}@test.invalid", is_verified=True)
            db.add(player)
            db.flush()
            uid = player.id
            token = issue_user_token(player)
        client = TestClient(app)
        path = "/auth/anticheat-report"
        headers = {"Authorization": f"Bearer {token}"}
        with self.assertLogs("playrush.audit", "INFO") as logs:
            reply = client.post(path, headers=headers, files={"reason": (None, "shortcut:view_source:huroof")})
            invalid = client.post(path, headers=headers, files={"reason": (None, "shortcut:developer:other")})
            guest = client.post(path, files={"reason": (None, "shortcut:developer:huroof")})
        self.assertTrue(reply.json()["received"])
        self.assertFalse(invalid.json()["received"])
        self.assertFalse(guest.json()["received"])
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"user_id={uid}", logs.output[0])
        self.assertIn("opening=unverified|action_taken=none", logs.output[0])
        self.assertNotIn(token, logs.output[0])
        with SessionLocal() as db:
            player = db.get(User, uid)
            self.assertFalse(player.is_banned)
            self.assertFalse(player.anticheat_score)
