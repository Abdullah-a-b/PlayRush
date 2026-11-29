"""
 نظام Anti-Cheat على الباك إند

الفلسفة: نفترض أن الفرونت **مخترَق دائماً** ونعتمد فقط على ما نراه على السيرفر.

ماذا يكشف:
1. أكشن مستحيل (buzz بدون سؤال نشط، answer بدون buzz)
2. سرعة لا بشرية (response < 80ms من ظهور السؤال)
3. Token reuse من IPs متعددة بفترة قصيرة
4. Spam (نفس الحدث > N مرة/ثانية)
5. أنماط زمنية مريبة (نفس delay بالمللي ثانية = bot)
6. Inputs خبيثة (SQL injection, XSS, oversized payloads)

العقوبة:
- مخالفة بسيطة: warning + log
- مخالفة متوسطة: temp_ban (5 دقائق)
- مخالفة خطيرة: permanent ban في DB
"""
import time
import asyncio
import statistics
import logging
from collections import OrderedDict, defaultdict, deque
from typing import Optional
from datetime import datetime, timedelta

logger = logging.getLogger("playrush.anticheat")

# ==========================================
# الحدود (مبنية على دراسات HCI لردود الأفعال البشرية)
# ==========================================
HUMAN_MIN_REACTION_MS = 80     # أسرع رد فعل بشري ممكن (visual stimulus  button)
HUMAN_AVG_REACTION_MS = 250    # متوسط طبيعي
SUSPICIOUS_REACTION_MS = 100   # أقل من هذا = مشتبه

# spam thresholds
MAX_EVENTS_PER_SECOND = 20     # أي event > 20/s = spam (بشري طبيعي 5-10)
MAX_BUZZ_PER_GAME = 50         # حد أقصى لـ buzz في لعبة واحدة
MAX_CHAT_PER_MINUTE = 30       # 30 رسالة في الدقيقة = spam

# token sharing thresholds
MAX_IPS_PER_TOKEN_PER_HOUR = 3  # token من 3 IPs مختلفة في ساعة = مشتبه

# ==========================================
# الحالات الزمنية (in-memory الآن، Redis لاحقاً)
# ==========================================

# {sid: deque of timestamps for each event type}
event_timeline = OrderedDict()
_last_rate_warning = float("-inf")

# {token: {ip: last_seen_ts}}
token_ip_history: dict = defaultdict(dict)

# {sid: list of reaction times for pattern detection}
reaction_times: dict = defaultdict(lambda: deque(maxlen=20))

# {sid: violation_score}
violation_scores: dict = defaultdict(int)

# {sid: temp_banned_until_ts}
temp_bans: dict = {}


# ==========================================
# Severity Levels
# ==========================================
class Severity:
    LOW = 1       # warning
    MEDIUM = 5    # accumulate
    HIGH = 20     # temp ban
    CRITICAL = 100  # permanent ban


# ==========================================
# الكاشفون (Detectors)
# ==========================================

def check_action_rate(sid: str, event_type: str, max_per_second: int = MAX_EVENTS_PER_SECOND) -> Optional[str]:
    """
    يكشف spam لحدث معين.
    يرجع None لو طبيعي، أو reason string لو spam.
    """
    now = time.time()
    if sid not in event_timeline:
        if len(event_timeline) >= 8192:
            event_timeline.popitem(last=False)
        event_timeline[sid] = defaultdict(lambda: deque(maxlen=128))
    event_timeline.move_to_end(sid)
    timeline = event_timeline[sid][event_type]
    timeline.append(now)

    # عدّ الأحداث في آخر ثانية
    one_sec_ago = now - 1.0
    recent = sum(1 for ts in timeline if ts > one_sec_ago)

    if recent > max_per_second:
        return f"spam_detected:{event_type}={recent}/s"
    return None


