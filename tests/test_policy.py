import unittest

from service.domain import policy
from tests.test_operator import Setup


class PolicyTests(Setup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.candidates = [dict(config, observation=observation) for config, observation in
                           zip(self.config['options'], self.inputs, strict=True)]

    def preview(self, candidates=None, context=None, **settings):
        return policy.inspect_plan({'context': self.request if context is None else context,
                                    'candidates': self.candidates if candidates is None else candidates,
                                    'bucket': 0, 'weight': 100, **settings})

    def test_current_observations_rank_documented_candidate_first(self):
        result = self.preview()
        self.assertEqual(result['ranked'][0]['key'], self.treatment)
        self.assertEqual(result['sources'][self.baseline], 'fresh')

    def test_duplicate_preview_candidate_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'unique'):
            self.preview(candidates=[self.candidates[0]] * 2)

    def test_invalid_schema_is_not_guessed(self):
        broken = {**self.candidates[0], 'observation': {'schema': 3}}
        with self.assertRaisesRegex(ValueError, 'schema'):
            self.preview(candidates=[broken, self.candidates[1]])

    def test_invalid_bucket_is_out_of_range(self):
        with self.assertRaisesRegex(ValueError, 'bucket'):
            self.preview(bucket=100)

    def test_candidate_keys_are_bound_to_validated_inputs(self):
        with self.assertRaises(ValueError):
            self.preview(candidates=[{**self.candidates[0], 'key': 'bad key'}])

    def test_project_specific_conditions(self):
        self.assertEqual(self.preview(context={**self.request, 'budget': 1})['ranked'], [])
