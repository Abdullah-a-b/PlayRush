"""Local-only, naturally finished Bank and Knowledge matches with synthetic players.

From Backend: PYTHONPATH=. PLAYRUSH_DISPOSABLE_DB=1 python -m scripts.qa_natural_finishes
Use a fresh loopback PostgreSQL database and a dummy SECRET_KEY.
"""
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit


def guard_local_database():
    parsed = urlsplit(os.environ.get("DATABASE_URL", ""))
    if (parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not parsed.scheme.startswith("postgres")
            or os.environ.get("PLAYRUSH_DISPOSABLE_DB") != "1"):
        raise SystemExit("Use a dedicated loopback PostgreSQL database with PLAYRUSH_DISPOSABLE_DB=1.")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["REDIS_URL"] = ""


def serve(port):
    import uvicorn
    from app.domains.games.bank import engine as bank_engine
    # Accelerate only Bank's clock in this subprocess. Production durations, turn
    # decisions, transitions, and the WebSocket event handlers remain unchanged.
    epoch, start = time.time(), time.monotonic()
    bank_engine.time = SimpleNamespace(time=lambda: epoch + (time.monotonic() - start) * 10)
    uvicorn.run("app.main:app", host="127.0.0.1", port=port, log_level="warning", lifespan="off")


async def normal_pair(port, stack, mode, kind, tokens):
    # Reuse the already vetted test client's regular local Socket.IO protocol.
    from scripts.qa_socket_match_matrix import client, emit, recv

    lobby = await asyncio.gather(*(client(stack, port, i) for i in range(2)))
    if kind == "ranked":
        await emit(lobby[0], "quick_play_search", {"token": tokens[0], "game_mode": mode, "requestId": "qa-a"})
        await recv(lobby[0], "quick_play_started")
        await emit(lobby[1], "quick_play_search", {"token": tokens[1], "game_mode": mode, "requestId": "qa-b"})
    else:
        await emit(lobby[0], "create_room", {"token": tokens[0], "game_mode": mode})
        code = (await recv(lobby[0], "room_created"))["room_code"]
        await emit(lobby[1], "join_room", {"token": tokens[1], "room_code": code})
    offers = await asyncio.gather(*(recv(w, "match_found") for w in lobby))
    code = offers[0]["room_code"]
    assert offers[1]["room_code"] == code
    games = await asyncio.gather(*(client(stack, port, i) for i in range(2)))
    await asyncio.gather(*(emit(w, "join_room", {"token": t, "room_code": code})
                           for w, t in zip(games, tokens)))
    joined = await asyncio.gather(*(recv(w, "room_joined") for w in games))
    return code, games, [p["your_sid"] for p in joined]


async def bank(port, kind, tokens):
    from app.domains.games.bank.events import _load_questions
    from scripts.qa_socket_match_matrix import emit, recv
    answers = {q["id"]: q["a"] for q in _load_questions()}
    answers["reserve_minutes"] = "60"
    async with AsyncExitStack() as stack:
        code, games, sids = await normal_pair(port, stack, "bank", kind, tokens)
        a, b = sids
        score = 0
        for no in range(1, 5):
            rounds = await asyncio.gather(*(recv(w, "bank_round_start", timeout=15) for w in games))
            assert all((p["round"], p["totalRounds"], p["turnSeconds"]) == (no, 4, 60) for p in rounds)
            qa, qb = await asyncio.gather(*(recv(w, "bank_question") for w in games))
            assert qa["id"] != qb["id"], "questions should be different across these local players"
            await asyncio.gather(*(emit(w, "bank_answer_start", {"roomCode": code}) for w in games))
            await asyncio.gather(*(recv(w, "bank_answering") for w in games))
            await asyncio.gather(emit(games[0], "bank_submit_answer", {"roomCode": code, "answer": answers[qa["id"]]}),
                                 emit(games[1], "bank_submit_answer", {"roomCode": code, "answer": "جواب تجريبي غير صحيح ززز"}))
            good, bad = await asyncio.gather(*(recv(w, "bank_answer_result") for w in games))
            assert good["correct"] and good["temp"] > 0 and not bad["correct"]
            pts = good["temp"]
            score += pts
            if no % 2:
                await recv(games[0], "bank_decision")
                await emit(games[0], "bank_bank", {"roomCode": code})
                saved = await recv(games[0], "bank_banked")
                assert saved["amount"] == pts and saved["safe"][a] == score
            done = await asyncio.gather(*(recv(w, "bank_player_done") for w in games))
            assert done[0]["autoBanked"] == (0 if no % 2 else pts)
            assert done[0]["safe"] == {a: score, b: 0}
            assert not done[1]["autoBanked"]
        results = await asyncio.gather(*(recv(w, "bank_match_over") for w in games))
        assert results[0] == results[1]
        assert results[0]["winner"] == a and results[0]["safe"] == {a: score, b: 0}
        assert not results[0].get("surrendered")
        await ensure_single_event(games, "bank_match_over")
        print(f"PASS Bank {kind}: four natural rounds, manual + automatic banking, score {score}–0, one result per player", flush=True)
        return code


