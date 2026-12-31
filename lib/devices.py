"""This machine's iOS simulators and Android AVDs: list, pick and create. Nothing is ever deleted."""
import json, os, re, subprocess

from common import HOME


class Failure(Exception):
    pass


def simctl():
    try:
        r = subprocess.run(['xcrun', 'simctl', 'list', '-j'], capture_output=True, text=True)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError):
        return None


def version(v):
    return tuple(int(x) for x in re.findall(r'\d+', v))


def runtime(data, prefix=None):
    """The newest available iOS, or the newest one starting with `prefix` (e.g. 18.6)."""
    ios = [r for r in data['runtimes'] if r.get('isAvailable') and r['identifier'].split('.')[-1].startswith('iOS-')]
    if prefix:
        ios = [r for r in ios if version(r['version'])[:len(version(prefix))] == version(prefix)]
    return max(ios, key=lambda r: version(r['version']), default=None)


def family(kind):
    """iphone, ipad, duo or None."""
    if kind['name'] == 'iPhone Duo':
        return 'duo'
    return {'iPhone': 'iphone', 'iPad': 'ipad'}.get(kind.get('productFamily'))


def preferred(kinds, fam):
    """The model to create: newest iPhone N Pro, iPad Air 11 (highest M chip), iPhone Duo; otherwise the last of the family."""
    same = [t for t in kinds if family(t) == fam]
    if fam == 'iphone':
        pro = [(int(m.group(1)), t) for t in same if (m := re.fullmatch(r'iPhone (\d+) Pro', t['name']))]
        if pro:
            return max(pro, key=lambda x: x[0])[1]
    if fam == 'ipad':
        # by chip number: simctl does not promise an order (Xcode 27 lists the newest first)
        air = [(int(m.group(1)), t) for t in same if (m := re.fullmatch(r'iPad Air 11-inch \(M(\d+)\)', t['name']))]
        if air:
            return max(air, key=lambda x: x[0])[1]
    return same[-1] if same else None


def pick(data, rt, cls, fam, count, own_only, taken):
    """Existing simulators that can serve the class: `berth-<class>-N` first, then (if allowed) others."""
    kinds = {t['identifier']: t for t in data['devicetypes']}
    model = preferred(rt.get('supportedDeviceTypes', []), fam)
    own = re.compile(rf'berth-{re.escape(cls)}-(\d+)')
    mine, others = [], []
    for d in data['devices'].get(rt['identifier'], []):
        kind = kinds.get(d.get('deviceTypeIdentifier'))
        if not d.get('isAvailable') or d['udid'] in taken or not kind or family(kind) != fam:
            continue
        if own.fullmatch(d['name']):
            mine.append(d)
        elif not own_only and not d['name'].startswith(('tmp-', 'berth-')):
            others.append(d)
    mine.sort(key=lambda d: int(own.fullmatch(d['name']).group(1)))
    others.sort(key=lambda d: (not model or d['deviceTypeIdentifier'] != model['identifier'], d['name']))
    return (mine + others)[:count]


def free_names(data, cls, count):
    used = {d['name'] for group in data['devices'].values() for d in group}
    n, names = 1, []
    while len(names) < count:
        if f'berth-{cls}-{n}' not in used:
            names.append(f'berth-{cls}-{n}')
        n += 1
    return names


def create(name, model, rt):
    r = subprocess.run(['xcrun', 'simctl', 'create', name, model['identifier'], rt['identifier']], capture_output=True, text=True)
    if r.returncode != 0:
        raise Failure(f'could not create simulator {name}: {r.stderr.strip()}')
    return r.stdout.strip()


def emulator():
    sdk = os.environ.get('ANDROID_HOME') or os.path.join(HOME, 'Library', 'Android', 'sdk')
    return os.path.join(sdk, 'emulator', 'emulator')


def avds():
    try:
        r = subprocess.run([emulator(), '-list-avds'], capture_output=True, text=True)
    except OSError:
        return []
    return [x.strip() for x in r.stdout.splitlines() if x.strip() and ' ' not in x.strip() and '|' not in x]


def avd_class(name):
    n = name.lower()
    return 'fold' if 'fold' in n else 'tablet' if 'tablet' in n else 'android'


def free_port(taken):
    port = 5554
    while f'emulator-{port}' in taken:
        port += 2
    return port
