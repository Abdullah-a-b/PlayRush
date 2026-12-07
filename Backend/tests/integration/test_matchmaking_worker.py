import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import socketio

from app.domains.games.sockets import matchmaking


class MatchmakingWorkerRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_first_attempt_failure_and_redis_unavailability_do_not_abandon_queue(self):
        server = socketio.AsyncServer(async_mode="asgi")
        server.emit = AsyncMock()
        matchmaking.register_matchmaking_events(server)
        user = SimpleNamespace(id=1234, player_name="Tester", avatar=None)
        redis = SimpleNamespace(
            eval=AsyncMock(return_value=1),
            lrange=AsyncMock(side_effect=[['{"time":9999999999}'], []]),
            getdel=AsyncMock(return_value=None),
        )
        retried = asyncio.Event()

        async def match(server, redis, mode, newcomer=None):
            if newcomer is not None:
                raise TimeoutError("temporary failure after queue insertion")
            retried.set()

        down = False

        async def redis_probe():
            nonlocal down
            if server.emit.await_count and not down:
                down = True
                return None
            return redis

        with (
            patch.object(matchmaking, "verify_socket_token", return_value=(user, Mock())),
            patch.object(matchmaking, "get_clean_avatar", return_value=""),
            patch.object(matchmaking, "add_to_queue", return_value=(True, "")),
            patch.object(matchmaking, "remove_from_queue"),
            patch("app.domains.games.leaver_penalty.get_leaver_ban", return_value=None),
            patch.object(matchmaking, "_redis_mm", side_effect=redis_probe),
            patch.object(matchmaking, "_cluster_try_match", side_effect=match),
        ):
            await server.handlers["/"]["quick_play_search"](
                "player-sid", {"token": "test", "requestId": "first", "game_mode": "huroof"},
            )
            await asyncio.wait_for(retried.wait(), 3)
            self.assertTrue(down)
            redis.eval.assert_awaited_once()
            self.assertEqual(
                [call.args[0] for call in server.emit.await_args_list], ["quick_play_started"]
            )
