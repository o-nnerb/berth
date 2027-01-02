"""What is refused or skipped: wrong commands, and tools and files that are not as expected."""
import os

from test_watchdog_cleanup import InProcess


class Commands(InProcess):
    def test_wrong_arguments_are_refused(self):
        for args in (['config', 'set', 'jobs'], ['config', 'set', 'jobs', 'a\nb'], ['resource', 'rm', 'nope'],
                     ['resource', 'add', 'disposable', 'x'], ['resource', 'add', 'ipad'], ['resource', 'off'],
                     ['resource', 'add', 'printer', '--create'], ['resource', 'group', 'ipad', 'a\nb'],
                     ['rule', 'off', 'nope'], ['project', 'add', '9x'], ['project', 'add', 'p', '--jobs-use', 'nope'],
                     ['project', 'rm', 'nope'], ['project', 'rm', 'default'], ['project', 'rm'], ['cleanup', '--now']):
            with self.subTest(args=args):
                self.berth(*args, rc=None)
                self.assertNotIn('Traceback', self.berth(*args, rc=None))
        self.assertIn('berth build', self.berth('nonsense', rc=2))
        self.assertIn('berth', self.berth('help'))

    def test_the_cleanup_command_lists_its_rules_and_runs_one_at_a_time(self):
        self.put('conf/cleanup/mine.conf', f'label=mine\npath={self.tmp}/junk\n')
        self.put('conf/config', 'disabled_cleanup=mine\n')
        listed = self.berth('cleanup', '--rules')
        self.assertIn('mine (yours) [off]', listed)
        self.assertIn('your rules:', listed)
        self.assertIn('freeable:', self.berth('cleanup'))
        out = self.python('''
            import fcntl, os, cleanup, sys
            f = open(os.path.join(cleanup.STATE, 'cleanup.lock'), 'a'); fcntl.flock(f, fcntl.LOCK_EX)
            sys.argv = ['cleanup.py']; cleanup.main()
        ''')
        self.assertIn('already running', out)

    def test_cleanup_skips_what_is_busy_broken_or_small(self):
        self.put('junk/small', 'x')
        self.put('devices-data/one/file', 'x')
        self.put('conf/cleanup/small.conf', f'path={self.tmp}/junk\n')
        self.put('conf/cleanup/broken.conf', f'path={self.tmp}/junk\nunless=(\n')
        self.put('conf/cleanup/ids.conf', f'label={{name}}\nids=printf "one\\tfirst\\n"\npath={self.tmp}/devices-data/{{id}}\n')
        out = self.python(f'''
            import fcntl, os, cleanup
            print(cleanup.output('no-such-program'), cleanup.size_gb('/nothing/here'))
            print([g for g, folder, lock in cleanup.candidates(False) if folder.startswith({self.tmp!r})])
            print(cleanup.clean(True)[0], os.path.exists({self.tmp + '/junk'!r}))
            f = open(os.path.join(cleanup.STATE, 'dev-one.lock'), 'a'); fcntl.flock(f, fcntl.LOCK_EX)
            print(cleanup.grab('dev-one'))
            cleanup.size_gb = lambda p: 5.0
            cleanup.IDLE_HOURS = 0
            cleanup.TARGET = 10**9
            cleanup.free = lambda: 0
            print([g for g, gb, folder in cleanup.clean(False)[1] if {self.tmp!r} in os.path.expanduser(folder)])
        ''')
        lines = out.strip().split('\n')
        self.assertEqual(lines[1], "['first', 'small']")
        self.assertEqual(lines[2:4], ['0.0 True', 'None'])

    def test_cleanup_stops_when_deleting_does_not_free_space(self):
        for name in ('one', 'two', 'three'):
            self.put(f'junk/{name}/file', 'x')
        out = self.python(f'''
            import cleanup
            names = ('one', 'two', 'three')
            cleanup.candidates = lambda critical: [(n, {self.tmp + '/junk/'!r} + n, None) for n in names]
            cleanup.size_gb = lambda p: 5.0
            cleanup.in_use = lambda folder: False
            cleanup.TARGET = 8
            cleanup.free = lambda: 0
            print(cleanup.clean(True)[0])
        ''')
        self.assertIn('cleanup: stopped, 10.0 GB deleted but only 0 GB free of the 8 GB target', out)
        self.assertEqual(sorted(os.listdir(self.tmp + '/junk')), ['three'])

    def test_settings_that_are_not_numbers_and_patterns_that_are_not_patterns(self):
        self.put('conf/rules/bad.conf', 'programs=bad\nprocess_match=(\n')
        out = self.python('''
            import common
            print(common.number('NOPE', 'nope', '7'), common.number('HOME', 'x', 3))
            print(common.rule_pattern('process_match', every=True) is not None, common.kind_of('???'))
            common.MAC = False
            os_free = common.disk_free_gb()
            print(os_free > 0)
        ''', BERTH_DISK_FREE_GB='')
        self.assertEqual(out.split(), ['7.0', '3.0', 'True', 'None', 'True'])

    def test_a_simulator_that_cannot_be_detected_or_made(self):
        self.put('fakes/simctl.json', '{"devices":{},"devicetypes":[],"runtimes":[]}')
        out = self.python(f'''
            import os, sys
            sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + '/share/providers'!r})
            import ios
            def left(call):
                try:
                    call()
                except SystemExit as e:
                    print(e.code)
            os.environ.update(BERTH_CLASS='iphone', BERTH_VERSION='99', BERTH_CREATE='1', BERTH_DRY_RUN='1',
                              BERTH_WANTED='1', BERTH_TAKEN='', BERTH_CLASSES='', BERTH_OLD='', BERTH_CONFIGURED='')
            ios.detect()
            os.environ['BERTH_OLD'] = '99'
            left(ios.make)
            real, ios.simctl = ios.simctl, lambda: None
            ios.detect(); left(ios.make)
        ''')
        self.assertIn('iOS 99 is not installed', out)
        self.assertIn('simctl did not answer', out)

    def test_an_ide_that_is_compiling_is_waited_for(self):
        self.put('conf/rules/mine.conf', 'programs=tool\nide=fakeide\ncompilers=fakecc\n')
        os.symlink('/bin/bash', f'{self.bin}/fakeide')
        os.symlink('/bin/bash', f'{self.bin}/fakecc')  # not sleep: where it is one binary for many tools, the name picks the tool
        self.fake('tool', 'true\n')
        ide = self.put('ide.sh', 'fakecc -c "sleep 12; :"\n:\n')
        running = __import__('subprocess').Popen([f'{self.bin}/fakeide', ide], env=self.env)
        self.addCleanup(running.wait, 30)
        __import__('time').sleep(0.5)
        self.assertIn('your IDE is compiling', self.berth('build', '--', 'tool', BERTH_WAIT_FOR_XCODE='1'))
