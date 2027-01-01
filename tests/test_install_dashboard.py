"""Installed the way brew does it (command through a link), the state folder and the dashboard."""
import json, os, shutil, socket, stat, subprocess, sys, threading, time, unittest, urllib.request

from harness import IPHONE1, ROOT, Sandbox


class ThroughBrew(Sandbox):
    def install(self):
        keg = f'{self.tmp}/Cellar/berth/1.2.0'
        for name in ('bin', 'lib', 'share'):
            shutil.copytree(f'{ROOT}/{name}', f'{keg}/libexec/{name}')
        os.makedirs(f'{keg}/bin')
        os.symlink('../libexec/bin/berth', f'{keg}/bin/berth')
        os.makedirs(f'{self.tmp}/prefix/bin')
        os.symlink('../../Cellar/berth/1.2.0/bin/berth', f'{self.tmp}/prefix/bin/berth')
        return f'{self.tmp}/prefix/bin/berth'

    def copies(self):
        return sorted(n for n in os.listdir(f'{self.tmp}/code') if not n.startswith('.')) if os.path.isdir(f'{self.tmp}/code') else []

    def test_an_upgrade_does_not_take_the_files_of_who_is_in_the_queue(self):
        c, one = self.install(), {'BERTH_BUILD_SLOTS': '1', 'BERTH_CODE': f'{self.tmp}/code'}
        self.launch('a', 'build', '--', *self.job('a'), command=c, **one), self.wait_start('a')
        self.launch('b', 'build', '--', *self.job('b'), command=c, **one), self.wait_queued('b')
        self.assertEqual(len(self.copies()), 1)
        status = self.berth('status', command=c, **one)
        self.assertRegex(status, r'build: a pid=\d+ since=[\d:]+ v1\.2\.0')
        self.assertIn('waiting: b v1.2.0', status)
        shutil.rmtree(f'{self.tmp}/Cellar/berth/1.2.0/libexec')  # what brew upgrade does
        self.open_gate('a'), self.wait_start('b')
        self.open_gate('b')
        self.wait_for(lambda: 'end b' in self.get('diary'), 'b to end')

    def test_only_copies_that_nobody_uses_are_removed(self):
        for name, age in (('1.0.0-1', 5000), ('1.0.9-2', 4000), ('1.1.0-3', 3000)):
            os.utime(self.folder(f'code/{name}/lib'), (time.time() - age,) * 2)
            os.utime(f'{self.tmp}/code/{name}', (time.time() - age,) * 2)
        user = subprocess.Popen(
            ['/bin/sh', '-c', 'sleep 30; :', f'{self.tmp}/code/1.0.9-2/lib/x'])
        self.addCleanup(lambda: (user.kill(), user.wait()))
        code = 'import sys; sys.path.insert(0, sys.argv[1]); import watchdog; [watchdog.check() for _ in "123"]'
        self.folder('state')
        subprocess.run([sys.executable, '-B', '-c', code, f'{ROOT}/lib'], check=True, capture_output=True,
                       env={**self.env, 'BERTH_CODE': f'{self.tmp}/code'})
        self.assertEqual(self.copies(), ['1.0.9-2', '1.1.0-3'])  # one in use, and the newest

    def test_finds_its_files_through_the_link(self):
        c = self.install()
        self.assertIn('berth 1.2.0', self.berth('version', command=c))
        self.assertIn('build: free', self.berth('status', command=c))
        self.assertIn('berth build', self.berth('instructions', command=c))
        self.assertIn('xcodebuild', self.berth('rule', command=c))
        self.berth('config', command=c)

    def test_queue_and_reservation_work_through_the_link(self):
        c, one = self.install(), {'BERTH_BUILD_SLOTS': '1'}
        self.launch('a', 'build', '--', *self.job('a'), command=c, **one), self.wait_start('a')
        self.launch('b', 'build', '--', *self.job('b'), command=c, **one), self.wait_queued('b')
        self.assertIn('waiting: b', self.berth('status', command=c, **one))
        self.still_waiting('b')  # it only waits if it recognizes the process of a
        self.open_gate('a'), self.wait_start('b')
        self.assertIn(IPHONE1, self.berth('reserve', 'iphone', 's1', command=c))
        self.berth('release', 's1', command=c)


