"""Track disconnect grace independently for each player in a room."""

from app.sockets.state import disconnect_timers


def forget_disconnect_grace(room_code, sid, task):
    key = (room_code, sid)
    if disconnect_timers.get(key) is task:
        disconnect_timers.pop(key, None)


def cancel_disconnect_grace(room_code, sid):
    if not sid:
        return False
    task = disconnect_timers.pop((room_code, sid), None)
    if not task or task.done():
        return False
    task.cancel()
    return True


def cancel_room_graces(room_code, *, except_task=None):
    for key, task in list(disconnect_timers.items()):
        if key[0] == room_code and task is not except_task:
            cancel_disconnect_grace(*key)


def disconnect_result(mode, room, winner):
    """Send the existing end-of-match event that each game client handles."""
    gs = room.get("game_state")
    winner = winner or {}
    sid = winner.get("sid") or winner.get("old_sid")
    if mode == "bank":
        safe = getattr(gs, "safe", {})
        return "bank_match_over", {
            "winner": sid, "winnerName": winner.get("name"), "safe": safe,
            "safeByName": {p.get("name", "?"): safe.get(p.get("sid") or p.get("old_sid"), 0)
                           for p in room["players"]},
            "surrendered": True, "reason": "disconnect",
        }
    if mode in {"career", "whoami"}:
        return mode + "_match_over", {
            "winner": sid, "scores": getattr(gs, "scores", {}),
            "surrendered": True, "reason": "disconnect",
        }
    if mode == "knowledge":
        return "knowledge_match_over", {
            "winner_sid": sid, "winner_name": winner.get("name"),
            "points": getattr(gs, "points", {}), "reason": "disconnect",
        }
    return "show_winner", {"color": winner.get("color") or "green", "reason": "surrender"}
