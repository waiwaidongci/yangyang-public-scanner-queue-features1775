import unittest

from service.domain import feedback, policy
from service.errors import ServiceError
from tests.test_operator import Setup


class FeedbackTests(Setup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.populate()
        self.response = self.call('decide', self.request)
        self.at = self.request['at']
        self.sample = {'decision': self.response['decision'], 'event': 'event-1', 'outcome': policy.POSITIVE,
                       'occurred': self.at + 8, 'at': self.at + 15}

    def test_model_prior_ignores_pending_exposures(self):
        self.assertEqual(feedback.estimate({'pending': 50}), 0.5)
        self.assertGreater(feedback.estimate({'positive': 8, 'negative': 1}), 0.5)

    def test_duplicate_feedback_reuses_exact_first_attribution(self):
        first = self.call('feedback', self.sample)
        second = self.call('feedback', self.sample)
        self.assertFalse(first['reused'])
        self.assertTrue(second['reused'])
        self.assertEqual(second['version'], self.response['version'])
        with self.assertRaises(ServiceError):
            self.call('feedback', {**self.sample, 'outcome': policy.NEGATIVE})

    def test_late_feedback_does_not_mutate_training_rows(self):
        with self.assertRaises(ServiceError) as raised:
            self.call('feedback', {**self.sample, 'at': self.at + 2 * policy.WINDOW})
        self.assertEqual(raised.exception.code, 'feedback_delayed')
        review = self.call('review-attribution', {'decision': self.response['decision']})
        self.assertIsNone(review['attribution']['event'])

    def test_sample_visible_only_at_ingestion_time(self):
        self.call('feedback', self.sample)
        snapshot = {'scope': self.request['scope'], 'at': self.sample['at'] - 1}
        self.assertEqual(self.call('export-samples', snapshot)['samples'][0]['state'], 'pending')
        seen = self.call('export-samples', {**snapshot, 'at': self.sample['at']})
        self.assertEqual(seen['samples'][0]['outcome'], policy.POSITIVE)

    def test_unlabeled_after_window_preserves_version(self):
        view = self.call('export-samples', {'scope': self.request['scope'], 'at': self.at + policy.WINDOW})
        row, = view['samples']
        self.assertEqual((row['state'], row['epoch']), ('unlabeled', 1))

    def test_circuit_treats_exact_boundary_as_failure(self):
        counts = {'regular': {'positive': 0, 'negative': 10}, 'exposure': {'positive': 3, 'negative': 2}}
        self.assertEqual(feedback.circuit(counts, self.config | {'minimum': 5}, 'regular'), {'exposure'})
        self.assertEqual(feedback.circuit(counts, self.config | {'minimum': 6}, 'regular'), set())
