"""Isolated environment for the tests: state, configuration, HOME, simctl, adb, emulator, ssh and rsync are
all fake. No test touches a real simulator, emulator, queue or remote machine."""
import glob, json, os, shutil, signal, subprocess, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def udid(n):
    return f'00000000-0000-0000-0000-{n:012d}'


IPHONE1, IPHONE2, IPAD, OLD = udid(1), udid(2), udid(3), udid(4)

FAKE_SIMCTL = """#!/bin/bash
echo "$*" >> "$FAKES/xcrun.log"
case "$2" in
  list) cat "$FAKES/simctl.json" 2>/dev/null || echo '{"devices":{},"runtimes":[],"devicetypes":[]}' ;;
  create) n=$(($(grep -c '^simctl create' "$FAKES/xcrun.log") + 100)); printf '00000000-0000-0000-0000-%012d\\n' $n ;;
esac
"""


def executable(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)
    os.chmod(path, 0o755)


class Sandbox(unittest.TestCase):
    RESOURCES = f'iphone={IPHONE1} {IPHONE2}\nipad={IPAD}\n'

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='berth-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fakes, self.bin, self.gates = self.folder('fakes'), self.folder('fake-bin'), self.folder('gates')
        self.diary = os.path.join(self.tmp, 'diary')
        executable(f'{self.bin}/xcrun', FAKE_SIMCTL)
        executable(f'{self.bin}/osascript', '#!/bin/sh\n:\n')
        executable(f'{self.bin}/caffeinate', '#!/bin/sh\n:\n')
        executable(f'{self.tmp}/sdk/platform-tools/adb', '#!/bin/sh\necho "$*" >> "$FAKES/adb.log"\n')
        executable(f'{self.tmp}/sdk/emulator/emulator', '#!/bin/sh\ncat "$FAKES/avds" 2>/dev/null\n')
        self.env = {
            'PATH': f'{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': self.folder('home'), 'TMPDIR': self.folder('tmpdir'),
            'LANG': 'de_DE.UTF-8', 'PERL_BADLANG': '0', 'FAKES': self.fakes, 'ANDROID_HOME': f'{self.tmp}/sdk',
            'BERTH_STATE': f'{self.tmp}/state', 'BERTH_CODE': f'{self.tmp}/code', 'BERTH_CONFIG': f'{self.tmp}/conf', 'BERTH_RESOURCES': f'{self.tmp}/conf/resources',
            'BERTH_WATCHDOG': '0', 'BERTH_WAIT_FOR_XCODE': '0', 'BERTH_POLL': '0.1', 'BERTH_DISK_FREE_GB': '100',
            'BERTH_CORES': '10', 'BERTH_MEMORY_GB': '32',  # 2 build slots, 2 run slots, 5 jobs
            'DIARY': self.diary, 'GATES': self.gates,
        }
        if os.environ.get('COVERAGE_BASH_DIR'):  # the coverage job in CI traces berth's bash
            self.env.update({k: os.environ[k] for k in ('COVERAGE_BASH_DIR', 'BASH_ENV')})
        self.put('conf/resources', self.RESOURCES)
        self.processes = []
        self.addCleanup(self.finish)

    # -------- files

    def folder(self, name):
        p = os.path.join(self.tmp, name)
        os.makedirs(p, exist_ok=True)
        return p

    def put(self, name, text):
        p = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(text)
        return p

    def get(self, name):
        try:
            with open(os.path.join(self.tmp, name)) as f:
                return f.read()
        except OSError:
            return ''

    def fake(self, name, text='echo "$0 $*" >> "$DIARY"\n'):
        executable(f'{self.bin}/{name}', '#!/bin/bash\n' + text)

    # -------- commands

    def berth(self, *args, rc=0, cwd=None, command=None, stdin='', **env):
        """Runs to the end and returns the output (stdout + stderr)."""
        r = subprocess.run([command or f'{ROOT}/bin/berth', *args], env={**self.env, **env}, cwd=cwd or self.tmp,
                           input=stdin, capture_output=True, text=True, timeout=60)
        out = r.stdout + r.stderr
        if rc is not None:
            self.assertEqual(r.returncode, rc, f'{args}: {out}')
        return out

    def launch(self, owner, *args, command=None, cwd=None, **env):
        """Leaves it running in the background."""
        with open(os.path.join(self.tmp, f'{owner}.out'), 'w') as out:
            p = subprocess.Popen([command or f'{ROOT}/bin/berth', *args], env={**self.env, 'BERTH_OWNER': owner, **env},
                                 cwd=cwd or self.tmp, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True,
                                 # a shell gives what it starts with & an ignored SIGINT, which bash cannot trap
                                 preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.processes.append(p)
        return p

    def job(self, name, *extra):
        """A command that notes its start and waits for its gate to open (30 s at most)."""
        text = (f'echo "start {name} ${{BERTH_UDID:-}}" >> "$DIARY"; i=0; '
                f'while [ ! -e "$GATES/{name}" ] && [ ! -e "$GATES/all" ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done; '
                f'echo "end {name}" >> "$DIARY"')
        return ['bash', '-c', text, *extra]

    def open_gate(self, name):
        self.put(f'gates/{name}', '')

    # -------- waits

    def wait_for(self, condition, what, limit=60):
        end = time.time() + limit
        while time.time() < end:
            if condition():
                return
            time.sleep(0.05)
        outputs = {os.path.basename(f): self.get(os.path.basename(f)) for f in glob.glob(f'{self.tmp}/*.out')}
        logs = glob.glob(f'{self.env["BERTH_STATE"]}/guardian.*.log')  # what a reservation's process said
        outputs.update({os.path.basename(f): self.get(os.path.relpath(f, self.tmp)) for f in logs})
        self.fail(f'did not happen: {what}\ndiary:\n{self.get("diary")}\noutputs: {outputs}')

    def started(self):
        return [line.split()[1] for line in self.get('diary').splitlines() if line.startswith('start ')]

    def resource_of(self, name):
        for line in self.get('diary').splitlines():
            c = line.split()
            if c[:2] == ['start', name]:
                return c[2] if len(c) > 2 else ''

    def wait_start(self, name):
        self.wait_for(lambda: name in self.started(), f'{name} to start')

    def wait_queued(self, owner):
        def found():
            return any(self.get(f).split()[:1] == [owner] for f in glob.glob(f'{self.env["BERTH_STATE"]}/*.ticket.*'))
        self.wait_for(found, f'{owner} to join the queue')

    def still_waiting(self, name, seconds=0.8):
        time.sleep(seconds)
        self.assertNotIn(name, self.started())

    def finish(self):
        self.put('gates/all', '')
        for f in glob.glob(f'{self.env["BERTH_STATE"]}/active.*'):
            os.remove(f)
        for p in self.processes:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)  # only what the test itself launched
                p.wait()
                self.fail(f'a test process did not end by itself: {p.args}')
        time.sleep(0.3)  # reservation guardians exit after their mark is gone


