#!/usr/bin/env python3
"""Disks: places where builds write what they generate, in the order they were added.

  berth disk                      list them
  berth disk add <name> <folder> [--min-free <GB>] [--max <GB>] [--purge-after <hours>]
  berth disk rm <name>            forgets it; nothing on it is deleted
  berth disk purge [--delete]     what is past --purge-after or over --max; without --delete, only lists

berth writes under <folder>/berth-cache/<project>/<folder of the job>, and deletes nothing outside it.
"""
import fcntl, glob, os, re, shutil, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanup, common, configfiles

PATH = os.path.join(common.ROOT_CONF, 'disks')  # one list for every project
CACHE, MARKER, TRASH = 'berth-cache', '.berth-cache', '.trash-'
OPTIONS = {'--min-free': 'min_free_gb', '--max': 'max_gb', '--purge-after': 'purge_hours'}


def disks():
    """[(name, folder, settings)], in the order of preference. A setting that is not a number is left out."""
    entries = common.pairs(PATH)
    return [(name, folder, {k: entries[f'{name}.{k}'] for k in OPTIONS.values() if entries.get(f'{name}.{k}', '').isdigit()})
            for name, folder in entries.items() if '.' not in name]


def write(found):
    os.makedirs(common.ROOT_CONF, exist_ok=True)
    with open(PATH + '.tmp', 'w') as f:
        for name, folder, settings in found:
            f.write(f'{name}={folder}\n' + ''.join(f'{name}.{k}={v}\n' for k, v in settings.items()))
    os.replace(PATH + '.tmp', PATH)


def add(args):
    usage = 'usage: berth disk add <name> <folder> [--min-free <GB>] [--max <GB>] [--purge-after <hours>]'
    if len(args) < 2 or len(args) % 2:
        sys.exit(usage)
    name, folder, settings = args[0], os.path.abspath(os.path.expanduser(args[1])), {}
    for option, value in zip(args[2::2], args[3::2]):
        value = re.sub(r'(?i)(gb|h)$', '', value)
        if option not in OPTIONS or not value.isdigit():
            sys.exit(usage)
        settings[OPTIONS[option]] = value
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', name) or name == 'none':
        sys.exit(f"berth: invalid disk name '{name}'")
    if not os.path.isdir(folder):
        sys.exit(f'berth: {folder} is not a folder (is the disk plugged in?)')
    if '\n' in folder or folder != folder.strip() or not cleanup.safe(folder):
        sys.exit(f"berth: {folder} cannot hold the cache: use a folder of its own, not the home folder, a whole "
                 "disk's first level or berth's folders")
    found = disks()
    new = (name, folder, settings)
    write([new if d[0] == name else d for d in found] + ([] if name in [d[0] for d in found] else [new]))
    print(f'{name}: {folder}')
    if sys.platform == 'darwin' and os.path.realpath(folder).startswith('/Volumes/'):
        print('note: macOS asks before a program uses another volume. If tests built here fail to load, give Xcode '
              'Full Disk Access (System Settings > Privacy & Security).')


def remove(args):
    if len(args) != 1 or args[0] not in [d[0] for d in disks()]:
        sys.exit('usage: berth disk rm <name> (berth disk lists them)')
    write([d for d in disks() if d[0] != args[0]])
    print(f'removed {args[0]}; its {CACHE} folder stays')


def show():
    found = disks()
    if not found:
        return print('no disks: builds write where each tool does. berth disk add <name> <folder>')
    for name, folder, settings in found:
        state = f'{shutil.disk_usage(folder).free / 1e9:.0f} GB free' if os.path.isdir(folder) else 'not there'
        print(f'{name}: {folder} · {state}' + ''.join(f' · {k}={v}' for k, v in settings.items()))


def caches(folder):
    """The cache folders berth made on a disk, least recently used first."""
    found = []
    for path in glob.glob(os.path.join(glob.escape(folder), CACHE, '*', '*')):
        marker = os.path.join(path, MARKER)
        if not os.path.islink(path) and not os.path.islink(os.path.dirname(path)) and os.path.isfile(marker):
            found.append((os.path.getmtime(marker), path))
    return sorted(found)


def take(path, used):
    """The marker, locked for ourselves, if the folder is as it was when listed and no job holds it."""
    marker = os.path.join(path, MARKER)
    try:
        f = open(marker, 'r+')
    except OSError:
        return None
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held, there = os.fstat(f.fileno()), os.stat(marker)
        if (held.st_ino, held.st_mtime) == (there.st_ino, used):  # a job may have used it since
            return f
    except OSError:
        pass
    f.close()
    return None


def remove_trash(folder, report):
    """What an earlier purge moved aside and could not finish."""
    for path in glob.glob(os.path.join(glob.escape(folder), CACHE, '*', TRASH + '*')):
        if not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
            if os.path.exists(path):
                report(f'could not delete all of {path}')


def purge(delete, report=print):
    """Returns the folders it deleted, or would delete. One at a time: two would each count on the other."""
    os.makedirs(common.ROOT_CONF, exist_ok=True)
    with open(PATH + '.purge-lock', 'a') as single:
        try:
            fcntl.flock(single, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            report('a purge is already running')
            return ['']
        return purge_disks(delete, report)


def purge_disks(delete, report):
    gone = []
    for name, folder, settings in disks():
        hours, limit = int(settings.get('purge_hours', 0)), int(settings.get('max_gb', 0))
        if delete:
            remove_trash(folder, report)
        if not (hours or limit):
            continue
        found = [(used, path, cleanup.size_gb(path)) for used, path in caches(folder)]
        total = sum(size for _, _, size in found)
        for used, path, size in found:
            old = hours and time.time() - used > hours * 3600
            if not (old or limit and total > limit):
                continue
            lock = take(path, used)
            if lock is None:
                continue
            with lock:
                if path in cleanup.process_list():
                    continue
                if delete:
                    # out of the way first: a job that starts meanwhile gets a new, whole folder
                    trash = os.path.join(os.path.dirname(path), f'{TRASH}{os.getpid()}-{len(gone)}')
                    try:
                        os.rename(path, trash)
                    except OSError as error:
                        report(f'disk {name}: cannot delete {path}: {error}')
                        continue
                    shutil.rmtree(trash, ignore_errors=True)
                    if os.path.exists(trash):
                        report(f'disk {name}: could not delete all of it, what is left is in {trash}')
                total -= size
                gone.append(path)
                report(f"disk {name}: {'deleted' if delete else 'would delete'} {size:.1f} GB · {path}")
    return gone


def main(args):
    action = args[0] if args else 'list'
    if action == 'list' and len(args) <= 1:
        show()
    elif action in ('add', 'rm'):
        with configfiles.locked():
            (add if action == 'add' else remove)(args[1:])
    elif action == 'purge' and args[1:] in ([], ['--delete']):
        delete = args[1:] == ['--delete']
        if not purge(delete):
            print('nothing to purge (only disks added with --purge-after or --max are looked at)')
    else:
        sys.exit('usage: berth disk [list | add <name> <folder> | rm <name> | purge [--delete]]')


if __name__ == '__main__':
    main(sys.argv[1:])
