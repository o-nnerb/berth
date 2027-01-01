"""What the Python parts share: paths, configuration, resources and rule files."""
import fnmatch, glob, os, pwd, re, subprocess, sys, time

MAC = sys.platform == 'darwin'
HOME = os.path.expanduser('~')
LIB = os.path.dirname(os.path.abspath(__file__))
CONF = os.environ.get('BERTH_CONFIG') or os.path.join(HOME, '.config', 'berth')
ROOT_CONF = os.environ.get('BERTH_ROOT_CONFIG') or CONF  # projects live under it and inherit its files
RESOURCES = os.environ.get('BERTH_RESOURCES') or os.path.join(CONF, 'resources')
STATE = os.environ.get('BERTH_STATE') or os.path.join(pwd.getpwuid(os.getuid()).pw_dir, '.local/state/berth')
ROOT_STATE = os.environ.get('BERTH_ROOT_STATE') or STATE


def state_dirs():
    """The state of the default queue and of every project."""
    names = (os.path.basename(p) for p in glob.glob(os.path.join(ROOT_CONF, 'projects', '*')) if os.path.isdir(p))
    return sorted({STATE, ROOT_STATE, *(f'{ROOT_STATE}-{n}' for n in names)})
CORE = 'berth-core.sh'  # a queue process is recognized by this name
ID_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]*')
CLASS_PATTERN = re.compile(r'[A-Za-z][A-Za-z0-9_-]*')


def read(path):
    try:
        with open(path, errors='replace') as f:
            return f.read().strip()
    except OSError:
        return ''


def pairs(path):
    """The key=value lines of a file, in order; comments and other lines are left out."""
    d = {}
    for line in read(path).splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            d[k.strip()] = v.strip()
    return d


def config_file():
    return os.path.join(CONF, 'config')


def config(env, key, default):
    """Environment, then file, then default: the same order as the core."""
    return os.environ.get(env) or pairs(config_file()).get(key) or default


def number(env, key, default):
    try:
        return float(config(env, key, default))
    except ValueError:
        return float(default)


def resources():
    """class -> list of ids, including the ones that are off."""
    return {k: v.split() for k, v in pairs(RESOURCES).items()
            if k not in ('disposable', 'disabled') and CLASS_PATTERN.fullmatch(k)}


def disabled():
    return set(pairs(RESOURCES).get('disabled', '').split())


def enabled():
    off = disabled()
    return {c: [i for i in ids if i not in off] for c, ids in resources().items()}


def definitions(kind):
    """(name, file in force, is the user's own) of share/<kind>/ and yours, sorted by name."""
    found = {}
    for folder, own in ((os.path.join(LIB, '..', 'share', kind), False), (os.path.join(ROOT_CONF, kind), True),
                        (os.path.join(CONF, kind), True)):
        for f in glob.glob(os.path.join(folder, '*.conf')):
            found[os.path.basename(f)[:-5]] = (os.path.normpath(f), own)
    return [(name, path, own) for name, (path, own) in sorted(found.items())]


def rules():
    return definitions('rules')


def rule_values(field, every=False):
    """That field of every rule that is on (or of every rule), where set."""
    found = [pairs(path) for _, path, _ in rules()] if every else enabled_definitions('rules')
    return [r[field] for r in found if r.get(field)]


def rule_words(field, every=False):
    return {w for value in rule_values(field, every) for w in value.split()}


def rule_pattern(field, every=False):
    """The rules' regular expressions of that field joined in one, or None. A broken one is left out."""
    good = []
    for value in rule_values(field, every):
        try:
            re.compile(value)
        except re.error:
            continue
        good.append(f'(?:{value})')
    return re.compile('|'.join(good)) if good else None


def outside_checker():
    """A test for "is this a tool that a rule wants to see only inside the queue?". The rules are read once,
    so ask for one per pass over the processes, not one per process."""
    wanted = [(set(r['outside'].split()), set(r.get('outside_except', '').split()))
              for r in enabled_definitions('rules') if r.get('outside')]
    return lambda name, cmd: any(name in names and not skip.intersection(cmd.split()) for names, skip in wanted)


def enabled_definitions(kind):
    """The settings of the ones that are on, yours first."""
    off = config('BERTH_DISABLED_' + kind.upper(), 'disabled_' + kind, '').split()
    found = sorted(definitions(kind), key=lambda d: not d[2])
    return [dict(pairs(path), file=path, key=name) for name, path, _ in found if name not in off]


def kind_of(ident):
    """The device kind whose match pattern fits the id, or None."""
    for kind in enabled_definitions('devices'):
        if any(fnmatch.fnmatchcase(ident, p) for p in kind.get('match', '').split()):
            return kind


def run_command(definition, field, **env):
    """Runs one of the definition's commands, or returns None if it has none."""
    command = definition.get(field)
    if not command:
        return None
    return subprocess.run(['/bin/sh', '-c', definition.get('prelude', '') + '\n' + command],
                          env={**os.environ, 'BERTH_SHARE': os.path.join(LIB, '..', 'share'),
                               'dir': os.path.dirname(definition.get('file', '')), **env},
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)


def device_command(kind, field, **env):
    """Output lines of one of the kind's commands; empty if it has none or fails."""
    r = run_command(kind, field, **env)
    return r.stdout.splitlines() if r and r.returncode == 0 else []


def device_kinds():
    """Yours first, then by `order`."""
    def order(kind):
        return not kind['own'], int(kind['order']) if kind.get('order', '').isdigit() else 50, kind['key']
    own = {name for name, _, mine in definitions('devices') if mine}
    return sorted((dict(k, own=k['key'] in own) for k in enabled_definitions('devices')), key=order)


def disabled_rules():
    return config('BERTH_DISABLED_RULES', 'disabled_rules', '').split()


cpu_samples = {}  # pid -> (when, start time, CPU ticks)


def measure_cpu(procs):
    """On Linux, ps gives the average since each process started, which never drops to zero when a job
    stalls. Replace it with the use since the last call, read from /proc (first call: ps's figure)."""
    if MAC:
        return
    now, hz, seen = time.monotonic(), os.sysconf('SC_CLK_TCK'), {}
    for pid, p in procs.items():
        try:
            with open(f'/proc/{pid}/stat') as f:
                fields = f.read().rsplit(')', 1)[1].split()
        except (OSError, IndexError):
            continue
        # own time plus that of finished children, or compilers that live a second would not show
        ticks, start = sum(int(x) for x in fields[11:15]), fields[19]
        seen[pid] = (now, start, ticks)
        before = cpu_samples.get(pid)
        if before and before[1] == start and now > before[0]:
            use = 100 * (ticks - before[2]) / hz / (now - before[0])
            p['cpu'] = round(min(use, 100 * (os.cpu_count() or 1)), 1)
    cpu_samples.clear()
    cpu_samples.update(seen)


def disk_free_gb():
    fake = os.environ.get('BERTH_DISK_FREE_GB')
    if fake:
        return float(fake)
    where = '/System/Volumes/Data' if os.path.isdir('/System/Volumes/Data') else '/'
    s = os.statvfs(where)
    return s.f_bavail * s.f_frsize / 2 ** 30


def risk_gb():
    return number('BERTH_DISK_RISK_GB', 'disk_risk_gb', 20)