async def check_account_rate(sid, event_type, max_per_second, room=None):
    from app.sockets.state import connected_players
    from app.infrastructure.redis_client import get_redis
    from uuid import uuid4
    uid = (room or {}).get("user_ids", {}).get(sid) or connected_players.get(sid, {}).get("user_id")
    client = get_redis()
    if not uid or client is None:
        return check_action_rate(str(uid) if uid else sid, event_type, max_per_second)
    try:
        count = await client.eval("""
            local t=redis.call('TIME')
            local ms=t[1]*1000+math.floor(t[2]/1000)
            redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',ms-1000)
            redis.call('ZADD',KEYS[1],ms,ARGV[1])
            redis.call('PEXPIRE',KEYS[1],2000)
            local count=redis.call('ZCARD',KEYS[1])
            if count>128 then redis.call('ZREMRANGEBYRANK',KEYS[1],0,count-129) end
            return count
        """, 1, f"pr:rate:{uid}:{event_type}", uuid4().hex)
    except Exception:
        global _last_rate_warning
        now = time.monotonic()
        if now - _last_rate_warning >= 60:
            logger.warning("تعذر فحص المعدل الموزع؛ يعمل الفحص المحلي")
            _last_rate_warning = now
        return check_action_rate(str(uid), event_type, max_per_second)
    if count > max_per_second:
        return f"spam_detected:{event_type}={count}/s"
    return None


def account_is_suspended(uid):
    from app.infrastructure.database import SessionLocal
    from app.domains.users.models import User
    from app.domains.games.models import FairPlayAccount
    with SessionLocal() as db:
        row = db.query(User.is_banned, FairPlayAccount.suspended_until).outerjoin(
            FairPlayAccount, FairPlayAccount.user_id == User.id).filter(User.id == uid).one_or_none()
        return row is None or bool(row[0] or (row[1] and row[1] > datetime.utcnow()))


def check_human_reaction(sid: str, question_shown_at: float) -> Optional[str]:
    """
    يكشف ردود فعل أسرع من بشري ممكن.
    Returns None if normal, reason string if suspicious.
    """
    now = time.time()
    reaction_ms = (now - question_shown_at) * 1000

    if reaction_ms < HUMAN_MIN_REACTION_MS:
        return f"superhuman_reaction:{reaction_ms:.0f}ms"

    # تتبع لاكتشاف bot patterns
    reaction_times[sid].append(reaction_ms)

    # لو عنده 10+ ردود وكلها بنفس التوقيت تقريباً (variance < 5ms) = bot
    if len(reaction_times[sid]) >= 10:
        rts = list(reaction_times[sid])
        std = statistics.stdev(rts)
        if std < 5:  # 5ms variance = إنسان مستحيل
            return f"bot_pattern:zero_variance(std={std:.2f}ms)"

    return None


async def match_reaction(sid, room, shown_at, version):
    uid = room.get("user_ids", {}).get(sid)
    mid = room.get("settlement_id")
    if not uid or not mid:
        return check_human_reaction(sid, shown_at)
    elapsed = (time.time() - shown_at) * 1000
    from app.infrastructure.redis_client import get_redis
    client = get_redis()
    if client is None:
        return check_human_reaction(str(uid), shown_at)
    key = f"pr:reaction:{{{uid}:{mid}}}"
    try:
        samples = await client.eval("""
            if not redis.call('SET',KEYS[2],'1','EX',900,'NX') then return {} end
            redis.call('LPUSH',KEYS[1],ARGV[1])
            redis.call('LTRIM',KEYS[1],0,19)
            redis.call('EXPIRE',KEYS[1],900)
            return redis.call('LRANGE',KEYS[1],0,19)
        """, 2, key, f"{key}:{version}:{shown_at}", str(elapsed))
    except Exception:
        return check_human_reaction(str(uid), shown_at)
    if samples and elapsed < HUMAN_MIN_REACTION_MS:
        return "superhuman_reaction:signal"
    if len(samples) >= 10 and statistics.stdev(map(float,samples)) < 5:
        return "bot_pattern:low_variance"
    return None


def check_token_ip_sharing(token_hash: str, current_ip: str) -> Optional[str]:
    """
    يكشف token usage من IPs متعددة (account sharing or stolen token).
    """
    now = time.time()
    history = token_ip_history[token_hash]

    # تنظيف القديم (> 1 hour)
    one_hour_ago = now - 3600
    history = {ip: ts for ip, ts in history.items() if ts > one_hour_ago}
    token_ip_history[token_hash] = history

    history[current_ip] = now

    if len(history) > MAX_IPS_PER_TOKEN_PER_HOUR:
        ips = list(history.keys())
        return f"token_shared:ips={ips}"
    return None


