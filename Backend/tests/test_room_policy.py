import ast
import asyncio
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from app.domains.games.room_policy import is_ranked_room


class RankedRoomPolicy(unittest.TestCase):
    def test_only_public_matchmaking_counts(self):
        self.assertTrue(is_ranked_room({"type": "public"}))
        for mode in ("bank", "career", "huroof", "knowledge", "whoami"):
            for room in (
                {"type": "solo"},
                {"type": "public", "is_solo": True},
                {"type": "public", "game_state": types.SimpleNamespace(is_solo=True)},
                {"type": "friendly"},
                {"type": "private"},
                {},
            ):
                with self.subTest(mode=mode, room=room):
                    self.assertFalse(is_ranked_room({**room, "game_mode": mode}))
        self.assertFalse(is_ranked_room(None))


class DisconnectSettlementPolicy(unittest.IsolatedAsyncioTestCase):
    async def test_timeouts_clean_up_but_only_ranked_timeouts_settle(self):
        source = Path(__file__).resolve().parents[1] / "app" / "sockets" / "connection.py"
        parsed = ast.parse(source.read_text(encoding="utf-8"))
        handler = next(node for node in ast.walk(parsed)
                       if isinstance(node, ast.AsyncFunctionDef)
                       and node.name == "handle_disconnection_timeout")
        for game in ("huroof", "career", "knowledge", "whoami", "bank"):
            for kind in ("solo", "friendly", "public"):
                with self.subTest(game=game, kind=kind):
                    room = {"type": kind, "state": "playing", "game_mode": game,
                            "game_state": types.SimpleNamespace(state_version=1),
                            "players": [{"old_sid": "player", "sid": None},
                                        {"sid": "opponent"}]}
                    write = Mock()
                    async def thread(fn, *args, **kwargs):
                        return fn(*args, **kwargs)
                    from app.sockets import disconnect_grace as grace
                    current = asyncio.current_task()
                    timers = {("local", "player"): current}
                    env = {
                        "asyncio": types.SimpleNamespace(sleep=AsyncMock(), to_thread=thread,
                                                         current_task=lambda: current),
                        "get_room_state": lambda _: room,
                        "is_ranked_room": is_ranked_room,
                        "sio": types.SimpleNamespace(emit=AsyncMock()),
                        "record_match_result": write,
                        "return_players_to_lobby": AsyncMock(),
                        "rooms": {"local": room},
                        "disconnect_result": grace.disconnect_result,
                        "cancel_room_graces": grace.cancel_room_graces,
                        "forget_disconnect_grace": grace.forget_disconnect_grace,
                    }
                    exec(compile(ast.Module(body=[handler], type_ignores=[]), str(source), "exec"), env)
                    from unittest.mock import patch
                    with patch.object(grace, "disconnect_timers", timers):
                        await env["handle_disconnection_timeout"]("local", "player")
                    self.assertEqual(write.call_count, int(kind == "public"))
                    self.assertEqual(room["state"], "finished")
                    self.assertNotIn("local", env["rooms"])
                    self.assertEqual(timers, {})
                    expected = "show_winner" if game == "huroof" else game + "_match_over"
                    self.assertEqual(env["sio"].emit.await_args.args[0], expected)


class PracticeNormalFinishPolicy(unittest.IsolatedAsyncioTestCase):
    async def test_normal_training_completion_emits_result_without_settlement(self):
        modes = {
            "huroof": ("process_answer_result", ("local", True, "جواب"), "huroof_match_over"),
            "bank": ("_finish_match", ("local",), "bank_match_over"),
            "career": ("_finish_match", ("local", "player"), "career_match_over"),
            "whoami": ("_finish_match", ("local", "player"), "whoami_match_over"),
            "knowledge": ("_finish", ("local",), "knowledge_match_over"),
        }
        root = Path(__file__).resolve().parents[1] / "app" / "domains" / "games"
        for mode, (name, args, event) in modes.items():
            with self.subTest(mode=mode):
                source = root / mode / "events.py"
                handler = next(node for node in ast.walk(ast.parse(source.read_text(encoding="utf-8-sig")))
                               if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
                gs = types.SimpleNamespace(
                    stage="playing", winner=None, is_solo=True, p1="player", p2="opponent",
                    buzzed_player="player", state_version=1, points_to_win_match=2,
                    points={"green": 1, "orange": 0, "player": 2, "opponent": 1},
                    active_hex={"index": 0}, check_win=lambda _: True,
                    safe={"player": 3, "opponent": 2}, pstate={},
                    scores={"player": 2, "opponent": 1}, leader=lambda: "player",
                    used_question_ids=[],
                )
                def decide_winner():
                    gs.winner = "player"
                    gs.stage = "finished"
                gs.decide_winner = decide_winner
                players = [{"sid": "player", "name": "QA", "user_id": 1, "color": "green"},
                           {"sid": "opponent", "name": "Bot", "user_id": None, "color": "orange"}]
                room = {"type": "solo", "is_solo": True, "game_mode": mode,
                        "state": "playing", "players": players, "game_state": gs}
                async def thread(fn, *args, **kwargs):
                    return fn(*args, **kwargs)
                match_result, sio = Mock(), types.SimpleNamespace(emit=AsyncMock())
                env = {
                    "time": types.SimpleNamespace(time=lambda: 0),
                    "asyncio": types.SimpleNamespace(sleep=AsyncMock(), to_thread=thread),
                    "get_room_state": lambda _: room, "_room_gs": lambda _: (room, gs),
                    "rooms": {} if mode == "knowledge" else {"local": room},
                    "sio": sio, "_sio_ref": sio,
                    "is_ranked_room": is_ranked_room, "record_match_result": match_result,
                    "record_human_answer": Mock(), "_solo": types.SimpleNamespace(BOT_SID="opponent"),
                    "_uid_of": lambda *_: None, "_safe_by_name": lambda *_: {},
                    "_name_of": lambda *_: "QA", "return_players_to_lobby": AsyncMock(),
                }
                exec(compile(ast.Module(body=[handler], type_ignores=[]), str(source), "exec"), env)
                await env[name](*args)
                match_result.assert_not_called()
                self.assertEqual(room["state"], "finished")
                self.assertEqual(sum(c.args[0] == event for c in sio.emit.await_args_list), 1)
