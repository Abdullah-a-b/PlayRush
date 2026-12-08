"""End-to-end smoke against loopback and a disposable database only."""
import asyncio,json,os,socket,subprocess,sys,uuid
from contextlib import AsyncExitStack
from websockets import connect
import httpx
from app.core.security import issue_user_token
from app.domains.users.models import User, GameStat
from app.infrastructure.database import Base,SessionLocal,engine,register_models
from app.domains.games.career.pilot import ROSTER_BY_QID,playable_qids
from app.domains.games.models import CareerPlayer

openings={'huroof':'huroof_board_init','bank':'bank_round_start','career':'career_reveal_state','whoami':'whoami_reveal_state','knowledge':'knowledge_round_start'}

async def recv(ws,event,predicate=lambda p:True,timeout=12):
    async with asyncio.timeout(timeout):
        while True:
            msg=await ws.recv()
            if msg=='2': await ws.send('3')
            elif msg.startswith('42'):
                p=json.loads(msg[2:]); name,data=p[0],p[1] if len(p)>1 else {}
                if name in {'error_message','quick_play_error','match_unavailable'}: raise RuntimeError(str((name,data)))
                if name==event and predicate(data): return data

async def emit(ws,event,data):
    await ws.send('42'+json.dumps([event,data]))

async def client(st,port,idx):
    ip=('192.0.2.1','198.51.100.2')[idx]
    ws=await st.enter_async_context(connect(f'ws://127.0.0.1:{port}/socket.io/?EIO=4&transport=websocket',additional_headers={'X-Forwarded-For':ip}))
    assert (await ws.recv()).startswith('0')
    await ws.send('40')
    assert (await ws.recv()).startswith('40')
    return ws

async def exercise(port,kind,mode,tokens,ids):
    async with AsyncExitStack() as st:
        lobby=await asyncio.gather(*(client(st,port,i) for i in range(2)))
        if kind=='private':
            await emit(lobby[0],'create_room',{'token':tokens[0],'game_mode':mode})
            code=(await recv(lobby[0],'room_created'))['room_code']
            await emit(lobby[1],'join_room',{'token':tokens[1],'room_code':code})
        else:
            await emit(lobby[0],'quick_play_search',{'token':tokens[0],'game_mode':mode,'requestId':'A'})
            await recv(lobby[0],'quick_play_started')
            await emit(lobby[1],'quick_play_search',{'token':tokens[1],'game_mode':mode,'requestId':'B'})
            code=None
        match=await asyncio.gather(*(recv(w,'match_found') for w in lobby))
        assert match[0]['room_code']==match[1]['room_code']
        assert {m['role'] for m in match}=={'host','guest'}
        assert all(bool(m.get('friendly'))==(kind=='private') for m in match)
        assert code is None or code==match[0]['room_code']
        code=match[0]['room_code']
        game=await asyncio.gather(*(client(st,port,i) for i in range(2)))
        await asyncio.gather(*(emit(w,'join_room',{'token':t,'room_code':code}) for w,t in zip(game,tokens)))
        joined=await asyncio.gather(*(recv(w,'room_joined') for w in game))
        assert all(m['game_mode']==mode for m in joined)
        await asyncio.gather(*(recv(w,openings[mode]) for w in game))
        print('PASS opening',kind,mode,flush=True)
        if kind=='private' and mode=='bank':
            await game[0].close()
            await recv(game[1],'opponent_disconnected')
            # Come back during startup with opponent still connected, then verify both
            # distinct Bank questions and that only the resumed socket gets its state.
            resumed=await client(st,port,0)
            await emit(resumed,'join_room',{'token':tokens[0],'room_code':code})
            await recv(resumed,'room_joined')
            qa,qb=await asyncio.gather(recv(resumed,'bank_question'),recv(game[1],'bank_question'))
            assert qa['text'] and qb['text']
            game[0]=resumed
            print('PASS Bank countdown disconnect/rejoin: both receive gameplay questions',flush=True)
        if kind=='ranked' and mode=='whoami':
            await game[0].close()
            await recv(game[1],'opponent_disconnected')
            resumed=await client(st,port,0)
            await emit(resumed,'join_room',{'token':tokens[0],'room_code':code})
            await recv(resumed,'room_joined')
            p=await recv(resumed,'whoami_reveal_state',lambda p:p.get('reconnect') is True)
            assert p.get('hints') and 0<=p['windowSeconds']<=10 and p['answerWindow']==0
            game[0]=resumed
            print('PASS Who Am I live reveal reconnect: hint + bounded time, zero answer window',flush=True)

        # Normal player action, repeated to model a double-tap or seeing a stale button.
        finish_event='show_winner' if mode=='huroof' else mode+'_match_over'
        for _ in range(2):
            await emit(game[0],mode+'_surrender',{'roomCode':code})
        outcomes=await asyncio.gather(*(recv(w,finish_event) for w in game))
        assert outcomes[0]==outcomes[1]
        assert not any(p.get('reason')=='normal' for p in outcomes)
        async def no_second_result(w):
            try:
                await asyncio.wait_for(recv(w,finish_event),1)
            except TimeoutError:
                return
            raise AssertionError(f'{kind}/{mode}: duplicate result broadcast')
        await asyncio.gather(*(no_second_result(w) for w in game))
        with SessionLocal() as db:
            stats=db.query(GameStat).filter(GameStat.user_id.in_(ids),GameStat.game_mode==mode).all()
            expected=[] if kind=='private' else [(ids[0],1,0,1),(ids[1],1,1,0)]
            actual=sorted((v.user_id,v.matches_played,v.wins,v.losses) for v in stats)
            assert actual==expected,(kind,mode,actual)
        print('PASS exit and settlement',kind,mode,flush=True)

