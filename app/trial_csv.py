"""Strict, local CSV evidence reader. No network, controller, or third-party imports."""
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
from pathlib import Path, PureWindowsPath
import re
import stat

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,31}')
_NUM = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?')
_SECRET = re.compile(
    r'password|passwd|auth(?:orization)?|secret|token|credential|cookie|session|private|'
    r'api[-_]?key|access[-_]?key|keychain|ssh|id_rsa|id_ed25519|o5_config|'
    r'(^|[_.-])(?:key|keys|env|pwd|login)(?:[_.-]|$)|密码|口令|密钥|令牌|凭据|凭证', re.I)
_META = ('device', 'condition', 'unit', 'limit', 'allowed', 'synthetic')
_REQUIRED = {'time', 'target', 'actual', 'effort', 'kp'}
_OPTIONAL = {'state', 'condition', 'device'}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _fields(record, required, optional=()):
    _check(isinstance(record, dict) and set(required) <= record.keys()
           and record.keys() <= set(required) | set(optional), 'missing or unknown profile field')


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs), 'duplicate JSON key')
    return result


def _identifier(value):
    _check(isinstance(value, str) and _ID.fullmatch(value), 'invalid identifier')
    return value


def _safe_file(path, suffix, size):
    _check(path.suffix.lower() == suffix and path.name.lower() != suffix, 'wrong file type')
    for part in path.parts[1:]:
        _check(not part.startswith('.') and part.rstrip('. ') == part
               and ':' not in part and not _SECRET.search(part)
               and not PureWindowsPath(part).is_reserved(), 'unsafe file path')
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        _check(not stat.S_ISLNK(info.st_mode) and not (
            getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
            'linked file path')
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= size,
           'invalid source or file too large')
    with path.open('rb') as f:
        raw = f.read(size + 1)
    _check(len(raw) == info.st_size, 'file changed during read')
    return raw


def _csv_path(root, name):
    _check(isinstance(name, str) and 0 < len(name) <= 230, 'invalid CSV path')
    parts = name.split('/')
    _check(all(re.fullmatch(r'[\w-][\w.-]*', v) and not _SECRET.search(v)
               and not v.endswith('.') for v in parts), 'use a local relative CSV path')
    path = root.joinpath(*parts)
    _check(path.is_relative_to(root) and path.suffix.lower() == '.csv', 'expected CSV file')
    return path


def _scalar(value, *, positive=False):
    _check(type(value) in (int, float) and 0 <= value <= 1e15
           and (not positive or value > 0), 'invalid JSON number')
    return value


def _number(value):
    _check(len(value) <= 48 and _NUM.fullmatch(value), 'invalid CSV number')
    n = Decimal(value)
    _check(n.is_finite() and (not n or -15 <= n.adjusted() <= 24),
           'CSV value out of range')
    return n


def _fixed(data):
    _check(isinstance(data, dict) and all(
        isinstance(v, str) and 0 < len(v) <= 128 and v == v.strip()
        and k and k == k.strip() for k, v in data.items()), 'invalid fixed fields')
    return data


