#!/usr/bin/env python3
"""Disk cleanup. It only deletes what rebuilds itself, and only what nobody is using.

  berth cleanup            dry run: lists what it would delete, first to last
  berth cleanup --delete   deletes in order until the disk is back to the target free space

Off by default. With cleanup=1 the watchdog calls it when the disk reaches the risk limit
(disk_risk_gb). It never touches code, archives, AVDs, or apps and logins inside simulators.
"""
import fcntl, glob, json, os, shutil, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
from common import HOME, STATE

RISK = common.risk_gb()
TARGET = common.number('BERTH_DISK_TARGET_GB', 'disk_target_gb', RISK * 2)  # stop deleting once here
CRITICAL = common.number('BERTH_DISK_CRITICAL_GB', 'disk_critical_gb', RISK / 2)  # below this, downloads go too
IDLE_HOURS = common.number('BERTH_CLEANUP_IDLE_HOURS', 'cleanup_idle_hours', 3)  # folder not written for this long
SIMULATORS = HOME + '/Library/Developer/CoreSimulator/Devices'
SIMULATOR_JUNK = ('data/Library/Application Support/PRBPosterExtensionDataStore',  # iOS wallpaper data, grows without end
                  'data/Library/Caches/com.apple.coresymbolicationd')  # crash symbols


def roots():
    """Project folders in which to look for Swift package .build folders. Empty = do not look."""
    text = common.config('BERTH_CLEANUP_ROOT', 'cleanup_root', '')
    return [os.path.expanduser(p) for p in text.split(':') if p.strip()]


def package_builds(root, depth=5):
    """.build next to a Package.swift, up to `depth` levels below the root."""
    base = root.rstrip('/').count('/')
    for folder, subs, files in os.walk(root):
        if '.build' in subs and 'Package.swift' in files:
            yield os.path.join(folder, '.build')
        subs[:] = [] if folder.count('/') - base >= depth else [x for x in subs if x not in ('.build', '.git', 'node_modules')]


def free():
    return common.disk_free_gb()


def output(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def size_gb(p):
    try:
        return int(output('du', '-sk', p).split()[0]) * 1024 / 1e9
    except (IndexError, ValueError):
        return 0.0


def process_list():
    return output('ps', '-axo', 'command=')


def grab(lock):
    """The queue lock, or None if someone holds it. Whoever gets it must close it."""
    try:
        f = open(os.path.join(STATE, lock + '.lock'), 'a')
    except OSError:
        return None
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def folder_lock(folder):
    total = subprocess.run(['cksum'], input=folder, capture_output=True, text=True).stdout.split()[0]
    return 'dir-' + total


def in_use(folder):
    if folder in process_list():
        return True
    # any file written recently is enough; find stops at the first one
    return bool(output('find', folder, '-mmin', f'-{int(IDLE_HOURS * 60)}', '-print', '-quit').strip())


def shut_down_simulators():
    try:
        listed = json.loads(output('xcrun', 'simctl', 'list', 'devices', '-j'))['devices']
    except (ValueError, KeyError):
        return []
    return [(d['udid'], d['name']) for group in listed.values() for d in group if d.get('state') == 'Shutdown']


def candidates(critical):
    """(group, folder, lock that must be free) in the order they should go."""
    # 1. junk iOS piles up inside a shut down simulator: apps and logins are not touched
    for udid, name in shut_down_simulators():
        for sub in SIMULATOR_JUNK:
            yield f'iOS junk in {name}', f'{SIMULATORS}/{udid}/{sub}', 'dev-' + udid
    # 2. per-session DerivedData, oldest first
    folders = [p for p in glob.glob(HOME + '/.cache/*') if os.path.isdir(p) and (p.endswith('-dd') or '-dd-' in p or p.endswith('-spm'))]
    for p in sorted(folders, key=os.path.getmtime):
        yield 'session DerivedData', p, folder_lock(p)
    # 3. Xcode's default DerivedData, only with Xcode closed
    if not output('pgrep', '-x', 'Xcode').strip():
        for p in sorted(glob.glob(HOME + '/Library/Developer/Xcode/DerivedData/*'), key=os.path.getmtime):
            if os.path.isdir(p):
                yield 'Xcode DerivedData', p, folder_lock(p)
    # 4. package .build folders, only in the project folders you named
    for p in sorted((b for r in roots() for b in package_builds(r)), key=os.path.getmtime):
        yield 'package .build', p, None
    for p in (HOME + '/Library/Caches/Homebrew', HOME + '/.cache/tuist'):
        yield 'tool cache', p, None
    # 5. disk almost full: what comes back by downloading
    if critical:
        yield 'SwiftPM cache (downloads again)', HOME + '/Library/Caches/org.swift.swiftpm', None
        yield 'swifterpm cache (downloads again)', HOME + '/.cache/swifterpm', None
        if 'GradleWrapperMain' not in process_list():
            yield 'Gradle cache (downloads again)', HOME + '/.gradle/caches', None
        yield 'physical iPhone symbols (rebuilt on connect)', HOME + '/Library/Developer/Xcode/iOS DeviceSupport', None


def clean(delete, report=print):
    """Returns (GB freed or freeable, what it did)."""
    total, rows = 0.0, []
    for group, folder, lock in candidates(free() < CRITICAL or not delete):
        if delete and free() >= TARGET:
            break
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        guard = grab(lock) if lock else None
        if lock and not guard:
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
                report(f'cleanup: deleted {gb:.1f} GB · {group} · {folder.replace(HOME, "~")}')
            total += gb
            rows.append((group, gb, folder.replace(HOME, '~')))
        finally:
            if guard:
                guard.close()
    return total, rows


def main():
    delete = '--delete' in sys.argv
    if set(sys.argv[1:]) - {'--delete'}:
        sys.exit('usage: berth cleanup [--delete]')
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