def simctl_json(devices_=()):
    """A pretend machine: iOS 27.3 (with Duo) and 18.6. devices_: (runtime, udid, name, model)."""
    def kind(ident, name, family):
        return {'identifier': ident, 'name': name, 'productFamily': family}
    kinds = [kind('t.17pro', 'iPhone 17 Pro', 'iPhone'), kind('t.18pro', 'iPhone 18 Pro', 'iPhone'),
             kind('t.duo', 'iPhone Duo', 'iPhone'), kind('t.air11', 'iPad Air 11-inch (M4)', 'iPad'),
             kind('t.air11m2', 'iPad Air 11-inch (M2)', 'iPad')]

    def rt(version, supported):
        return {'identifier': 'com.apple.CoreSimulator.SimRuntime.iOS-' + version.replace('.', '-'), 'version': version,
                'isAvailable': True, 'supportedDeviceTypes': supported}
    runtimes = [rt('18.6', [kinds[0], kinds[3]]), rt('27.3', kinds)]
    devices = {r['identifier']: [] for r in runtimes}
    for version, u, name, model in devices_:
        devices['com.apple.CoreSimulator.SimRuntime.iOS-' + version.replace('.', '-')].append(
            {'udid': u, 'name': name, 'deviceTypeIdentifier': model, 'isAvailable': True, 'state': 'Shutdown'})
    return json.dumps({'devicetypes': kinds, 'runtimes': runtimes, 'devices': devices})
