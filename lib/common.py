"""What the Python parts share: paths, configuration, resources and rule files."""
import glob, os, re

HOME = os.path.expanduser('~')
LIB = os.path.dirname(os.path.abspath(__file__))
CONF = os.environ.get('BERTH_CONFIG') or os.path.join(HOME, '.config', 'berth')
RESOURCES = os.environ.get('BERTH_RESOURCES') or os.path.join(CONF, 'resources')
STATE = os.environ.get('BERTH_STATE') or '/tmp/berth-%d' % os.getuid()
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


def rules():
    """(name, file in force, is the user's own), sorted by name."""
    found = {}
    for folder, own in ((os.path.join(LIB, '..', 'share', 'rules'), False), (os.path.join(CONF, 'rules'), True)):
        for f in glob.glob(os.path.join(folder, '*.conf')):
            found[os.path.basename(f)[:-5]] = (os.path.normpath(f), own)
    return [(name, path, own) for name, (path, own) in sorted(found.items())]


def disabled_rules():
    return config('BERTH_DISABLED_RULES', 'disabled_rules', '').split()


def disk_free_gb():
    fake = os.environ.get('BERTH_DISK_FREE_GB')
    if fake:
        return float(fake)
    where = '/System/Volumes/Data' if os.path.isdir('/System/Volumes/Data') else '/'
    s = os.statvfs(where)
    return s.f_bavail * s.f_frsize / 2 ** 30


def risk_gb():
    return number('BERTH_DISK_RISK_GB', 'disk_risk_gb', 20)