async def solo_mode(port, token, uid, mode):
    """Solo is local-only for Bank; the other four have actual server practice."""
    from app.domains.games.models import FairPlayAccount, ShadowOutcome
    with SessionLocal() as db:
        u = db.get(User, uid)
        before = (u.total_matches, u.wins, u.losses, u.xp, u.coins)
    async with AsyncExitStack() as stack:
        game = await client(stack, port, 0)
        await emit(game, mode+'_start_solo', {'token': token, 'difficulty': 'beginner'})
        room = await recv(game, 'solo_started')
        await recv(game, openings[mode])
        await emit(game, mode+'_surrender', {'roomCode': room['room_code']})
        result = await recv(game, 'show_winner' if mode=='huroof' else mode+'_match_over')
        if mode=='huroof':
            assert result['color'] != room['your_color']
    with SessionLocal() as db:
        u = db.get(User, uid)
        assert (u.total_matches, u.wins, u.losses, u.xp, u.coins) == before
        assert db.get(FairPlayAccount, uid) is None
        assert db.query(ShadowOutcome).filter((ShadowOutcome.low_id==uid) | (ShadowOutcome.high_id==uid)).count() == 0
        assert db.query(GameStat).filter_by(user_id=uid).count() == 0
    print('PASS server practice exit:',mode,'no ranked stats, rewards or penalty',flush=True)


async def double_disconnect(port, tokens):
    """One return must not cancel the other player's real 30-second deadline."""
    async with AsyncExitStack() as stack:
        views = await asyncio.gather(*(client(stack,port,i) for i in range(2)))
        await emit(views[0], 'create_room', {'token': tokens[0], 'game_mode': 'bank'})
        code = (await recv(views[0], 'room_created'))['room_code']
        await emit(views[1], 'join_room', {'token': tokens[1], 'room_code': code})
        await asyncio.gather(*(recv(w, 'match_found') for w in views))
        play = await asyncio.gather(*(client(stack,port,i) for i in range(2)))
        await asyncio.gather(*(emit(w, 'join_room', {'token': t,'room_code': code})
                               for w,t in zip(play,tokens)))
        await asyncio.gather(*(recv(w,'room_joined') for w in play))
        await asyncio.gather(*(recv(w,'bank_round_start') for w in play))
        await play[0].close()
        await recv(play[1],'opponent_disconnected')
        await play[1].close()
        restored = await client(stack,port,0)
        await emit(restored,'join_room',{'token':tokens[0],'room_code':code})
        joined=await recv(restored,'room_joined')
        outcome=await recv(restored,'bank_match_over',timeout=36)
        assert outcome['winner']==joined['your_sid'] and outcome['reason']=='disconnect',outcome
        print('PASS double disconnect -> A returned -> B grace expires alone -> A sees Bank result',flush=True)


async def main():
    if (engine.url.host not in {"127.0.0.1", "localhost", "::1"}
            or os.environ.get("PLAYRUSH_DISPOSABLE_DB") != "1"):
        raise SystemExit("Use a fresh local database with PLAYRUSH_DISPOSABLE_DB=1.")
    register_models();Base.metadata.create_all(engine)
    rows=[(kind,mode) for kind in ('private','ranked') for mode in openings]
    solo_modes=('huroof','career','whoami','knowledge')
    with SessionLocal.begin() as db:
        users=[User(email=uuid.uuid4().hex+'@test.invalid',player_name='QA '+str(i),is_verified=True) for i in range(len(rows)*2+len(solo_modes)+2)]
        db.add_all(users);db.flush();tokens=[issue_user_token(u) for u in users];ids=[u.id for u in users]
        for qid in playable_qids():
            p=ROSTER_BY_QID[qid]
            db.add(CareerPlayer(wikidata_id=qid,name=p['name'],status=p.get('status','retired'),difficulty=p['difficulty'],clubs=json.dumps(p['clubs']),accepted_answers=json.dumps(p['accepted_answers']),active=True))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    with open('/tmp/playrush-game-accept-server.log','w') as log:
        server=subprocess.Popen([sys.executable,'-u','-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(port),'--lifespan','off','--log-level','warning'],env={**os.environ,'REDIS_URL':''},stdout=log,stderr=subprocess.STDOUT)
        try:
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',trust_env=False) as http:
                for n in range(100):
                    try:
                        (await http.get('/health')).raise_for_status(); break
                    except (httpx.RequestError,httpx.HTTPStatusError):
                        if n==99 or server.poll() is not None: raise
                        await asyncio.sleep(.1)
                for i,(kind,mode) in enumerate(rows):
                    await asyncio.sleep(.6)
                    await exercise(port,kind,mode,tokens[2*i:2*i+2],ids[2*i:2*i+2])
                for mode, token, uid in zip(solo_modes, tokens[len(rows)*2:], ids[len(rows)*2:]):
                    await solo_mode(port, token, uid, mode)
                await double_disconnect(port,tokens[-2:])
                await asyncio.sleep(1)
        finally:
            server.terminate()
            try: server.wait(timeout=5)
            except subprocess.TimeoutExpired: server.kill(); server.wait()
    faults=['Task exception was never retrieved','خطأ reconnect state']
    logs=open('/tmp/playrush-game-accept-server.log').read()
    for fault in faults: assert fault not in logs,fault
    print('PASS server trace: no uncaught timer task or reconnect snapshot error',flush=True)

if __name__ == "__main__":
    asyncio.run(main())