async def knowledge(port, tokens):
    from app.domains.games.knowledge.events import _load_questions
    from scripts.qa_socket_match_matrix import emit, recv
    rows = {q["q"]: [entry["display"] for entry in q["pool"]] for q in _load_questions()}
    rows["اذكر أيام الأسبوع"] = ["السبت", "الأحد", "الاثنين", "الثلاثاء"]
    async with AsyncExitStack() as stack:
        code, games, sids = await normal_pair(port, stack, "knowledge", "ranked", tokens)
        a, b = sids
        repeats = 0
        opponent_result = asyncio.create_task(recv(games[1], "knowledge_match_over", timeout=85))
        for no in range(1, 6):
            p = await recv(games[0], "knowledge_round_start", timeout=15)
            assert p["index"] == no and p["total"] == 5 and not p["tiebreak"]
            pool = iter(rows[p["q"]])
            first = None
            for _ in range(6):
                turn = await recv(games[0], "knowledge_turn")
                who = turn["sid"]
                if who == a:
                    answer = next(pool)
                    first = first or answer
                    await emit(games[0], "knowledge_submit_answer", {"roomCode": code, "answer": answer})
                    result = await recv(games[0], "knowledge_correct")
                    assert result["sid"] == a and result["answer"]
                else:
                    assert who == b
                    # A genuine wrong response, and then actual duplicate list entries.
                    answer = first or "جواب تجريبي غير صحيح ززز"
                    await emit(games[1], "knowledge_submit_answer", {"roomCode": code, "answer": answer})
                    strike = await recv(games[0], "knowledge_strike")
                    assert strike["sid"] == b and strike["reason"] == ("repeat" if first else "wrong")
                    repeats += int(strike["reason"] == "repeat")
                    if strike["count"] == 3:
                        break
            segment = await recv(games[0], "knowledge_round_over")
            assert segment["index"] == no and segment["loser_sid"] == b
            assert segment["points"][a] > segment["points"][b]
        results = await asyncio.gather(recv(games[0], "knowledge_match_over"), opponent_result)
        assert results[0] == results[1]
        assert results[0]["winner_sid"] == a and results[0]["reason"] == "normal" and repeats > 0
        assert results[0]["points"][a] > results[0]["points"][b]
        await ensure_single_event(games, "knowledge_match_over")
        print(f"PASS Knowledge ranked: five natural rounds, rejected {repeats} repeated answers, one result per player", flush=True)
        return code


async def ensure_single_event(games, event):
    from scripts.qa_socket_match_matrix import recv

    async def no_second(game):
        try:
            await recv(game, event, timeout=1)
        except TimeoutError:
            return
        raise AssertionError(f"Duplicate {event} received")

    await asyncio.gather(*(no_second(w) for w in games))


def check_stats(ids, code, mode, kind):
    from app.domains.games.models import MatchSettlement, PublicMatchLease, ShadowOutcome
    from app.domains.users.models import GameStat
    from app.infrastructure.database import SessionLocal
    with SessionLocal() as db:
        stats = db.query(GameStat).filter(GameStat.user_id.in_(ids), GameStat.game_mode == mode).all()
        values = sorted((x.user_id, x.matches_played, x.wins, x.losses) for x in stats)
        if kind != "ranked":
            assert values == []
            return
        assert values == [(ids[0], 1, 1, 0), (ids[1], 1, 0, 1)], values
        lease = db.query(PublicMatchLease).filter_by(room_code=code).one()
        assert lease.status == "settled" and lease.winner_id == ids[0]
        assert db.query(MatchSettlement).filter_by(match_id=lease.match_id).count() == 1
        observed = db.query(ShadowOutcome).filter_by(match_id=lease.match_id).one()
        assert observed.winner_id == ids[0] and not observed.surrendered
        print(f"PASS {mode}: one settlement, one win and one loss; not a surrender", flush=True)


async def main():
    import httpx
    from app.core.security import issue_user_token
    from app.domains.users.models import User
    from app.infrastructure.database import Base, SessionLocal, engine, register_models
    register_models()
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as db:
        users = [User(email=f"{uuid.uuid4().hex}@qa.invalid", player_name=f"Natural QA {n}", is_verified=True)
                 for n in range(6)]
        db.add_all(users)
        db.flush()
        ids = [u.id for u in users]
        tokens = [issue_user_token(u) for u in users]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="playrush-natural-") as scratch:
        log = Path(scratch) / "server.log"
        with log.open("w") as stream:
            server = subprocess.Popen([sys.executable, "-u", "-m", "scripts.qa_natural_finishes", "--serve", str(port)],
                                      stdout=stream, stderr=subprocess.STDOUT)
            try:
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
                    for i in range(100):
                        try:
                            response = await http.get("/health")
                            response.raise_for_status()
                            assert response.json()["db"] == "ok"
                            break
                        except (httpx.RequestError, httpx.HTTPStatusError):
                            if i == 99 or server.poll() is not None:
                                raise
                            await asyncio.sleep(.1)
                tasks = [(lambda: bank(port, "ranked", tokens[:2]), ids[:2], "bank", "ranked"),
                         (lambda: bank(port, "private", tokens[2:4]), ids[2:4], "bank", "private"),
                         (lambda: knowledge(port, tokens[4:]), ids[4:], "knowledge", "ranked")]
                # Bank and Knowledge do not share queues. Open matches sequentially
                # so that two Bank searches cannot select another synthetic pair.
                for run, users, mode, kind in tasks:
                    code = await run()
                    check_stats(users, code, mode, kind)
            except BaseException:
                print(log.read_text()[-16000:], file=sys.stderr)
                raise
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
        faults = ("Task exception was never retrieved", "خطأ reconnect state")
        for fault in faults:
            assert fault not in log.read_text(), fault
        print("PASS server log: no unhandled game-task exceptions", flush=True)


if __name__ == "__main__":
    guard_local_database()
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]))
    else:
        asyncio.run(main())
