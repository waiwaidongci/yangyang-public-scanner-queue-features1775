"""Attribute delayed outcomes to the decisions and rule epochs that produced them."""
from ..errors import ServiceError
from .releases import code, whole
from .signals import timestamp


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS feedback (
        event TEXT PRIMARY KEY,
        decision TEXT NOT NULL UNIQUE REFERENCES decision(identifier),
        outcome TEXT NOT NULL,
        occurred INTEGER NOT NULL,
        ingested INTEGER NOT NULL
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS decision_scope_epoch ON decision(scope,epoch,chosen,at)')


def apply(db, data, positive, negative, window):
    event = code(data['event'], 'event')
    identifier = code(data['decision'], 'decision')
    occurred = timestamp(data['occurred'], 'occurred')
    ingested = timestamp(data['at'])
    outcome = data['outcome']
    if outcome not in (positive, negative):
        raise ValueError(f'outcome must be {positive} or {negative}')
    if occurred > ingested:
        raise ValueError('Feedback cannot precede the event it reports')
    decision = db.execute('SELECT * FROM decision WHERE identifier=?', (identifier,)).fetchone()
    if decision is None:
        raise ServiceError(404, 'unknown_decision', 'The decision to attribute was not found')
    if decision['chosen'] is None:
        raise ServiceError(409, 'empty_decision', 'No candidate was exposed by this decision')
    stored = db.execute('SELECT * FROM feedback WHERE event=? OR decision=?', (event, identifier)).fetchone()
    if stored is not None:
        if (stored['event'], stored['decision'], stored['outcome'], stored['occurred']) != (
            event, identifier, outcome, occurred
        ):
            raise ServiceError(409, 'feedback_collision', 'This event or decision has different feedback')
        reused = True
    else:
        if not (decision['at'] <= occurred < decision['at'] + window):
            raise ServiceError(409, 'attribution_window', 'Outcome is outside the exposure window')
        if ingested >= decision['at'] + 2 * window:
            raise ServiceError(409, 'feedback_delayed', 'The sample ingest window has closed')
        db.execute('INSERT INTO feedback VALUES(?,?,?,?,?)', (event, identifier, outcome, occurred, ingested))
        reused = False
    return {'decision': identifier, 'event': event, 'outcome': outcome, 'reused': reused,
            'version': decision['version'], 'epoch': decision['epoch'], 'key': decision['chosen']}


def observation_counts(db, scope, epoch, at, positive, negative):
    data = {}
    rows = db.execute('''SELECT d.chosen, f.outcome, count(*) AS count
        FROM decision d LEFT JOIN feedback f ON d.identifier=f.decision AND f.ingested<=?
        WHERE d.scope=? AND d.epoch=? AND d.at<=? AND d.chosen IS NOT NULL
        GROUP BY d.chosen, f.outcome''', (at, scope, epoch, at))
    for row in rows:
        summary = data.setdefault(row['chosen'], {'positive': 0, 'negative': 0, 'pending': 0})
        kind = {positive: 'positive', negative: 'negative', None: 'pending'}[row['outcome']]
        summary[kind] += row['count']
    return data


def circuit(counts, cfg, baseline):
    failed = set()
    for key, group in counts.items():
        if key == baseline:
            continue
        mature = group['positive'] + group['negative']
        if mature >= cfg['minimum'] and 100 * group['negative'] >= cfg['ceiling'] * mature:
            failed.add(key)
    return failed


def sample_export(db, data, window):
    scope = code(data['scope'], 'scope')
    at = timestamp(data['at'])
    cursor = code(data.get('after', '0'), 'after')
    limit = whole(data.get('limit', 25), 'limit', 1, 100)
    rows = db.execute('''SELECT d.identifier, d.scope, d.version, d.epoch, d.chosen, d.at AS exposed,
        f.outcome, f.occurred, f.ingested
        FROM decision d LEFT JOIN feedback f ON d.identifier=f.decision AND f.ingested<=?
        WHERE d.scope=? AND d.identifier>? AND d.at<=? AND d.chosen IS NOT NULL
        ORDER BY d.identifier LIMIT ?''', (at, scope, '' if cursor == '0' else cursor, at, limit + 1)).fetchall()
    visible = []
    for row in rows[:limit]:
        item = dict(row)
        item['state'] = 'labeled' if item['outcome'] else 'unlabeled' if at >= item['exposed'] + window else 'pending'
        visible.append(item)
    return {'samples': visible, 'next': visible[-1]['identifier'] if len(rows) > limit else None}


def timeline(db, data):
    identifier = code(data['decision'], 'decision')
    row = db.execute('''SELECT d.identifier, d.scope, d.at, d.epoch, d.version, d.chosen,
        f.event, f.outcome, f.occurred, f.ingested
        FROM decision d LEFT JOIN feedback f ON f.decision=d.identifier WHERE d.identifier=?''', (identifier,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_decision', 'The decision was not found')
    return {'attribution': dict(row)}


def estimate(group, *, positive_prior=1, negative_prior=1):
    successes = group.get('positive', 0)
    failures = group.get('negative', 0)
    return (successes + positive_prior) / (successes + failures + positive_prior + negative_prior)


def interval(group):
    """Wilson 95% interval for mature exposures, ignoring pending feedback."""
    yes, no = group.get('positive', 0), group.get('negative', 0)
    size = yes + no
    if size == 0:
        return [0.0, 1.0]
    z = 1.95996398454
    rate = yes / size
    midpoint = (rate + z*z / (2 * size)) / (1 + z*z / size)
    span = z * (rate * (1 - rate) / size + z*z / (4 * size * size)) ** 0.5 / (1 + z*z / size)
    return [round(max(midpoint - span, 0), 6), round(min(midpoint + span, 1), 6)]


def dashboard(db, data, cfg, positive, negative):
    scope = code(data['scope'], 'scope')
    at = timestamp(data['at'])
    counts = observation_counts(db, scope, cfg['epoch'], at, positive, negative)
    failed = circuit(counts, cfg, cfg['options'][0]['key'])
    return {'epoch': cfg['epoch'], 'version': cfg['version'], 'circuit': sorted(failed),
            'groups': {key: {**item, 'interval': interval(item)} for key, item in counts.items()}}


def revision_cohorts(db, data, window):
    scope = code(data['scope'], 'scope')
    first = timestamp(data['from'], 'from')
    end = timestamp(data['at'])
    if end < first:
        raise ValueError('at must be on or after from')
    rows = db.execute('''SELECT d.version, d.epoch, d.chosen, count(*) AS exposures,
        sum(CASE WHEN f.event IS NOT NULL THEN 1 ELSE 0 END) AS labeled,
        sum(CASE WHEN f.event IS NULL AND d.at+?<=? THEN 1 ELSE 0 END) AS unlabeled
        FROM decision d LEFT JOIN feedback f ON f.decision=d.identifier AND f.ingested<=?
        WHERE d.scope=? AND d.chosen IS NOT NULL AND d.at BETWEEN ? AND ?
        GROUP BY d.version, d.epoch, d.chosen ORDER BY d.epoch DESC, d.chosen LIMIT 101''',
        (window, end, end, scope, first, end)).fetchall()
    cohorts = []
    for row in rows[:100]:
        item = dict(row)
        item['pending'] = item['exposures'] - item['labeled'] - item['unlabeled']
        item['label_rate'] = round(item['labeled'] / item['exposures'], 5)
        cohorts.append(item)
    return {'from': first, 'at': end, 'cohorts': cohorts, 'truncated': len(rows) > 100}
