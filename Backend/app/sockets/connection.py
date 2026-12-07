import asyncio
from app.sockets.state import connected_players, game_lobby_players, disconnect_timers
from app.sockets.disconnect_grace import (cancel_room_graces, disconnect_result,
                                         forget_disconnect_grace)
from app.domains.games.core_manager import leave_room, get_room_state, rooms
from app.domains.games.room_policy import is_ranked_room
from app.domains.wallet.reward_service import record_match_result
from app.domains.games.sockets.lobby import return_players_to_lobby, presence_delta # نستوردها من ملف اللوبي

def register_connection_events(sio):
    async def handle_disconnection_timeout(room_code, old_sid):
        task = asyncio.current_task()
        try:
            await asyncio.sleep(30)
            room = get_room_state(room_code)
            if not room or room.get('state') != 'playing':
                return
            missing = next((p for p in room['players']
                            if p.get('old_sid') == old_sid and p.get('sid') is None), None)
            if not missing:
                return
            winner = next((p for p in room['players'] if p is not missing), None)
            mode = room.get('game_mode', 'huroof')
            # اقفل الحالة ومؤقتاتها قبل كتابة النتيجة كي لا تتسابق نهايتان.
            room['state'] = 'finished'
            gs = room.get('game_state')
            if gs:
                gs.state_version += 9999
                gs.stage = 'finished'
            cancel_room_graces(room_code, except_task=task)
            if winner and is_ranked_room(room):
                await asyncio.to_thread(record_match_result, winner, missing, mode,
                                        extra={'reason': 'surrender'})
            event, payload = disconnect_result(mode, room, winner)
            await sio.emit(event, payload, room=room_code)
            await return_players_to_lobby(sio, room)
            if rooms.get(room_code) is room:
                rooms.pop(room_code, None)
        except asyncio.CancelledError:
            pass  # عاد اللاعب قبل انقضاء المهلة
        except Exception as e:
            print(f" [Timeout handler] {type(e).__name__}: {e}")
        finally:
            forget_disconnect_grace(room_code, old_sid, task)

    @sio.event
    async def connect(sid, environ):
        # Connect event: نفحص banned IP/users قبل قبول الاتصال
        # Anti-Cheat: rate limit على connections من نفس IP
        from app.sockets.network_address import connection_address
        client_ip = connection_address(environ)

        from app.core.anticheat import check_action_rate, report_violation, Severity
        # حد أقصى 10 connections/ثانية من نفس IP
        rate_issue = check_action_rate(f"ip:{client_ip}", 'socket_connect', max_per_second=10)
        if rate_issue:
            print(f" [connect] rejected ip={client_ip} reason={rate_issue}")
            return False  # يرفض الاتصال


        # نخزّن الـ IP مؤقتاً للاستخدام في منع اللعب ضد النفس/نفس المنطقة
        from app.sockets.state import sid_ip_map
        sid_ip_map[sid] = client_ip
        # عنقود: نسجّل أي worker يملك هذا الاتصال (no-op بلا Redis)
        from app.core import cluster
        await cluster.register_conn(sid)

    @sio.event
    async def disconnect(sid):
        # تنظيف خريطة الـ IP
        from app.sockets.state import sid_ip_map
        sid_ip_map.pop(sid, None)
        from app.domains.games.core_manager import remove_from_queue
        remove_from_queue(sid)
        # عنقود: إلغاء تسجيل الاتصال (no-op بلا Redis)
        from app.core import cluster
        await cluster.unregister_conn(sid)

        if sid in connected_players:
            del connected_players[sid]
            # delta صغير (pid فقط) بدل بث القائمة الكاملة للجميع
            await presence_delta(sio, sid, 'leave')

        # تنظيف قوائم لوبيات الألعاب (بدون بث — الواجهة تشتق القوائم من نظام الحضور)
        for game_mode, players in game_lobby_players.items():
            players.pop(sid, None)
                    
        # تنظيف طابور البحث: لو انقطع اللاعب وهو يبحث، نزيل قفله
        # فوراً — وإلا يبقى عالقاً في Redis حتى 120ث ويمنعه من البحث
        # ثانيةً برسالة "أنت بالفعل في البحث من جهاز آخر".
        try:
            from app.domains.games.sockets.matchmaking import _cluster_leave_queue
            await _cluster_leave_queue(sid)
        except Exception as _e:
            print(f" [disconnect] تنظيف طابور البحث: {_e}")

        # مسار انقطاع الغرفة — مشترك بين الانقطاع المحلي وإشعار
        # sid_gone القادم من worker آخر (الغرفة قد تعيش عند مالك آخر)
        await _room_disconnect(sid)
        from app.core import cluster as _cl
        await _cl.broadcast_sid_gone(sid)

    async def _room_disconnect(sid):
        room_code, room = leave_room(sid)
        if room_code and room and room.get('state') == 'playing':
            key = (room_code, sid)
            if key not in disconnect_timers:
                disconnect_timers[key] = asyncio.create_task(handle_disconnection_timeout(room_code, sid))
            await sio.emit('opponent_disconnected', {'msg': 'انقطع اتصال الخصم، ننتظر عودته...'}, room=room_code)

    # نسجّل المسار كمعالج لإشعارات الانقطاع القادمة من workers أخرى
    from app.core import cluster as _cluster_reg
    _cluster_reg.on_remote_sid_gone = _room_disconnect