def check_payload_safety(data: dict, max_string_len: int = 500) -> Optional[str]:
    """
    يكشف payloads خبيثة:
    - strings كبيرة جداً (DoS)
    - patterns SQL/XSS مشهورة
    - nested objects عميقة جداً
    """
    if not isinstance(data, dict):
        return None

    # حد أقصى لـ payload size
    try:
        import json
        size = len(json.dumps(data))
        if size > 10240:  # 10 KB
            return f"oversized_payload:{size}bytes"
    except Exception:
        pass

    # فحص كل string في الـ payload
    def walk(obj, depth=0):
        if depth > 10:
            return f"deeply_nested_payload:depth={depth}"

        if isinstance(obj, str):
            if len(obj) > max_string_len:
                return f"oversized_string:{len(obj)}chars"

            lower = obj.lower()
            # SQL injection patterns
            sql_patterns = [
                "' or '1'='1", "'; drop", "1=1--", "union select",
                "/*", "*/", "xp_cmdshell", "exec(", "execute(",
            ]
            for p in sql_patterns:
                if p in lower:
                    return f"sql_injection_attempt:{p}"

            # XSS patterns
            xss_patterns = [
                "<script", "javascript:", "onerror=", "onload=",
                "onclick=", "<iframe", "vbscript:", "data:text/html",
            ]
            for p in xss_patterns:
                if p in lower:
                    return f"xss_attempt:{p}"

        elif isinstance(obj, dict):
            for v in obj.values():
                r = walk(v, depth + 1)
                if r:
                    return r
        elif isinstance(obj, list):
            if len(obj) > 1000:
                return f"oversized_array:{len(obj)}items"
            for item in obj:
                r = walk(item, depth + 1)
                if r:
                    return r
        return None

    return walk(data)


# ==========================================
# Action Validation (للـ huroof game)
# ==========================================

def validate_huroof_buzz(sid: str, room: dict, sid_player_map: dict) -> Optional[str]:
    """
    يتحقق إن الـ buzz شرعي:
    1. اللاعب فعلاً في هذه الغرفة
    2. السؤال نشط الآن
    3. لم يستخدم حقه مسبقاً في هذا السؤال
    """
    # 1. اللاعب في الغرفة؟
    if not room:
        return "ghost_buzz:no_room"

    players = room.get('players', [])
    sid_in_room = any(p.get('sid') == sid for p in players)
    if not sid_in_room:
        return "impersonation:sid_not_in_room"

    # 2. اللعبة في حالة "playing"؟
    if room.get('state') != 'playing':
        return f"invalid_state_buzz:state={room.get('state')}"

    # 3. سؤال نشط؟
    gs = room.get('game_state')
    if not gs or not getattr(gs, 'current_question', None):
        return "buzz_without_question"

    return None


def validate_huroof_answer(sid: str, room: dict, expected_buzzer_sid: Optional[str]) -> Optional[str]:
    """
    يتحقق إن الـ answer شرعي:
    1. اللاعب هو من ضغط buzz أصلاً (not impersonation)
    2. السؤال نشط
    """
    if not room:
        return "ghost_answer:no_room"

    if expected_buzzer_sid and expected_buzzer_sid != sid:
        return f"answer_impersonation:expected={expected_buzzer_sid[:6]}_got={sid[:6]}"

    return None


# ==========================================
# Violation Handler — يقرر العقوبة
# ==========================================

def _account_violation(uid, severity, reason):
    from app.infrastructure.database import SessionLocal
    from app.domains.games.models import FairPlayAccount
    from app.domains.users.models import User
    now = datetime.utcnow()
    with SessionLocal.begin() as db:
        user = db.query(User).filter_by(id=uid).with_for_update().one()
        row = db.get(FairPlayAccount,uid)
        if row is None:
            row = FairPlayAccount(user_id=uid,score=0,updated=now)
            db.add(row)
        if row.updated < now-timedelta(hours=1):
            row.score = 0
        row.score += severity
        row.updated = now
        if severity >= Severity.CRITICAL or row.score >= 50:
            row.permanent_reason = reason[:200]
            user.is_banned = True
        elif row.score >= 20:
            row.suspended_until = now+timedelta(minutes=5)
        return row.score