class State(Sandbox):
    def test_folder_for_this_user_only(self):
        self.berth('status')
        self.assertEqual(stat.S_IMODE(os.stat(f'{self.tmp}/state').st_mode), 0o700)

    def test_a_link_in_place_of_the_folder_is_refused(self):
        os.symlink(self.folder('someone-else'), f'{self.tmp}/state')
        self.assertIn('unsafe state', self.berth('build', '--', 'true', rc=2))


class Dashboard(Sandbox):
    def setUp(self):
        super().setUp()
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.env['BERTH_PORT'] = str(self.port)

    def get_json(self, path):
        with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/{path}', timeout=10) as r:
            return json.load(r)

    def up(self):
        try:
            return self.get_json('whoami')['app'] == 'berth'
        except (OSError, ValueError):
            return False

    def stop_it(self):
        self.berth('dashboard', '--stop')

    def test_starts_in_the_background_opens_and_stops(self):
        self.fake('browser', 'echo "opened $1" >> "$DIARY"\n')
        self.addCleanup(self.stop_it)
        out = self.berth('dashboard', BROWSER=f'{self.bin}/browser %s')
        self.assertIn(f'http://localhost:{self.port}/', out)
        self.wait_for(lambda: f'opened http://localhost:{self.port}/' in self.get('diary'), 'the browser to open')
        pid = self.get_json('whoami')['pid']
        self.berth('dashboard', '--no-open')
        self.assertEqual(self.get_json('whoami')['pid'], pid)  # the same one, not a second dashboard
        self.assertEqual(self.get('diary').count('opened'), 1)
        self.assertIn('dashboard stopped', self.berth('dashboard', '--stop'))
        self.wait_for(lambda: not self.up(), 'the dashboard to stop')
        self.assertIn('not running', self.berth('dashboard', '--stop'))

    def test_shows_slots_queue_and_resources(self):
        self.put('conf/resources', f'iphone={IPHONE1}\nport=3000 3001\ndisabled=3001\ntv=berth-tmp-tv\ngroup.tv=Living room\n')
        one = {'BERTH_BUILD_SLOTS': '1'}
        self.launch('a', 'build', '--', *self.job('a'), **one), self.wait_start('a')
        self.launch('b', 'build', '--', *self.job('b'), **one), self.wait_queued('b')
        dashboard = self.launch('dashboard', 'dashboard', '--foreground', **one)
        self.addCleanup(dashboard.terminate)
        self.wait_for(self.up, 'the dashboard to start')
        state = self.get_json('state?key=' + self.get('state/dashboard.key'))
        slots = {v['name']: v for v in state['slots']}
        self.assertEqual(slots['build']['owner'], 'a')
        self.assertEqual([x['who'] for x in slots['build']['waiting']], ['b'])
        self.assertEqual(slots['iphone']['group'], 'group:iOS simulators')
        self.assertEqual(slots['port']['group'], 'other')
        self.assertEqual(slots['tv']['group'], 'group:Living room')
        self.assertIn('port#2 · off', slots)
        dashboard.terminate()

    def test_the_state_needs_the_key(self):
        dashboard = self.launch('dashboard', 'dashboard', '--foreground')
        self.addCleanup(dashboard.terminate)
        self.wait_for(self.up, 'the dashboard to start')
        for path in ('state', 'state?key=', 'state?key=wrong'):
            with self.assertRaises(urllib.error.HTTPError):
                self.get_json(path)
        self.assertIn(f'?key={self.get("state/dashboard.key")}', self.get('dashboard.out'))
        dashboard.terminate()

    def test_a_port_taken_by_something_that_is_not_http(self):
        other = socket.socket()
        self.addCleanup(other.close)
        other.bind(('127.0.0.1', self.port))
        other.listen()

        def answer():
            try:
                while True:
                    c = other.accept()[0]
                    c.sendall(b'not http\r\n'), c.close()
            except OSError:
                pass
        threading.Thread(target=answer, daemon=True).start()
        self.addCleanup(self.stop_it)
        self.assertIn(f'http://localhost:{self.port + 1}/', self.berth('dashboard', '--no-open'))

    def test_page_is_served_and_other_hosts_are_refused(self):
        dashboard = self.launch('dashboard', 'dashboard', '--foreground')
        self.addCleanup(dashboard.terminate)
        self.wait_for(self.up, 'the dashboard to start')
        with urllib.request.urlopen(f'http://localhost:{self.port}/', timeout=10) as r:
            self.assertIn('<h1>Berth</h1>', r.read().decode())
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}/state', headers={'Host': 'evil.example'})
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(request, timeout=10)
        dashboard.terminate()


if __name__ == '__main__':
    unittest.main()
