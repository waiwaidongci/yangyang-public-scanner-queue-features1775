"""Store candidate sets and atomically select an active rule revision."""
import json
import re
from ..codec import encode, payload_hash
from ..errors import ServiceError

IDENTIFIER = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}\Z')


def code(value, field):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f'{field} must have 1–64 lowercase identifier characters')
    return value


def whole(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{field} must be an integer between {low} and {high}')
    return value


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS rule_revision (
        version INTEGER PRIMARY KEY,
        digest TEXT NOT NULL UNIQUE,
        options TEXT NOT NULL,
        ttl INTEGER NOT NULL,
        weight INTEGER NOT NULL,
        minimum INTEGER NOT NULL,
        ceiling INTEGER NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS rollout (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        version INTEGER NOT NULL REFERENCES rule_revision(version),
        epoch INTEGER NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS revision_history (
        epoch INTEGER PRIMARY KEY,
        version INTEGER NOT NULL REFERENCES rule_revision(version),
        previous INTEGER REFERENCES rule_revision(version),
        action TEXT NOT NULL
    )''')


def rules(db, version):
    row = db.execute('SELECT * FROM rule_revision WHERE version=?', (version,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_release', 'Policy revision was not prepared')
    result = dict(row)
    result['options'] = json.loads(result['options'])
    return result


def prepare(db, data, normalize):
    supplied = data['options']
    if not isinstance(supplied, list) or not 2 <= len(supplied) <= 30:
        raise ValueError('options must contain 2–30 candidates')
    options = []
    known = set()
    for item in supplied:
        if not isinstance(item, dict):
            raise ValueError('Options must be objects')
        identifier = code(item['key'], 'key')
        if identifier in known:
            raise ValueError('Candidate keys must be unique')
        known.add(identifier)
        options.append({'key': identifier, **normalize(item)})
    baseline = code(data['baseline'], 'baseline')
    if baseline not in known:
        raise ValueError('baseline must name a candidate')
    options.sort(key=lambda item: (item['key'] != baseline, item['key']))
    settings = {
        'options': options,
        'ttl': whole(data.get('ttl', 90), 'ttl', 1, 86400),
        'weight': whole(data.get('weight', 15), 'weight', 0, 100),
        'minimum': whole(data.get('minimum', 5), 'minimum', 1, 500),
        'ceiling': whole(data.get('ceiling', 40), 'ceiling', 1, 100),
    }
    fingerprint = payload_hash(settings)
    row = db.execute('SELECT version FROM rule_revision WHERE digest=?', (fingerprint,)).fetchone()
    if row is not None:
        return {'version': row['version'], 'digest': fingerprint, 'reused': True}
    cursor = db.execute('''INSERT INTO rule_revision(digest, options, ttl, weight, minimum, ceiling)
        VALUES (?, ?, ?, ?, ?, ?)''', (fingerprint, encode(options), settings['ttl'], settings['weight'],
                                     settings['minimum'], settings['ceiling']))
    return {'version': cursor.lastrowid, 'digest': fingerprint, 'reused': False}


def current(db, *, required=True):
    row = db.execute('SELECT version, epoch FROM rollout WHERE singleton=1').fetchone()
    if row is None:
        if required:
            raise ServiceError(409, 'no_active_release', 'Activate a prepared revision first')
        return {'version': None, 'epoch': 0}
    return {**rules(db, row['version']), 'epoch': row['epoch']}


def change(db, data, *, restore=False, gate=None):
    target = whole(data['version'], 'version', 1, 2**31 - 1)
    expected = whole(data['expected_epoch'], 'expected_epoch', 0, 2**31 - 1)
    active = current(db, required=False)
    rules(db, target)
    if expected != active['epoch']:
        raise ServiceError(409, 'stale_epoch', 'The active release changed during review')
    old = active['version']
    if target == old:
        return {'version': target, 'epoch': expected, 'changed': False}
    if restore:
        observed = db.execute('SELECT 1 FROM revision_history WHERE version=?', (target,)).fetchone()
        if observed is None:
            raise ServiceError(409, 'never_active', 'Cannot restore a release that was never active')
    elif old is not None and target < old:
        raise ServiceError(409, 'release_order', 'Use restore to revisit a prior revision')
    elif old is not None and gate is not None:
        gate(db, target, active)
    epoch = expected + 1
    db.execute('''INSERT INTO rollout VALUES(1, ?, ?)
        ON CONFLICT(singleton) DO UPDATE SET version=excluded.version, epoch=excluded.epoch''', (target, epoch))
    db.execute('INSERT INTO revision_history VALUES(?, ?, ?, ?)',
               (epoch, target, old, 'restore' if restore else 'activate'))
    return {'version': target, 'epoch': epoch, 'changed': True}


def history(db, data):
    day = whole(data.get('limit', 30), 'limit', 1, 100)
    return {'events': [dict(row) for row in db.execute('''SELECT * FROM revision_history
        ORDER BY epoch DESC LIMIT ?''', (day,))]}


def diff(db, data):
    before = rules(db, whole(data['from'], 'from', 1, 2**31 - 1))
    after = rules(db, whole(data['to'], 'to', 1, 2**31 - 1))
    left = {option['key']: option for option in before['options']}
    right = {option['key']: option for option in after['options']}
    return {
        'added': sorted(right.keys() - left.keys()),
        'removed': sorted(left.keys() - right.keys()),
        'updated': sorted(key for key in left.keys() & right.keys() if left[key] != right[key]),
        'baseline_changed': before['options'][0]['key'] != after['options'][0]['key'],
        'settings': {key: [before[key], after[key]] for key in ('ttl', 'weight', 'minimum', 'ceiling')
                     if before[key] != after[key]},
    }
