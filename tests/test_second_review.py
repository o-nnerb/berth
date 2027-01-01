"""Locks the watchdog must leave alone, the dashboard across versions and its key, and smaller leftovers."""
import glob, json, os, pty, select, signal, socket, subprocess, sys, time, unittest, urllib.error, urllib.request

from harness import ROOT, Sandbox



ONE = {'BERTH_BUILD_SLOTS': '1', 'BERTH_RUN_SLOTS': '1'}


class Locks(Sandbox):
    def watchdog(self):
        code = 'import sys; sys.path.insert(0, sys.argv[1]); import watchdog; [watchdog.check() for _ in "123"]'
        subprocess.run([sys.executable, '-B', '-c', code, f'{ROOT}/lib'], env=self.env, check=True, capture_output=True)

    def test_a_running_cleanup_keeps_its_lock(self):
        folder = self.folder('home/work/DD')
        with open(f'{folder}/big', 'wb') as f:
            f.write(b'x' * 120 * 1024 * 1024)
        os.utime(f'{folder}/big', (1, 1)), os.utime(folder, (1, 1))
        self.put('conf/cleanup/x.conf', f'path={folder}\nlock=folder\n')
        self.fake("du", "echo measuring >> $DIARY\nwhile [ ! -e \"$GATES/du\" ]; do sleep 0.05; done\nexec /usr/bin/du \"$@\"\n")
        off = ' '.join(f[:-5] for f in os.listdir(f'{ROOT}/share/cleanup'))
        self.launch('clean', 'cleanup', '--delete', BERTH_DISK_FREE_GB='1', BERTH_DISABLED_CLEANUP=off)
        self.wait_for(lambda: 'measuring' in self.get('diary'), 'the cleanup to hold the folder')
        lock, = glob.glob(f'{self.env["BERTH_STATE"]}/dir-*.lock')
        self.watchdog()
        self.assertTrue(os.path.exists(lock))
        self.open_gate('du')
        self.wait_for(lambda: not os.path.exists(f'{lock[:-5]}.owner'), 'the cleanup to sign off')

    def test_the_before_command_of_a_killed_berth_keeps_the_resource(self):
        self.put("conf/resources", "port=3000\nbefore.port=echo before >> $DIARY; while [ ! -e $GATES/x ]; do sleep 0.05; done\n")
        p = self.launch('a', 'run', '--sim', 'port', '--', 'true')
        self.wait_for(lambda: 'before' in self.get('diary'), 'before.')
        os.kill(p.pid, signal.SIGKILL), p.wait()
        self.watchdog()
        self.assertTrue(os.path.exists(f'{self.env["BERTH_STATE"]}/dev-3000.lock'))
        self.open_gate('x')

    def test_waits_of_requests_that_are_gone(self):
        self.put('state/waits/wait.999999', 'default other\n')
        self.watchdog()
        self.assertFalse(os.path.exists(f'{self.tmp}/state/waits/wait.999999'))


class Cancel(Sandbox):
    def test_a_signal_just_before_the_job_starts_still_stops_it(self):
        # with a reservation, berth runs grep between setting its traps and starting the job: slow it there
        self.berth('reserve', 'iphone', 'a', **ONE)
        self.addCleanup(self.berth, 'release', 'a', **ONE)
        self.fake('grep', 'case "$*" in *" pid="*) echo window >> $DIARY; sleep 2 ;; esac\nexec /usr/bin/grep "$@"\n')
        p = self.launch('a', 'run', '--', 'sh', '-c', 'sleep 20; echo finished >> $DIARY', **ONE)
        self.wait_for(lambda: 'window' in self.get('diary'), 'berth to be about to start the job')
        p.terminate()
        self.assertEqual(p.wait(timeout=15), 143)
        self.assertNotIn('finished', self.get('diary'))


