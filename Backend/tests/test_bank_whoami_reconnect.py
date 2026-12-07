"""Regression tests for the Bank countdown and Who Am I reconnect snapshots."""

import ast
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.domains.games.bank.engine import BankGameState
from app.domains.games.reconnect import remap_match_sid, resolve_sid
from app.domains.games.whoami.engine import WhoamiGameState

BACKEND = Path(__file__).resolve().parents[1]


def load_handler(path, name, environment):
    tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
    handler = next(node for node in ast.walk(tree)
                   if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    handler.decorator_list = []
    exec(compile(ast.Module(body=[handler], type_ignores=[]), path, "exec"), environment)
    return environment[name]


class BankTimerReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_timer_stops_safely_when_sid_no_longer_has_state(self):
        game = BankGameState("a", "b")
        game.start_round()
        room = {"state": "playing"}
        end_turn = AsyncMock()
        timer = load_handler(
            "app/domains/games/bank/events.py", "_player_timer",
            {"asyncio": SimpleNamespace(sleep=AsyncMock()), "resolve_sid": resolve_sid,
             "_room_gs": lambda code: (room, game), "_end_player_turn": end_turn},
        )
        await timer("ABC", "stale", game.round)
        end_turn.assert_not_called()

    async def test_timer_follows_sid_changes_and_ends_original_players_turn(self):
        game = BankGameState("old", "b")
        game.start_round()
        game.pstate["old"]["started_at"] = time.time() - game.TURN_SECONDS - 1
        room = {"state": "playing", "game_state": game}
        end_turn = AsyncMock()

        async def reconnect(delay):
            remap_match_sid(room, "old", "new")

        timer = load_handler(
            "app/domains/games/bank/events.py", "_player_timer",
            {"asyncio": SimpleNamespace(sleep=reconnect), "resolve_sid": resolve_sid,
             "_room_gs": lambda code: (room, game), "_end_player_turn": end_turn},
        )
        await timer("ABC", "old", game.round)
        end_turn.assert_awaited_once_with("ABC", "new", game.round)

    async def test_reconnecting_player_does_not_replace_disconnected_opponents_state(self):
        game = BankGameState("host-old", "guest-old")
        game.start_round()
        game.safe.update({"host-old": 25, "guest-old": 100})
        room = {"state": "playing", "game_state": game,
                "players": [{"sid": "host-new"}, {"sid": None}]}
        remap_match_sid(room, "host-old", "host-new")
        sio = SimpleNamespace(emit=AsyncMock())
        path = "app/domains/games/sockets/room_events.py"
        tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
        branch = next(
            node for node in ast.walk(tree) if isinstance(node, ast.If)
            and ast.unparse(node.test) == "reconnect_game_mode == 'bank' and gs"
        )
        snapshot = ast.parse("async def snapshot(): pass").body[0]
        snapshot.body = branch.body
        namespace = {"gs": game, "room": room, "sio": sio, "sid": "host-new"}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[snapshot], type_ignores=[])),
                     path, "exec"), namespace)
        await namespace["snapshot"]()
        self.assertEqual((game.p1, game.p2), ("host-new", "guest-old"))
        self.assertEqual(game.safe, {"host-new": 25, "guest-old": 100})
        self.assertEqual(set(game.pstate), {"host-new", "guest-old"})
        self.assertEqual(sio.emit.await_args.args[0], "bank_state")


class WhoamiReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def reconnect_payload(self, game, clock=100):
        sio = SimpleNamespace(emit=AsyncMock())
        handler = load_handler(
            "app/domains/games/whoami/events.py", "send_whoami_reconnect_state",
            {"time": SimpleNamespace(time=lambda: clock),
             "get_room_state": lambda code: {"game_state": game}},
        )
        await handler(sio, "ABC", "a")
        sio.emit.assert_awaited_once()
        event, payload = sio.emit.await_args.args
        self.assertEqual(event, "whoami_reveal_state")
        self.assertEqual(sio.emit.await_args.kwargs, {"to": "a"})
        self.assertTrue(payload["reconnect"])
        return payload

    async def test_first_hint_reconnect_before_timer_exists(self):
        game = WhoamiGameState("a", "b")
        game.start_new_character({"id": "first", "hints": ["first hint", "second hint"]})
        self.assertIsNone(game.reveal_started_at)
        self.assertIsNone(game.reveal_wait)
        payload = await self.reconnect_payload(game)
        self.assertEqual(payload["hints"], ["first hint"])
        self.assertEqual(payload["windowSeconds"], game.HINT_INTERVAL)
        self.assertEqual(payload["answerWindow"], 0)

    async def test_active_and_expired_reveal_timers(self):
        game = WhoamiGameState("a", "b")
        game.start_new_character({"id": "first", "hints": ["first hint"]})
        game.reveal_started_at, game.reveal_wait = 96, 10
        self.assertEqual((await self.reconnect_payload(game))["windowSeconds"], 6)
        self.assertEqual((await self.reconnect_payload(game, 120))["windowSeconds"], 0)

    async def test_answer_countdown_uses_its_own_deadline(self):
        game = WhoamiGameState("a", "b")
        game.start_new_character({"id": "first", "hints": ["first hint"]})
        game.stage = "buzzed"
        game.buzzed_player = "a"
        game.answer_deadline = 106
        payload = await self.reconnect_payload(game)
        self.assertEqual((payload["windowSeconds"], payload["answerWindow"]), (0, 6))
