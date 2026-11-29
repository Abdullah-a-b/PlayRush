import re
import time
import json
import asyncio
from app.sockets.state import connected_players, global_chat_history, game_lobby_players, game_chat_history
from app.domains.wallet.reward_service import get_clean_avatar
from app.sockets.auth_helper import verify_socket_token


def _public_player(sid):
    """لاعب واحد بدون حقول داخلية (user_id/token) + pid كمفتاح ثابت للعميل."""
    p = connected_players.get(sid)
    if not p:
        return None
    d = {k: v for k, v in p.items() if k not in ('user_id', 'token')}
    d['pid'] = sid
    import time as _t
    d['ts'] = p.get('ts') or _t.time()
    return d


def _lobby_identity(token, data):
    user, db = verify_socket_token(token)
    try:
        if user:
            name = user.player_name or 'لاعب'
            return name, get_clean_avatar(user.avatar, name), user.id
        name = str(data.get('name', 'لاعب'))[:30]
        return name, get_clean_avatar(data.get('avatar', ''), name), None
    finally:
        if db is not None:
            db.close()


def _dedup_players(players):
    """🔁 منسحب عاد للوبي بsid جديد وسجلّه القديم (داخل اللعبة) لم ينتهِ
    TTL بعد → نسختان. نُبقي الأحدث (ts الأكبر) لكل اسم."""
    best = {}
    for pl in players:
        key = pl.get('name') or pl.get('pid')
        if key not in best or (pl.get('ts', 0) > best[key].get('ts', 0)):
            best[key] = pl
    return list(best.values())


def _public_players():
    """قائمة المتصلين كاملة — تُرسل كـ snapshot للمنضم الجديد فقط (to=sid)."""
    return _dedup_players([pl for s in list(connected_players.keys()) if (pl := _public_player(s))])


# ============================================================
# نظام الحضور بالفروقات (Delta Presence) — إصلاح بث اللوبي الكامل
# بدل بث القائمة الكاملة للجميع عند كل تغيير (N² traffic عند 5000 متصل)،
# نبث فرقاً صغيراً (لاعب واحد) والعميل يحدّث خريطته المحلية.
# snapshot الكامل يُرسل مرة واحدة فقط للمنضم الجديد.
#
# المرحلة ب: مع REDIS_URL يصبح المخزن *عالمياً* عبر كل الـ workers:
#   - كل فرق join/update يكتب `pr:presence:{sid}` (TTL 90ث) — write-through.
# - snapshot يقرأ من Redis  المنضم يرى لاعبي كل الـ workers.
#   - heartbeat كل 30ث يجدد TTL لاعبي هذا الـ worker؛ لو worker انهار،
#     لاعبوه يختفون من الحضور خلال ≤90ث تلقائياً (تنظيف ذاتي).
# - فشل Redis في أي لحظة  سقوط رشيق للوضع المحلي (المنصة لا تقف).
# ============================================================
_PRESENCE_KEY = 'pr:presence:'
_PRESENCE_TTL = 90


async def _presence_redis():
    """عميل Redis إن كان مفعّلاً وحيّاً، وإلا None (وضع محلي)."""
    from app.infrastructure.redis_client import redis_enabled, redis_available, get_redis
    if not redis_enabled():
        return None
    if not await redis_available():
        return None
    return get_redis()


_presence_snapshot_task = None


async def _read_presence_snapshot():
    players = None
    r = await _presence_redis()
    if r is not None:
        try:
            players, cursor = [], 0
            while True:
                cursor, batch = await r.scan(cursor=cursor, match=_PRESENCE_KEY + '*', count=1000)
                if batch:
                    for value in await r.mget(batch):
                        if value:
                            try:
                                players.append(json.loads(value))
                            except ValueError:
                                continue
                if cursor == 0:
                    break
        except Exception:
                            pass
        except Exception as e:
            print(f" [presence] قراءة Redis فشلت — snapshot محلي: {e}")
            players = None
    if players is None:
        players = _public_players()
    else:
        players = _dedup_players(players)
    return players


async def _load_presence_snapshot():
    try:
        return await asyncio.wait_for(_read_presence_snapshot(), timeout=2)
    except TimeoutError:
        return _public_players()


async def send_presence_snapshot(sio, to_sid):
    global _presence_snapshot_task
    if _presence_snapshot_task is None or _presence_snapshot_task.done():
        _presence_snapshot_task = asyncio.create_task(_load_presence_snapshot())
    players = await asyncio.shield(_presence_snapshot_task)
    # 🧢 سقف الحمولة: مع آلاف المتصلين لا نرسل القائمة كاملة —
    # أول SNAPSHOT_CAP سجلاً + العدد الإجمالي للعداد
    SNAPSHOT_CAP = 300
    total = len(players)
    if total > SNAPSHOT_CAP:
        players = players[:SNAPSHOT_CAP]
    await sio.emit('online_players_snapshot',
                   {'players': players, 'total': total} if total > SNAPSHOT_CAP else players,
                   to=to_sid)


