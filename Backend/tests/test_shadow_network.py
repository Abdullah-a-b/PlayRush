import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.core.shadow_network import network_cases


def detect(results):
    rows = (SimpleNamespace(low_id=min(w, l), high_id=max(w, l), winner_id=w,
                            match_id=str(i), surrendered=s)
            for i, (w, l, s) in enumerate(results))
    return [reason for reason, _, _ in network_cases(rows)]


class NetworkReview(unittest.TestCase):
    def test_many_to_one(self):
        matches = [(1, r, True) for r in (2, 3, 4)] * 2
        self.assertIn("multiple_accounts_conceding_to_one", detect(matches))
        self.assertEqual(detect([(w, l, False) for w, l, _ in matches]), [])

    def test_cycle_without_surrenders(self):
        cycle = [(1, 2, False), (2, 3, False), (3, 1, False)] * 2
        self.assertEqual(detect(cycle), ["concentrated_circular_wins"])
        self.assertEqual(detect(cycle + [(2, 1, False)]), [])

    def test_selective_losses_require_outside_comparison(self):
        losses = [(1, 2, True)] * 2 + [(1, 2, False)] * 3
        self.assertEqual(detect(losses), [])
        self.assertIn("selective_losses_to_one_opponent", detect(losses + [(2, 3, False)] * 5))

class GeminiReviewContract(unittest.TestCase):
    def test_batch_labels_are_validated_before_use(self):
        from unittest.mock import Mock, patch
        from app.core.match_review import classify_batch
        model = Mock()
        with patch("app.infrastructure.gemini_model.load_gemini_model", return_value=model):
            for payload, expected in [('["review"]', ["review"]), ('["ban"]', None), ('[]', None)]:
                model.generate_content.return_value.text = payload
                self.assertEqual(classify_batch([{"game":"bank"}]), expected)


class MatchReviewRetryTests(unittest.TestCase):
    def test_transient_failure_retries_then_uses_classifier_result(self):
        from app.core import match_review

        features = [{"game": "bank"}]
        with patch.object(match_review, "classify_batch", side_effect=[TimeoutError, ["ordinary"]]) as classify, \
             patch.object(match_review.time, "sleep") as sleep:
            self.assertEqual(match_review._classify_with_retry(features), ["ordinary"])
        self.assertEqual(classify.call_count, 2)
        sleep.assert_called_once_with(0.5)

    def test_persistent_failure_falls_back_and_no_model_does_not_retry(self):
        from app.core import match_review

        for value, expected_calls in [(TimeoutError, 2), (None, 1)]:
            with self.subTest(value=value), \
                 patch.object(match_review, "classify_batch",
                              side_effect=value if value is not None else None,
                              return_value=None) as classify, \
                 patch.object(match_review.time, "sleep"):
                self.assertIsNone(match_review._classify_with_retry([{"game": "bank"}]))
            self.assertEqual(classify.call_count, expected_calls)
