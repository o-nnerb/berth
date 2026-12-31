"""Watchdog and cleanup, imported in a process of their own with the isolated environment."""
import os, subprocess, sys, textwrap, unittest

from harness import ROOT, Sandbox


class InProcess(Sandbox):
    def python(self, code, **env):
        os.makedirs(self.env['BERTH_STATE'], exist_ok=True)
        r = subprocess.run([sys.executable, '-B', '-c', 'import sys; sys.path.insert(0, sys.argv[1])\n' + textwrap.dedent(code), f'{ROOT}/lib'],
                           env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout


class Watchdog(InProcess):
    def test_a_request_born_during_the_check_keeps_its_ticket(self):
        out = self.python("""
            import os, watchdog
            old = os.path.join(watchdog.STATE, 'build.ticket.00000000001.000000.999999')
            new = os.path.join(watchdog.STATE, 'build.ticket.00000000002.000000.999998')
            open(old, 'w').write('dead')
            def processes():  # the new request shows up after the listing and is not in ps
                open(new, 'w').write('newborn')
                return {}, {}
            watchdog.processes = processes
            fixes = watchdog.check()[2]
            print(repr(open(old).read()), repr(open(new).read()), len(fixes))
        """)
        self.assertEqual(out.strip(), "'' 'newborn' 1")

    def test_frees_a_slot_held_by_leftovers(self):
        out = self.python("""
            import fcntl, os, subprocess, sys, watchdog
            lock = os.path.join(watchdog.STATE, 'build.lock')
            holder = subprocess.Popen([sys.executable, '-c',
                'import fcntl,sys,time; f=open(sys.argv[1],"a"); fcntl.flock(f, fcntl.LOCK_EX); print("ok", flush=True); time.sleep(30)',
                lock], stdout=subprocess.PIPE, text=True)
            holder.stdout.readline()
            open(os.path.join(watchdog.STATE, 'build.owner'), 'w').write('x pid=999999 since=00:00:00')
            try:
                watchdog.check()
                print(watchdog.locked(lock))
                alerts = watchdog.check()[0]
                print(watchdog.locked(lock), any('held by leftovers' in a['text'] for a in alerts))
            finally:
                holder.kill(); holder.wait()
        """)
        self.assertEqual(out.split(), ['True', 'False', 'True'])

    def test_disk_alert_follows_your_limit(self):
        code = "import watchdog\nprint([a['text'] for a in watchdog.check()[0] if a['key'] == 'disk'])"
        self.assertEqual(self.python(code, BERTH_DISK_FREE_GB='30').strip(), '[]')
        self.put('conf/config', 'disk_risk_gb=40\n')
        self.assertIn('risk limit: 40 GB', self.python(code, BERTH_DISK_FREE_GB='30'))

    def test_cleanup_is_off_by_default(self):
        code = """
            import watchdog
            calls = []
            watchdog.subprocess.Popen = lambda *a, **k: calls.append(a)
            print(watchdog.call_cleanup(), len(calls))
        """
        self.assertEqual(self.python(code, BERTH_DISK_FREE_GB='1').split(), ['False', '0'])
        self.put('conf/config', 'cleanup=1\n')
        self.assertEqual(self.python(code, BERTH_DISK_FREE_GB='1').split(), ['True', '1'])
        self.assertEqual(self.python(code, BERTH_DISK_FREE_GB='50').split(), ['False', '0'])


class Cleanup(InProcess):
    def setUp(self):
        super().setUp()
        for project, package in (('package', True), ('other', False)):
            self.put(f'projects/{project}/.build/junk', 'x')
            if package:
                self.put(f'projects/{project}/Package.swift', '')
        for folder, subs, files in os.walk(f'{self.tmp}/projects', topdown=False):
            for n in files + subs:
                os.utime(os.path.join(folder, n), (1, 1))  # idle for ages
            os.utime(folder, (1, 1))

    def clean(self, delete):
        return self.python(f"""
            import cleanup
            cleanup.size_gb = lambda p: 1.0
            print([p for _, _, p in cleanup.clean({delete}, report=lambda s: None)[1]])
        """, BERTH_DISK_FREE_GB='1')

    def exists(self, project):
        return os.path.isdir(f'{self.tmp}/projects/{project}/.build')

    def test_without_a_root_it_does_not_look_at_projects(self):
        self.assertEqual(self.clean(True).strip(), '[]')
        self.assertTrue(self.exists('package'))

    def test_with_a_root_dry_run_then_deletes_only_packages(self):
        self.put('conf/config', f'cleanup_root={self.tmp}/projects\n')
        self.assertIn('package/.build', self.clean(False))
        self.assertTrue(self.exists('package'))
        self.clean(True)
        self.assertFalse(self.exists('package'))
        self.assertTrue(self.exists('other'))

    def test_your_own_rule_names_the_paths(self):
        self.put('projects/web/node_modules/junk', 'x')
        self.put('projects/web/package.json', '')
        self.put('conf/cleanup/node.conf', f'label=node\nfind=node_modules\nbeside=package.json\nunder={self.tmp}/projects\n')
        self.put('conf/cleanup/mine.conf', f'path={self.tmp}/projects/oth*/.build\n')
        for folder, subs, files in os.walk(f'{self.tmp}/projects', topdown=False):
            for n in files + subs:
                os.utime(os.path.join(folder, n), (1, 1))
            os.utime(folder, (1, 1))
        self.clean(True)
        self.assertFalse(os.path.exists(f'{self.tmp}/projects/web/node_modules'))
        self.assertFalse(self.exists('other'))
        self.assertTrue(self.exists('package'))

    def test_a_rule_turned_off_or_replaced_is_not_applied(self):
        self.put('home/.cache/tuist/junk', 'x')
        os.utime(f'{self.tmp}/home/.cache/tuist/junk', (1, 1))
        os.utime(f'{self.tmp}/home/.cache/tuist', (1, 1))
        self.put('conf/config', 'disabled_cleanup=tool-caches\n')
        self.assertNotIn('tuist', self.clean(False))
        self.put('conf/config', '')
        self.assertIn('tuist', self.clean(False))
        self.put('conf/cleanup/tool-caches.conf', 'label=nothing\n')
        self.assertNotIn('tuist', self.clean(False))

    def test_never_what_holds_the_folders_of_berth(self):
        os.makedirs(f'{self.env["HOME"]}/.config/berth')
        out = self.python("""
            import cleanup
            print(cleanup.safe(os.path.join(cleanup.HOME, '.config')), cleanup.safe(os.path.join(cleanup.HOME, '.cache', 'x')))
        """.replace('import cleanup', 'import os, cleanup'), BERTH_CONFIG=f'{self.env["HOME"]}/.config/berth')
        self.assertEqual(out.split(), ['False', 'True'])

    def test_never_the_home_folder_or_above(self):
        self.put('conf/cleanup/bad.conf', 'path=~\npath=/\npath=/tmp\npath=$NOT_SET/x\npath=relative\n'
                 f'path={self.tmp}\npath={self.tmp}/state\n')
        self.assertEqual(self.clean(True).strip(), '[]')
        self.assertTrue(os.path.isdir(self.env['HOME']))


if __name__ == '__main__':
    unittest.main()