async def presence_delta(sio, sid, op):
    """يبث فرقاً صغيراً للجميع (عبر كل الـ workers مع Redis manager).
    op: 'join' | 'update' | 'leave' — مع write-through لمخزن Redis."""
    r = await _presence_redis()
    if op == 'leave':
        if r is not None:
            try:
                await r.delete(_PRESENCE_KEY + sid)
            except Exception:
                pass
        await sio.emit('online_player_delta', {'op': 'leave', 'pid': sid})
        return
    pl = _public_player(sid)
    if pl:
        if r is not None:
            try:
                await r.set(_PRESENCE_KEY + sid, json.dumps(pl, ensure_ascii=False), ex=_PRESENCE_TTL)
            except Exception:
                pass
        await sio.emit('online_player_delta', {'op': op, 'player': pl})


async def presence_heartbeat_loop(*_):
    """(supervised) يجدد TTL حضور لاعبي هذا الـ worker كل 30ث.
    SET كامل (لا EXPIRE فقط) — يعافي المفاتيح لو Redis أُفرغ."""
    from app.infrastructure.redis_client import redis_enabled
    if not redis_enabled():
        return  # لا Redis  لا حاجة للنبض
    while True:
        await asyncio.sleep(30)
        r = await _presence_redis()
        if r is None:
            continue
        try:
            pipe = r.pipeline()
            n = 0
            for s in list(connected_players.keys()):
                pl = _public_player(s)
                if pl:
                    pipe.set(_PRESENCE_KEY + s, json.dumps(pl, ensure_ascii=False), ex=_PRESENCE_TTL)
                    n += 1
            if n:
                await pipe.execute()
        except Exception as e:
            print(f" [presence] heartbeat: {e}")


async def return_players_to_lobby(sio, room):
    """
    يُستدعى بعد انتهاء معركة. مهمته:
    - تنظيف بيانات الـ avatar للاعبين (لو فيها قيم خبيثة)
    - لا يُحدّث location مسبقاً — اللاعب يحدّث location بنفسه عبر join_game_lobby
      عندما يصل فعلاً للوبي.
    """
    game_mode = room.get('game_mode', 'huroof')
    if game_mode not in game_lobby_players:
        game_lobby_players[game_mode] = {}

    for player in room.get('players', []):
        p_sid = player.get('sid')
        if not p_sid:
            continue
        p_name = player.get('name', 'لاعب')
        p_avatar = get_clean_avatar(player.get('avatar', ''), p_name)

        if p_sid in connected_players:
            connected_players[p_sid]['avatar'] = p_avatar
            # delta بدل بث القائمة الكاملة — لاعبان فقط تغيّرا
            await presence_delta(sio, p_sid, 'update')


def _sanitize_chat_text(raw: str) -> str:
    """فلتر نص الشات: يقص ويمنع الرسائل الفارغة."""
    return str(raw).strip()[:200]


