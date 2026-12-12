"""Neutral cancellation and aid reimbursement for public matches with expired owners."""
import asyncio
import os
import logging
import time
from datetime import timedelta

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert

from app.core.cluster import WORKER_ID
from app.domains.games.models import ActiveMatchMember, MatchCancellationNotice, MatchHelpDebit, MatchSettlement, PublicMatchLease
from app.infrastructure.database import SessionLocal

GRACE = max(60, int(os.environ.get("MATCH_OWNER_GRACE_SEC", "150")))


def owns_live_lease(db, row, states=("active",)):
    if row.owner != WORKER_ID or row.status not in states:
        return False
    now = db.query(func.timezone("UTC", func.clock_timestamp())).scalar()
    return row.heartbeat > now - timedelta(seconds=GRACE)


def register(room, mid, reserved=False):
    a, b = room["players"]
    with SessionLocal.begin() as db:
        db.execute(insert(PublicMatchLease).values(
            match_id=mid, room_code=room["code"], first_uid=a["user_id"], second_uid=b["user_id"],
            owner=WORKER_ID, status="reserved" if reserved else "active", heartbeat=func.timezone("UTC", func.now())
        ).on_conflict_do_nothing(index_elements=["match_id"]))
        row = db.get(PublicMatchLease, mid, with_for_update=True)
        if not owns_live_lease(db, row, ("reserved", "active")):
            raise RuntimeError("match owner expired")
        uids = sorted((a['user_id'], b['user_id']))
        if row.room_code != room['code'] or sorted((row.first_uid, row.second_uid)) != uids or uids[0] == uids[1]:
            raise RuntimeError("invalid match membership")
        # يعالج أيضاً المباريات القديمة التي سبقت إضافة جدول العضوية.
        other = db.query(PublicMatchLease.match_id).filter(PublicMatchLease.match_id != mid,
            PublicMatchLease.status.in_(("reserved", "active")),
            PublicMatchLease.first_uid.in_(uids) | PublicMatchLease.second_uid.in_(uids)).first()
        if reserved:
            from app.domains.games.core_manager import eligible_accounts, eligible_stage, pair_relations
            from app.sockets.network_address import network_key
            pair = tuple(uids)
            if eligible_accounts(db, uids) != set(uids):
                raise RuntimeError("account ineligible")
            blocked, friends, previous = pair_relations(db, [uids[0]], [uids[1]])
            now = db.query(func.extract("epoch", func.clock_timestamp())).scalar()
            elapsed = float(now) - min(a["time"], b["time"])
            if eligible_stage(network_key(a.get("ip")), network_key(b.get("ip")), elapsed,
                              pair in blocked, pair in friends, pair in previous) is None:
                raise RuntimeError("pair ineligible at reservation")
        if other:
            raise RuntimeError("account already matched")
        for uid in uids:
            db.execute(insert(ActiveMatchMember).values(user_id=uid, match_id=mid)
                       .on_conflict_do_nothing(index_elements=['user_id']))
            if db.get(ActiveMatchMember, uid).match_id != mid:
                raise RuntimeError("account already matched")
        if reserved:
            from app.domains.wallet.reward_service import repeat_reward_multiplier
            now_utc = db.query(func.timezone("UTC", func.clock_timestamp())).scalar()
            return int(100 * repeat_reward_multiplier(db, *uids, now_utc))
        row.status = "active"
        row.heartbeat = func.timezone("UTC", func.now())


def _refund_help_debit(db, debit):
    db.execute(text("""INSERT INTO player_help_inventory(user_id,help_id,quantity)
        VALUES(:uid,:hid,1) ON CONFLICT(user_id,help_id) DO UPDATE SET
        quantity=player_help_inventory.quantity+1"""), {"uid":debit.user_id,"hid":debit.help_id})


