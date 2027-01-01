"""Writing the configuration files: only the requested lines change, comments stay."""
import contextlib, fcntl, os

from common import RESOURCES, ROOT_CONF, config_file, pairs

RESOURCES_HEADER = """# Shared resources. One class per line, items separated by spaces:
#   iphone=UDID1 UDID2          iOS simulators
#   android=emulator-5554       Android emulators (the AVD of each in avd.emulator-5554=Name)
#   port=3000 3001              anything else: ports, databases, environments
#   before.port=...  after.port=...   your own command before and after each use, with {id}
#   group.port=Name             heading for the class in status and on the dashboard
#   disabled=...                items that stay listed but are not used
#   disposable=...              iOS simulator classes that berth ERASES before and after each use
"""


@contextlib.contextmanager
def locked():
    """Hold it from reading a file to writing it back, or what another command wrote in between is lost.
    One lock for every project. Not reentrant."""
    os.makedirs(ROOT_CONF, exist_ok=True)
    with open(os.path.join(ROOT_CONF, '.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, path)


def change(path, changes, header=''):
    """changes: key -> value; None or '' removes the line."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = header.splitlines()
    out, done = [], set()
    for line in lines:
        k = line.split('=', 1)[0].strip() if '=' in line and not line.lstrip().startswith('#') else None
        if k not in changes:
            out.append(line)
        elif k not in done:
            if changes[k]:
                out.append(f'{k}={changes[k]}')
            done.add(k)
    out += [f'{k}={v}' for k, v in changes.items() if k not in done and v]
    write_text(path, '\n'.join(out) + '\n')


def change_config(changes):
    change(config_file(), changes, '# Berth configuration (berth config shows what is in effect).\n')


def change_resources(changes):
    change(RESOURCES, changes, RESOURCES_HEADER)


def resource_values():
    return pairs(RESOURCES)
