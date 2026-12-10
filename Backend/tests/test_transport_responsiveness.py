import asyncio
import threading
import os
import subprocess
import sys
from pathlib import Path
import unittest
from contextlib import ExitStack, asynccontextmanager, suppress
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.schema import MetaData


class _TransportCase:
    @classmethod
    def setUpClass(cls):
        # اختبارات النقل لا تحتاج قاعدة بيانات حقيقية أو مهام التشغيل الخارجية.
        from app.infrastructure import database

        with ExitStack() as fixtures:
            fixtures.enter_context(patch.object(MetaData, "create_all"))
            if hasattr(database, "initialize_database"):
                fixtures.enter_context(patch.object(database, "initialize_database"))
            from app.main import app
        cls.app = app

    def test_background_database_jobs_do_not_stall_either_transport(self):
        from app.jobs import cron_jobs
        from app.domains.support import player_reports, service

        for job, module, operation in [
            (cron_jobs.cleanup_abandoned_accounts, cron_jobs, "_purge_abandoned_accounts"),
            (cron_jobs.release_expired_penalties, player_reports, "release_expired_bans"),
            (cron_jobs.cleanup_closed_tickets_job, service, "cleanup_old_closed_tickets"),
        ]:
            with self.subTest(job=job.__name__):
                started, release, ended = (threading.Event() for _ in range(3))

                def slow_operation(*args, **kwargs):
                    started.set()
                    try:
                        release.wait(5)
                        return 0
                    finally:
                        ended.set()

                @asynccontextmanager
                async def isolated_lifespan(app):
                    task = asyncio.create_task(job())
                    try:
                        yield
                    finally:
                        release.set()
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task

                with patch.object(module, operation, slow_operation), patch.object(
                    self.app.router, "lifespan_context", isolated_lifespan
                ), TestClient(self.app) as client:
                    try:
                        self.assertTrue(started.wait(2))
                        live = client.get("/live")
                        self.assertEqual(live.status_code, 200)
                        self.assertEqual(live.json(), {"status": "ok"})
                        self.assertEqual(live.headers["cache-control"], "no-store")
                        poll = client.get("/socket.io/?EIO=4&transport=polling")
                        self.assertEqual(poll.status_code, 200)
                        self.assertTrue(poll.text.startswith("0"))
                        with client.websocket_connect(
                            "/socket.io/?EIO=4&transport=websocket",
                            headers={"Upgrade": "websocket", "Connection": "Upgrade"},
                        ) as ws:
                            self.assertTrue(ws.receive_text().startswith("0"))
                        self.assertFalse(ended.is_set(), "يجب أن يستجيب النقلان قبل انتهاء عمل قاعدة البيانات")
                    finally:
                        release.set()

class TransportResponsiveness(unittest.TestCase):
    def test_isolated_transports(self):
        # بعض اختبارات الوحدة تستبدل وحدات الخادم في sys.modules.
        # نختبر تطبيق ASGI الحقيقي في عملية مستقلة.
        backend = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            cwd=backend,
            env={**os.environ, "PYTHONPATH": str(backend)},
            capture_output=True,
            text=True,
            timeout=35,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    class TransportCase(_TransportCase, unittest.TestCase):
        pass

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TransportCase)
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
