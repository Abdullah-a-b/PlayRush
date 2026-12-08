"""
 أحداث "ماذا تعرف" — Socket.IO (نسخة الأدوار والقوائم)

الدروس المدمجة:
- تحميل الأسئلة والتطبيع مرة واحدة بالذاكرة (كاش) — صفر DB بالمسار الساخن.
- صندوق الكتابة يظهر لصاحب الدور فقط، وبسرعة: العميل يعرضه فور
  knowledge_turn محلياً (لا رحلة إضافية).
- سباق المهلة×التحكيم: الإرسال يبطل مؤقت الدور فوراً (bump)، وعلم
  judging يمنع مهلة متأخرة من ضرب سترايك أثناء حكم AI.
- المكرر داخل الجولة = خطأ مباشر (سترايك) برسالة واضحة.
- الانسحاب: المنسحب 0 مكافآت وخصمه فوز كامل (reward_service يطبقها).
"""
import asyncio
import json
import os
import random
import secrets
import time

from app.domains.games.core_manager import get_room_state, rooms
from app.domains.games.room_policy import is_ranked_room
from app.domains.wallet.reward_service import record_match_result
from app.core.text_processor import normalize_arabic
from app.domains.games import trained_bot
from app.domains.games.knowledge.engine import KnowledgeGameState
from app.domains.games.knowledge.solo_bot import LEVELS, plan_turn, recall_probability
from app.sockets.auth_helper import verify_socket_token

_sio_ref = None
_start_round_ref = None

# ==========================================================
# كاش أسئلة القوائم (تُحمَّل وتُطبَّع مرة واحدة)
# ==========================================================
_QCACHE = {'loaded': False, 'questions': []}
from app.core.paths import DATA_DIR

_DATA_FILE = str(DATA_DIR / 'knowledge_questions.json')


def _norm(t):
    try:
        return normalize_arabic(t or "")
    except Exception:
        return (t or '').strip()


def _load_questions():
    """يحمّل أسئلة القوائم + سؤال السور (من قائمة SURAHS المدققة)."""
    from pathlib import Path
    from app.core.huroof_answers import _forms as answer_forms
    stamp = Path(_DATA_FILE).stat().st_mtime_ns if Path(_DATA_FILE).exists() else None
    if _QCACHE['loaded'] and _QCACHE.get('stamp') == stamp:
        return _QCACHE['questions']
    _QCACHE['stamp'] = stamp
    out = []
    try:
        with open(_DATA_FILE, encoding='utf-8') as f:
            raw = json.load(f).get('questions', [])
        from app.domains.games.ranked_content import eligible
        for q in raw:
            if not q.get("active", True) or q.get("id") == "kq_world_currencies":
                continue
            pool = []
            for entry in q.get('answers', []):
                variants = [v.strip() for v in str(entry).split('|') if v.strip()]
                if not variants:
                    continue
                pool.append({'display': variants[0],
                             'norm': set().union(*(answer_forms(v) for v in variants))})
            if len(pool) >= 15:
                out.append({'id': q['id'], 'q': q['q'],
                            'cat': q.get('cat', 'عام'), 'pool': pool, '_ranked': eligible(q,'knowledge')})
    except Exception as e:
        print(f" [knowledge] تحميل الأسئلة: {e}")
    # سؤال السور — يُبنى من القائمة المنسّقة نفسها (مصدر واحد للحقيقة)
    try:
        from scripts.huroof_questions_import import SURAHS
        pool = [{'display': s, 'norm': answer_forms(s) | answer_forms('سورة ' + s)}
                for s in SURAHS]
        out.append({'id': 'kq_surahs', 'q': 'اذكر سوراً من القرآن الكريم',
                    'cat': 'دين', 'pool': pool, '_ranked': True})
    except Exception as e:
        print(f" [knowledge] سؤال السور غير متاح: {e}")
    _QCACHE['questions'] = out
    _QCACHE['loaded'] = True
    print(f" [knowledge] حُمّل {len(out)} سؤال قائمة "
          f"(أكبر قائمة {max((len(x['pool']) for x in out), default=0)} إجابة)")
    return out


# ---------- عدم تكرار الأسئلة عبر المباريات (شخصي لكل مستخدم، نمط البنك) ----------
def _seen_qids_for_user(user_id):
    """أسئلة سبق أن شاهدها هذا المستخدم (فلترة شخصية)."""
    if not user_id:
        return set()
    try:
        from app.infrastructure.database import SessionLocal
        from app.domains.games.models import KnowledgeSeen
        db = SessionLocal()
        try:
            rows = db.query(KnowledgeSeen.question_id).filter(
                KnowledgeSeen.user_id == user_id).all()
            return {qid for (qid,) in rows}
        finally:
            db.close()
    except Exception as e:
        print(f" [knowledge] seen fetch: {e}")
        return set()


def _record_seen_bulk(user_id, question_ids):
    """يسجّل أسئلة المباراة دفعةً (fire-and-forget عند النهاية، في thread)."""
    if not user_id or not question_ids:
        return
    try:
        from app.infrastructure.database import SessionLocal
        from app.domains.games.models import KnowledgeSeen
        db = SessionLocal()
        try:
            from sqlalchemy.dialects.postgresql import insert
            values = [dict(user_id=user_id, question_id=qid) for qid in sorted(set(question_ids))]
            db.execute(insert(KnowledgeSeen).values(values).on_conflict_do_nothing(
                index_elements=["user_id", "question_id"]))
            db.commit()
        finally:
            db.close()
    except Exception as e:
        print(f" [knowledge] seen bulk: {e}")


