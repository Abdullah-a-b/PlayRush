"""Only public matchmaking rooms can change competitive results or reputation."""


def is_ranked_room(room):
    return bool(
        room
        and room.get("type") == "public"
        and not room.get("is_solo")
        and not getattr(room.get("game_state"), "is_solo", False)
    )