class Dashboard(Sandbox):
    def setUp(self):
        super().setUp()
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.env['BERTH_PORT'] = str(self.port)
        self.addCleanup(lambda: self.berth('dashboard', '--stop'))

    def get_url(self, path):
        with urllib.request.urlopen(f'http://localhost:{self.port}/{path}', timeout=10) as r:
            return r.geturl(), r.read().decode()

    def test_an_empty_key_file_is_replaced_not_trusted(self):
        self.put('state/dashboard.key', '')
        os.chmod(f'{self.tmp}/state', 0o700)
        self.berth('dashboard', '--no-open')
        self.assertTrue(self.get('state/dashboard.key'))
        with self.assertRaises(urllib.error.HTTPError):
            self.get_url('state')

    def test_one_from_another_version_is_replaced(self):
        old = f'{self.tmp}/old'
        subprocess.run(['cp', '-R', f'{ROOT}/bin', f'{ROOT}/lib', f'{ROOT}/share', self.folder('old')], check=True)
        with open(f'{old}/lib/dashboard.py', 'a') as f:
            f.write('\n# an earlier release\n')
        self.berth('dashboard', '--no-open', command=f'{old}/bin/berth')
        first = json.loads(self.get_url('whoami')[1])
        self.berth('dashboard', '--no-open')
        second = json.loads(self.get_url('whoami')[1])
        self.assertNotEqual((first['pid'], first['code']), (second['pid'], second['code']))

    def test_the_browser_gets_an_address_that_works_once(self):
        self.fake('browser', 'echo "$1" >> "$FAKES/address"\n')
        self.berth('dashboard', BROWSER=f'{self.bin}/browser %s')
        self.wait_for(lambda: self.get('fakes/address').strip(), 'the browser to open')
        address, key = self.get('fakes/address').strip(), self.get('state/dashboard.key')
        self.assertNotIn(key, address)
        path = address.split(f':{self.port}/')[1]
        self.assertIn(f'?key={key}', self.get_url(path)[0])
        with self.assertRaises(urllib.error.HTTPError):
            self.get_url(path)


class Hook(Sandbox):
    def ask(self, command):
        event = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}})
        return self.berth('hook', 'pre-tool-use', stdin=event)

    def test_shell_options_heredocs_and_questions(self):
        for command in ('bash -o pipefail -c "swift build"', 'bash -euo pipefail -c "swift build"',
                        'echo $((1 << N))\nswift build', 'grep "<<EOF" f\nswift build', "grep '<<EOF' f\nswift build"):
            self.assertIn('deny', self.ask(command), command)
        for command in ('cat <<\\EOF\nswift build\nEOF', 'cat <<"EOF"\nswift build\nEOF', 'command -v swift build'):
            self.assertEqual(self.ask(command), '', command)


class Small(Sandbox):
    def test_reserving_without_a_name_is_refused(self):
        self.assertIn('give your name', self.berth('reserve', 'iphone', rc=1))
        for command in ('renew', 'release'):
            self.assertIn('give the name', self.berth(command, rc=1))

    def test_dev_tty_fails_instead_of_suspending(self):
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.tmp)
            os.execve(f'{ROOT}/bin/berth', ['berth', 'build', '--', 'bash', '-c',
                      'read -r x </dev/tty; echo "rc:$?" >> $DIARY'], self.env)
        self.addCleanup(os.close, fd)

        def drained():
            try:
                if select.select([fd], [], [], 0)[0]:  # never block: a suspended job writes nothing
                    os.read(fd, 4096)
            except OSError:
                pass
            return 'rc:' in self.get('diary')
        try:
            self.wait_for(drained, 'the read to fail')
        finally:
            # a job left suspended (the defect) would keep berth waiting: kill its group first
            for note in glob.glob(f'{self.env["BERTH_STATE"]}/job.*'):
                with open(note) as f:
                    try:
                        os.killpg(int(f.read()), signal.SIGKILL)
                    except (OSError, ValueError):
                        pass
            os.kill(pid, signal.SIGTERM), os.waitpid(pid, 0)

    def test_the_state_folder_is_private_when_made_for_a_wait(self):
        for name in 'xy':
            self.berth('project', 'add', name)
            self.put(f'conf/projects/{name}/config', 'build_slots=1\n')
        subprocess.run(['rm', '-rf', f'{self.tmp}/state'], check=True)
        self.launch('a', '--project', 'x', 'build', '--', *self.job('a')), self.wait_start('a')
        self.launch('b', '--project', 'y', 'build', '--', f'{ROOT}/bin/berth', '--project', 'x', 'build', '--', 'true')
        self.wait_for(lambda: os.path.isdir(f'{self.tmp}/state/waits'), 'the wait between projects')
        self.assertEqual(os.stat(f'{self.tmp}/state').st_mode & 0o777, 0o700)
        self.open_gate('a')


if __name__ == '__main__':
    unittest.main()
