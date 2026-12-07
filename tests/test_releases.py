import unittest

from service.domain import releases
from service.errors import ServiceError
from tests.test_operator import Setup


class ReleaseTests(Setup, unittest.TestCase):
    def setUp(self):
        self.start()

    def test_validation_disallows_boolean_window(self):
        with self.assertRaises(ValueError):
            releases.whole(True, 'ttl', 1, 90)
        with self.assertRaises(ServiceError):
            self.call('prepare', {**self.config, 'ttl': True})

    def test_release_hash_ignores_input_order(self):
        first = self.call('prepare', self.config)
        other = self.call('prepare', {**self.config, 'options': self.config['options'][::-1]})
        self.assertEqual(first['digest'], other['digest'])
        self.assertEqual(first['version'], other['version'])
        self.assertTrue(other['reused'])

    def test_compare_and_swap_rejects_stale_epoch(self):
        first = self.activate()
        other = self.call('prepare', {**self.config, 'weight': 25})
        with self.assertRaises(ServiceError) as raised:
            self.call('activate', {'version': other['version'], 'expected_epoch': 0})
        self.assertEqual(raised.exception.code, 'stale_epoch')
        with self.app.storage.connection() as db:
            self.assertEqual(releases.current(db)['version'], first['version'])

    def test_never_active_release_cannot_be_restored(self):
        self.activate()
        other = self.call('prepare', {**self.config, 'weight': 20})
        with self.assertRaises(ServiceError) as raised:
            self.call('restore-release', {'version': other['version'], 'expected_epoch': 1})
        self.assertEqual(raised.exception.code, 'never_active')

    def test_diff_notes_baseline_switch_and_parameter_change(self):
        first = self.call('prepare', self.config)
        other = self.call('prepare', {**self.config, 'baseline': self.treatment, 'ttl': 40})
        diff = self.call('release-diff', {'from': first['version'], 'to': other['version']})
        self.assertTrue(diff['baseline_changed'])
        self.assertEqual(diff['settings']['ttl'], [60, 40])
        self.assertEqual(diff['updated'], [])

    def test_duplicate_candidate_rejected(self):
        repeats = [self.config['options'][0]] * 2
        with self.assertRaises(ServiceError):
            self.call('prepare', {**self.config, 'options': repeats})