def _recycle_seen(user_id):
    """نفدت الأسئلة لهذا المستخدم  نحذف أقدم نصف مشاهداته ليعيد رؤيتها."""
    if not user_id:
        return
    try:
        from app.infrastructure.database import SessionLocal
        from app.domains.games.models import KnowledgeSeen
        db = SessionLocal()
        try:
            rows = db.query(KnowledgeSeen).filter(
                KnowledgeSeen.user_id == user_id).order_by(
                KnowledgeSeen.seen_at.asc()).all()
            for r in rows[: max(1, len(rows) // 2)]:
                db.delete(r)
            db.commit()
        finally:
            db.close()
    except Exception as e:
        print(f" [knowledge] seen recycle: {e}")


def _pick_question(used_ids, uid1=None, uid2=None, ranked=False):
    """يختار سؤالاً غير مكرّر: بالمباراة (used_ids) + مشاهدات الطرفين.
    عند النفاد يعيد التدوير. الفلترة تستبعد ما شاهده أيّ طرف (عدالة)."""
    import random
    pool = [q for q in _load_questions() if not ranked or q.get("_ranked")]
    seen = _seen_qids_for_user(uid1) | _seen_qids_for_user(uid2)
    blocked = set(used_ids) | seen
    qs = [q for q in pool if q['id'] not in blocked]
    if not qs and (uid1 or uid2):
        # نفدت لهذين المستخدمين  تدوير ثم إعادة
        _recycle_seen(uid1); _recycle_seen(uid2)
        seen = _seen_qids_for_user(uid1) | _seen_qids_for_user(uid2)
        blocked = set(used_ids) | seen
        qs = [q for q in pool if q['id'] not in blocked]
    if not qs:  # ملاذ أخير: بالمباراة فقط
        qs = [q for q in pool if q['id'] not in set(used_ids)]
    if not qs:
        qs = pool
    return random.choice(qs) if qs else None


async def trigger_knowledge_start(sio, room_code):
    """يبدأ المباراة (من room_events عند اكتمال الطرفين)."""
    room = get_room_state(room_code)
    if not room or not room.get('game_state'):
        return
    gs = room['game_state']
    if gs.stage != 'waiting':
        return
    gs.stage = 'starting'
    import random
    gs.first_turn_round = random.choice([gs.p1, gs.p2])  # البادئ عشوائي
    await asyncio.sleep(3.2)  # ⏳ أنيميشن "استعد 3-2-1"
    room = get_room_state(room_code)
    if not room or not room.get('game_state'):
        return
    if _start_round_ref:
        await _start_round_ref(room_code)


def register_knowledge_events(sio):
    # معالجات الصداقة/الحظر داخل اللعب (مشتركة)
    from app.domains.games.sockets.social_handlers import register_social_handlers
    register_social_handlers(sio, get_room_state)
    global _sio_ref, _start_round_ref
    _sio_ref = sio

    def _room_gs(room_code):
        room = get_room_state(room_code)
        if not room or not room.get('game_state'):
            return None, None
        gs = room['game_state']
        # مزامنة sids المحرك بلاعبي الغرفة في كل وصول — الجذر الأمتن
        # للمشكلتين: gs.p1/p2/turn قد تحمل sids قديمة (طابور/reconnect)
        # بينما الغرفة تحمل الحالية. نطابق عبر user_id (المعرّف الثابت).
        try:
            players = room.get('players', [])
            if len(players) == 2 and hasattr(gs, 'remap_sid'):
                for slot, uid_attr in (('p1', 'p1_uid'), ('p2', 'p2_uid')):
                    cur = getattr(gs, slot, None)
                    uid = getattr(gs, uid_attr, None)
                    if cur is None:
                        continue
                    rp = next((p for p in players if p.get('user_id') == uid), None) if uid else None
                    if rp is None:
                        idx = 0 if slot == 'p1' else 1
                        rp = players[idx]
                    new_sid = rp.get('sid')
                    if new_sid and new_sid != cur:
                        gs.remap_sid(cur, new_sid)
        except Exception as _e:
            print(f" [knowledge] مزامنة sid: {_e}")
        return room, gs

    def _name_of(room, sid):
        p = next((p for p in room.get('players', []) if p.get('sid') == sid), None)
        return p.get('name', 'لاعب') if p else 'لاعب'

    # ---------- دورة الجولة ----------
    async def _start_round(room_code):
        room, gs = _room_gs(room_code)
        if not room or gs.stage == 'finished':
            return
        # عدم التكرار: بالمباراة (used_question_ids) + مشاهدات الطرفين
        # (شخصي لكل مستخدم عبر المباريات، نمط البنك). في thread لأن فيه DB.
        _u1 = getattr(gs, 'p1_uid', None)
        _u2 = getattr(gs, 'p2_uid', None)
        q = await asyncio.to_thread(_pick_question, gs.used_question_ids, _u1, _u2, ranked=room.get("type") == "public")
        if not q:
            # Built-in reviewed reserve; independent of external data files.
            q = {"id":"reserve_weekdays","q":"اذكر أيام الأسبوع","cat":"عام",
                 "pool":[{"display":day,"norm":{_norm(day)}} for day in
                         ("السبت","الأحد","الاثنين","الثلاثاء","الأربعاء","الخميس","الجمعة")]}
        # تناوب البادئ بين الجولات (الجولة 1 حُسمت عشوائياً بالبداية)
        starter = gs.first_turn_round if gs.round_index == 0 else \
            gs.opponent(gs.first_turn_round)
        pool = [{'display': it['display'], 'norm': set(it['norm'])}
                for it in q['pool']]
        gs.begin_round({'id': q['id'], 'q': q['q'], 'cat': q['cat']}, pool, starter)
        gs.first_turn_round = starter
        is_tb = gs.round_index > gs.TOTAL_ROUNDS
        confirm = gs.round_index == 1 and room.get('confirm_first_question', False)
        if confirm:
            room['awaiting_first_view'] = True
        await _sio_ref.emit('knowledge_round_start', {
            'confirmFirstQuestion': confirm,
            'index': gs.round_index, 'total': gs.TOTAL_ROUNDS,
            'tiebreak': is_tb, 'q': q['q'], 'category': q['cat'],
            'pool_size': len(pool),
        }, room=room_code)
        if confirm:
            return
        await asyncio.sleep(1.2)  # لحظة قراءة السؤال
        await _begin_turn(room_code, starter)

    @sio.event
    async def knowledge_question_visible(sid, data):
        if not isinstance(data, dict) or not isinstance(data.get('roomCode'), str):
            return
        code = data['roomCode']
        room, gs = _room_gs(code)
        if not room or not room.get('is_solo') or room.get('host') != sid:
            return
        if gs.round_index == 1 and room.pop('awaiting_first_view', False):
            await asyncio.sleep(1.2)
            await _begin_turn(code, gs.first_turn_round)

    async def _begin_turn(room_code, sid):
        room, gs = _room_gs(room_code)
        if not room or gs.stage != 'turn':
            return
        # الجذر النهائي: الـsid الوارد قد يكون sid محرك قديم (من
        # starter/opponent قبل مزامنة _room_gs). نترجمه لـsid الغرفة
        # الحالي عبر user_id — وإلا knowledge_turn يحمل sid قديماً لا
        # يطابق your_sid بالواجهة  iAmActive=false  كل إجابة سترايك.
        players = room.get('players', [])
        if sid not in (p.get('sid') for p in players):
            # نحدد أي slot، ثم نأخذ sid الغرفة الحالي لصاحب نفس user_id
            uid = gs.p1_uid if sid == gs.p1 else (gs.p2_uid if sid == gs.p2 else None)
            rp = next((p for p in players if p.get('user_id') == uid), None) if uid else None
            if rp is None and len(players) == 2:
                rp = players[0] if sid == gs.p1 else players[1]
            if rp and rp.get('sid'):
                sid = rp['sid']
        version = gs.begin_turn(sid)
        # حدث واحد للجميع: صاحب الدور يفتح صندوقه محلياً فوراً
        # نرسل turn_ends_at (Unix timestamp من الـ server) ليحسب الـ frontend
        # الوقت المتبقي بدقة بدلاً من بدء عداد محلي — يلغي تأثير تأخر الشبكة
        turn_ends_at = time.time() + gs.TURN_SECONDS
        await _sio_ref.emit('knowledge_turn', {
            'sid': sid, 'name': _name_of(room, sid),
            'seconds': gs.TURN_SECONDS,
            'turn_ends_at': turn_ends_at,
            'strikes': gs.strikes, 'points': gs.points,
            'helps_used': {k: list(v) for k, v in gs.helps_used.items()},
            'dodge_blocked': gs.dodge_blocked,
            'retry_armed': gs.retry_armed,
            'double_round': gs.double_round,
        }, room=room_code)
        if room.get('is_solo') and sid == gs.p2:
            sio.start_background_task(_turn_timeout, room_code, version)
            sio.start_background_task(_bot_turn, room_code, version)
            return
        # 🎯 حدث موجّه حصري لصاحب الدور: يفتح صندوق الإجابة عنده مباشرة
        # بلا أي مطابقة sid/اسم بالواجهة — الحل الجذري لـ"الصندوق ما يطلع"
        await _sio_ref.emit('knowledge_your_turn', {
            'seconds': gs.TURN_SECONDS,
            'turn_ends_at': turn_ends_at,
        }, to=sid)
        sio.start_background_task(_turn_timeout, room_code, version)

    async def _bot_turn(room_code, version):
        room, gs = _room_gs(room_code)
        if not room:
            return
        level = room['difficulty']
        started = time.monotonic()
        suggestion = await trained_bot.decide(
            'knowledge', level, 'turn', ['answer', 'pass'],
            question=gs.current_q['q'],
            used_answers=[gs.answers_pool[i]['display'] for i in sorted(gs.used_answer_idx)],
            strikes=gs.strikes[gs.p2],
            opponent_strikes=gs.strikes[gs.p1],
            seconds=gs.TURN_SECONDS,
        )
        current_room, current_state = _room_gs(room_code)
        if current_room is not room or current_state.state_version != version or not gs.can_submit(gs.p2):
            return

        if suggestion and suggestion[0] == 'pass':
            delay, answer = gs.TURN_SECONDS, None
        elif suggestion and suggestion[0] == 'answer':
            answer = suggestion[1].strip()[:60]
            pressure = len(gs.used_answer_idx) / max(1, len(gs.answers_pool))
            _, earliest, latest = LEVELS[level]
            delay = random.uniform(earliest, latest)
            if gs.match_answer(_norm(answer))[0] == 'correct' and random.random() > recall_probability(level, pressure):
                if gs.used_answer_idx and random.random() < .4:
                    answer = gs.answers_pool[random.choice(sorted(gs.used_answer_idx))]['display']
                else:
                    delay, answer = gs.TURN_SECONDS, None
        else:
            related = [q for q in _load_questions() if q['cat'] == gs.current_q['cat']
                       and q['id'] != gs.current_q['id']]
            distractors = []
            if related:
                distractors = [item['display'] for item in random.choice(related)['pool']
                               if gs.match_answer(_norm(item['display']))[0] == 'none']
            delay, answer = plan_turn(gs.answers_pool, gs.used_answer_idx, level, distractors=distractors)

        await asyncio.sleep(max(0, delay - (time.monotonic() - started)))
        current_room, current_state = _room_gs(room_code)
        if current_room is not room or current_state.state_version != version or not gs.can_submit(gs.p2):
            return
        if answer is None:
            await _apply_strike(room_code, gs.p2, 'timeout', '')
            return
        await _judge_submission(room_code, gs, gs.p2, answer)

    @sio.event
    async def knowledge_start_solo(sid, data):
        data = data if isinstance(data, dict) else {}
        user, db = await asyncio.to_thread(verify_socket_token, data.get('token'))
        if not user:
            await sio.emit('solo_error', {'message': 'سجّل الدخول لبدء مباراة فردية'}, to=sid)
            return
        try:
            human = {'sid': sid, 'name': user.player_name or 'لاعب',
                     'avatar': user.avatar or '../assets/avatars/avatar_1.svg', 'user_id': user.id}
        finally:
            db.close()
        if any(room.get('is_solo') and room.get('game_mode') == 'knowledge'
               and room.get('host') == sid for room in rooms.values()):
            return
        difficulty = data.get('difficulty')
        if not isinstance(difficulty, str) or difficulty not in LEVELS:
            difficulty = 'medium'
        code = secrets.token_hex(6).upper()
        bot = {'sid': 'bot:' + code, 'name': 'الكمبيوتر',
               'avatar': '../assets/avatars/avatar_2.svg', 'user_id': None}
        players = [human, bot]
        gs = KnowledgeGameState(sid, bot['sid'], room_code=code, players=players)
        rooms[code] = {'code': code, 'type': 'solo', 'is_solo': True, 'host': sid,
                       'game_mode': 'knowledge', 'state': 'playing', 'created_at': time.time(),
                       'difficulty': difficulty, 'players': players, 'game_state': gs,
                       'confirm_first_question': data.get('confirmFirstQuestion') is True}
        from app.core import cluster
        await cluster.claim_room(code)
        await sio.enter_room(sid, code)
        await sio.emit('solo_started', {'room_code': code}, to=sid)
        await sio.emit('room_joined', {'your_sid': sid, 'players': [
            {'sid': p['sid'], 'stats': {'name': p['name'], 'avatar': p['avatar']}} for p in players
        ]}, to=sid)
        sio.start_background_task(trigger_knowledge_start, sio, code)

    async def _turn_timeout(room_code, version):
        room, gs = _room_gs(room_code)
        if not room:
            return
        # ⏱ GRACE_BUFFER يمنع سترايك ظالم لإجابات وصلت في آخر لحظة (network lag)
        await asyncio.sleep(gs.TURN_SECONDS + gs.GRACE_BUFFER)
        room, gs = _room_gs(room_code)
        # الحارس: الإصدار. لو تغيّر فالدور تقدّم (إجابة/دور جديد)  نخرج.
        if not room or gs.state_version != version or gs.stage != 'turn':
            return
        # إجابة قيد المعالجة (judging=True)؟ نخرج نهائياً — لا نكسرها
        # ولا نضرب سترايك. مسار الإجابة (بما فيه AI) هو من يحسم، بلا
        # ضغط وقت. هذا يمنع "انتهى الوقت وسترايك" بينما AI يفكّر.
        if gs.judging:
            return
        # ⏱ انتهى العدّاد فعلاً بلا أي إجابة  سترايك مهلة + نقل الدور
        await _apply_strike(room_code, gs.turn, 'timeout', None)

    async def _apply_strike(room_code, sid, reason, echo_answer):
        room, gs = _room_gs(room_code)
        if not room or gs.stage != 'turn':
            return
        # «محاولة ثانية»: إجابة مكتوبة خاطئة (لا المهلة) لا تُحسب —
        # يُفتح للاعب 5 ثوانٍ لمحاولة أخرى في نفس الدور (خارج جولات الحسم)
        if reason in ('wrong', 'repeat') and gs.consume_retry_if_armed(sid):
            retry_secs = 5
            gs.turn_started_at = time.time()
            gs.turn_extra = retry_secs - gs.TURN_SECONDS   # المتبقي = 5ث بالضبط
            version = gs.bump_version()                    # يُبطل مؤقّت الدور القديم
            new_ends_at = gs.turn_started_at + retry_secs
            await _sio_ref.emit('knowledge_retry', {
                'sid': sid, 'name': _name_of(room, sid),
                'reason': reason, 'answer': echo_answer or '',
                'seconds': retry_secs, 'turn_ends_at': new_ends_at,
                'strikes': gs.strikes,
                'retry_armed': gs.retry_armed,
            }, room=room_code)

            async def _retry_timeout():
                await asyncio.sleep(retry_secs + gs.GRACE_BUFFER)
                r2, g2 = _room_gs(room_code)
                if not r2 or g2.state_version != version or g2.stage != 'turn':
                    return
                if g2.judging:
                    return
                await _apply_strike(room_code, g2.turn, 'timeout', None)
            sio.start_background_task(_retry_timeout)
            return
        count = gs.add_strike(sid)
        await _sio_ref.emit('knowledge_strike', {
            'sid': sid, 'name': _name_of(room, sid),
            'count': count, 'max': gs.MAX_STRIKES,
            'reason': reason,            # wrong | timeout | repeat
            'answer': echo_answer or '',
            'strikes': gs.strikes,
        }, room=room_code)
        if count >= gs.MAX_STRIKES:
            await _close_round(room_code, loser_sid=sid)
        else:
            await asyncio.sleep(0.9)
            await _begin_turn(room_code, gs.opponent(sid))

    async def _on_correct(room_code, sid, display):
        room, gs = _room_gs(room_code)
        if not room or gs.stage != 'turn':
            return
        await _sio_ref.emit('knowledge_correct', {
            'sid': sid, 'name': _name_of(room, sid),
            'answer': display,
            'used': len(gs.used_answer_idx), 'pool': len(gs.answers_pool),
        }, room=room_code)
        if gs.pool_exhausted():
            await _close_round(room_code, loser_sid=None)  # نفدت القائمة
            return
        await asyncio.sleep(0.9)
        await _begin_turn(room_code, gs.opponent(sid))

    async def _close_round(room_code, loser_sid):
        room, gs = _room_gs(room_code)
        if not room or gs.stage != 'turn':
            return
        gains = gs.close_round(loser_sid)
        await _sio_ref.emit('knowledge_round_over', {
            'index': gs.round_index,
            'loser_sid': loser_sid,
            'loser_name': _name_of(room, loser_sid) if loser_sid else None,
            'exhausted': loser_sid is None,
            'gains': gains, 'points': gs.points, 'strikes': gs.strikes,
        }, room=room_code)
        if gs.is_over():
            await asyncio.sleep(gs.BETWEEN_SECONDS)
            await _finish(room_code)
            return
        if gs.round_index >= gs.TOTAL_ROUNDS:
            gs.tiebreak += 1  # حسم إضافي عند التعادل
            await _sio_ref.emit('knowledge_tiebreak', {'round': gs.tiebreak}, room=room_code)
        await asyncio.sleep(gs.BETWEEN_SECONDS)
        gs.stage = 'turn'  # يسمح لبدء جولة جديدة
        await _start_round(room_code)

    async def _finish(room_code, surrender_by=None):
        room, gs = _room_gs(room_code)
        if not room or gs.stage == 'finished':
            return
        if surrender_by:
            gs.winner = gs.opponent(surrender_by)
            gs.stage = 'finished'
            gs.bump_version()
        else:
            gs.decide_winner()
        room['state'] = 'finished'
        winner_sid = gs.winner
        # الجذر: gs.winner (sid المحرك) قد لا يطابق sid الغرفة (تغيّر
        # عبر join/reconnect). لو الطباق المباشر فشل، نستنتج بالاستبعاد
        # عبر p1/p2 — وإلا wp/lp=None  record_match_result لا يُستدعى 
        # البروفايل 0 مباريات.
        players = room['players']
        wp = next((p for p in players if p['sid'] == winner_sid), None)
        if wp is None and len(players) == 2:
            # نطابق عبر ترتيب p1/p2 بالمحرك
            loser_engine_sid = gs.p1 if winner_sid == gs.p2 else gs.p2
            wp = next((p for p in players if p['sid'] != loser_engine_sid), None)
            if wp is None:
                wp = players[0]  # ملاذ أخير: لا نفقد التسجيل
        lp = next((p for p in players if p is not wp), None)
        if wp and lp and is_ranked_room(room):
            try:
                extra = {'winner_score': gs.points.get(winner_sid, 0),
                         'loser_score': gs.points.get(lp['sid'], 0),
                         'friendly': room.get('type') == 'friendly'}
                if surrender_by:
                    extra['reason'] = 'surrender'  # المنسحب 0 — خصمه فوز كامل
                await asyncio.to_thread(record_match_result, wp, lp, 'knowledge', extra=extra)
            except Exception as e:
                print(f" [knowledge] تسجيل: {e}")
        elif is_ranked_room(room):
            print(f" [knowledge] تعذّر تحديد الفائز/الخاسر — لم تُسجّل "
                  f"(winner_sid={winner_sid} players={[p['sid'] for p in players]})")
        # نسجّل أسئلة هذه المباراة كـ"مُشاهَدة" لكل لاعب (منع التكرار مستقبلاً)
        _qids = list(gs.used_question_ids)
        for _p in players:
            _uid = _p.get('user_id')
            if _uid and _qids:
                asyncio.create_task(asyncio.to_thread(_record_seen_bulk, _uid, _qids))
        await _sio_ref.emit('knowledge_match_over', {
            'winner_sid': winner_sid,
            'winner_name': _name_of(room, winner_sid),
            'points': gs.points,
            'reason': 'surrender' if surrender_by else 'normal',
        }, room=room_code)
        if room_code in rooms:
            from app.domains.games.sockets.lobby import return_players_to_lobby
            if not room.get('is_solo'):
                await return_players_to_lobby(_sio_ref, room)
            del rooms[room_code]

    # ---------- أحداث اللاعبين ----------
    @sio.event
    async def knowledge_submit_answer(sid, data):
        room_code = (data or {}).get('roomCode')
        room, gs = _room_gs(room_code)
        if not room:
            return
        answer = str((data or {}).get('answer', '')).strip()[:60]
        if not answer:
            return
        # الجذر النهائي: قد يصل sid الاتصال مختلفاً عن gs.turn لو انزاح
        # (إعادة اتصال Socket.IO تلقائية، pollingws). نطابق المُرسِل بلاعب
        # الغرفة، فإن كان هو صاحب الدور (نفس user_id) نصحّح sid ونقبل —
        # بدل رفض صامت يؤدي لمهلة+سترايك رغم أن الإجابة وصلت صحيحة.
        sender = next((p for p in room.get('players', []) if p.get('sid') == sid), None)
        if sender is None:
            return  # ليس لاعباً في هذه الغرفة
        turn_uid = gs.p1_uid if gs.turn == gs.p1 else (gs.p2_uid if gs.turn == gs.p2 else None)
        if turn_uid is not None and sender.get('user_id') == turn_uid and gs.turn != sid:
            # صاحب الدور لكن sid انزاح  نصحّح sid المحرك للمُرسِل
            if hasattr(gs, 'remap_sid'):
                gs.remap_sid(gs.turn, sid)
        if not gs.can_submit(sid):
            return
        await _judge_submission(room_code, gs, sid, answer)

    async def _judge_submission(room_code, gs, sid, answer):
        # الإرسال يلتزم: يبطل مؤقّت الدور فوراً + قفل التحكيم
        gs.judging = True
        gs.bump_version()

        verdict, idx = gs.match_answer(_norm(answer))
        if verdict == 'correct':
            gs.consume_answer(idx)
            gs.judging = False
            await _on_correct(room_code, sid, gs.answers_pool[idx]['display'])
            return
        if verdict == 'repeat':
            gs.judging = False
            await _apply_strike(room_code, sid, 'repeat',
                                gs.answers_pool[idx]['display'])
            return
        # لا نحول كيانًا مختلفًا إلى إجابة متبقية اعتمادًا على التشابه.
        gs.judging = False
        await _apply_strike(room_code, sid, 'wrong', answer)

    @sio.event
    async def knowledge_surrender(sid, data):
        room_code = (data or {}).get('roomCode')
        room, gs = _room_gs(room_code)
        if not room or gs.stage == 'finished':
            return
        # نتحقق من لاعبي الغرفة مباشرة (مصدر الحقيقة) لا قائمة المحرك
        # المخزّنة — تفادياً لفشل الانسحاب لو تغيّر sid بعد reconnect
        in_room = any(p.get('sid') == sid for p in room.get('players', []))
        if not in_room:
            return
        # نضمن أن المحرك يعرف هذا الـ sid (لو تغيّر ولم يُعَد ربطه)
        if sid not in (gs.p1, gs.p2):
            # نربطه بمكان اللاعب في الغرفة
            players = room.get('players', [])
            if len(players) >= 2:
                # نطابق بالاسم/الترتيب: أول لاعب=p1، ثاني=p2
                idx = next((i for i, p in enumerate(players) if p.get('sid') == sid), None)
                if idx == 0 and hasattr(gs, 'remap_sid'):
                    gs.remap_sid(gs.p1, sid)
                elif idx == 1 and hasattr(gs, 'remap_sid'):
                    gs.remap_sid(gs.p2, sid)
        await _finish(room_code, surrender_by=sid)

    @sio.event
    async def knowledge_use_help(sid, data):
        """استخدام مساعدة (نمط بقية الألعاب). data: { roomCode, helpId, token }

        الكتالوج في knowledge/helps.py. كل مساعدة مرة واحدة بالمباراة،
        وتُستهلك من مخزون اللاعب (وضع التطوير = بلا استهلاك).
        «مراوغة» لها قواعدها الخاصة: سترايكان بالضبط + قفل 2-2.
        """
        from app.domains.games.knowledge.helps import get_help
        from app.domains.games.core_manager import _allow_same_ip
        room_code = (data or {}).get('roomCode')
        help_id = (data or {}).get('helpId')
        room, gs = _room_gs(room_code)
        if not room or gs.stage != 'turn':
            return
        # تصحيح انزياح sid (نفس منطق knowledge_submit_answer)
        sender = next((p for p in room.get('players', []) if p.get('sid') == sid), None)
        if sender is None:
            return
        turn_uid = gs.p1_uid if gs.turn == gs.p1 else (gs.p2_uid if gs.turn == gs.p2 else None)
        if turn_uid is not None and sender.get('user_id') == turn_uid and gs.turn != sid:
            if hasattr(gs, 'remap_sid'):
                gs.remap_sid(gs.turn, sid)
        from app.core.anticheat import check_account_rate
        if await check_account_rate(sid, 'knowledge_use_help', max_per_second=1, room=get_room_state((data or {}).get('roomCode') or (data or {}).get('room_code'))):
            return
        h = get_help(help_id)
        if not h:
            await sio.emit('knowledge_help_result',
                           {'ok': False, 'msg': 'مساعدة غير معروفة'}, to=sid)
            return
        # كل المساعدات هنا توقيتها 'turn': تُستخدم في دورك فقط
        if gs.turn != sid or gs.judging:
            await sio.emit('knowledge_help_result',
                           {'ok': False, 'msg': 'تُستخدم في دورك فقط'}, to=sid)
            return
        # مرة واحدة لكل مساعدة بالمباراة
        if gs.help_used(sid, help_id):
            await sio.emit('knowledge_help_result',
                           {'ok': False, 'msg': 'استخدمتها في هذه المباراة'}, to=sid)
            return
        # شروط خاصة قبل الاستهلاك (حتى لا يُهدر المخزون على طلب مرفوض)
        if help_id == 'k_dodge':
            if gs.dodge_blocked.get(sid, False):
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'مراوغتك مُقفلة: خصمك سبقك في حالة 2-2'}, to=sid)
                return
            if gs.strikes.get(sid, 0) != gs.DODGE_STRIKES:
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'المراوغة تتاح فقط وعندك سترايكان'}, to=sid)
                return
        if help_id in ('k_retry', 'k_double_round') and gs.in_tiebreak():
            await sio.emit('knowledge_help_result',
                           {'ok': False, 'msg': 'لا تعمل في جولات الحسم'}, to=sid)
            return
        if help_id == 'k_retry' and gs.retry_armed.get(sid, False):
            await sio.emit('knowledge_help_result',
                           {'ok': False, 'msg': 'محاولتك الثانية مفعّلة بالفعل'}, to=sid)
            return
        if help_id == 'k_double_round' and gs.double_round.get(sid, False):
            await sio.emit('knowledge_help_result',
                           {'ok': False, 'msg': 'المضاعفة مفعّلة لهذه الجولة'}, to=sid)
            return
        from app.domains.games.help_policy import help_denial
        denial = help_denial(room, gs, sid, 'knowledge', help_id)
        if denial:
            await sio.emit('knowledge_help_result', {'ok': False, 'msg': denial}, to=sid)
            return
        # الاستهلاك من المخزون (وضع التطوير = بلا استهلاك)
        dev_mode = _allow_same_ip()
        user_id = sender.get('user_id')
        # 🤖 الوضع الفردي: لا خصم من مخزون اللاعب (تدريب لا مقامرة).
        #    تتجدّد كل مباراة فردية، ويبقى قيد "مرة لكل مباراة" ساريًا.
        _is_solo = bool(getattr(gs, "is_solo", False))
        if not dev_mode and not _is_solo and user_id:
            from app.domains.wallet.help_inventory import consume_help
            if not consume_help(user_id, help_id, room.get("settlement_id") if room.get("type") == "public" else None):
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'لا تملك هذه المساعدة'}, to=sid)
                return
        # ===== التأثيرات =====
        if help_id == 'k_dodge':
            # bump_version داخل use_pass يُبطل مؤقّت الدور (حارس الإصدار)
            blocked_opp = gs.use_dodge(sid)
            opp = gs.opponent(sid)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': '🌀 راوغت — انتقل الدور بلا سترايك'}, to=sid)
            await _sio_ref.emit('knowledge_dodge', {
                'sid': sid, 'name': _name_of(room, sid),
                'blocked_sid': opp if blocked_opp else None,
                'helps_used': {k: list(v) for k, v in gs.helps_used.items()},
                'dodge_blocked': gs.dodge_blocked,
                'strikes': gs.strikes,
            }, room=room_code)
            await asyncio.sleep(1.1)
            room, gs = _room_gs(room_code)
            if not room or gs.stage != 'turn':
                return
            await _begin_turn(room_code, gs.opponent(sid))
            return
        if help_id == 'k_time_plus':
            extra = int((h.get('params') or {}).get('seconds', 5))
            gs.turn_extra += extra
            version = gs.bump_version()   # يُبطل مؤقّت المهلة القديم
            new_ends_at = (gs.turn_started_at or time.time()) + gs.TURN_SECONDS + gs.turn_extra
            remaining = max(0.5, new_ends_at - time.time())
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': f'⏱️ +{extra} ثوانٍ لدورك!'}, to=sid)
            # الطرفان يريان المؤقّت الجديد (شفافية)
            await _sio_ref.emit('knowledge_time_plus', {
                'sid': sid, 'name': _name_of(room, sid),
                'turn_ends_at': new_ends_at,
            }, room=room_code)

            async def _extended_timeout():
                await asyncio.sleep(remaining + gs.GRACE_BUFFER)
                r2, g2 = _room_gs(room_code)
                if not r2 or g2.state_version != version or g2.stage != 'turn':
                    return
                if g2.judging:
                    return
                await _apply_strike(room_code, g2.turn, 'timeout', None)
            sio.start_background_task(_extended_timeout)
            gs.mark_help_used(sid, help_id)
            await _notify_opponent_help(room, gs, sid, h)
            return
        if help_id == 'k_first_letter':
            import random as _rnd
            unsaid = [it for i, it in enumerate(gs.answers_pool)
                      if i not in gs.used_answer_idx]
            if not unsaid:
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'القائمة نفدت'}, to=sid)
                return
            display = _rnd.choice(unsaid)['display'].strip()
            first = display[0] if display else '؟'
            gs.mark_help_used(sid, help_id)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': f'🔤 إجابة لم تُذكر تبدأ بحرف "{first}"'}, to=sid)
            await _notify_opponent_help(room, gs, sid, h)
            return
        if help_id == 'k_last_letter':
            import random as _rnd
            unsaid = [it for i, it in enumerate(gs.answers_pool)
                      if i not in gs.used_answer_idx]
            if not unsaid:
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'القائمة نفدت'}, to=sid)
                return
            display = _rnd.choice(unsaid)['display'].strip()
            last = display[-1] if display else '؟'
            gs.mark_help_used(sid, help_id)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': f'🔚 إجابة لم تُذكر تنتهي بحرف "{last}"'}, to=sid)
            await _notify_opponent_help(room, gs, sid, h)
            return
        if help_id == 'k_letter_count':
            import random as _rnd
            unsaid = [it for i, it in enumerate(gs.answers_pool)
                      if i not in gs.used_answer_idx]
            if not unsaid:
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'القائمة نفدت'}, to=sid)
                return
            display = _rnd.choice(unsaid)['display'].strip()
            count = len(display.replace(' ', ''))
            gs.mark_help_used(sid, help_id)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': f'🔢 إجابة لم تُذكر من {count} حروف'}, to=sid)
            await _notify_opponent_help(room, gs, sid, h)
            return
        if help_id == 'k_hawk_eye':
            import random as _rnd
            unsaid = [it for i, it in enumerate(gs.answers_pool)
                      if i not in gs.used_answer_idx]
            if not unsaid:
                await sio.emit('knowledge_help_result',
                               {'ok': False, 'msg': 'القائمة نفدت'}, to=sid)
                return
            display = _rnd.choice(unsaid)['display'].strip()
            first = display[0] if display else '؟'
            last = display[-1] if display else '؟'
            gs.mark_help_used(sid, help_id)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': f'🦅 إجابة لم تُذكر تبدأ بـ"{first}" وتنتهي بـ"{last}"'}, to=sid)
            await _notify_opponent_help(room, gs, sid, h)
            return
        if help_id == 'k_retry':
            gs.retry_armed[sid] = True
            gs.mark_help_used(sid, help_id)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': '🔄 محاولة ثانية جاهزة — خطؤك المكتوب القادم لا يُحسب'}, to=sid)
            await _notify_opponent_help(room, gs, sid, h)
            return
        if help_id == 'k_double_round':
            gs.double_round[sid] = True
            gs.mark_help_used(sid, help_id)
            await sio.emit('knowledge_help_result', {
                'ok': True, 'helpId': help_id,
                'info': '💎 مضاعفة مفعّلة — انجُ في هذه الجولة تُضاعَف نقاطك!'}, to=sid)
            await _notify_opponent_help(room, gs, sid, h)
            return

    async def _notify_opponent_help(room, gs, sid, h):
        """إشعار الخصم (شفافية بلا كشف المحتوى) — نمط بقية الألعاب."""
        opp = gs.opponent(sid)
        await _sio_ref.emit('knowledge_opponent_used_help', {
            'helpId': h.get('id'), 'name': h.get('name'),
            'icon': h.get('icon')}, to=opp)

    @sio.event
    async def knowledge_state(sid, data):
        """إعادة مزامنة عند reconnect."""
        room_code = (data or {}).get('roomCode')
        room, gs = _room_gs(room_code)
        if not room or not gs.is_player_in_game(sid):
            return
        payload = {
            'stage': gs.stage, 'index': gs.round_index,
            'total': gs.TOTAL_ROUNDS, 'points': gs.points,
            'strikes': gs.strikes,
            'helps_used': {k: list(v) for k, v in gs.helps_used.items()},
            'dodge_blocked': gs.dodge_blocked,
            'retry_armed': gs.retry_armed,
            'double_round': gs.double_round,
        }
        if gs.stage == 'turn' and gs.current_q:
            elapsed = time.time() - (gs.turn_started_at or time.time())
            payload.update({
                'q': gs.current_q.get('q', ''),
                'category': gs.current_q.get('cat', ''),
                'turn': gs.turn,
                'seconds_left': max(0, int(gs.TURN_SECONDS + getattr(gs, 'turn_extra', 0) - elapsed)),
                'turn_ends_at': (gs.turn_started_at or time.time()) + gs.TURN_SECONDS + getattr(gs, 'turn_extra', 0),
            })
        await sio.emit('knowledge_state', payload, to=sid)

    _start_round_ref = _start_round