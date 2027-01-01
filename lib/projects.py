#!/usr/bin/env python3
"""berth project: separate queues on one machine, each with its own slots, resources and dashboard.

  berth project [list]
  berth project add <name> [--jobs-use <project>]
  berth project rm <name>
  berth --project <name> <command>     or BERTH_PROJECT=<name>
"""
import argparse, fcntl, glob, os, shutil, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common, configfiles, dashboard

DEFAULT = 'default'
ROOT_CONF = common.ROOT_CONF
ROOT_STATE = os.environ.get('BERTH_ROOT_STATE') or common.STATE


def fail(text):
    sys.exit(f'berth: {text}')


def folder(name):
    return ROOT_CONF if name == DEFAULT else os.path.join(ROOT_CONF, 'projects', name)


def state(name):
    return ROOT_STATE if name == DEFAULT else f'{ROOT_STATE}-{name}'


def names():
    found = (os.path.basename(p) for p in glob.glob(os.path.join(ROOT_CONF, 'projects', '*')) if os.path.isdir(p))
    return [DEFAULT] + sorted(n for n in found if common.CLASS_PATTERN.fullmatch(n) and n != DEFAULT)


def port_of(name):
    value = common.pairs(os.path.join(folder(name), 'config')).get('port', '')
    return int(value) if value.isdigit() else 8770


def list_projects():
    for name in names():
        settings = common.pairs(os.path.join(folder(name), 'config'))
        address = 'dashboard off'
        for port in range(port_of(name), port_of(name) + 10):
            who = dashboard.whoami(port)
            if who.get('app') == 'berth' and who.get('state') == state(name):
                address = dashboard.url(port, state(name))
                break
        detail = [f"port {port_of(name)}", address]
        detail += [f'{k} {settings[k]}' for k in ('build_slots', 'run_slots', 'jobs_use') if k in settings]
        print(f"{name}: {' · '.join(detail)}")


def add(name, jobs_use):
    if not common.CLASS_PATTERN.fullmatch(name) or name == DEFAULT:
        fail(f"invalid project name '{name}' (letters, numbers, - and _, starting with a letter; not '{DEFAULT}')")
    if name.lower() in (n.lower() for n in names()):  # one folder on a disk that ignores case
        fail(f'project {name} already exists')
    if jobs_use and jobs_use not in names() + [name]:
        fail(f'unknown project: {jobs_use}')
    taken = {port_of(n) for n in names()}
    port = next(p for p in range(8771, 65536) if p not in taken)
    text = f'# Settings of project {name}: berth --project {name} config\nport={port}\n'
    if jobs_use:
        text += f'jobs_use={jobs_use}\n'
    configfiles.write_text(os.path.join(folder(name), 'config'), text)
    print(f'{name}: created, dashboard on port {port}')
    print(f'use it with: berth --project {name} <command>   (configuration in {folder(name)})')


def in_use(name):
    for path in glob.glob(os.path.join(state(name), '*.lock')):
        if os.path.basename(path) in ('watchdog.lock', 'cleanup.lock'):
            continue
        with open(path, 'a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
            except OSError:
                return True
    # someone in line holds nothing yet
    return any(dashboard.alive(p.rsplit('.', 1)[1]) for p in glob.glob(os.path.join(state(name), '*.ticket.*'))
               if os.path.getsize(p))


def remove(name):
    if name == DEFAULT or name not in names():
        fail(f'unknown project: {name}' if name != DEFAULT else 'the default project cannot be removed')
    if in_use(name):
        fail(f'project {name} has a job or reservation running, or someone waiting')
    users = [n for n in names() if n != name and common.pairs(os.path.join(folder(n), 'config')).get('jobs_use') == name]
    if users:
        fail(f"jobs of {', '.join(users)} go to {name} (jobs_use): change that first")
    shutil.rmtree(folder(name))
    print(f'{name}: removed (its configuration was deleted)')


def main():
    ap = argparse.ArgumentParser(prog='berth project', description='Separate queues on one machine.')
    ap.add_argument('action', nargs='?', default='list', choices=['list', 'add', 'rm'])
    ap.add_argument('name', nargs='?')
    ap.add_argument('--jobs-use', metavar='PROJECT', help='the project that berth commands inside its jobs go to')
    o = ap.parse_args()
    if o.action == 'list':
        return list_projects()
    if not o.name:
        fail(f'give the name: berth project {o.action} <name>')
    with configfiles.locked():
        add(o.name, o.jobs_use) if o.action == 'add' else remove(o.name)


if __name__ == '__main__':
    main()
