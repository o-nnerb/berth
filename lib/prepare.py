#!/usr/bin/env python3
"""berth setup: detect (or create, with --create) simulators and write the configuration. Deletes nothing.

  berth setup                    use the simulators and AVDs that already exist
  berth setup --create           create simulators just for the queue (berth-<class>-N) where missing
  berth setup --old ios=18.6     class iphone18, disposable (only with a simulator berth created)
  berth setup --reset            start the resources over (the previous file is kept)
  berth setup --dry-run          show what it would do, without writing or creating
"""
import argparse, glob, os, shutil, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common, configfiles


def config_template():
    v = os.environ.get
    return f"""# Berth configuration. A commented line = default (the value shown is this machine's).
# You can also change them with: berth config set <key> <value>
# build_slots={v('BERTH_BUILD_SLOTS', '1')}
# run_slots={v('BERTH_RUN_SLOTS', '1')}
# jobs={v('BERTH_JOBS', '4')}
# timeout_min=60
# kill_after_s=10
# command_timeout_s=300
# disk_risk_gb=20
# port=8770
# notify=1
# wait_for_ide=1
# lock_options=
# disabled_rules=
# disabled_devices=
# disabled_events=
# disabled_cleanup=
# remote_min_disk_gb=10
# cleanup=0
# cleanup_root=
"""


def elsewhere():
    """The devices of the other projects (ids, and names such as the AVD): two queues do not see each other's locks."""
    files = [os.path.join(common.ROOT_CONF, 'resources'), *glob.glob(os.path.join(common.ROOT_CONF, 'projects', '*', 'resources'))]
    mine = os.path.realpath(common.RESOURCES)
    names = [kind['name_key'] for kind in common.device_kinds() if kind.get('name_key')]
    ids, taken_names = [], []
    for path in files:
        if os.path.realpath(path) == mine:
            continue
        for key, value in common.pairs(path).items():
            if any(key.startswith(n + '.') for n in names):
                taken_names.append(value)
            elif '.' not in key and key not in ('disposable', 'disabled'):
                ids += value.split()
    return ids, taken_names


def detect(o, current, classes, old, changes, warnings, notes):
    """Each device kind says what is on this machine, one line each, tab separated:
    resource <class> <id> | set <key> <value> | disposable <class> | say <text> | warn <text>"""
    configured = [(c, i) for c, ids in classes.items() for i in ids]
    other_ids, other_names = elsewhere()
    for kind in common.device_kinds():
        taken = [i for _, i in configured] + [i for c, v in changes.items() if c != 'disposable' and '.' not in c for i in v.split()]
        name_key = kind.get('name_key')
        names = [v for k, v in current.items() if name_key and k.startswith(name_key + '.')]
        names += other_names
        taken += other_ids
        r = common.run_command(
            kind, 'detect', BERTH_CREATE='1' if o.create else '0', BERTH_DRY_RUN='1' if o.dry_run else '0',
            BERTH_WANTED=str(int(common.number('BERTH_RUN_SLOTS', 'run_slots', 1))),
            BERTH_CONFIGURED=' '.join(f'{c}:{i}' for c, i in configured), BERTH_TAKEN=' '.join(taken),
            BERTH_CLASSES=' '.join(list(classes) + [c for c in changes if '.' not in c]), BERTH_NAMES='\n'.join(names),
            BERTH_OLD=' '.join(v for k, v in old if k == kind['key']))
        if r is None:
            continue
        found = False
        for line in r.stdout.splitlines():
            what, *rest = line.split('\t')
            if what == 'say' and rest:
                print(rest[0])
            elif what == 'warn' and rest:
                warnings.append(rest[0])
            elif what == 'set' and len(rest) == 2 and '.' in rest[0]:
                changes[rest[0]] = rest[1]
            elif what == 'disposable' and rest:
                listed = changes.get('disposable', current.get('disposable', '')).split()
                changes['disposable'] = ' '.join(listed + [c for c in rest[:1] if c not in listed])
            elif what == 'resource' and len(rest) == 2:
                cls, ident = rest
                if cls in classes or cls in ('disposable', 'disabled') or not common.CLASS_PATTERN.fullmatch(cls) \
                        or not common.ID_PATTERN.fullmatch(ident):
                    continue  # what you configured is not touched
                changes[cls] = ' '.join(changes.get(cls, '').split() + [ident])
                found = True
        if r.returncode != 0:
            sys.exit(f"berth: {kind['key']}: {r.stderr.strip() or 'detection failed'}")
        if found and kind.get('shared_note'):
            notes.append(kind['shared_note'])


def main():
    ap = argparse.ArgumentParser(prog='berth setup', description='Detect or create simulators and write the configuration.')
    ap.add_argument('--create', action='store_true', help='create the missing simulators, just for the queue')
    ap.add_argument('--old-ios', action='append', default=[], metavar='X.Y', help='the same as --old ios=X.Y')
    ap.add_argument('--old', action='append', default=[], metavar='KIND=VERSION', help='disposable class on an old version')
    ap.add_argument('--reset', action='store_true', help='start the resources over')
    ap.add_argument('--dry-run', action='store_true', help='write and create nothing')
    o = ap.parse_args()

    current = {} if o.reset else configfiles.resource_values()
    classes = {} if o.reset else common.resources()
    old = [x.partition('=')[::2] for x in o.old] + [('ios', v) for v in o.old_ios]
    changes, warnings, notes = {}, [], []
    detect(o, current, classes, old, changes, warnings, notes)

    for w in warnings:
        print('warning:', w)
    if not changes:
        print('resources: nothing to add')
    for note in notes:
        print(note)
    if o.dry_run:
        for k, v in changes.items():
            print(f'would write: {k}={v}')
        return

    if not os.path.exists(common.config_file()):
        configfiles.write_text(common.config_file(), config_template())
        print('wrote', common.config_file())
    if o.reset and os.path.exists(common.RESOURCES):
        previous = common.RESOURCES + '.previous'
        if os.path.exists(previous):  # an older one is numbered, never overwritten
            n = 1
            while os.path.exists(f'{previous}.{n}'):
                n += 1
            os.replace(previous, f'{previous}.{n}')
        shutil.move(common.RESOURCES, previous)
        print('previous file at', common.RESOURCES + '.previous')
    if changes or not os.path.exists(common.RESOURCES):
        configfiles.change_resources(changes)
        print('wrote', common.RESOURCES)


if __name__ == '__main__':
    try:
        with configfiles.locked():
            main()
    except KeyboardInterrupt:
        sys.exit(130)
