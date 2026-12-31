"""iOS simulators: what `berth setup` finds and `berth resource add --create` makes. Nothing is ever deleted.

Run by share/devices/ios.conf. It gets BERTH_* variables and answers one line per fact, tab separated:
resource <class> <id> | disposable <class> | say <text> | warn <text>
"""
import json, os, re, shutil, subprocess, sys


def out(*fields):
    print(*fields, sep='\t', flush=True)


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
        sys.exit(f'could not create simulator {name}: {r.stderr.strip()}')
    return r.stdout.strip()


def detect():
    env = os.environ
    creating, dry_run = env['BERTH_CREATE'] == '1', env['BERTH_DRY_RUN'] == '1'
    wanted, taken = int(env['BERTH_WANTED']), set(env['BERTH_TAKEN'].split())
    classes = set(env['BERTH_CLASSES'].split())
    data = simctl()
    if data is None:
        if sys.platform == 'darwin' or shutil.which('xcrun'):  # elsewhere there is nothing to warn about
            out('warn', 'simctl did not answer: no iOS simulators (is Xcode installed?)')
        return
    existing = {d['udid'] for g in data['devices'].values() for d in g}
    gone = {}
    for cls, ident in (x.split(':', 1) for x in env['BERTH_CONFIGURED'].split()):
        if len(ident) == 36 and ident.count('-') == 4 and ident not in existing:
            gone.setdefault(cls, []).append(ident)
    for cls, ids in gone.items():
        out('warn', f'{cls}: simulator that no longer exists ({" ".join(ids)}); remove it with: berth resource rm <id>')

    rt = runtime(data)
    requests = [('iphone', 'iphone', wanted, rt), ('ipad', 'ipad', 1, rt), ('duo', 'duo', 1, rt)] if rt else []
    if not rt:
        out('warn', 'no iOS runtime installed')
    old = []
    for prefix in env['BERTH_OLD'].split():
        found = runtime(data, prefix)
        if not found:
            out('warn', f'iOS {prefix} is not installed')
            continue
        cls = f"iphone{version(found['version'])[0]}"
        old.append(cls)
        requests.append((cls, 'iphone', 1, found))

    for cls, fam, n, r in requests:
        if cls in classes:
            if cls in old:
                out('warn', f'{cls} already exists and was left as it was (disposable or not)')
            continue
        model = preferred(r.get('supportedDeviceTypes', []), fam)
        if not model:
            continue  # this iOS does not have the family (e.g. no iPhone Duo)
        # a disposable one is erased on every use: only a simulator berth created may get in
        found = pick(data, r, cls, fam, n, creating or cls in old, taken)
        ids = [d['udid'] for d in found]
        for d in found:
            out('say', f"{cls}: using simulator '{d['name']}' (iOS {r['version']})")
        if len(ids) < n and creating:
            for name in free_names(data, cls, n - len(ids)):
                if dry_run:
                    out('say', f"{cls}: would create '{name}' ({model['name']}, iOS {r['version']})")
                    continue
                ids.append(create(name, model, r))
                out('say', f"{cls}: created '{name}' ({model['name']}, iOS {r['version']})")
        elif len(ids) < n:
            out('warn', f"{cls}: {n - len(ids)} simulator(s) missing for iOS {r['version']}; use --create")
        for ident in ids:
            out('resource', cls, ident)
            taken.add(ident)
        if ids and cls in old:
            out('disposable', cls)


def make():
    cls, wanted = os.environ['BERTH_CLASS'], os.environ['BERTH_VERSION']
    data = simctl()
    if data is None:
        sys.exit('simctl did not answer: cannot create a simulator')
    rt = runtime(data, wanted)
    if not rt:
        sys.exit(f'iOS {wanted} is not installed')
    fam = 'ipad' if cls.startswith('ipad') else 'duo' if cls.startswith('duo') else 'iphone'
    model = preferred(rt.get('supportedDeviceTypes', []), fam)
    if not model:
        sys.exit(f'iOS {rt["version"]} has no {fam} device')
    name = free_names(data, cls, 1)[0]
    udid = create(name, model, rt)
    out('say', f"created '{name}' ({model['name']}, iOS {rt['version']})")
    out('resource', cls, udid)


if __name__ == '__main__':
    {'detect': detect, 'create': make}[sys.argv[1]]()
