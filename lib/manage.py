#!/usr/bin/env python3
"""berth config, berth resource and berth rule: change slots, resources and rules without editing files."""
import argparse, contextlib, fnmatch, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common, configfiles

# key -> (what it is, default, minimum if it is a number)
KEYS = {
    'build_slots': ('builds at the same time', None, 1),
    'run_slots': ('tests and executions at the same time', None, 1),
    'jobs': ('cores per build', None, 1),
    'timeout_min': ('minutes before a job is stopped', '60', 1),
    'kill_after_s': ('seconds a stopped job has to end before it is killed', '10', 1),
    'command_timeout_s': ('seconds a device command, or your before./after. one, has to return', '300', 1),
    'disk_risk_gb': ('free GB below which the disk is at risk', '20', 0),
    'disk_target_gb': ('free GB at which cleanup stops', 'twice the risk', 0),
    'disk_critical_gb': ('free GB below which cleanup also deletes download caches', 'half the risk', 0),
    'port': ('dashboard port', '8770', 1),
    'jobs_use': ('project that berth commands inside jobs go to', 'the same one', None),
    'notify': ('screen notifications (1 or 0)', '1', 0),
    'wait_for_ide': ('a build waits for your open IDE to finish compiling (1 or 0)', '1', 0),
    'lock_options': ('options whose folder one command at a time may use', 'the ones in the tool rules', None),
    'disabled_rules': ('tool rules that are off', '', None),
    'disabled_devices': ('device kinds that are off', '', None),
    'disabled_cleanup': ('cleanup rules that are off', '', None),
    'disabled_events': ('event commands that are off', '', None),
    'remote_min_disk_gb': ('free GB another machine needs before receiving a copy', '10', 0),
    'cleanup': ('automatic cleanup when the disk is at risk (1 or 0)', '0', 0),
    'cleanup_root': ('project folders where cleanup looks for .build (separated by :)', '', None),
    'cleanup_idle_hours': ('hours without writes before cleanup considers a folder idle', '3', 0),
}
RENAMED = {'wait_for_xcode': 'wait_for_ide'}  # old name -> new; old files keep working
COMPUTED = {'build_slots': 'BERTH_BUILD_SLOTS', 'run_slots': 'BERTH_RUN_SLOTS', 'jobs': 'BERTH_JOBS'}


def fail(text):
    sys.exit(f'berth: {text}')


def config(args):
    ap = argparse.ArgumentParser(prog='berth config')
    ap.add_argument('action', nargs='?', default='list', choices=['list', 'set', 'unset'])
    ap.add_argument('key', nargs='?')
    ap.add_argument('value', nargs='?')
    o = ap.parse_args(args)
    stored = common.pairs(common.config_file())
    for old, new in RENAMED.items():
        if old in stored:
            stored.setdefault(new, stored[old])
    o.key = RENAMED.get(o.key, o.key)
    drop = {old: None for old, new in RENAMED.items() if new == o.key}
    if o.action == 'list':
        for k, (what, default, _) in KEYS.items():
            value = stored.get(k) or (os.environ.get(COMPUTED[k]) if k in COMPUTED else default)
            source = 'yours' if stored.get(k) else 'default'
            print(f'{k} = {value}  ({source}) · {what}')
        print('file:', common.config_file())
        return
    if o.key not in KEYS:
        fail(f'unknown key: {o.key}. Valid: {", ".join(KEYS)}')
    if o.action == 'unset':
        configfiles.change_config({o.key: None, **drop})
        return print(f'{o.key} is back to the default')
    if o.value is None:
        fail(f'give the value: berth config set {o.key} <value>')
    minimum = KEYS[o.key][2]
    if minimum is not None and (not o.value.isdigit() or int(o.value) < minimum):
        fail(f'{o.key} must be a whole number, at least {minimum}')
    if '\n' in o.value:
        fail('the value cannot contain a line break')
    if o.key == 'jobs_use':
        import projects
        if o.value not in projects.names():
            fail(f'unknown project: {o.value} (berth project list)')
    if o.key == 'port' and int(o.value) > 65535:
        fail('port must be at most 65535')  # B5
    configfiles.change_config({o.key: o.value, **drop})
    print(f'{o.key} = {o.value}')


def list_resources():
    all_resources, off = common.resources(), common.disabled()
    if not all_resources:
        return print('no resources configured. Start with: berth setup')
    values = configfiles.resource_values()
    disposable = values.get('disposable', '').split()
    for cls, ids in all_resources.items():
        group = values.get('group.' + cls)
        print(cls + (' (disposable: erased on every use)' if cls in disposable else '') + (f'  · group: {group}' if group else ''))
        for i in ids:
            extra = f"  AVD {values['avd.' + i]}" if 'avd.' + i in values else ''
            print(f'  {i}{extra}' + ('  [off]' if i in off else ''))


def targets(name):
    """The ids of a class, or the id itself."""
    all_resources = common.resources()
    if name in all_resources:
        return all_resources[name]
    if any(name in ids for ids in all_resources.values()):
        return [name]
    fail(f'no class or id "{name}" (see: berth resource list)')


def set_group(cls, group):
    """The heading the class is listed under; an empty name takes it out of its group."""
    group = group.strip()
    if '\n' in group or '\r' in group:
        fail('the group name cannot contain a line break')
    configfiles.change_resources({'group.' + cls: group})
    print(f'{cls}: group {group}' if group else f'{cls}: no group')


