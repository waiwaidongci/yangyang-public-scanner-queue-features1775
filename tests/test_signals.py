import unittest

from service.domain import signals
from service.errors import ServiceError
from tests.test_operator import Setup


class SignalTests(Setup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.populate()
        self.origin = self.inputs[0]
        self.scope = self.origin['scope']
        self.key = self.origin['key']

    def status(self, at):
        with self.app.storage.connection() as db:
            return signals.resolve(db, self.scope, self.key, at, 60)

    def test_before_observation_never_reads_future_data(self):
        self.assertEqual(self.status(89)['state'], 'missing')

    def test_ttl_includes_boundary_and_clears_stale_values(self):
        self.assertEqual(self.status(150)['state'], 'fresh')
        self.assertEqual(self.status(151)['state'], 'stale')
        self.assertEqual(self.status(151)['value'], {})

    def test_rebind_discards_old_machine_values(self):
        self.call('register', {'scope': self.scope, 'key': self.key, 'generation': 2})
        self.assertEqual(self.status(92)['generation'], 2)
        self.assertEqual(self.status(92)['state'], 'missing')
        with self.assertRaises(ServiceError) as raised:
            self.call('observe', self.origin)
        self.assertEqual(raised.exception.code, 'inactive_source')

    def test_old_sequence_must_match_original_payload(self):
        self.assertTrue(self.call('observe', self.origin)['reused'])
        with self.assertRaises(ServiceError) as raised:
            self.call('observe', {**self.origin, 'seen': 93})
        self.assertEqual(raised.exception.code, 'observation_order')

    def test_advancing_sequence_cannot_rewind_time(self):
        with self.assertRaises(ServiceError) as raised:
            self.call('observe', {**self.origin, 'sequence': 2, 'seen': 89})
        self.assertEqual(raised.exception.code, 'observation_time')
        self.assertEqual(self.status(100)['sequence'], 1)

    def test_coverage_counts_future_observations_separately(self):
        check = self.call('source-coverage', {'scope': self.scope, 'at': 80})
        self.assertEqual(check['totals']['missing'], 2)
        self.assertEqual([row['future_count'] for row in check['candidates']], [1, 1])
