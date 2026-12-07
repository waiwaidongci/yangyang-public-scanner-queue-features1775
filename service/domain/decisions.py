"""Commit a versioned online decision and explain the inputs used to make it."""
import hashlib
import json
from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import feedback, releases, signals


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS decision (
        identifier TEXT PRIMARY KEY,
        scope TEXT NOT NULL,
        epoch INTEGER NOT NULL REFERENCES revision_history(epoch),
        version INTEGER NOT NULL REFERENCES rule_revision(version),
        at INTEGER NOT NULL,
        chosen TEXT,
        fingerprint TEXT NOT NULL,
        result TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS shadow_query (
        identifier TEXT PRIMARY KEY,
        version INTEGER NOT NULL REFERENCES rule_revision(version),
        compared_epoch INTEGER NOT NULL REFERENCES revision_history(epoch),
        scope TEXT NOT NULL,
        rank_delta INTEGER NOT NULL,
        missing INTEGER NOT NULL,
        evidence TEXT NOT NULL
    )''')

    db.execute('''CREATE TABLE IF NOT EXISTS traffic_claim (
        traffic_group TEXT NOT NULL,
        subject TEXT NOT NULL,
        slot INTEGER NOT NULL,
        scope TEXT NOT NULL,
        PRIMARY KEY(traffic_group, subject, slot)
    )''')


def request(data, normalize):
    return {'identifier': releases.code(data['request'], 'request'),
            'scope': releases.code(data['scope'], 'scope'),
            'at': signals.timestamp(data['at']),
            'input': normalize(data)}


def live_candidates(db, cfg, args):
    options = []
    for option in cfg['options']:
        state = signals.resolve(db, args['scope'], option['key'], args['at'], cfg['ttl'])
        options.append({'key': option['key'], 'option': option, 'signal': state})
    return options


def evaluate(db, cfg, args, policy):
    candidates = live_candidates(db, cfg, args)
    counts = feedback.observation_counts(db, args['scope'], cfg['epoch'], args['at'],
                                         policy.POSITIVE, policy.NEGATIVE)
    baseline = candidates[0]['key']
    blocked = feedback.circuit(counts, cfg, baseline) if policy.GUARD else set()
    seed = f"{cfg['version']}:{args['scope']}:{policy.cohort(args)}".encode()
    bucket = int.from_bytes(hashlib.blake2s(seed, digest_size=4).digest(), 'big') % 100
    choices = policy.rank(candidates, args['input'], counts, blocked, bucket, cfg['weight'])
    return {'decision': args['identifier'], 'scope': args['scope'], 'version': cfg['version'],
            'epoch': cfg['epoch'], 'bucket': bucket, 'chosen': choices[0]['key'] if choices else None,
            'ranked': choices, 'blocked': sorted(blocked),
            'signals': {row['key']: {k: v for k, v in row['signal'].items() if k != 'value'}
                        for row in candidates}}


def decide(db, data, policy):
    args = request(data, policy.context)
    fingerprint = payload_hash(args)
    old = db.execute('SELECT * FROM decision WHERE identifier=?', (args['identifier'],)).fetchone()
    cfg = releases.current(db)
    if old is not None:
        if old['fingerprint'] != fingerprint:
            raise ServiceError(409, 'decision_reused', 'Decision identifier has already been used')
        original = json.loads(old['result'])
        now = evaluate(db, cfg, args, policy)
        fields = ('epoch', 'chosen', 'ranked', 'signals', 'blocked')
        changed = [key for key in fields if now[key] != original[key]]
        if changed:
            raise ServiceError(409, 'decision_expired', 'Decision inputs changed: ' + ', '.join(changed))
        return {**original, 'reused': True}
    result = evaluate(db, cfg, args, policy)
    claim = policy.traffic_claim(args)
    assigned_treatment = result['chosen'] and result['chosen'] != cfg['options'][0]['key']
    if claim and assigned_treatment:
        existing = db.execute('SELECT scope FROM traffic_claim WHERE traffic_group=? AND subject=? AND slot=?', claim).fetchone()
        if existing and existing['scope'] != args['scope']:
            raise ServiceError(409, 'traffic_excluded', 'Another experiment already occupies this traffic group')
        db.execute('INSERT OR IGNORE INTO traffic_claim VALUES(?,?,?,?)', (*claim, args['scope']))
    db.execute('INSERT INTO decision VALUES(?,?,?,?,?,?,?,?)',
               (args['identifier'], args['scope'], cfg['epoch'], cfg['version'], args['at'],
                result['chosen'], fingerprint, encode(result)))
    return {**result, 'reused': False}


def retrieve(db, data):
    identifier = releases.code(data['decision'], 'decision')
    row = db.execute('SELECT * FROM decision WHERE identifier=?', (identifier,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_decision', 'The decision was not found')
    active = releases.current(db)
    return {'historical': json.loads(row['result']), 'active_epoch': active['epoch'],
            'superseded': active['epoch'] != row['epoch']}


def scope_head(db, scope):
    rows = db.execute('''SELECT c.candidate, c.generation, c.enabled, MAX(o.sequence) AS sequence
        FROM signal_cursor c LEFT JOIN observation o ON c.scope=o.scope
        AND c.candidate=o.candidate AND c.generation=o.generation
        WHERE c.scope=? GROUP BY c.candidate, c.generation, c.enabled ORDER BY c.candidate''', (scope,))
    return payload_hash([dict(row) for row in rows])


def shadow(db, data, policy):
    args = request(data, policy.context)
    version = releases.whole(data['version'], 'version', 1, 2**31 - 1)
    active = releases.current(db)
    if version <= active['version']:
        raise ServiceError(409, 'shadow_version', 'Use a new prepared version for shadow reads')
    candidate = releases.rules(db, version)
    old = evaluate(db, active, args, policy)
    trial = evaluate(db, {**candidate, 'epoch': active['epoch']}, args, policy)
    if not old['ranked']:
        raise ServiceError(422, 'no_reference', 'Active ranking did not find a reference record')
    position = next((index for index, item in enumerate(trial['ranked']) if item['key'] == old['chosen']), -1)
    missed = position < 0
    old_shadow = db.execute('SELECT evidence FROM shadow_query WHERE identifier=?', (args['identifier'],)).fetchone()
    receipt = {'request': args['identifier'], 'version': version, 'compared_epoch': active['epoch'],
               'reference': old['chosen'], 'candidate': trial['chosen'], 'rank_delta': position,
               'missing': missed, 'input_hash': payload_hash(args), 'scope_head': scope_head(db, args['scope'])}
    if old_shadow is not None:
        if json.loads(old_shadow['evidence']) != receipt:
            raise ServiceError(409, 'shadow_reused', 'Shadow receipt cannot be overwritten')
    else:
        db.execute('INSERT INTO shadow_query VALUES(?,?,?,?,?,?,?)', (args['identifier'], version, active['epoch'],
                   args['scope'], position, int(missed), encode(receipt)))
    return receipt


def shadow_summary(db, version, active):
    observations = db.execute('''SELECT scope, rank_delta, missing, evidence
        FROM shadow_query WHERE version=? AND compared_epoch=?''', (version, active['epoch']))
    heads, current = {}, []
    obsolete = 0
    for row in observations:
        if row['scope'] not in heads:
            heads[row['scope']] = scope_head(db, row['scope'])
        if json.loads(row['evidence'])['scope_head'] == heads[row['scope']]:
            current.append(row)
        else:
            obsolete += 1
    return {'version': version, 'epoch': active['epoch'], 'queries': len(current), 'obsolete': obsolete,
            'scopes': len({row['scope'] for row in current}), 'missing': sum(row['missing'] for row in current),
            'max_delta': max((row['rank_delta'] for row in current), default=0)}


def shadow_gate(db, version, active):
    summary = shadow_summary(db, version, active)
    if summary['queries'] < active['minimum'] or summary['scopes'] < min(active['minimum'], 2):
        raise ServiceError(409, 'shadow_coverage', 'Shadow queries do not cover enough distinct scopes')
    if summary['missing'] or summary['max_delta'] > 2:
        raise ServiceError(409, 'shadow_regression', 'Shadow index missed or buried an existing top result')
    return summary
