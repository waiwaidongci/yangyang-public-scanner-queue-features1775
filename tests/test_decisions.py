import unittest

from service.domain import decisions, policy
from service.errors import ServiceError
from tests.test_operator import Setup


class DecisionTests(Setup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.populate()

    def test_output_carries_active_release_and_derived_source_versions(self):
        result = self.call('decide', self.request)
        self.assertEqual((result['version'], result['epoch']), (1, 1))
        self.assertEqual(result['signals'][self.treatment]['generation'], 1)
        self.assertEqual(result['signals'][self.treatment]['schema'], 2)
        self.assertNotIn('value', result['signals'][self.treatment])

    def test_duplicate_request_does_not_produce_second_exposure(self):
        self.assertFalse(self.call('decide', self.request)['reused'])
        self.assertTrue(self.call('decide', self.request)['reused'])
        snapshot = {key: self.request[key] for key in ('scope', 'at')}
        self.assertEqual(len(self.call('export-samples', snapshot)['samples']), 1)

    def test_request_identifier_cannot_switch_subject(self):
        self.call('decide', self.request)
        with self.assertRaises(ServiceError) as raised:
            self.call('decide', {**self.request, 'scope': 'another'})
        self.assertEqual(raised.exception.code, 'decision_reused')

    def test_replayed_decision_rechecks_generation(self):
        made = self.call('decide', self.request)
        binding = {'scope': self.request['scope'], 'key': self.treatment, 'generation': 2, 'enabled': False}
        self.call('register', binding)
        with self.assertRaises(ServiceError) as raised:
            self.call('decide', self.request)
        self.assertEqual(raised.exception.code, 'decision_expired')
        current = self.call('decide', {**self.request, 'request': 'new-result'})
        self.assertEqual(current['chosen'], self.baseline)
        audit = self.call('review-decision', {'decision': made['decision']})
        self.assertEqual(audit['historical']['chosen'], self.treatment)

    def test_bad_identifier_fails_before_candidate_selection(self):
        with self.assertRaises(ValueError):
            decisions.request({**self.request, 'request': '..spaces here'}, policy.context)

    def test_empty_result_writes_no_attributable_exposure(self):
        for key in (self.baseline, self.treatment):
            self.call('register', {'scope': self.request['scope'], 'key': key, 'generation': 2, 'enabled': False})
        result = self.call('decide', self.request)
        self.assertIsNone(result['chosen'])
        self.assertEqual(result['ranked'], [])
        rows = self.call('export-samples', {key: self.request[key] for key in ('scope', 'at')})
        self.assertEqual(rows['samples'], [])
