#!/usr/bin/env python3
"""Disk cleanup. It only deletes what rebuilds itself, and only what nobody is using.

  berth cleanup            dry run: lists what it would delete, first to last
  berth cleanup --delete   deletes in order until the target free space, or until it deleted that much
  berth cleanup --rules    what it looks at: share/cleanup/ and yours

Off by default. With cleanup=1 the watchdog calls it when the disk reaches the risk limit
(disk_risk_gb). The paths come from the rules; the packaged ones never touch code, archives, AVDs, or apps and logins
inside simulators.
"""
import fcntl, glob, os, re, shutil, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
from common import HOME, STATE

RISK = common.risk_gb()
TARGET = common.number('BERTH_DISK_TARGET_GB', 'disk_target_gb', RISK * 2)  # stop deleting once here
CRITICAL = common.number('BERTH_DISK_CRITICAL_GB', 'disk_critical_gb', RISK / 2)  # below this, downloads go too
IDLE_HOURS = common.number('BERTH_CLEANUP_IDLE_HOURS', 'cleanup_idle_hours', 3)  # folder not written for this long


def roots():
    """Project folders in which to look. Empty = do not look."""
    text = common.config('BERTH_CLEANUP_ROOT', 'cleanup_root', '')
    return [p for p in text.split(':') if p.strip()]


def values(path, key):
    """Every value of a key that may repeat."""
    lines = (line.strip().split('=', 1) for line in common.read(path).splitlines())
    return [x[1].strip() for x in lines if len(x) == 2 and x[0].strip() == key]


def expand(path):
    return os.path.normpath(os.path.expanduser(os.path.expandvars(path.strip())))


def safe(folder):
    """Rules are written by hand: never the home folder or above it, the first level of the disk,
    a path with a variable that is not set, or berth's own folders, what is in them or what holds them."""
    if not os.path.isabs(folder) or '$' in folder or folder.count(os.sep) < 2:
        return False
    real, home = os.path.realpath(folder), os.path.realpath(HOME)
    if (home + os.sep).startswith(real.rstrip(os.sep) + os.sep):
        return False
    for own in (os.path.realpath(x) for x in (*common.state_dirs(), common.CONF, common.ROOT_CONF)):
        if (real + os.sep).startswith(own + os.sep) or (own + os.sep).startswith(real + os.sep):
            return False
    return True


def search(top, name, beside, depth=5):
    """Folders called `name` next to a file called `beside`, up to `depth` levels below the root."""
    base = top.rstrip('/').count('/')
    for folder, subs, files in os.walk(top):
        if name in subs and (not beside or beside in files):
            yield os.path.join(folder, name)
        subs[:] = [] if folder.count('/') - base >= depth else [x for x in subs if x not in (name, '.build', '.git', 'node_modules')]


def cleanup_rules():
    def order(rule):
        return int(rule['order']) if rule.get('order', '').isdigit() else 100, rule['key']
    return sorted(common.enabled_definitions('cleanup'), key=order)


def free():
    return common.disk_free_gb()


def output(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True).stdout
    except FileNotFoundError:  # no xcrun or pgrep here
        return ''


def size_gb(p):
    try:
        return int(output('du', '-sk', p).split()[0]) * 1024 / 1e9
    except (IndexError, ValueError):
        return 0.0


def process_list():
    return output('ps', '-ww', '-axo', 'command=')