def _summarize(raw, config, trial, seen, full_precision):
    columns = config['columns']
    fixed = _fixed(config.get('fixed', {})).copy()
    extra = _fixed(trial.get('fixed', {}))
    _check(not set(extra).intersection(fixed), 'trial cannot override shared checks')
    fixed.update(extra)
    rows = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    names = next(rows, [])
    _check(names and len(names) <= 128 and all(s and s == s.strip() for s in names)
           and len(set(names)) == len(names) and set(columns.values()) <= set(names)
           and set(fixed) <= set(names), 'invalid CSV header')
    for label in ('condition', 'device'):
        if label in columns:
            key = columns[label]
            _check(key not in fixed or fixed[key] == config[label], 'conflicting labels')
            fixed[key] = config[label]
        elif label in names:
            _check(label not in fixed or fixed[label] == config[label], 'conflicting labels')
            fixed[label] = config[label]
    _check('condition' in columns or 'condition' in names or 'sha256' in trial,
           'map a condition column or pin the source hash')
    # Hash the trajectory independently of absolute start time, labels,
    # decimal spelling, CSV layout, idle rows, and Kp annotations.
    fingerprint = hashlib.sha256()
    errors = []
    peak = Decimal(0)
    hits = 0
    limit = Decimal(str(config['limit']))
    gain = Decimal(str(trial['kp']))
    previous = None
    active = set(config.get('active', []))
    for n, values in enumerate(rows, 1):
        _check(n <= 100_000, 'more than 100000 records')
        _check(len(values) == len(names) and all(v and v == v.strip() and '\x00' not in v
               and v.lower().lstrip('+-') not in ('nan', 'inf', 'infinity') for v in values),
               'invalid row or missing value')
        row = dict(zip(names, values))
        _check(all(row[key] == value for key, value in fixed.items()),
               'unexpected device, condition or fixed field')
        v = {k: _number(row[columns[k]]) for k in _REQUIRED}
        _check(v['kp'] == gain, 'mixed Kp')
        _check(v['time'] >= 0 and (previous is None or v['time'] > previous),
               'time must increase strictly')
        previous = v['time']
        if active and row[columns['state']] not in active:
            continue
        if not errors:
            start = v['time']
        point = v['time']-start, v['target'], v['actual'], v['effort']
        canonical = ','.join(format(x.normalize(), 'f') if x else '0' for x in point)
        fingerprint.update((canonical+'\n').encode('ascii'))
        errors.append(abs(v['actual'] - v['target']))
        effort = abs(v['effort'])
        hits += int(effort >= limit)
        peak = max(peak, effort)
    _check(errors, 'no active samples')
    digest = fingerprint.digest()
    _check(digest not in seen, 'duplicate active trajectory')
    seen.add(digest)
    errors.sort()
    n = len(errors)
    def clean(value):
        return int(value) if value == int(value) else float(value)
    rmse = math.sqrt(math.fsum(float(e) ** 2 for e in errors) / n)
    return dict(id=trial['id'], kp=trial['kp'], n=n,
                rmse=rmse if full_precision else round(rmse, config.get('precision', 6)),
                p95=clean(errors[(95*n - 1)//100]), peak=clean(peak), hits=hits)


def _load(path, full_precision):
    _check(isinstance(path, (Path, str)), 'expected profile path')
    path = Path(path)
    _check('..' not in path.parts and not str(path).startswith(('//', '\\\\')),
           'expected local profile')
    path = path.absolute()
    root = path.parent.parent if path.parent.name == 'profiles' else path.parent
    _check(root != root.parent, 'place profile inside a project directory')
    cfg = json.loads(_safe_file(path, '.json', 256*1024).decode('utf-8-sig'),
                     object_pairs_hook=_unique)
    _fields(cfg, (*_META, 'columns', 'trials'), ('active', 'fixed', 'precision'))
    for key in ('device', 'condition', 'unit'):
        _identifier(cfg[key])
    _scalar(cfg['limit'], positive=True)
    _check(type(cfg['synthetic']) is bool, 'declare synthetic true or false')
    precision = cfg.get('precision', 6)
    _check(type(precision) is int and 0 <= precision <= 12, 'invalid precision')
    allowed = cfg['allowed']
    _check(isinstance(allowed, list) and 1 <= len(allowed) <= 128
           and len({_scalar(v) for v in allowed}) == len(allowed), 'invalid Kp choices')
    cols = cfg['columns']
    _fields(cols, _REQUIRED, _OPTIONAL)
    _check(all(isinstance(v, str) and v.strip() == v and 0 < len(v) <= 128
               for v in cols.values()) and len(set(cols.values())) == len(cols),
           'invalid or duplicate column mapping')
    _check(('active' in cfg) == ('state' in cols), 'state and active must occur together')
    if 'active' in cfg:
        active = cfg['active']
        _check(isinstance(active, list) and active
               and all(isinstance(v, str) and v.strip() == v and v for v in active)
               and len(set(active)) == len(active), 'invalid active states')
    trials = cfg['trials']
    _check(isinstance(trials, list) and 1 <= len(trials) <= 24, 'expected 1 to 24 trials')
    ids, files, output = set(), set(), []
    raw_hashes, trajectories = set(), set()
    for trial in trials:
        _fields(trial, ('id', 'kp', 'file'), ('sha256', 'fixed'))
        name = _identifier(trial['id'])
        _check(name not in ids and _scalar(trial['kp']) in allowed,
               'duplicate ID or Kp outside choices')
        source = _csv_path(root, trial['file'])
        _check(source not in files, 'same CSV listed twice')
        ids.add(name)
        files.add(source)
        raw = _safe_file(source, '.csv', 32*1024*1024)
        content_hash = hashlib.sha256(raw).hexdigest()
        _check(content_hash not in raw_hashes, 'duplicate CSV content')
        raw_hashes.add(content_hash)
        if 'sha256' in trial:
            digest = trial['sha256']
            _check(isinstance(digest, str) and re.fullmatch('[0-9a-fA-F]{64}', digest)
                   and content_hash == digest.lower(), 'CSV hash mismatch')
        output.append(_summarize(raw, cfg, trial, trajectories, full_precision))
    return {**{k: cfg[k] for k in _META}, 'trials': output}


def load_trials(path, *, full_precision=False):
    """Return a JSON-ready summary, or ValueError without exposing source rows."""
    try:
        _check(type(full_precision) is bool, 'full_precision must be boolean')
        return _load(path, full_precision)
    except (OSError, csv.Error, InvalidOperation, OverflowError, RecursionError,
            UnicodeError, json.JSONDecodeError, TypeError, RuntimeError):
        raise ValueError('cannot load trial evidence') from None