def created(cls, version, kind_name):
    """A new device for the class, made by the first kind that creates such classes."""
    kind = next((k for k in common.device_kinds() if k.get('create') and (not kind_name or k['key'] == kind_name)
                 and any(fnmatch.fnmatchcase(cls, p) for p in k.get('creates', '').split())), None)
    if not kind:
        fail(f'no device kind knows how to create a {cls}' + (f' ({kind_name})' if kind_name else ''))
    r = common.run_command(kind, 'create', BERTH_CLASS=cls, BERTH_VERSION=version or '')
    found = []
    for line in r.stdout.splitlines():
        what, *rest = line.split('\t')
        if what == 'say' and rest:
            print(rest[0])
        elif what == 'resource' and len(rest) == 2 and common.ID_PATTERN.fullmatch(rest[1]):
            found.append(rest[1])
    if r.returncode != 0 or not found:
        fail(r.stderr.strip() or f"{kind['key']}: nothing was created")
    return found


def add(cls, ids, create, version, kind_name, group):
    if not common.CLASS_PATTERN.fullmatch(cls) or cls in ('disposable', 'disabled'):
        fail(f'invalid class name: {cls} (letters, numbers, - and _)')
    all_resources = common.resources()
    if group is not None and cls in all_resources and not ids and not create:
        return set_group(cls, group)
    used = {i: c for c, listed in all_resources.items() for i in listed}
    for i in ids:
        if not common.ID_PATTERN.fullmatch(i):
            fail(f'invalid id: {i} (no spaces or slashes; . _ : - are fine)')
        if i in used:
            fail(f'{i} is already in class {used[i]}')
    if create:
        ids = ids + created(cls, version, kind_name)
    if not ids:
        fail('give the id (udid, emulator-NNNN, port...) or use --create')
    configfiles.change_resources({cls: ' '.join(all_resources.get(cls, []) + ids)})
    print(f'{cls}: ' + ' '.join(all_resources.get(cls, []) + ids))
    if group is not None:
        set_group(cls, group)


def remove(name):
    """Takes it out of the configuration. The simulator itself is not deleted."""
    gone = set(targets(name))
    changes = {}
    values = configfiles.resource_values()
    for cls, ids in common.resources().items():
        if gone & set(ids):
            left = [i for i in ids if i not in gone]
            changes[cls] = ' '.join(left)
            if not left:
                for key in ('before.' + cls, 'after.' + cls, 'group.' + cls):
                    changes[key] = None
                changes['disposable'] = ' '.join(c for c in values.get('disposable', '').split() if c != cls)
    for i in gone:
        changes['avd.' + i] = None
    changes['disabled'] = ' '.join(i for i in values.get('disabled', '').split() if i not in gone)
    configfiles.change_resources(changes)
    print('removed from the queue: ' + ' '.join(sorted(gone)) + ' (nothing was deleted from the computer)')


def switch(name, on):
    chosen = targets(name)
    off = configfiles.resource_values().get('disabled', '').split()
    off = [i for i in off if i not in chosen] + ([] if on else chosen)
    configfiles.change_resources({'disabled': ' '.join(off)})
    print(('on: ' if on else 'off: ') + ' '.join(chosen))


def resource(args):
    ap = argparse.ArgumentParser(prog='berth resource')
    ap.add_argument('action', nargs='?', default='list', choices=['list', 'add', 'off', 'on', 'rm'])
    ap.add_argument('name', nargs='?', help='class or id')
    ap.add_argument('ids', nargs='*')
    ap.add_argument('--create', action='store_true', help='create a new device for the class')
    ap.add_argument('--version', '--ios', help='system version of the device to create')
    ap.add_argument('--kind', help='device kind to create it with')
    ap.add_argument('--group', help='heading for the class in status and on the dashboard ("" removes it)')
    o = ap.parse_intermixed_args(args)
    if o.group is not None and o.action != 'add':
        fail('--group goes with: berth resource add <class>')
    if o.action == 'list':
        return list_resources()
    if not o.name:
        fail(f'give the class or id: berth resource {o.action} <name>')
    if o.action == 'add':
        add(o.name, o.ids, o.create, o.version, o.kind, o.group)
    elif o.action == 'rm':
        remove(o.name)
    else:
        switch(o.name, o.action == 'on')


def rule(args):
    ap = argparse.ArgumentParser(prog='berth rule')
    ap.add_argument('action', nargs='?', default='list', choices=['list', 'off', 'on'])
    ap.add_argument('name', nargs='?')
    o = ap.parse_args(args)
    off = common.disabled_rules()
    found = common.rules()
    if o.action == 'list':
        for name, path, own in found:
            r = common.pairs(path)
            detail = ' '.join(filter(None, [r.get('programs'), r.get('actions') and f"({r['actions']})", r.get('lane') and '→ ' + r['lane'],
                                             r.get('forbidden') == '1' and 'refused', r.get('guard') and '[hook]']))
            print(f"{name}{' (yours)' if own else ''}{' [off]' if name in off else ''}: {detail}")
        print('your rules:', os.path.join(common.CONF, 'rules'))
        return
    names = [name for name, _, _ in found]
    if o.name not in names:
        fail(f'unknown rule: {o.name}. Valid: {", ".join(names)}')
    off = [n for n in off if n != o.name] + ([o.name] if o.action == 'off' else [])
    configfiles.change_config({'disabled_rules': ' '.join(off) or None})
    print(f"{o.name}: {'off' if o.action == 'off' else 'on'}")


if __name__ == '__main__':
    command, rest = sys.argv[1], sys.argv[2:]
    try:
        writes = rest[:1] not in ([], ['list'])
        with configfiles.locked() if writes else contextlib.nullcontext():
            {'config': config, 'resource': resource, 'rule': rule}[command](rest)
    except KeyboardInterrupt:
        sys.exit(130)
