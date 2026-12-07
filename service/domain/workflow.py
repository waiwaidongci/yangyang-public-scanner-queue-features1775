"""Connect configuration, live signals, decisions, and attributed feedback."""
from . import decisions, feedback, policy, releases, signals


def configure(db):
    releases.configure(db)
    signals.configure(db)
    decisions.configure(db)
    feedback.configure(db)


def report(db, data):
    return feedback.dashboard(db, data, releases.current(db), policy.POSITIVE, policy.NEGATIVE)


def change(db, data):
    return releases.change(db, data, gate=decisions.shadow_gate if policy.SHADOW else None)


def shadow_report(db, data):
    version = releases.whole(data['version'], 'version', 1, 2**31 - 1)
    releases.rules(db, version)
    return decisions.shadow_summary(db, version, releases.current(db))


ACTIONS = {
    policy.ACTIONS['prepare']: lambda db, data: releases.prepare(db, data, policy.option),
    policy.ACTIONS['activate']: change,
    policy.ACTIONS['register']: signals.register,
    policy.ACTIONS['observe']: lambda db, data: signals.observe(db, data, policy.observation),
    policy.ACTIONS['decide']: lambda db, data: decisions.decide(db, data, policy),
    policy.ACTIONS['feedback']: lambda db, data: feedback.apply(db, data, policy.POSITIVE, policy.NEGATIVE, policy.WINDOW),
    'restore-release': lambda db, data: releases.change(db, data, restore=True),
    'release-history': releases.history,
    'release-diff': releases.diff,
    'source-history': signals.source_history,
    'source-coverage': lambda db, data: signals.coverage(db, data, releases.current(db)),
    'preview-policy': lambda db, data: policy.inspect_plan(data),
    'signal-snapshot': lambda db, data: signals.fetch(db, data, releases.current(db)['ttl']),
    'review-decision': decisions.retrieve,
    'review-attribution': feedback.timeline,
    'review-feedback': report,
    'review-cohorts': lambda db, data: feedback.revision_cohorts(db, data, policy.WINDOW),
    'export-samples': lambda db, data: feedback.sample_export(db, data, policy.WINDOW),
}
if policy.SHADOW:
    ACTIONS['compare-shadow-query'] = lambda db, data: decisions.shadow(db, data, policy)
    ACTIONS['review-shadow-gate'] = shadow_report

REPLAY_ACTIONS = {policy.ACTIONS[key] for key in ('prepare', 'activate', 'register', 'observe', 'feedback')}