def maintain(active_ids):
    cancelled = []
    with SessionLocal.begin() as db:
        now = db.query(func.timezone("UTC", func.now())).scalar()
        cutoff = now - timedelta(seconds=GRACE)
        if active_ids:
            db.query(PublicMatchLease).filter(PublicMatchLease.owner == WORKER_ID,
                PublicMatchLease.match_id.in_(active_ids), PublicMatchLease.status == "active",
                PublicMatchLease.heartbeat > cutoff).update({"heartbeat": now}, synchronize_session=False)
        stale = db.query(PublicMatchLease).filter(PublicMatchLease.status.in_(("reserved","active")),
            PublicMatchLease.heartbeat <= cutoff).order_by(PublicMatchLease.heartbeat).limit(50).with_for_update(skip_locked=True)
        for row in stale:
            match_id = row.match_id
            try:
                # عطل استرداد مباراة واحدة لا يتراجع عن نبضات العامل أو عن بقية المباريات.
                with db.begin_nested():
                    db.query(ActiveMatchMember).filter_by(match_id=match_id).delete()
                    if db.get(MatchSettlement, match_id):
                        row.status = "settled"
                        continue
                    row.status = "cancelled"
                    for debit in db.query(MatchHelpDebit).filter_by(match_id=match_id).order_by(
                            MatchHelpDebit.user_id, MatchHelpDebit.help_id):
                        _refund_help_debit(db, debit)
                    db.add(MatchCancellationNotice(match_id=match_id))
                    notice = (row.room_code, row.first_uid, row.second_uid)
            except Exception:
                logging.getLogger(__name__).exception("تعذر استرداد مباراة واحدة: %s", match_id)
                continue
            cancelled.append(notice)
    return cancelled


def last_result(code, uid):
    with SessionLocal() as db:
        row = db.query(PublicMatchLease).filter(PublicMatchLease.room_code == code,
            (PublicMatchLease.first_uid == uid) | (PublicMatchLease.second_uid == uid)
        ).order_by(PublicMatchLease.heartbeat.desc()).first()
        if not row or row.status in ("active","reserved"):
            return {}
        if row.status == "cancelled":
            return {"status": "cancelled"}
        return {"status": "settled", "result": "draw" if row.winner_id is None else
                "win" if row.winner_id == uid else "loss"}


def pending_notices():
    with SessionLocal() as db:
        return db.query(PublicMatchLease.match_id, PublicMatchLease.room_code, PublicMatchLease.first_uid,
                        PublicMatchLease.second_uid).join(MatchCancellationNotice,
            MatchCancellationNotice.match_id == PublicMatchLease.match_id).order_by(
            MatchCancellationNotice.created_at).limit(100).all()


def acknowledge_notice(mid):
    with SessionLocal.begin() as db:
        db.query(MatchCancellationNotice).filter_by(match_id=mid).delete()


last_successful_cycle = None


async def recovery_loop(sio):
    global last_successful_cycle
    from app.domains.games.core_manager import rooms
    from app.infrastructure.redis_client import get_redis
    delay = 20
    while True:
        await asyncio.sleep(delay)
        started = time.monotonic()
        try:
            mids = [r["settlement_id"] for r in list(rooms.values()) if r.get("settlement_id")
                    and r.get("type") == "public" and r.get("state") != "finished"]
            await asyncio.to_thread(maintain, mids)
            notices = await asyncio.to_thread(pending_notices)
            for mid, code, a, b in notices:
                try:
                    client = get_redis()
                    if client is not None:
                        for uid in (a, b):
                            await client.eval("if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end",
                                              1, "pr:mm_active:"+str(uid), code)
                    await sio.emit("match_unavailable", {"status":"cancelled","matchId":mid}, room=code)
                    await asyncio.to_thread(acknowledge_notice, mid)
                except Exception:
                    logging.exception("تعذر إرسال إشعار الإلغاء %s", mid)
            logging.getLogger(__name__).info("recovery duration_ms=%d pending_batch=%d",
                (time.monotonic()-started)*1000,len(notices))
            last_successful_cycle = time.time()
            delay = 20
        except Exception:
            logging.exception("تعذر إكمال دورة استعادة المباريات")
            delay = min(60, delay * 2)
