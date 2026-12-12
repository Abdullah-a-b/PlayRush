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
            patch("app.domains.games.core_manager.queue_admission_error", return_value=None),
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

    async def test_cancel_during_redis_probe_never_enters_a_queue(self):
        server = socketio.AsyncServer(async_mode="asgi")
        server.emit = AsyncMock()
        matchmaking.register_matchmaking_events(server)
        handlers = server.handlers["/"]
        user = SimpleNamespace(id=1234, player_name="Tester", avatar=None)
        pending = asyncio.Event()
        release_probe = asyncio.Event()

        async def redis_probe():
            if not pending.is_set():
                pending.set()
                await release_probe.wait()
            return None

        with (
            patch.object(matchmaking, "verify_socket_token", return_value=(user, Mock())),
            patch("app.domains.games.leaver_penalty.get_leaver_ban", return_value=None),
            patch.object(matchmaking, "_redis_mm", side_effect=redis_probe),
            patch.object(matchmaking, "add_to_queue") as local_join,
            patch.object(matchmaking, "_cluster_join_queue") as redis_join,
        ):
            task = asyncio.create_task(handlers["quick_play_search"](
                "sid", {"token": "test", "requestId": "cancel-during-probe", "game_mode": "huroof"},
            ))
            await asyncio.wait_for(pending.wait(), 2)
            await handlers["cancel_quick_play"]("sid", {"requestId": "cancel-during-probe"})
            release_probe.set()
            await asyncio.wait_for(task, 2)
            local_join.assert_not_called()
            redis_join.assert_not_called()
            server.emit.assert_awaited_once_with(
                "quick_play_cancelled", {"requestId": "cancel-during-probe"}, to="sid",
            )

    async def test_failed_reservations_yield_within_a_bounded_batch(self):
        import json
        import time

        entries = [json.dumps(dict(sid=str(i), user_id=i, time=time.time())) for i in range(10)]
        redis = SimpleNamespace(set=AsyncMock(return_value=True), llen=AsyncMock(return_value=10),
            lrange=AsyncMock(return_value=entries), lindex=AsyncMock(return_value=entries[-1]),
            mget=AsyncMock(return_value=["connected"] * 10), eval=AsyncMock(return_value=0))
        socket = AsyncMock()
        choices = [(i, j) for i in range(10) for j in range(i+1, 10)]
        with patch.object(matchmaking, "ranked_pairs", return_value=choices):
            await matchmaking._cluster_try_match(socket, redis, "bank")
        attempts = [call for call in redis.eval.await_args_list if call.args[1] == 13]
        self.assertGreater(len(attempts), 0)
        self.assertLessEqual(len(attempts), 24)
        self.assertEqual(redis.eval.await_args.args[1], 1)  # releases the lock
        socket.emit.assert_not_awaited()
