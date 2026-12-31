"""Android virtual devices found by `berth setup`, run by share/devices/android.conf with $sdk set.
It does not create them. Answers one line per fact: resource <class> <id> | set <key> <value> | say <text>
"""
import os, subprocess


def out(*fields):
    print(*fields, sep='\t')


def avds():
    try:
        r = subprocess.run([os.path.join(os.environ['sdk'], 'emulator', 'emulator'), '-list-avds'], capture_output=True, text=True)
    except OSError:
        return []
    return [x.strip() for x in r.stdout.splitlines() if x.strip() and ' ' not in x.strip() and '|' not in x]


def avd_class(name):
    n = name.lower()
    return 'fold' if 'fold' in n else 'tablet' if 'tablet' in n else 'android'


def main():
    env = os.environ
    wanted, taken = int(env['BERTH_WANTED']), set(env['BERTH_TAKEN'].split())
    classes, known = set(env['BERTH_CLASSES'].split()), set(env['BERTH_NAMES'].splitlines())
    count = {}
    for avd in avds():
        cls = avd_class(avd)
        if avd in known or cls in classes or count.get(cls, 0) >= (wanted if cls == 'android' else 1):
            continue
        port = 5554
        while f'emulator-{port}' in taken:
            port += 2
        serial = f'emulator-{port}'
        taken.add(serial)
        count[cls] = count.get(cls, 0) + 1
        out('resource', cls, serial)
        out('set', f'avd.{serial}', avd)
        out('say', f"{cls}: using AVD '{avd}' on {serial}")


if __name__ == '__main__':
    main()