def register_lobby_events(sio):

    @sio.on('join_global_lobby')
    async def join_global_lobby(sid, data):
        # نحاول التحقق من التوكن إن وُجد — إن لم يكن موجوداً نقبل بالاسم كـ guest
        token = data.get('token')
        player_name, avatar, _uid = await asyncio.to_thread(_lobby_identity, token, data)
        if (data.get('authenticatedOnly') and _uid is None) or not sio.manager.is_connected(sid, '/'):
            return

        # نخزّن user_id + token (للإشعارات الحية + الكتم) — كان مفقوداً هنا
        connected_players[sid] = {
            'name': player_name, 'avatar': avatar, 'location': 'global',
            'user_id': _uid, 'token': token
        }
        await sio.emit('chat_history', global_chat_history, to=sid)
        # snapshot كامل للمنضم فقط + delta صغير للجميع
        await send_presence_snapshot(sio, sid)
        await presence_delta(sio, sid, 'join')

    @sio.on('join_game_lobby')
    async def join_game_lobby(sid, data):
        token = data.get('token')
        game_mode = data.get('gameMode')

        # اللوبي يتطلب توكن صالح
        player_name, avatar, _uid = await asyncio.to_thread(_lobby_identity, token, data)
        if (data.get('authenticatedOnly') and _uid is None) or not sio.manager.is_connected(sid, '/'):
            return

        if game_mode not in game_lobby_players:
            game_lobby_players[game_mode] = {}
        if game_mode not in game_chat_history:
            game_chat_history[game_mode] = []

        game_lobby_players[game_mode][sid] = {'name': player_name, 'avatar': avatar}
        connected_players[sid] = {
            'name': player_name,
            'avatar': avatar,
            'location': game_mode,
            'token': token,  # نحتفظ بالتوكن للاستخدام الداخلي فقط (لا يُبث للعلن)
            'user_id': _uid
        }

        # snapshot كامل للمنضم فقط + delta صغير للجميع
        await send_presence_snapshot(sio, sid)
        await presence_delta(sio, sid, 'join')
        await sio.emit('game_chat_history', game_chat_history[game_mode], to=sid)

        # أُزيلت حلقة update_game_lobby_players:
        # كانت تبث قائمة بحجم N لكل لاعب باللوبي (N² رسائل لكل انضمام)
        # والواجهة لا تستمع لهذا الحدث أصلاً — لوبي اللعبة يشتق قائمته
        # من نظام الحضور بالفلترة على location.

    # ==========================================
    # رسائل الشات
    # ==========================================
    @sio.on('get_player_profile')
    async def get_player_profile(sid, data):
        """يجلب بروفايل لاعب + إحصائياته + علاقتي به (لفتحه من الإشعارات).
        data: { token, target_id, game_mode? }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        my_id = user.id
        db.close()

        target_id = (data or {}).get('target_id')
        try:
            target_id = int(target_id)
        except (TypeError, ValueError):
            target_id = None
        if not target_id:
            await sio.emit('player_profile_result', {'ok': False, 'msg': 'معرّف غير صالح'}, to=sid)
            return

        game_mode = (data or {}).get('game_mode') or None

        from app.domains.wallet.reward_service import fetch_stats_by_user_id
        import asyncio as _asyncio
        stats = await _asyncio.to_thread(fetch_stats_by_user_id, target_id, game_mode)

        # العلاقة الحالية (لإظهار زر الصداقة/الحظر الصحيح)
        relation = 'none'
        if target_id == my_id:
            relation = 'self'
        else:
            from app.domains.users.friends import (are_friends, is_blocked_between,
                                              i_blocked_them, get_pending_requests)
            if is_blocked_between(my_id, target_id):
                relation = 'i_blocked' if i_blocked_them(my_id, target_id) else 'they_blocked'
            elif are_friends(my_id, target_id):
                relation = 'friends'
            else:
                incoming = [r.get('id') for r in get_pending_requests(my_id)]
                if target_id in incoming:
                    relation = 'pending_incoming'
                else:
                    outgoing = [r.get('id') for r in get_pending_requests(target_id)]
                    if my_id in outgoing:
                        relation = 'pending_outgoing'

        await sio.emit('player_profile_result', {
            'ok': True, 'target_id': target_id,
            'stats': stats, 'relation': relation
        }, to=sid)

    @sio.on('get_quick_chat_catalog')
    async def get_quick_chat_catalog_handler(sid, data=None):
        """يُرسل قائمة العبارات الجاهزة للعميل (الأساسية + المشتراة)."""
        from app.core.quick_chat import get_catalog_for_user
        context = (data or {}).get('context', 'lobby') if isinstance(data, dict) else 'lobby'
        game = (data or {}).get('game') if isinstance(data, dict) else None
        # نجلب العبارات المشتراة للاعب (إن وُجد)
        owned_phrases = []
        try:
            uid = connected_players.get(sid, {}).get('user_id')
            if uid:
                from app.domains.wallet.cosmetics import get_owned_cosmetics
                owned_phrases = get_owned_cosmetics(uid)
        except Exception:
            owned_phrases = []
        catalog = get_catalog_for_user(context, owned_phrases, game)
        await sio.emit('quick_chat_catalog', catalog, to=sid)

    @sio.on('send_chat_message')
    async def send_chat_message(sid, data):
        """ رسالة جاهزة عامة (Quick Chat). العميل يرسل معرّف عبارة فقط —
        لا نص حر. الخادم يحوّل المعرّف لنصّه المعتمد. (الدردشة الحرة مؤجّلة)."""
        from app.core.anticheat import (
            check_account_rate, check_payload_safety,
            report_violation, is_temp_banned, Severity
        )

        if is_temp_banned(sid):
            return

        payload_issue = check_payload_safety(data, max_string_len=50)
        if payload_issue:
            await report_violation(sid, sio, f"chat:{payload_issue}", severity=Severity.HIGH)
            return

        # حد المعدّل (ضد السبام بالعبارات)
        rate_issue = await check_account_rate(sid, 'chat_message', max_per_second=2)
        if rate_issue:
            await report_violation(sid, sio, f"chat_spam:{rate_issue}", severity=Severity.MEDIUM)
            return

        if sid not in connected_players:
            return

        # فحص الكتم (من نظام البلاغات) — يبقى ساري حتى مع العبارات الجاهزة
        _uid = connected_players[sid].get('user_id')
        if _uid:
            from app.domains.support.player_reports import is_chat_muted
            if is_chat_muted(_uid):
                await sio.emit('chat_error', {'msg': 'أنت مكتوم من الشات بسبب بلاغات'}, to=sid)
                return

        # نقطة الأمان: نقبل معرّف عبارة فقط، ونحوّله لنصّه المعتمد من الخادم.
        from app.core.quick_chat import resolve_phrase, resolve_emoji
        phrase_id = data.get('phraseId') if isinstance(data, dict) else None
        text = resolve_phrase(phrase_id)
        if text is None:
            # معرّف غير صالح — محاولة تلاعب محتملة
            await report_violation(sid, sio, "chat:invalid_phrase_id", severity=Severity.MEDIUM)
            return
        emoji_id = resolve_emoji(phrase_id)

        # الاسم من server state لا من الـ data — يمنع انتحال الهوية
        sender_name = connected_players[sid].get('name', 'لاعب')
        sender_uid = connected_players[sid].get('user_id')
        msg = {'sender': sender_name, 'text': text, 'isSystem': False, 'id': f"{sid}-{int(time.time()*1000)}", 'sender_id': sender_uid, 'emojiId': emoji_id}
        global_chat_history.append(msg)
        if len(global_chat_history) > 50:
            global_chat_history.pop(0)
        await sio.emit('new_chat_message', msg)
        return

    @sio.on('send_game_chat_message')
    async def send_game_chat_message(sid, data):
        """ رسالة جاهزة داخل لوبي اللعبة. معرّف عبارة فقط — لا نص حر."""
        from app.core.anticheat import (
            check_account_rate, check_payload_safety,
            report_violation, is_temp_banned, Severity
        )

        if is_temp_banned(sid):
            return

        payload_issue = check_payload_safety(data, max_string_len=50)
        if payload_issue:
            await report_violation(sid, sio, f"game_chat:{payload_issue}", severity=Severity.HIGH)
            return

        rate_issue = await check_account_rate(sid, 'game_chat_message', max_per_second=2)
        if rate_issue:
            await report_violation(sid, sio, f"game_chat_spam:{rate_issue}", severity=Severity.MEDIUM)
            return

        if sid not in connected_players:
            return

        game_mode = data.get('gameMode') if isinstance(data, dict) else None
        if not game_mode:
            return

        # فحص الكتم
        _uid = connected_players[sid].get('user_id')
        if _uid:
            from app.domains.support.player_reports import is_chat_muted
            if is_chat_muted(_uid):
                await sio.emit('chat_error', {'msg': 'أنت مكتوم من الشات بسبب بلاغات'}, to=sid)
                return

        # نتحقق أن اللاعب فعلاً في لوبي هذا الـ game_mode
        if game_mode not in game_lobby_players or sid not in game_lobby_players[game_mode]:
            return

        # معرّف عبارة فقط  نص معتمد من الخادم
        from app.core.quick_chat import resolve_phrase, resolve_emoji
        phrase_id = data.get('phraseId')
        text = resolve_phrase(phrase_id)
        if text is None:
            await report_violation(sid, sio, "game_chat:invalid_phrase_id", severity=Severity.MEDIUM)
            return
        emoji_id = resolve_emoji(phrase_id)

        sender_name = connected_players[sid].get('name', 'لاعب')
        sender_uid = connected_players[sid].get('user_id')
        msg = {'sender': sender_name, 'text': text, 'isSystem': False, 'sender_id': sender_uid, 'emojiId': emoji_id}

        if game_mode not in game_chat_history:
            game_chat_history[game_mode] = []
        game_chat_history[game_mode].append(msg)
        if len(game_chat_history[game_mode]) > 50:
            game_chat_history[game_mode].pop(0)

        for p_sid in list(game_lobby_players[game_mode].keys()):
            await sio.emit('new_game_chat_message', msg, to=p_sid)

    @sio.on('send_room_chat_message')
    async def send_room_chat_message(sid, data):
        """ رسالة جاهزة داخل غرفة مباراة (Quick Chat). معرّف عبارة فقط — لا نص حر.
        تُبثّ لكل من في الغرفة عبر Socket.IO room."""
        from app.core.anticheat import (
            check_account_rate, check_payload_safety,
            report_violation, is_temp_banned, Severity
        )

        if is_temp_banned(sid):
            return

        payload_issue = check_payload_safety(data, max_string_len=50)
        if payload_issue:
            await report_violation(sid, sio, f"room_chat:{payload_issue}", severity=Severity.HIGH)
            return

        rate_issue = await check_account_rate(sid, 'room_chat_message', max_per_second=2)
        if rate_issue:
            await report_violation(sid, sio, f"room_chat_spam:{rate_issue}", severity=Severity.MEDIUM)
            return

        # ملاحظة عنقودية: هذا المعالج قد يعمل عند الـ worker المالك
        # بينما sid المرسِل يعيش على worker آخر — فلا نشترط وجوده في
        # connected_players المحلية؛ هويته تُشتق من عضويته بالغرفة نفسها
        # (نفس ضمانة منع الانتحال: الاسم من الخادم لا من الحمولة).
        room_code = None
        if isinstance(data, dict):
            room_code = data.get('roomCode') or data.get('room_code')
        if not room_code:
            return

        # نتحقق أن اللاعب فعلاً عضو في هذه الغرفة
        from app.domains.games.core_manager import rooms
        room = rooms.get(room_code)
        room_player = None
        if room:
            room_player = next((p for p in room.get('players', [])
                                if p.get('sid') == sid), None)
        if not room_player:
            return

        # فحص الكتم (من نظام البلاغات) — uid من المحلي أو من الغرفة
        _uid = (connected_players.get(sid, {}).get('user_id')
                or room_player.get('user_id'))
        if _uid:
            from app.domains.support.player_reports import is_chat_muted
            if is_chat_muted(_uid):
                await sio.emit('chat_error', {'msg': 'أنت مكتوم من الشات بسبب بلاغات'}, to=sid)
                return

        # معرّف عبارة فقط  نص معتمد من الخادم
        from app.core.quick_chat import resolve_phrase
        text = resolve_phrase(data.get('phraseId'))
        if text is None:
            await report_violation(sid, sio, "room_chat:invalid_phrase_id", severity=Severity.MEDIUM)
            return

        sender_name = (connected_players.get(sid, {}).get('name')
                       or room_player.get('name', 'لاعب'))
        msg = {'sender': sender_name, 'text': text, 'senderSid': sid, 'isSystem': False}
        await sio.emit('new_room_chat_message', msg, room=room_code)

    @sio.on('update_player_info')
    async def update_player_info(sid, data):
        if sid not in connected_players:
            return

        # نحاول التحقق من التوكن — إن صالح نجلب الاسم من DB
        token = connected_players[sid].get('token')
        user, db = verify_socket_token(token)
        if user:
            player_data = connected_players[sid]
            player_data['name'] = user.player_name or player_data['name']
            player_data['avatar'] = get_clean_avatar(user.avatar, player_data['name'])
            connected_players[sid] = player_data
            db.close()
        else:
            # guest: نقبل التحديث لكن بعد تنظيف
            player_data = connected_players[sid]
            player_data['avatar'] = get_clean_avatar(data.get('avatar', ''), player_data['name'])
            connected_players[sid] = player_data

        # delta بدل بث القائمة الكاملة
        await presence_delta(sio, sid, 'update')

    # ==========================================
    # Anti-Cheat: حظر فوري عبر السوكيت
    # ==========================================
    @sio.on('severe_security_breach')
    async def handle_security_breach(sid, data):
        from app.infrastructure.database import SessionLocal
        from app.domains.users.models import User

        # نتحقق من التوكن بدل الاسم — يمنع حظر لاعب آخر بمعرفة اسمه فقط
        token = connected_players.get(sid, {}).get('token')
        if not token:
            return

        user, db = verify_socket_token(token)
        if not user:
            return

        reason = (data or {}).get('reason', 'unknown')
        print(f" [security] breach by {user.player_name} | sid={sid} | reason={reason}")

        try:
            if not getattr(user, 'is_banned', False):
                user.is_banned = True
                db.commit()
                print(f" [security] تم حظر {user.player_name} في قاعدة البيانات")
        finally:
            db.close()

        try:
            await sio.emit('force_logout', {'message': 'تم حظر حسابك نهائياً.'}, to=sid)
            await sio.disconnect(sid)
        except Exception:
            pass

    # ==========================================
    # أحداث الإشعارات (صندوق الإشعارات في اللوبي/Categories)
    # ==========================================
    @sio.on('fetch_notifications')
    async def fetch_notifications(sid, data):
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()

        from app.domains.notifications.service import get_notifications, get_unread_count
        notifs = get_notifications(uid)
        unread = get_unread_count(uid)
        await sio.emit('notifications_list', {'items': notifs, 'unread': unread}, to=sid)

    @sio.on('mark_notifications_read')
    async def mark_notifications_read(sid, data):
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()

        from app.domains.notifications.service import mark_all_read
        mark_all_read(uid)
        await sio.emit('notifications_marked_read', {}, to=sid)

    # ==========================================
    # أحداث قسم الأصدقاء (اللوبي + categories)
    # ==========================================
    @sio.on('fetch_friends_data')
    async def fetch_friends_data(sid, data):
        """يجلب: قائمة الأصدقاء + الطلبات الواردة المعلّقة."""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()

        from app.domains.users.friends import get_friends, get_pending_requests
        friends = get_friends(uid)
        pending = get_pending_requests(uid)
        await sio.emit('friends_data', {
            'friends': friends,
            'pending': pending,
            'pending_count': len(pending),
        }, to=sid)

    @sio.on('respond_friend_request')
    async def respond_friend_request_event(sid, data):
        """قبول/رفض طلب صداقة. data: { token, requester_id, accept }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        responder_name = user.player_name
        db.close()

        requester_id = (data or {}).get('requester_id')
        try:
            requester_id = int(requester_id)
        except (TypeError, ValueError):
            requester_id = None
        accept = bool((data or {}).get('accept'))
        if not requester_id:
            return

        from app.domains.users.friends import respond_friend_request
        result = respond_friend_request(uid, requester_id, accept)
        # friend_result: يستمع له game JS و player_profile؛ friend_response_result: يستمع له friends_panel
        await sio.emit('friend_result', result, to=sid)
        await sio.emit('friend_response_result', result, to=sid)

        # لو قُبل، نُشعر صاحب الطلب (لو متصل)
        if result.get('ok') and accept:
            from app.domains.notifications.service import add_notification, find_online_sid
            notif = add_notification(requester_id, 'friend_accepted',
                                     f'قبل {responder_name} طلب صداقتك', sender_id=uid)
            online_sid = find_online_sid(requester_id)
            if online_sid and notif:
                await sio.emit('new_notification', notif, to=online_sid)
                # 🆕 تحديث زر الطالب داخل المباراة (لو كان يلعب ضد هذا الخصم)
                await sio.emit('opponent_accepted_friend', {}, to=online_sid)

    @sio.on('remove_friend')
    async def remove_friend_event(sid, data):
        """حذف صديق. data: { token, friend_id }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()

        friend_id = (data or {}).get('friend_id')
        if not friend_id:
            return
        from app.domains.users.friends import unblock_user  # نعيد استخدام الحذف
        # حذف الصداقة (نحذف العلاقة المقبولة)
        from app.infrastructure.database import engine
        from sqlalchemy import text
        try:
            with engine.connect() as conn:
                conn.execute(text("""
                    DELETE FROM friendships
                    WHERE status = 'accepted'
                      AND ((user_id = :a AND friend_id = :b) OR (user_id = :b AND friend_id = :a))
                """), {"a": uid, "b": friend_id})
                conn.commit()
        except Exception:
            pass
        await sio.emit('friend_removed', {'friend_id': friend_id}, to=sid)

    # ----------------------------------------
    # البحث عن لاعب بالمعرّف (ID) لإضافته صديقاً
    # ----------------------------------------
    @sio.on('search_player_by_id')
    async def search_player_by_id(sid, data):
        """يبحث عن لاعب بـ player_id (مثل PR-12345). data: { token, player_id }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        try:
            me_id = user.id
            query_pid = ((data or {}).get('player_id') or '').strip().upper()
            if not query_pid:
                await sio.emit('search_player_result', {'ok': False, 'msg': 'أدخل معرّفاً صحيحاً'}, to=sid)
                return

            from app.domains.users.models import User
            target = db.query(User).filter(User.player_id == query_pid).first()
            if not target:
                await sio.emit('search_player_result', {'ok': False, 'msg': 'لم يُعثر على لاعب بهذا المعرّف'}, to=sid)
                return

            # نحدّد العلاقة الحالية
            if target.id == me_id:
                relation = 'self'
            else:
                from app.domains.users.friends import (are_friends, get_pending_requests,
                                                   is_blocked_between, i_blocked_them)
                if is_blocked_between(me_id, target.id):
                    # محظور: نفرّق بين "أنا حظرته" (أقدر أرفع) و"هو حظرني" (لا أقدر)
                    relation = 'i_blocked' if i_blocked_them(me_id, target.id) else 'they_blocked'
                elif are_friends(me_id, target.id):
                    relation = 'friends'
                else:
                    # هل يوجد طلب معلّق بأي اتجاه؟
                    pending_ids = [r.get('id') for r in get_pending_requests(me_id)]
                    pending_ids += [r.get('id') for r in get_pending_requests(target.id)]
                    relation = 'pending' if target.id in pending_ids or me_id in pending_ids else 'none'

            await sio.emit('search_player_result', {'ok': True, 'player': {
                'id': target.id, 'player_id': target.player_id,
                'name': target.player_name, 'avatar': target.avatar,
                'relation': relation,
            }}, to=sid)
        finally:
            db.close()

    @sio.on('send_friend_request_by_id')
    async def send_friend_request_by_id(sid, data):
        """يرسل طلب صداقة للاعب وُجد عبر البحث. data: { token, friend_id }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        uname = user.player_name
        db.close()

        friend_id = (data or {}).get('friend_id')
        try:
            friend_id = int(friend_id)
        except (TypeError, ValueError):
            friend_id = None
        print(f" [add-by-id] uid={uid} friend_id={friend_id} (type={type(friend_id).__name__})")
        if not friend_id:
            print(" [add-by-id]  friend_id فارغ")
            return

        from app.domains.users.friends import send_friend_request, is_blocked_between
        if is_blocked_between(uid, friend_id):
            print(" [add-by-id]  يوجد حظر")
            await sio.emit('friend_result', {'ok': False, 'msg': 'تعذّر إرسال الطلب'}, to=sid)
            return
        result = send_friend_request(uid, friend_id)
        print(f" [add-by-id] نتيجة send_friend_request: {result}")
        await sio.emit('friend_result', result, to=sid)
        # نُشعر الطرف الآخر لو متصل
        if result.get('ok'):
            from app.domains.notifications.service import add_notification, find_online_sid
            notif = add_notification(friend_id, 'friend_request', f'أرسل لك {uname} طلب صداقة', sender_id=uid)
            online_sid = find_online_sid(friend_id)
            print(f" [add-by-id] إشعار={bool(notif)} | online_sid للطرف الآخر={online_sid}")
            if online_sid and notif:
                await sio.emit('new_notification', notif, to=online_sid)
                print(" [add-by-id]  أُرسل الإشعار الحي للطرف الآخر")

    @sio.on('unblock_player_by_id')
    async def unblock_player_by_id(sid, data):
        """يرفع الحظر عن لاعب (أنا من حظرته). data: { token, target_id }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()

        target_id = (data or {}).get('target_id')
        try:
            target_id = int(target_id)
        except (TypeError, ValueError):
            target_id = None
        if not target_id:
            return

        from app.domains.users.friends import unblock_user
        result = unblock_user(uid, target_id)
        await sio.emit('unblock_result', result, to=sid)

    @sio.on('remove_friend_by_id')
    async def remove_friend_by_id(sid, data):
        """حذف صديق عبر معرّفه (من بروفايل الإشعارات). data: { token, friend_id }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()
        friend_id = (data or {}).get('friend_id')
        try:
            friend_id = int(friend_id)
        except (TypeError, ValueError):
            return
        from app.infrastructure.database import engine
        from sqlalchemy import text
        try:
            with engine.connect() as conn:
                conn.execute(text("""
                    DELETE FROM friendships
                    WHERE status = 'accepted'
                      AND ((user_id = :a AND friend_id = :b) OR (user_id = :b AND friend_id = :a))
                """), {"a": uid, "b": friend_id})
                conn.commit()
            await sio.emit('friend_result', {'ok': True, 'msg': 'تم حذف الصديق'}, to=sid)
            await sio.emit('friend_removed', {'friend_id': friend_id}, to=sid)
        except Exception:
            await sio.emit('friend_result', {'ok': False, 'msg': 'تعذّر الحذف'}, to=sid)

    @sio.on('block_player_by_id')
    async def block_player_by_id(sid, data):
        """حظر لاعب عبر معرّفه. data: { token, target_id }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        db.close()
        target_id = (data or {}).get('target_id')
        try:
            target_id = int(target_id)
        except (TypeError, ValueError):
            return
        from app.domains.users.friends import block_user
        result = block_user(uid, target_id)
        await sio.emit('block_result', result, to=sid)
        if result.get('ok'):
            await sio.emit('friend_removed', {'friend_id': target_id}, to=sid)

    @sio.on('report_player_by_id')
    async def report_player_by_id(sid, data):
        """بلاغ عن لاعب عبر معرّفه. data: { token, target_id, reason? }"""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            await sio.emit('report_result', {'ok': False, 'msg': 'يجب تسجيل الدخول'}, to=sid)
            return
        reporter_id = user.id
        db.close()
        target_id = (data or {}).get('target_id')
        try:
            target_id = int(target_id)
        except (TypeError, ValueError):
            await sio.emit('report_result', {'ok': False, 'msg': 'هدف غير صالح'}, to=sid)
            return
        reason = (data or {}).get('reason') or 'toxic_chat'
        try:
            from app.domains.support.player_reports import submit_report
            result = submit_report(reporter_id, target_id, reason=reason, game_mode=None)
        except Exception:
            result = {'ok': False, 'msg': 'تعذّر إرسال البلاغ'}
        await sio.emit('report_result', {'ok': result.get('ok', False), 'msg': result.get('msg', 'تم إرسال البلاغ')}, to=sid)

    @sio.on('invite_friend_to_play')
    async def invite_friend_to_play(sid, data):
        """يدعو صديقاً متصلاً للعب. data: { token, friend_id, gameMode }
        لا نص حر — مجرد دعوة بمعرّفات. الخادم يتحقق من الصداقة والاتصال."""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        inviter_name = user.player_name
        db.close()

        friend_id = (data or {}).get('friend_id')
        game_mode = (data or {}).get('gameMode')
        if not friend_id or not game_mode:
            return

        # نتأكد أنهما صديقان فعلاً (لا دعوات لغرباء)
        from app.domains.users.friends import get_friends, is_blocked_between
        friend_ids = [f.get('id') for f in get_friends(uid)]
        if friend_id not in friend_ids:
            await sio.emit('play_invite_result', {'ok': False, 'msg': 'ليس في قائمة أصدقائك'}, to=sid)
            return
        if is_blocked_between(uid, friend_id):
            return

        # نتأكد أن الصديق متصل
        from app.domains.notifications.service import find_online_sid
        friend_sid = find_online_sid(friend_id)
        if not friend_sid:
            await sio.emit('play_invite_result', {'ok': False, 'msg': 'صديقك غير متصل الآن'}, to=sid)
            return

        # نرسل الدعوة للصديق (معرّفات فقط — لا نص حر)
        await sio.emit('play_invite_received', {
            'inviterId': uid,
            'inviterName': inviter_name,
            'inviterSid': sid,
            'gameMode': game_mode,
        }, to=friend_sid)
        await sio.emit('play_invite_result', {'ok': True, 'msg': 'أُرسلت الدعوة'}, to=sid)

    @sio.on('respond_play_invite')
    async def respond_play_invite(sid, data):
        """قبول/رفض دعوة لعب. data: { token, inviterId, gameMode, accept }
        عند القبول: ننشئ غرفة خاصة ونرسل الكود للطرفين."""
        token = (data or {}).get('token')
        user, db = verify_socket_token(token)
        if not user:
            return
        uid = user.id
        responder_name = user.player_name
        db.close()

        inviter_id = (data or {}).get('inviterId')
        game_mode = (data or {}).get('gameMode')
        accept = bool((data or {}).get('accept'))
        if not inviter_id or not game_mode:
            return

        from app.domains.notifications.service import find_online_sid
        inviter_sid = find_online_sid(inviter_id)

        # رفض  نُعلم الداعي فقط
        if not accept:
            if inviter_sid:
                await sio.emit('play_invite_declined', {'byName': responder_name}, to=inviter_sid)
            return

        # تأكد أنهما صديقان (قد تتغيّر الحالة بين الدعوة والرد)
        from app.domains.users.friends import get_friends
        if inviter_id not in [f.get('id') for f in get_friends(uid)]:
            return
        if not inviter_sid:
            await sio.emit('play_invite_result', {'ok': False, 'msg': 'الداعي لم يعد متصلاً'}, to=sid)
            return

        # ننشئ غرفة ودية بكود آمن، ونهيّئها بالكامل (مثل اللعب السريع)
        import secrets, string
        from app.domains.games.core_manager import rooms
        from app.domains.games.core_manager import _create_game_state
        import time as _time
        alphabet = string.ascii_uppercase + string.digits
        room_code = ''.join(secrets.choice(alphabet) for _ in range(6))
        inviter_name = connected_players.get(inviter_sid, {}).get('name', 'صديق')
        inviter_avatar = connected_players.get(inviter_sid, {}).get('avatar', '')
        inviter_token = connected_players.get(inviter_sid, {}).get('token')
        guest_name = connected_players.get(sid, {}).get('name', responder_name)
        guest_avatar = connected_players.get(sid, {}).get('avatar', '')
        guest_token = connected_players.get(sid, {}).get('token')

        # غرفة ودية مُهيّأة كاملة: state=starting + game_state + user_ids
        # (هذا ما كان ناقصاً: بدونه لا يبدأ البورد، ويُعامل كأنه غير جاهز)
        room = {
            'code': room_code,
            'type': 'friendly',          # يضمن صفر تصنيف/مكافآت
            'game_mode': game_mode,
            'state': 'starting',
            'created_at': _time.time(),
            'players': [
                {'sid': inviter_sid, 'name': inviter_name, 'avatar': inviter_avatar,
                 'token': inviter_token, 'user_id': inviter_id, 'role': 'host', 'color': 'green'},
                {'sid': sid, 'name': guest_name, 'avatar': guest_avatar,
                 'token': guest_token, 'user_id': uid, 'role': 'guest', 'color': 'orange'},
            ],
            'game_state': _create_game_state(
                game_mode, room_code,
                {'sid': inviter_sid, 'name': inviter_name, 'avatar': inviter_avatar,
                 'token': inviter_token, 'user_id': inviter_id},
                {'sid': sid, 'name': guest_name, 'avatar': guest_avatar,
                 'token': guest_token, 'user_id': uid},
            ),
            'user_ids': {inviter_sid: inviter_id, sid: uid},
        }
        if room['game_state'] is None:
            for target in (sid, inviter_sid):
                await sio.emit('play_invite_result', {'ok': False, 'msg': 'تعذر إنشاء المباراة'}, to=target)
            return
        rooms[room_code] = room
        # ملاحظة: لا نستدعي record_matchup للمباريات الودية (لا تدخل مكافحة التواطؤ)

        # نُدخل الـ socket للطرفين في غرفة Socket.IO
        # هذا الـ worker أنشأ الغرفة الودية — نسجّله مالكاً
        from app.core import cluster
        await cluster.claim_room(room_code)
        await sio.enter_room(inviter_sid, room_code)
        await sio.enter_room(sid, room_code)

        # نبثّ match_found للطرفين (نفس تدفّق اللعب السريع  شاشة العد 3-2-1)
        players_list = [
            {'name': inviter_name, 'avatar': inviter_avatar, 'color': 'green', 'role': 'host'},
            {'name': guest_name,   'avatar': guest_avatar,   'color': 'orange', 'role': 'guest'},
        ]
        await sio.emit('match_found', {
            'room_code': room_code, 'role': 'host',
            'players': players_list, 'friendly': True, 'gameMode': game_mode
        }, to=inviter_sid)
        await sio.emit('match_found', {
            'room_code': room_code, 'role': 'guest',
            'players': players_list, 'friendly': True, 'gameMode': game_mode
        }, to=sid)
