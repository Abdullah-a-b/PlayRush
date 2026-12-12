import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.domains.users import service


class ClientFairPlayPolicyTests(unittest.TestCase):
    def setUp(self):
        self.repo = Mock()
        self.user = SimpleNamespace(id=123, is_banned=False, anticheat_score=9)
        lookup = patch.object(service, "get_user_from_token", return_value=self.user)
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_client_reports_leave_account_and_existing_score_unchanged(self):
        with patch.object(service, "is_dev_mode", return_value=False):
            self.assertEqual(service.record_anticheat_report(self.repo, "session", "keyboard", "127.0.0.1"),
                             {"received": True, "score": 9})
        self.assertFalse(self.user.is_banned)
        self.assertEqual(self.user.anticheat_score, 9)
        self.repo.commit.assert_not_called()

    def test_shortcut_receipt_has_server_identity_and_no_sanction(self):
        with self.assertLogs("playrush.audit", level="INFO") as logs:
            receipt = service.record_anticheat_report(self.repo, "session", "shortcut:view_source:bank", "127.0.0.1")
        self.assertTrue(receipt["received"])
        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        for part in ("utc=", "user_id=123", "signal=view_source", "reported_game=bank",
                     "evidence=client_shortcut_only", "opening=unverified", "action_taken=none"):
            self.assertIn(part, line)
        self.assertNotIn("127.0.0.1", line)
        self.assertFalse(self.user.is_banned)
        self.assertEqual(self.user.anticheat_score, 9)
        self.repo.commit.assert_not_called()

    def test_unknown_shortcut_label_is_not_written(self):
        with patch.object(service, "log_fair_play_shortcut_signal") as log:
            self.assertEqual(service.record_anticheat_report(self.repo, "session", "shortcut:developer:other", "ip"),
                             {"received": False})
            log.assert_not_called()

    @patch.object(service, "_decode_token_email", return_value="user@example.test")
    def test_legacy_signal_reports_existing_ban_but_does_not_change_it(self, _):
        self.assertFalse(service.self_ban(self.repo, "session")["banned"])
        self.assertFalse(self.user.is_banned)
        self.user.is_banned = True
        self.assertTrue(service.self_ban(self.repo, "session")["banned"])
        self.assertTrue(self.user.is_banned)
        self.repo.commit.assert_not_called()

    def test_unauthenticated_signal_is_not_recorded(self):
        self.assertEqual(service.record_anticheat_report(self.repo, None, "ignored", "127.0.0.1"),
                         {"received": False})
        self.repo.commit.assert_not_called()


class LegacySocketPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_signal_is_acknowledged_without_session_side_effects(self):
        from unittest.mock import AsyncMock
        import socketio
        from app.domains.games.sockets.lobby import register_lobby_events

        server = socketio.AsyncServer(async_mode="asgi")
        server.emit = AsyncMock()
        server.disconnect = AsyncMock()
        register_lobby_events(server)
        result = await server.handlers["/"]["severe_security_breach"]("test-session")
        self.assertEqual(result, {"received": True})
        server.emit.assert_not_awaited()
        server.disconnect.assert_not_awaited()
