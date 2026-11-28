"""From Backend run python -m scripts.review_shadow_play. Read-only, UTC, last 24 hours."""
from datetime import datetime, timedelta, timezone

from app.core.shadow_network import network_cases
from app.domains.games.models import MatchReview, ShadowOutcome
from app.infrastructure.database import SessionLocal, register_models


def main():
    import argparse
    from app.domains.games.models import ReviewedPairRestriction
    from sqlalchemy.dialects.postgresql import insert
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-match")
    parser.add_argument("--reviewer")
    parser.add_argument("--reason")
    parser.add_argument("--expires", help="UTC ISO 8601 with timezone")
    args = parser.parse_args()
    register_models()
    if args.confirm_match:
        if not all((args.reviewer, args.reason, args.expires)):
            parser.error("reviewer, reason and expiry are required")
        expiry = datetime.fromisoformat(args.expires)
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            parser.error("expiry must be a future timezone-aware timestamp")
        with SessionLocal.begin() as db:
            evidence = db.get(ShadowOutcome, args.confirm_match)
            review = db.get(MatchReview, args.confirm_match)
            if not evidence or not review:
                parser.error("review evidence not found")
            fields = dict(evidence_match=review.match_id, reviewer=args.reviewer,
                          reason=args.reason, expires_at=expiry.astimezone(timezone.utc).replace(tzinfo=None))
            db.execute(insert(ReviewedPairRestriction).values(low_id=evidence.low_id,
                high_id=evidence.high_id, **fields).on_conflict_do_update(
                index_elements=["low_id","high_id"], set_=fields))
        return
    end = datetime.now(timezone.utc).replace(tzinfo=None)
    with SessionLocal() as db:
        reviews = db.query(MatchReview).join(ShadowOutcome).filter(
            (MatchReview.local_label == "review") | (MatchReview.ai_label == "review")
        ).order_by(ShadowOutcome.settled_at.desc()).limit(100)
        for review in reviews:
            print(review.match_id, review.status, review.local_label, review.ai_label, review.signals)
        cases = db.query(ShadowOutcome).filter(ShadowOutcome.review_reason.isnot(None)).order_by(
            ShadowOutcome.settled_at.desc()).limit(100)
        for case in cases:
            print(case.settled_at, case.match_id, case.low_id, case.high_id, case.review_reason)
        rows = db.query(ShadowOutcome).filter(
            ShadowOutcome.settled_at >= end - timedelta(days=1), ShadowOutcome.settled_at < end
        ).yield_per(500)
        for reason, accounts, matches in network_cases(rows):
            print(reason, "accounts", accounts, "matches", matches)


if __name__ == "__main__":
    main()
