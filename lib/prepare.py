#!/usr/bin/env python3
"""berth setup: detect (or create, with --create) simulators and write the configuration. Deletes nothing.

  berth setup                    use the simulators and AVDs that already exist
  berth setup --create           create simulators just for the queue (berth-<class>-N) where missing
  berth setup --old-ios 18.6     class iphone18, disposable (only with a simulator berth created)
  berth setup --reset            start the resources over (the previous file is kept)
  berth setup --dry-run          show what it would do, without writing or creating
"""
import argparse, os, shutil, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common, configfiles, devices


def config_template():
    v = os.environ.get
    return f"""# Berth configuration. A commented line = default (the value shown is this machine's).
# You can also change them with: berth config set <key> <value>
# build_slots={v('BERTH_BUILD_SLOTS', '1')}
# run_slots={v('BERTH_RUN_SLOTS', '1')}
# jobs={v('BERTH_JOBS', '4')}
# timeout_min=60
# disk_risk_gb=20
# port=8770
# notify=1
# wait_for_xcode=1
# lock_options=-derivedDataPath
# disabled_rules=
# disabled_devices=
# disabled_cleanup=
# remote_min_disk_gb=10
# cleanup=0
# cleanup_root=
"""


def main():
    ap = argparse.ArgumentParser(prog='berth setup', description='Detect or create simulators and write the configuration.')
    ap.add_argument('--create', action='store_true', help='create the missing simulators, just for the queue')
    ap.add_argument('--old-ios', action='append', default=[], metavar='X.Y', help='disposable class on an old iOS')
    ap.add_argument('--reset', action='store_true', help='start the resources over')
    ap.add_argument('--dry-run', action='store_true', help='write and create nothing')
    o = ap.parse_args()

    current = {} if o.reset else configfiles.resource_values()
    classes = {} if o.reset else common.resources()
    taken = {i for ids in classes.values() for i in ids}
    changes, warnings = {}, []
    wanted = int(common.number('BERTH_RUN_SLOTS', 'run_slots', 1))

    data = devices.simctl()
    if data is None and not common.MAC and not shutil.which('xcrun'):
        pass  # no iOS simulators outside macOS: nothing to warn about
    elif data is None:
        warnings.append('simctl did not answer: no iOS simulators (is Xcode installed?)')
    else:
        existing = {d['udid'] for g in data['devices'].values() for d in g}
        for cls, ids in classes.items():
            gone = [i for i in ids if len(i) == 36 and i.count('-') == 4 and i not in existing]
            if gone:
                warnings.append(f'{cls}: simulator that no longer exists ({" ".join(gone)}); remove it with: berth resource rm <id>')

        rt = devices.runtime(data)
        requests = [('iphone', 'iphone', wanted, rt), ('ipad', 'ipad', 1, rt), ('duo', 'duo', 1, rt)] if rt else []
        if not rt:
            warnings.append('no iOS runtime installed')
        old = []
        for prefix in o.old_ios:
            found = devices.runtime(data, prefix)
            if not found:
                warnings.append(f'iOS {prefix} is not installed')
                continue
            cls = f"iphone{devices.version(found['version'])[0]}"
            old.append(cls)
            requests.append((cls, 'iphone', 1, found))

        for cls, fam, n, r in requests:
            if cls in classes:
                if cls in old:
                    old.remove(cls)
                    warnings.append(f'{cls} already exists and was left as it was (disposable or not)')
                continue
            model = devices.preferred(r.get('supportedDeviceTypes', []), fam)
            if not model:
                continue  # this iOS does not have the family (e.g. no iPhone Duo)
            # a disposable one is erased on every use: only a simulator berth created may get in
            found = devices.pick(data, r, cls, fam, n, o.create or cls in old, taken)
            ids = [d['udid'] for d in found]
            for d in found:
                print(f"{cls}: using simulator '{d['name']}' (iOS {r['version']})")
            if len(ids) < n and o.create:
                for name in devices.free_names(data, cls, n - len(ids)):
                    if o.dry_run:
                        print(f"{cls}: would create '{name}' ({model['name']}, iOS {r['version']})")
                        continue
                    ids.append(devices.create(name, model, r))
                    print(f"{cls}: created '{name}' ({model['name']}, iOS {r['version']})")
            elif len(ids) < n:
                warnings.append(f"{cls}: {n - len(ids)} simulator(s) missing for iOS {r['version']}; use --create")
            if ids:
                changes[cls] = ' '.join(ids)
                taken.update(ids)
        disposable = current.get('disposable', '').split()
        new = [c for c in old if c in changes]
        if new:
            changes['disposable'] = ' '.join(disposable + [c for c in new if c not in disposable])

    for avd in devices.avds():
        if avd in current.values():
            continue
        cls = devices.avd_class(avd)
        ids = changes.get(cls, '').split()
        if cls in classes or len(ids) >= (wanted if cls == 'android' else 1):
            continue
        serial = f'emulator-{devices.free_port(taken)}'
        taken.add(serial)
        changes[cls] = ' '.join(ids + [serial])
        changes[f'avd.{serial}'] = avd
        print(f"{cls}: using AVD '{avd}' on {serial}")

    for w in warnings:
        print('warning:', w)
    if not changes:
        print('resources: nothing to add')
    if any(c in changes for c in ('iphone', 'ipad', 'duo')):
        print('Shared simulators go back to light mode and the default text size, and are shut down after use.')
    if o.dry_run:
        for k, v in changes.items():
            print(f'would write: {k}={v}')
        return

    if not os.path.exists(common.config_file()):
        configfiles.write_text(common.config_file(), config_template())
        print('wrote', common.config_file())
    if o.reset and os.path.exists(common.RESOURCES):
        shutil.move(common.RESOURCES, common.RESOURCES + '.previous')
        print('previous file at', common.RESOURCES + '.previous')
    if changes or not os.path.exists(common.RESOURCES):
        configfiles.change_resources(changes)
        print('wrote', common.RESOURCES)


if __name__ == '__main__':
    try:
        main()
    except devices.Failure as e:
        sys.exit(f'berth: {e}')
