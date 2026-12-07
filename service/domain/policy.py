"""Normalize inputs and decide which online candidates are usable."""
import re
import unicodedata
from .releases import code, whole

TOKEN = re.compile(r'[^\W_]+', re.UNICODE)


def flag(value, name):
    if type(value) is not bool:
        raise ValueError(f'{name} must be boolean')
    return value


def labels(value, name, limit=12):
    if not isinstance(value, list) or not value or len(value) > limit:
        raise ValueError(f'{name} must have 1–{limit} entries')
    normalized = [code(item, name) for item in value]
    if len(set(normalized)) != len(normalized):
        raise ValueError(f'{name} cannot contain duplicate entries')
    return normalized


def text(value, name, maximum=150):
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a string')
    normalized = ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
    if not 1 <= len(normalized) <= maximum or not TOKEN.search(normalized):
        raise ValueError(f'{name} must contain 1–{maximum} meaningful characters')
    return normalized


def amount(data, name, maximum=1_000_000):
    return whole(data[name], name, 0, maximum)


def result(key, score, reason, **facts):
    return {'key': key, 'score': round(score, 5), 'reason': reason, **facts}


def ordered(options):
    return sorted(options, key=lambda row: (-row['score'], row['key']))


def cohort(args):
    return args['input'].get('cohort', args['identifier'])


def traffic_claim(args):
    return None


def inspect_plan(data):
    """Validate a partner payload and explain the decision without exposing traffic."""
    supplied = data['candidates']
    if not isinstance(supplied, list) or not 1 <= len(supplied) <= 30:
        raise ValueError('candidates must contain 1–30 options')
    raw_request = data['context']
    if not isinstance(raw_request, dict):
        raise ValueError('context must be an object')
    parsed_context = context(raw_request)
    parsed_candidates = []
    admitted = set()
    observations = {}
    for record in supplied:
        if not isinstance(record, dict):
            raise ValueError('Each candidate must be an object')
        key = code(record['key'], 'key')
        if key in admitted:
            raise ValueError('Candidate keys must be unique')
        admitted.add(key)
        candidate = {**option(record), 'key': key}
        signal = {'state': 'missing', 'value': {}}
        if 'observation' in record:
            source = record['observation']
            if not isinstance(source, dict):
                raise ValueError('observation must be an object')
            protocol = whole(source['schema'], 'schema', 1, 2)
            signal = {'state': 'fresh', 'value': observation(protocol, source)}
        parsed_candidates.append({'key': key, 'option': candidate, 'signal': signal})
        observations[key] = signal['state']
    bucket = whole(data.get('bucket', 0), 'bucket', 0, 99)
    weight = whole(data.get('weight', 0), 'weight', 0, 100)
    preview = rank(parsed_candidates, parsed_context, {}, set(), bucket, weight)
    keys = {item['key'] for item in preview}
    return {'ranked': preview, 'filtered': sorted(admitted - keys), 'sources': observations,
            'context': parsed_context, 'bucket': bucket}


POSITIVE, NEGATIVE = 'scan_started', 'turned_away'
WINDOW = 1800
GUARD, SHADOW = False, False
ACTIONS = dict(prepare='stage-scanner-profile', activate='publish-scanner-profile',
               register='register-scanner-generation', observe='ingest-queue-observation',
               decide='find-scanner', feedback='record-scan-outcome')


def option(data):
    formats = labels(data['formats'], 'formats')
    if not set(formats) <= {'a4', 'a3', 'microfilm', 'book-cradle'}:
        raise ValueError('Unknown scan format')
    return {'formats': sorted(formats), 'catalog_wait': amount(data, 'catalog_wait', 7200),
            'step_free': flag(data['step_free'], 'step_free'),
            'per_page': whole(data['per_page'], 'per_page', 1, 300),
            'turnover': amount(data, 'turnover', 600),
            'staffed': flag(data['staffed'], 'staffed')}


def observation(schema, data):
    if schema == 1:
        return {'waiting': amount(data, 'waiting', 40), 'remaining': 0,
                'jammed': not flag(data['available'], 'available'), 'room_closed': False,
                'confidence': 'legacy', 'batch_pages': 8}
    pages = whole(data['batch_pages'], 'batch_pages', 1, 250)
    return {'waiting': amount(data, 'line_depth', 40), 'remaining': amount(data, 'seconds_left', 7200),
            'jammed': flag(data['jammed'], 'jammed'), 'room_closed': flag(data['room_closed'], 'room_closed'),
            'confidence': 'live', 'batch_pages': pages}


def context(data):
    scan_format = code(data['format'], 'format')
    if scan_format not in {'a4', 'a3', 'microfilm', 'book-cradle'}:
        raise ValueError('Unknown scan format')
    return {'format': scan_format, 'pages': whole(data['pages'], 'pages', 1, 250),
            'budget': whole(data['budget'], 'budget', 1, 14400),
            'staff_help': flag(data.get('staff_help', False), 'staff_help'),
            'step_free': flag(data.get('step_free', False), 'step_free')}


def qualifies(candidate, context):
    if context['format'] not in candidate['formats']:
        return False
    if context['step_free'] and not candidate['step_free']:
        return False
    return not context['staff_help'] or candidate['staffed']


def wait_estimate(candidate, signal):
    if signal['state'] != 'fresh':
        return candidate['catalog_wait'], 'catalog_' + signal['state'], 'estimated'
    values = signal['value']
    if values['jammed'] or values['room_closed']:
        return None, 'unavailable', values['confidence']
    if values['confidence'] == 'legacy':
        # Older controllers only report queue length. Preserve the catalog floor.
        wait = values['waiting'] * (candidate['turnover'] + 8 * candidate['per_page'])
        return max(candidate['catalog_wait'], wait), 'legacy_queue', 'estimated'
    batch = candidate['turnover'] + values['batch_pages'] * candidate['per_page']
    return values['remaining'] + values['waiting'] * batch, 'live_queue', 'measured'


def rank(candidates, request, counts, blocked, bucket, weight):
    accepted = []
    for row in candidates:
        item, signal = row['option'], row['signal']
        if signal['state'] == 'disabled' or not qualifies(item, request):
            continue
        wait, reason, confidence = wait_estimate(item, signal)
        if wait is None:
            continue
        duration = item['turnover'] + request['pages'] * item['per_page']
        total = wait + duration
        if total <= request['budget']:
            accepted.append(result(item['key'], -total, reason, wait_seconds=wait,
                                   completion_seconds=total, confidence=confidence))
    return ordered(accepted)
