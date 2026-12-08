import os
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from app.domains.games.core_manager import candidate_pairs


class QueueBoundaries(unittest.TestCase):
    def test_shared_network_not_eligible_at_two_seconds(self):
        for a,b in (("192.0.2.1:4567","::ffff:192.0.2.1"),
                    ("[2001:db8:1::12]:2345","2001:db8:1::34"),
                    ("192.0.2.1","2001:db8:1::34"), (None,"192.0.2.1")):
            entries=[dict(time=0,ip=a,user_id=1),dict(time=2,ip=b,user_id=2)]
            for previous, threshold in ((set(),10),({(1,2)},15)):
                self.assertFalse(candidate_pairs(entries,set(),set(),previous,2))
                self.assertTrue(candidate_pairs(entries,set(),set(),previous,threshold))

    def test_older_wait_opens_class_but_never_bypasses_blocks(self):
        for threshold, shared_ip, previous, friends in [(0,False,False,False),(5,False,True,False),
                (10,True,False,False),(15,True,True,False),(20,False,False,True)]:
            a = dict(user_id=1,time=100,ip='192.0.2.1')
            b = dict(user_id=2,time=100+threshold,ip='192.0.2.1' if shared_ip else '192.0.2.2')
            args = ({(1,2)} if friends else set(), {(1,2)} if previous else set())
            self.assertEqual(candidate_pairs([a,b],set(),*args,b['time']),[(0,1)])
            if threshold:
                self.assertEqual(candidate_pairs([a,b],set(),*args,b['time']-.01),[])
            self.assertEqual(candidate_pairs([a,b],{(1,2)},*args,b['time']),[])
            self.assertEqual(candidate_pairs([a,b],set(),*args,130),[])

    def test_preferred_new_arrival_and_no_duplicate_candidates(self):
        from app.domains.games.core_manager import sampled_pairs
        pairs = list(sampled_pairs(200, 99, 199))
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertTrue(all((i,199) in pairs for i in range(24)))
        players = [dict(user_id=i,time=t,ip=f'192.0.2.{i+1}') for i,t in ((1,100),(2,103))]
        self.assertEqual(candidate_pairs(players,set(),set(),set(),103),[(0,1)])

    def test_failed_factory_does_not_publish_room(self):
        from app.domains.games import core_manager as cm
        players = [dict(user_id=i,sid=str(i),name=str(i),avatar="") for i in (1,2)]
        with patch.object(cm,"_create_game_state",return_value=None), self.assertRaises(RuntimeError):
            cm.create_match_room(*players,"bank","TESTFAIL")
        self.assertNotIn("TESTFAIL",cm.rooms)

    def test_local_persistence_failure_returns_both_original_requests(self):
        import asyncio
        from unittest.mock import AsyncMock
        from app.domains.games import core_manager as cm
        players = [dict(user_id=i,sid=str(i),time=time.time(),name=str(i),avatar="",requestId=str(i))
                   for i in (1,2)]
        with patch.dict(cm.matchmaking_queue,bank=list(players)), patch.object(cm,"ranked_pairs",return_value=[(0,1)]), \
             patch.object(cm,"_create_game_state",return_value=object()), \
             patch.object(cm,"persist_reservation",new=AsyncMock(side_effect=RuntimeError("db offline"))):
            before = set(cm.rooms)
            with self.assertRaises(cm.MatchStartFailure) as failed:
                asyncio.run(cm.check_queue_for_match("bank"))
            self.assertEqual(list(failed.exception.players),players)
            self.assertEqual(set(cm.rooms),before)

    def test_local_room_not_visible_before_reservation_commits(self):
        import asyncio
        from app.domains.games import core_manager as cm

        async def exercise():
            players = [dict(user_id=i, sid=str(i), time=time.time(), name=str(i), avatar="")
                       for i in (1, 2)]
            with patch.dict(cm.matchmaking_queue, bank=list(players)), patch.object(cm, "rooms", {}), \
                 patch.object(cm, "ranked_pairs", return_value=[(0, 1)]), \
                 patch.object(cm, "_create_game_state", return_value=object()), \
                 patch("app.domains.games.match_recovery.register", side_effect=commit):
                matched, code, _, _ = await cm.check_queue_for_match("bank")
                self.assertTrue(matched)
                self.assertEqual(cm.rooms[code]["state"], "starting")
                self.assertTrue(cm.rooms[code]["settlement_id"])

        def commit(room, *_):
            self.assertNotIn(room["code"], cm.rooms)
            self.assertFalse(cm.join_room(room["code"], "new-sid", "new", "", 1)[0])

        asyncio.run(exercise())

    def test_first_entry_does_not_hold_others(self):
        entries=[dict(time=0,user_id=i,ip=f'192.0.2.{i+1}') for i in (1,2,3)]
        self.assertEqual(candidate_pairs(entries,{(1,2),(1,3)},set(),set(),1),[(1,2)])



class ShadowPlayTests(unittest.TestCase):
    def test_flags_patterns_but_not_regular_rematches(self):
        from app.core.shadow_play import review_reason
        self.assertIsNone(review_reason([(1, False)] * 5))
        self.assertIsNone(review_reason([(1, True)] * 4))
        self.assertIsNone(review_reason([(1, True)] * 4 + [(None, False)]))
        self.assertEqual(review_reason([(1, True)] * 5), "five_same_winner_with_repeated_surrenders")
        self.assertEqual(review_reason([(i % 2, True) for i in range(5)]),
                         "five_alternating_winners_with_repeated_surrenders")

    def test_new_players_can_match_immediately(self):
        players = [dict(user_id=i, time=100, ip=f'192.0.2.{i+1}') for i in (1, 2)]
        self.assertEqual(candidate_pairs(players, set(), set(), set(), 100), [(0, 1)])

class MigratedQuizContent(unittest.TestCase):
    def test_change_or_disablement_invalidates_grandfathered_entry(self):
        import json
        from app.core.paths import DATA_DIR
        from app.domains.games.ranked_content import eligible, fingerprint
        for mode in ("bank","knowledge"):
            raw = json.loads((DATA_DIR/(mode+"_questions.json")).read_text(encoding="utf8"))
            row = (raw["questions"] if isinstance(raw,dict) else raw)[0]
            self.assertTrue(eligible(row,mode))
            self.assertFalse(eligible(dict(row,active=False),mode))
            edited = dict(row,q=row["q"]+" updated")
            self.assertFalse(eligible(edited,mode))
            approved = dict(edited,ranked_approved=True,reviewed_hash=fingerprint(edited),
                            reviewed_at="2026-11-28",source="test editorial review")
            self.assertTrue(eligible(approved,mode))
