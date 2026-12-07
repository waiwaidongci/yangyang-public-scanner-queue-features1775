"""Normalize versioned online observations and resolve scoped, fresh inputs."""
import json
from ..codec import encode, payload_hash
from ..errors import ServiceError
from .releases import code, whole

MAX_TIME = 4_102_444_800


def timestamp(value, field='at'):
    return whole(value, field, 0, MAX_TIME)


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS signal_cursor (
        scope TEXT NOT NULL,
        candidate TEXT NOT NULL,
        generation INTEGER NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        PRIMARY KEY(scope, candidate)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS observation (
        scope TEXT NOT NULL,
        candidate TEXT NOT NULL,
        generation INTEGER NOT NULL,
        sequence INTEGER NOT NULL,
        seen INTEGER NOT NULL,
        protocol INTEGER NOT NULL,
        value TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY(scope, candidate, generation, sequence),
        FOREIGN KEY(scope, candidate) REFERENCES signal_cursor(scope, candidate)
    )''')


def register(db, data):
    scope = code(data['scope'], 'scope')
    candidate = code(data['key'], 'key')
    generation = whole(data['generation'], 'generation', 1, 2**31 - 1)
    enabled = data.get('enabled', True)
    if type(enabled) is not bool:
        raise ValueError('enabled must be boolean')
    previous = db.execute('SELECT * FROM signal_cursor WHERE scope=? AND candidate=?', (scope, candidate)).fetchone()
    if previous is not None:
        if generation < previous['generation']:
            raise ServiceError(409, 'stale_generation', 'A newer generation is already registered')
        if generation == previous['generation']:
            if bool(previous['enabled']) != enabled:
                raise ServiceError(409, 'generation_required', 'State changes need a new generation')
            return {'generation': generation, 'enabled': enabled, 'changed': False}
    db.execute('''INSERT INTO signal_cursor VALUES(?, ?, ?, ?)
        ON CONFLICT(scope,candidate) DO UPDATE SET generation=excluded.generation, enabled=excluded.enabled''',
               (scope, candidate, generation, int(enabled)))
    return {'generation': generation, 'enabled': enabled, 'changed': True}


def observe(db, data, normalize):
    scope = code(data['scope'], 'scope')
    candidate = code(data['key'], 'key')
    generation = whole(data['generation'], 'generation', 1, 2**31 - 1)
    sequence = whole(data['sequence'], 'sequence', 1, 2**31 - 1)
    seen = timestamp(data['seen'], 'seen')
    protocol = whole(data['schema'], 'schema', 1, 2)
    cursor = db.execute('SELECT * FROM signal_cursor WHERE scope=? AND candidate=?', (scope, candidate)).fetchone()
    if not cursor or cursor['generation'] != generation or not cursor['enabled']:
        raise ServiceError(409, 'inactive_source', 'Observation does not belong to the active source')
    value = normalize(protocol, data)
    digest = payload_hash({'value': value, 'seen': seen, 'protocol': protocol})
    previous = db.execute('''SELECT * FROM observation WHERE scope=? AND candidate=? AND generation=?
        ORDER BY sequence DESC LIMIT 1''', (scope, candidate, generation)).fetchone()
    if previous and sequence <= previous['sequence']:
        existing = db.execute('''SELECT digest FROM observation WHERE scope=? AND candidate=?
            AND generation=? AND sequence=?''', (scope, candidate, generation, sequence)).fetchone()
        if existing and existing['digest'] == digest:
            return {'generation': generation, 'sequence': sequence, 'reused': True}
        raise ServiceError(409, 'observation_order', 'Sequence is old or reused with different contents')
    if previous and seen < previous['seen']:
        raise ServiceError(409, 'observation_time', 'Source time went backwards')
    db.execute('INSERT INTO observation VALUES(?,?,?,?,?,?,?,?)',
               (scope, candidate, generation, sequence, seen, protocol, encode(value), digest))
    return {'generation': generation, 'sequence': sequence, 'reused': False}


def resolve(db, scope, key, at, ttl):
    row = db.execute('SELECT generation, enabled FROM signal_cursor WHERE scope=? AND candidate=?', (scope, key)).fetchone()
    if row is None:
        return {'generation': None, 'state': 'missing', 'value': {}}
    generation = row['generation']
    if not row['enabled']:
        return {'generation': generation, 'state': 'disabled', 'value': {}}
    usable = db.execute('''SELECT * FROM observation WHERE scope=? AND candidate=? AND generation=?
        AND seen<=? ORDER BY sequence DESC LIMIT 1''', (scope, key, generation, at)).fetchone()
    if usable is None:
        return {'generation': generation, 'state': 'missing', 'value': {}}
    state = 'fresh' if at - usable['seen'] <= ttl else 'stale'
    return {'generation': generation, 'state': state, 'seen': usable['seen'], 'sequence': usable['sequence'],
            'schema': usable['protocol'], 'value': json.loads(usable['value']) if state == 'fresh' else {}}


def fetch(db, data, ttl):
    scope = code(data['scope'], 'scope')
    at = timestamp(data['at'])
    keys = data['keys']
    if not isinstance(keys, list) or not 1 <= len(keys) <= 30:
        raise ValueError('keys must contain 1–30 candidates')
    keys = [code(key, 'key') for key in keys]
    if len(set(keys)) != len(keys):
        raise ValueError('keys must be unique')
    return {'scope': scope, 'at': at, 'signals': {key: resolve(db, scope, key, at, ttl) for key in keys}}


def source_history(db, data):
    scope = code(data['scope'], 'scope')
    key = code(data['key'], 'key')
    limit = whole(data.get('limit', 20), 'limit', 1, 100)
    entries = db.execute('''SELECT generation, sequence, seen, protocol FROM observation
        WHERE scope=? AND candidate=? ORDER BY generation DESC, sequence DESC LIMIT ?''', (scope, key, limit))
    return {'sources': [dict(row) for row in entries]}


def coverage(db, data, cfg):
    at = timestamp(data['at'])
    scope = code(data['scope'], 'scope')
    options = {option['key'] for option in cfg['options']}
    records = {row['candidate']: row for row in db.execute('''SELECT c.*,
        (SELECT count(*) FROM observation o WHERE o.scope=c.scope AND o.candidate=c.candidate
         AND o.generation=c.generation AND o.seen>?) AS future_count
        FROM signal_cursor c WHERE c.scope=?''', (at, scope))}
    totals = dict(fresh=0, stale=0, disabled=0, missing=0)
    rows = []
    for key in sorted(options):
        current = resolve(db, scope, key, at, cfg['ttl'])
        totals[current['state']] += 1
        record = records.get(key)
        rows.append({'key': key, 'generation': current['generation'], 'state': current['state'],
                     'age_seconds': at - current['seen'] if 'seen' in current else None,
                     'future_count': record['future_count'] if record else 0,
                     'protocol': current.get('schema')})
    return {'version': cfg['version'], 'epoch': cfg['epoch'], 'scope': scope, 'totals': totals,
            'candidates': rows, 'unconfigured': sorted(records.keys() - options)}