async def report_violation(sid: str, sio, reason: str, severity: int = Severity.MEDIUM,
                            user_id: Optional[int] = None) -> bool:
    """
    يسجّل مخالفة ويطبق العقوبة المناسبة.
    Returns True if banned (caller should disconnect).
    """
    if reason.startswith(('token_shared:', 'superhuman_reaction:', 'bot_pattern:')):
        logger.info("Timing/network signal only: %s",reason)
        return False
    from app.sockets.state import connected_players
    uid = user_id or connected_players.get(sid,{}).get('user_id')
    if uid:
        score = await asyncio.to_thread(_account_violation,uid,severity,reason)
        user_id = uid
    else:
        violation_scores[sid] += severity
        score = violation_scores[sid]
    logger.warning(f" [anti-cheat] sid={sid[:8]} reason={reason} severity={severity} total_score={score}")

    # ==========================================
    # تطبيق العقوبات
    # ==========================================

    # 1. CRITICAL severity = ban فوري دائم
    if severity >= Severity.CRITICAL:
        await _permanent_ban(sid, sio, user_id, reason)
        return True

    # 2. تراكم النقاط = ban تدريجي
    if score >= 50:
        await _permanent_ban(sid, sio, user_id, f"accumulated:{score}")
        return True
    elif score >= 20:
        await _temp_ban(sid, sio, duration_sec=300, reason=reason)
        return True

    # 3. warning فقط (score < 20)
    try:
        await sio.emit('anticheat_warning', {'reason': 'سلوك غير عادي'}, to=sid)
    except Exception:
        pass

    return False


async def _temp_ban(sid: str, sio, duration_sec: int, reason: str):
    """حظر مؤقت (5 دقائق افتراضياً)."""
    until = time.time() + duration_sec
    temp_bans[sid] = until
    logger.warning(f"⏱  [anti-cheat] temp_ban sid={sid[:8]} for {duration_sec}s reason={reason}")
    try:
        await sio.emit('force_logout', {
            'message': f'تم تعليق حسابك مؤقتاً ({duration_sec // 60} دقائق) لسلوك مريب.'
        }, to=sid)
        await sio.disconnect(sid)
    except Exception as e:
        logger.error(f"temp_ban emit failed: {e}")


async def _permanent_ban(sid: str, sio, user_id: Optional[int], reason: str):
    """حظر دائم في DB."""
    logger.error(f" [anti-cheat] PERMANENT BAN sid={sid[:8]} user_id={user_id} reason={reason}")

    if user_id:
        try:
            from app.infrastructure.database import SessionLocal
            from app.domains.users.models import User
            db = SessionLocal()
            try:
                user = db.query(User).filter(User.id == user_id).first()
                if user:
                    user.is_banned = True
                    db.commit()
                    logger.error(f" user {user.email} banned permanently in DB")
            finally:
                db.close()
        except Exception as e:
            logger.error(f"Failed to ban in DB: {e}")

    try:
        await sio.emit('force_logout', {
            'message': 'تم حظر حسابك نهائياً لانتهاك سياسات اللعب العادل.'
        }, to=sid)
        await sio.disconnect(sid)
    except Exception:
        pass


def is_temp_banned(sid: str) -> bool:
    """يفحص لو الـ sid معلق مؤقتاً."""
    until = temp_bans.get(sid)
    if until is None:
        return False
    if time.time() > until:
        del temp_bans[sid]
        return False
    return True


def cleanup_old_data():
    """ينظف البيانات القديمة (يُستدعى من cron)."""
    now = time.time()
    one_hour_ago = now - 3600

    # نظّف temp_bans منتهية
    expired = [sid for sid, until in temp_bans.items() if until < now]
    for sid in expired:
        del temp_bans[sid]

    # نظّف event_timeline قديم
    sids_to_remove = []
    for sid in list(event_timeline.keys()):
        # لو ما في أي event حديث، احذف
        max_recent = 0
        for event_type, timeline in event_timeline[sid].items():
            if timeline:
                max_recent = max(max_recent, max(timeline))
        if max_recent < one_hour_ago:
            sids_to_remove.append(sid)
    for sid in sids_to_remove:
        del event_timeline[sid]
        violation_scores.pop(sid, None)
        reaction_times.pop(sid, None)

    return len(expired) + len(sids_to_remove)
