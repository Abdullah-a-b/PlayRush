import unittest
from unittest.mock import Mock, patch

from app.sockets import disconnect_grace as grace


class IndividualGraceTests(unittest.TestCase):
    def test_return_only_cancels_own_timer_even_if_other_left_later(self):
        a, b = Mock(), Mock()
        a.done.return_value = b.done.return_value = False
        timers = {("game", "a"): a, ("game", "b"): b}
        with patch.object(grace, "disconnect_timers", timers):
            self.assertTrue(grace.cancel_disconnect_grace("game", "a"))
            a.cancel.assert_called_once()
            b.cancel.assert_not_called()
            self.assertEqual(timers, {("game", "b"): b})

    def test_no_timer_or_stale_finally_cannot_cancel_newer_grace(self):
        old, new = Mock(), Mock()
        new.done.return_value = False
        timers = {("game", "a"): new}
        with patch.object(grace, "disconnect_timers", timers):
            self.assertFalse(grace.cancel_disconnect_grace("game", "unknown"))
            grace.forget_disconnect_grace("game", "a", old)
            self.assertEqual(timers, {("game", "a"): new})
            grace.forget_disconnect_grace("game", "a", new)
            self.assertFalse(timers)

    def test_finish_cancels_other_timers_but_never_its_own_or_other_rooms(self):
        a, b, foreign = Mock(), Mock(), Mock()
        a.done.return_value = b.done.return_value = foreign.done.return_value = False
        timers = {("game", "a"): a, ("game", "b"): b, ("other", "c"): foreign}
        with patch.object(grace, "disconnect_timers", timers):
            grace.cancel_room_graces("game", except_task=a)
            b.cancel.assert_called_once()
            a.cancel.assert_not_called()
            foreign.cancel.assert_not_called()
            self.assertEqual(set(timers), {("game", "a"), ("other", "c")})
