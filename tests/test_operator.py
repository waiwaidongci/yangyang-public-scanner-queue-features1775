import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import policy, workflow
from service.scenario import load_steps, play

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'


def sample(name):
    return json.loads((FIXTURES / f'{name}.json').read_text())


class Setup:
    def start(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'runtime.sqlite3'
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        self.config = sample('release-plan')
        self.inputs = sample('live-observations')
        self.request = sample('operator-request')
        self.baseline, self.treatment = (row['key'] for row in self.config['options'])

    def call(self, action, data):
        return self.app.dispatch(policy.ACTIONS.get(action, action), data)[0]

    def activate(self):
        self.call('prepare', self.config)
        return self.call('activate', {'version': 1, 'expected_epoch': 0})

    def populate(self):
        self.activate()
        for row in self.inputs:
            self.call('register', {field: row[field] for field in ('scope', 'key', 'generation')})
            self.call('observe', row)


class OperatorTests(Setup, unittest.TestCase):
    def setUp(self):
        self.start()

    def test_documented_cycle(self):
        steps = load_steps(FIXTURES / 'demo.json')
        result = play(self.app, steps)
        self.assertEqual(result['passed'], len(steps))
        self.assertGreater(len(steps), 10)

    def test_fresh_runtime_can_reopen_full_workflow(self):
        self.populate()
        decision = self.call('decide', self.request)
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        review = self.call('review-decision', {'decision': decision['decision']})
        self.assertEqual(review['historical']['signals'], decision['signals'])
        self.assertEqual(review['active_epoch'], decision['epoch'])

    def test_preview_has_no_exposure_sample(self):
        self.populate()
        fixtures = [dict(option, observation=signals) for option, signals in
                    zip(self.config['options'], self.inputs, strict=True)]
        preview = self.call('preview-policy', {'context': self.request, 'candidates': fixtures, 'weight': 100})
        self.assertEqual(preview['ranked'][0]['key'], self.treatment)
        data = self.call('export-samples', {'scope': self.request['scope'], 'at': self.request['at']})
        self.assertEqual(data['samples'], [])