def grab(lock):
    """The queue lock in every project, or None if someone holds it. Whoever gets it must close them."""
    held = []
    for state in common.state_dirs():
        if not os.path.isdir(state):
            continue
        try:
            held.append(open(os.path.join(state, lock + '.lock'), 'a'))
            fcntl.flock(held[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.fstat(held[-1].fileno()).st_ino != os.stat(held[-1].name).st_ino:  # removed while being opened
                raise OSError
            with open(held[-1].name[:-5] + '.owner', 'w') as note:  # so that the watchdog knows who holds it
                note.write(f"cleanup pid={os.getpid()} since={time.strftime('%T')}\n")
        except OSError:
            close(held)
            return None
    return held


def close(held):
    for f in held:
        note = f.name[:-5] + '.owner'
        if f' pid={os.getpid()} ' in common.read(note):  # only its own, not that of whoever holds it
            try:
                os.remove(note)
            except OSError:
                pass
        f.close()


def folder_lock(folder):
    total = subprocess.run(['cksum'], input=os.path.realpath(folder), capture_output=True, text=True).stdout.split()[0]
    return 'dir-' + total


def in_use(folder):
    if folder in process_list():
        return True
    # any file written recently is enough; find stops at the first one
    return bool(output('find', folder, '-mmin', f'-{int(IDLE_HOURS * 60)}', '-print', '-quit').strip())


def folders_of(rule, ident=None):
    """The folders a rule names now, oldest first."""
    if rule.get('find'):
        found = [f for top in values(rule['file'], 'under') or roots()
                 for f in search(expand(top), rule['find'], rule.get('beside'))]
    else:
        patterns = [p.replace('{id}', ident) if ident else p for p in values(rule['file'], 'path')]
        found = [f for p in patterns for f in glob.glob(expand(p))]
    return sorted({f for f in found if os.path.isdir(f) and safe(f)}, key=os.path.getmtime)


def busy(rule):
    """Is a process running that the rule says to wait for?"""
    pattern = rule.get('unless')
    if not pattern:
        return False
    try:
        return any(re.search(pattern, line) for line in process_list().splitlines())
    except re.error:
        return True  # a rule that cannot be checked deletes nothing


def candidates(critical):
    """(group, folder, lock that must be free) in the order the rules give."""
    for rule in cleanup_rules():
        label = rule.get('label', rule['key'])
        if (rule.get('critical') == '1' and not critical) or busy(rule):
            continue
        if rule.get('ids'):  # one set of folders per device, each only while nobody has it
            for line in common.device_command(rule, 'ids'):
                ident, _, name = line.partition('\t')
                if common.ID_PATTERN.fullmatch(ident):
                    for folder in folders_of(rule, ident):
                        yield label.replace('{name}', name), folder, 'dev-' + ident
            continue
        for folder in folders_of(rule):
            yield label, folder, folder_lock(folder) if rule.get('lock') == 'folder' else None


def clean(delete, report=print):
    """Returns (GB freed or freeable, what it did)."""
    total, rows = 0.0, []
    missing = TARGET - free() if delete else 0.0
    for group, folder, lock in candidates(free() < CRITICAL or not delete):
        if delete and free() >= TARGET:
            break
        if delete and total >= missing:
            # what was deleted should have been enough: going on would only cost more rebuilds
            report(f'cleanup: stopped, {total:.1f} GB deleted but only {free():.0f} GB free of the {TARGET:.0f} GB target '
                   '(snapshots, clones or another writer may be holding the space)')
            break
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        guard = grab(lock) if lock else None
        if lock and guard is None:
            continue  # the queue is using it
        try:
            # a locked, shut down simulator is already protected; everything else must be idle
            if not (lock and lock.startswith('dev-')) and in_use(folder):
                continue
            gb = size_gb(folder)
            if gb < 0.1:
                continue
            if delete:
                shutil.rmtree(folder, ignore_errors=True)
                left = size_gb(folder) if os.path.exists(folder) else 0.0
                done = 'deleted' if not os.path.exists(folder) else 'could not delete all of it, freed'
                gb = max(gb - left, 0.0)
                report(f'cleanup: {done} {gb:.1f} GB · {group} · {folder.replace(HOME, "~")}')
            total += gb
            rows.append((group, gb, folder.replace(HOME, '~')))
        finally:
            close(guard or [])
    return total, rows


def main():
    delete = '--delete' in sys.argv
    if sys.argv[1:] == ['--rules']:
        off = common.config('BERTH_DISABLED_CLEANUP', 'disabled_cleanup', '').split()
        for name, path, own in common.definitions('cleanup'):
            r = common.pairs(path)
            what = values(path, 'path') or [f"{r.get('find')} beside {r.get('beside', 'anything')}"]
            print(f"{name}{' (yours)' if own else ''}{' [off]' if name in off else ''}: {', '.join(what)}")
        return print('your rules:', os.path.join(common.CONF, 'cleanup'))
    if set(sys.argv[1:]) - {'--delete'}:
        sys.exit('usage: berth cleanup [--delete | --rules]')
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    single = open(os.path.join(STATE, 'cleanup.lock'), 'a')
    try:
        fcntl.flock(single, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return print('a cleanup is already running')
    before = free()
    total, rows = clean(delete)
    if not delete:
        for group, gb, folder in rows:
            print(f'{gb:6.1f} GB  {group}  {folder}')
    print(f"{'freed' if delete else 'freeable'}: {total:.1f} GB · free before {before:.0f} GB, now {free():.0f} GB")


if __name__ == '__main__':
    main()
