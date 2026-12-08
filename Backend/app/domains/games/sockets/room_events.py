import secrets
import time
import string
import asyncio
from app.sockets.state import connected_players
from app.sockets.disconnect_grace import cancel_disconnect_grace
from app.domains.games.core_manager import _create_game_state, create_room, join_room, get_room_state
from app.domains.wallet.reward_service import get_player_full_stats, get_clean_avatar
from app.sockets.auth_helper import verify_socket_token


def register_room_events(sio):

    @sio.on('create_room')
    async def handle_create_room(sid, data):
        token = data.get('token')

        # إنشاء غرفة خاصة يتطلب توكن صالح
        user, db = verify_socket_token(token)
        if not user:
            await sio.emit('error_message', 'يجب تسجيل الدخول لإنشاء غرفة خاصة', to=sid)
            return
        host_uid = user.id
        host_name = user.player_name or 'لاعب'
        avatar = get_clean_avatar(user.avatar, host_name)
        db.close()

        game_mode = data.get('game_mode')
        if game_mode not in ('huroof', 'bank', 'career', 'whoami', 'knowledge'):
            await sio.emit('error_message', 'اللعبة غير متاحة', to=sid)
            return

        # room_code بـ secrets بدل random — يمنع تخمين كود الغرفة الخاصة
        alphabet = string.ascii_uppercase + string.digits
        room_code = ''.join(secrets.choice(alphabet) for _ in range(6))

        room = create_room(room_code, sid, host_name, 2, game_mode, "0.0.0.0", avatar, "private")
        room['players'][0].update(user_id=host_uid, token=token)
        room['user_ids'] = {sid: host_uid}
        # هذا الـ worker مالك الغرفة الخاصة
        from app.core import cluster
        await cluster.claim_room(room_code)
        await sio.emit('room_created', {'room_code': room_code, 'players': [{k:v for k,v in p.items() if k not in ('token','user_id')} for p in room['players']]}, to=sid)

    @sio.on('join_room')
    async def handle_join_room(sid, data):
        room_code = data.get('room_code')
        token = data.get('token')

        # نجلب الاسم والأفاتار من DB إن وُجد التوكن — يمنع انتحال الهوية
        user, db = verify_socket_token(token)
        joining_user_id = None
        if user:
            player_name = user.player_name or 'مجهول'
            avatar = get_clean_avatar(user.avatar, player_name)
            joining_user_id = user.id
            db.close()
        else:
            await sio.emit('error_message', 'انتهت الجلسة؛ سجل الدخول مجددًا', to=sid)
            return

        waiting_room = get_room_state(room_code)
        if not waiting_room:
            from app.domains.games.match_recovery import last_result
            result = await asyncio.to_thread(last_result, room_code, joining_user_id)
            await sio.emit('match_unavailable',result,to=sid)
            await sio.emit('error_message','الغرفة غير موجودة أو انتهت صلاحيتها',to=sid)
            return
        if waiting_room['state'] == 'waiting' and any(
            player.get('user_id') == joining_user_id for player in waiting_room['players']
        ):
            await sio.emit('error_message', 'أنت موجود بالفعل في هذه الغرفة', to=sid)
            return

        success, msg = join_room(room_code, sid, player_name, avatar, user_id=joining_user_id)
        print(f" [join_room] sid={sid} uid={joining_user_id} name={player_name!r} room={room_code}  success={success} msg={msg!r}")
        if not success:
            await sio.emit('error_message', msg, to=sid)
            return

        # نخزّن user_id مباشرة على اللاعب (مصدر حقيقة ثابت لا يتأثر بتغيّر sid)
        room_obj = get_room_state(room_code)
        if room_obj and room_obj['type'] == 'private' and room_obj['state'] == 'waiting':
            host, guest = room_obj['players'] if len(room_obj['players']) == 2 else (None, None)
            if guest and guest['sid'] == sid:
                guest['token'] = token
                mode = room_obj['game_mode']
                room_obj['game_state'] = _create_game_state(mode, room_code, host, guest)
                room_obj['state'] = 'starting'
                room_obj['type'] = 'friendly'
                room_obj['user_ids'][sid] = joining_user_id
                players = [{k: player[k] for k in ('name', 'avatar', 'color', 'role')}
                           for player in (host, guest)]
                for player in (host, guest):
                    await sio.emit('match_found', {
                        'room_code': room_code, 'role': player['role'], 'players': players,
                        'friendly': True, 'gameMode': mode,
                    }, to=player['sid'])
                return

        if room_obj and joining_user_id:
            for p in room_obj['players']:
                if p['sid'] == sid:
                    p['user_id'] = joining_user_id

        from app.domains.games.reconnect import remap_match_sid
        returned_during_grace = False
        if room_obj and msg == 'reconnected':
            for player in room_obj['players']:
                if player.get('sid') == sid:
                    old_sid = player.get('old_sid')
                    returned_during_grace = cancel_disconnect_grace(room_code, old_sid)
                    remap_match_sid(room_obj, old_sid, sid)

        # مزامنة شاملة: نربط sids المحرك بلاعبي الغرفة الحاليين عبر
        # user_id (مصدر الحقيقة الثابت). يعالج جذر KeyError/فشل الدور:
        # حالة اللعبة تُنشأ بـsids الطابور، ثم اللاعبون ينضمون بـsids
        # مختلفة — بلا هذه المزامنة يبقى p1/p2/turn على sids قديمة.
        if room_obj and room_obj.get('game_state'):
            gs = room_obj['game_state']
            if hasattr(gs, 'remap_sid'):
                # نبني خريطة uid  sid الحالي من لاعبي الغرفة
                uid_to_sid = {p.get('user_id'): p.get('sid')
                              for p in room_obj['players'] if p.get('user_id')}
                # p1/p2 بالمحرك: نطابقهما بترتيب اللاعبين عبر user_id
                players = room_obj['players']
                for slot in ('p1', 'p2'):
                    cur = getattr(gs, slot, None)
                    if cur is None:
                        continue
                    # اللاعب صاحب هذا الـslot: نجده بالـsid القديم أو الترتيب
                    match_p = next((p for p in players if p.get('sid') == cur), None)
                    if match_p is None:
                        # الـsid تغيّر — نطابق بالترتيب (p1=players[0], p2=players[1])
                        idx = 0 if slot == 'p1' else 1
                        if idx < len(players):
                            new_sid = players[idx].get('sid')
                            if new_sid and new_sid != cur:
                                gs.remap_sid(cur, new_sid)

        # (احتياط) reconnect صريح بـold_sid
        if msg == "reconnected":
            if room_obj and room_obj.get('game_state'):
                gs = room_obj['game_state']
                for p in room_obj['players']:
                    if p['sid'] == sid and p.get('old_sid') and p['old_sid'] != sid:
                        old = p['old_sid']
                        if hasattr(gs, 'remap_sid'):
                            gs.remap_sid(old, sid)
                        if getattr(gs, 'p1', None) == old: gs.p1 = sid
                        if getattr(gs, 'p2', None) == old: gs.p2 = sid
                        if getattr(gs, 'turn', None) == old: gs.turn = sid
                        if getattr(gs, 'buzzed_player', None) == old: gs.buzzed_player = sid

        await sio.enter_room(sid, room_code)

        room = get_room_state(room_code)

        game_mode = room.get('game_mode', 'huroof')
        # نميّز مباراة الصديق (الودية) في الحالة المعروضة
        _loc = f'playing_{game_mode}'
        if room.get('type') == 'friendly':
            _loc += '_friendly'
        # نحافظ على user_id الموجود (لا نفقده عند تحديث الحالة)
        _existing_uid = connected_players.get(sid, {}).get('user_id')
        connected_players[sid] = {
            'name': player_name,
            'avatar': avatar,
            'location': _loc,
            'token': token,
            'user_id': _existing_uid or joining_user_id,
        }

        # نبثّ delta صغيراً (ليظهر "يخوض معركة" لحظياً بلا تحديث الصفحة)
        try:
            from app.domains.games.sockets.lobby import presence_delta
            await presence_delta(sio, sid, 'update')
        except Exception:
            pass

        safe_room = {k: v for k, v in room.items() if k not in ('game_state', 'sid_aliases')}
        fetch_tasks = []

        for p in safe_room['players']:
            if p.get('sid') == sid and token:
                p['token'] = token
            p_token = p.get('token') or (
                connected_players.get(p['sid'], {}).get('token') if p.get('sid') else None
            )
            fetch_tasks.append(get_player_full_stats(p_token, p['name'], p.get('avatar', '')))

        stats_results = await asyncio.gather(*fetch_tasks)
        for i, p in enumerate(safe_room['players']):
            p['stats'] = stats_results[i]
            if p['stats']:
                p['avatar'] = p['stats']['avatar']

        # نزيل الحقول الداخلية قبل الإرسال للعميل (user_id, old_sid)
        safe_room['players'] = [
            {k: v for k, v in p.items() if k not in ('user_id', 'old_sid', 'token', '_socket_joined_sid')}
            for p in safe_room['players']
        ]

        # نحسب علاقة هذا اللاعب بخصمه (لإظهار زر الصداقة/الحظر الصحيح)
        # نقرأ user_id من كائن اللاعب مباشرةً (أوثق من user_ids map الذي قد يتأخّر بناؤه)
        me_player  = next((p for p in room['players'] if p.get('sid') == sid), None)
        opp_player = next((p for p in room['players'] if p.get('sid') != sid), None)
        my_uid  = (me_player or {}).get('user_id') or (room.get('user_ids') or {}).get(sid)
        opp_uid = (opp_player or {}).get('user_id')
        relation = 'none'
        if my_uid and opp_uid:
            from app.domains.users.friends import (are_friends, is_blocked_between,
                                              i_blocked_them, get_pending_requests)
            if is_blocked_between(my_uid, opp_uid):
                relation = 'i_blocked' if i_blocked_them(my_uid, opp_uid) else 'they_blocked'
            elif are_friends(my_uid, opp_uid):
                relation = 'friends'
            else:
                # هل يوجد طلب معلّق؟ ومن أرسله؟
                incoming = [r.get('id') for r in get_pending_requests(my_uid)]  # من أرسلوا لي
                if opp_uid in incoming:
                    relation = 'pending_incoming'   # الخصم أرسل لي  أقدر أقبل
                else:
                    outgoing = [r.get('id') for r in get_pending_requests(opp_uid)]  # من أرسلوا للخصم
                    if my_uid in outgoing:
                        relation = 'pending_outgoing'  # أنا أرسلت له  في انتظار الرد
        safe_room['opponent_relation'] = relation
        safe_room['opponent_user_id'] = opp_uid  # لقبول الطلب الوارد داخل المباراة
        # sid هذا اللاعب صراحةً — الجذر الأمتن: الواجهة تعرف sid الخادم
        # الخاص بها يقيناً بدل تخمينه من socket.id أو مطابقة الاسم (كانت
        # تفشل لو اختلف الاسم بين DB والواجهة  المشكلة الأزلية).
        safe_room['your_sid'] = sid

        await sio.emit('room_joined', safe_room, to=sid)
        # الانضمام وحده لا يكفي: لا تبدأ المباراة قبل إشعار كل طرف ببيانات غرفته.
        # نربط الجاهزية بمعرّف الاتصال حتى لا يرثها اتصال بديل أو منقطع.
        if get_room_state(room_code) is not room:
            return
        player = next((p for p in room['players'] if p.get('sid') == sid), None)
        if player is None:
            return
        player['_socket_joined_sid'] = sid
        await sio.emit('update_players_stats', safe_room['players'], room=room_code)
        await sio.emit('player_joined', {'player': player_name}, room=room_code)

        # بدء المباراة تلقائياً عند انضمام الطرفين فعلياً لغرفة socket.io
        gs_check = room.get('game_state')
        all_connected = all(p.get('sid') and p.get('_socket_joined_sid') == p['sid']
                            for p in room['players'])
        both_present = len(room['players']) >= 2 and all_connected
        print(f" [join_room] room={room_code} game_mode={room.get('game_mode')} "
              f"players={[{'sid': p.get('sid'), 'uid': p.get('user_id'), 'name': p.get('name'), 'joined': bool(p.get('sid') and p.get('_socket_joined_sid') == p['sid'])} for p in room['players']]} "
              f"state={room['state']} both_present={both_present} has_gs={gs_check is not None}")
        if both_present and room['state'] == 'starting' and gs_check:
            room['state'] = 'playing'
            from app.domains.games.help_policy import freeze_match_loadouts
            await asyncio.to_thread(freeze_match_loadouts, room)
            # نضمن أن p1/p2/turn تشير للـ sids الحالية (لا القديمة من اللوبي)
            # نربط حسب اللون: green=host=p1, orange=guest=p2
            green_player = next((p for p in room['players'] if p.get('color') == 'green'), None)
            orange_player = next((p for p in room['players'] if p.get('color') == 'orange'), None)
            if green_player and orange_player:
                old_p1, old_p2 = gs_check.p1, gs_check.p2
                sids_changed = (old_p1 != green_player['sid'] or old_p2 != orange_player['sid'])

                # huroof يستخدم turn؛ ألعاب أخرى قد لا تملكه
                turn_was_green = getattr(gs_check, 'turn', old_p1) == old_p1
                gs_check.p1 = green_player['sid']
                gs_check.p2 = orange_player['sid']
                if hasattr(gs_check, 'turn'):
                    gs_check.turn = gs_check.p1 if turn_was_green else gs_check.p2

                # نعيد بناء مفاتيح النقاط/السترايك فقط لو الـ sids تغيّرت (انتقال لوبيلعبة)
                # لو لم تتغيّر (اتصال مباشر) نبقيها كما هي لتجنّب مسح بيانات جارية
                if sids_changed:
                    if hasattr(gs_check, 'scores'):
                        gs_check.scores = {gs_check.p1: 0, gs_check.p2: 0}
                    if hasattr(gs_check, 'strikes'):
                        gs_check.strikes = {gs_check.p1: 0, gs_check.p2: 0}
                    if hasattr(gs_check, 'helps_used'):
                        gs_check.helps_used = {gs_check.p1: set(), gs_check.p2: set()}
                    # [knowledge] points + total_strikes مفهرسة بالsid —
                    # يجب إعادة بنائها كذلك وإلا KeyError يوقف close_round
                    if hasattr(gs_check, 'points'):
                        gs_check.points = {gs_check.p1: 0, gs_check.p2: 0}
                    if hasattr(gs_check, 'total_strikes'):
                        gs_check.total_strikes = {gs_check.p1: 0, gs_check.p2: 0}
                    # نستدعي _sync_keys كشبكة أمان إضافية لو كانت اللعبة تملكها
                    if hasattr(gs_check, '_sync_keys'):
                        gs_check._sync_keys()

                # نبني user_ids من user_id المخزّن على كل لاعب (ثابت)
                new_uids = {}
                for p in room['players']:
                    if p.get('user_id') is not None:
                        new_uids[p['sid']] = p['user_id']
                if new_uids:
                    room['user_ids'] = new_uids

            game_mode = room.get('game_mode', 'huroof')
            if game_mode == 'huroof':
                from app.domains.games.huroof.events import start_huroof_opening
                room['opening_draw_pending'] = True
                sio.start_background_task(start_huroof_opening, room_code)
            elif game_mode == 'career':
                # مسيرة لاعب: نُعلم الطرفين أن اللعبة جاهزة، ثم نبدأها
                # gs_check.stage == 'waiting' يضمن أننا لا نبدأ مرتين
                if gs_check.stage == 'waiting':
                    print(f" [career] بدء المباراة | room={room_code} | players={len(room['players'])}")
                    await sio.emit('career_ready', {'roomCode': room_code}, room=room_code)
                    try:
                        from app.domains.games.career.events import trigger_career_start
                        await trigger_career_start(sio, room_code)
                        print(f" [career] trigger_career_start اكتمل | room={room_code}")
                    except Exception as _e:
                        print(f" [career] خطأ بدء: {_e}")
                        import traceback; traceback.print_exc()
                else:
                    print(f" [career] تجاهل trigger مكرر | room={room_code} | stage={gs_check.stage}")

            elif game_mode == 'knowledge':
                # ماذا تعرف: نُعلم الطرفين ثم نبدأ أول سؤال
                gs_check = room.get('game_state')
                if gs_check and getattr(gs_check, 'stage', '') == 'waiting':
                    await sio.emit('knowledge_ready', {'roomCode': room_code}, room=room_code)
                    try:
                        from app.domains.games.knowledge.events import trigger_knowledge_start
                        await trigger_knowledge_start(sio, room_code)
                    except Exception as _e:
                        print(f" [knowledge] خطأ بدء: {_e}")
                        import traceback; traceback.print_exc()

            elif game_mode == 'bank':
                # البنك: نُعلم الطرفين ثم نبدأ أول دور
                if gs_check.stage == 'waiting':
                    print(f" [bank] بدء المباراة | room={room_code}")
                    await sio.emit('bank_ready', {'roomCode': room_code}, room=room_code)
                    try:
                        from app.domains.games.bank.events import trigger_bank_start
                        await trigger_bank_start(sio, room_code)
                    except Exception as _e:
                        print(f" [bank] خطأ بدء: {_e}")
                        import traceback; traceback.print_exc()

            elif game_mode == 'whoami':
                # من أنا: نُعلم الطرفين ثم نبدأ أول شخصية
                gs_check = room.get('game_state')
                if gs_check and getattr(gs_check, 'stage', '') == 'waiting':
                    await sio.emit('whoami_ready', {'roomCode': room_code}, room=room_code)
                    try:
                        from app.domains.games.whoami.events import trigger_whoami_start
                        await trigger_whoami_start(sio, room_code)
                    except Exception as _e:
                        print(f" [whoami] خطأ بدء: {_e}")
                        import traceback; traceback.print_exc()

        if msg in ["reconnected", "reconnected_ready"]:
            if returned_during_grace:
                opponent_sid = next((p.get('sid') for p in room['players']
                                     if p.get('sid') and p['sid'] != sid), None)
                if opponent_sid:
                    await sio.emit('opponent_reconnected', {'msg': 'عاد الخصم للعب!'}, to=opponent_sid)

            gs = room.get('game_state')
            reconnect_game_mode = room.get('game_mode', 'huroof')

            if reconnect_game_mode == 'huroof' and gs and hasattr(gs, 'board'):
                # إعادة إرسال حالة حروف للاعب العائد
                await sio.emit('huroof_board_init', {'board': gs.board, 'opening_draw': bool(room.get('opening_draw_pending'))}, to=sid)
                if room['state'] == 'playing' and not room.get('opening_draw_pending'):
                    await sio.emit('huroof_turn_changed', {
                        'turn_sid': gs.turn,
                        'turn_color': ('green' if gs.turn == gs.p1 else 'orange')
                    }, room=room_code)
                    if gs.stage != 'selecting' and gs.current_question and gs.active_hex:
                        await sio.emit('huroof_hex_locked', {
                            'hexIndex': gs.active_hex['index'],
                            'letter': gs.active_hex['letter']
                        }, to=sid)
                        from math import ceil
                        from app.domains.games.huroof.events import public_question_payload
                        await sio.emit('huroof_new_question', {
                            'questionData': public_question_payload(gs.current_question),
                            'round': 'r1',
                            'timer': max(0, ceil((gs.active_timer or {}).get('ends_at', 0) - time.time()))
                        }, to=sid)

                    if gs.stage.startswith('answer_') and gs.buzzed_player == sid:
                        import time as _clock
                        from math import ceil
                        remaining = max(0, ceil((gs.active_timer or {}).get('ends_at', 0) - _clock.time()))
                        await sio.emit('huroof_chance_transfer', {'to_sid':sid, 'timer':remaining, 'round':gs.stage.replace('answer_', '')}, to=sid)

            elif reconnect_game_mode == 'career' and gs:
                # إعادة إرسال حالة مسيرة لاعب للاعب العائد
                if room['state'] == 'playing' and gs.stage != 'waiting':
                    try:
                        from app.domains.games.career.events import send_career_reconnect_state
                        await send_career_reconnect_state(sio, room_code, sid)
                    except Exception as _re:
                        print(f" [career] خطأ reconnect state: {_re}")

            elif reconnect_game_mode == 'whoami' and gs:
                # إعادة إرسال حالة «من أنا» للاعب العائد
                if room['state'] == 'playing' and gs.stage != 'waiting':
                    try:
                        from app.domains.games.whoami.events import send_whoami_reconnect_state
                        await send_whoami_reconnect_state(sio, room_code, sid)
                    except Exception as _re:
                        print(f" [whoami] خطأ reconnect state: {_re}")

            elif reconnect_game_mode == 'bank' and gs:
                # إعادة إرسال حالة البنك للاعب العائد
                if room['state'] == 'playing' and gs.stage != 'waiting':
                    try:
                        # رُبط هذا اللاعب سابقاً بهويته. غياب معرّف الخصم
                        # أثناء انقطاعه ليس سبباً لنقل حالته للاعب العائد.
                        ps = gs.pstate.get(sid, {})
                        await sio.emit('bank_state', {
                            'safe': gs.safe, 'temp': {sid: ps.get('temp', 0)},
                            'round': gs.round, 'totalRounds': gs.TOTAL_ROUNDS,
                            'stage': gs.stage,
                        }, to=sid)
                        q = ps.get('question')
                        if q and gs.stage == 'playing' and not ps.get('done'):
                            await sio.emit('bank_question', {
                                'id': q['id'], 'text': q['q'],
                                'category': q.get('cat', ''),
                                'remaining': round(gs.remaining(sid), 1),
                            }, to=sid)
                        if ps.get('answering'):
                            import time as _clock
                            await sio.emit('bank_answering', {
                                'answerWindow': max(0, ps.get('answer_deadline', _clock.time()) - _clock.time()),
                                'remaining': round(gs.remaining(sid), 1),
                            }, to=sid)
                    except Exception as _re:
                        print(f" [bank] خطأ reconnect state: {_re}")

    @sio.on('start_game')
    async def handle_start_game(sid, data):
        room_code = data.get('room_code')
        room = get_room_state(room_code)
        if room and room.get('host') == sid and room.get('state') == 'waiting':
            room['state'] = 'starting'
            await sio.emit('game_started', {'roomCode': room_code}, room=room_code)