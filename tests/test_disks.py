"""Disks: where builds write what they generate, and what a purge may delete."""
import glob, os, subprocess, time, unittest

from harness import ROOT, Sandbox


class Disks(Sandbox):
    def setUp(self):
        super().setUp()
        self.fake('xcodebuild', 'printf "%s\\n" "$*" >> "$DIARY"\n')
        self.fake('swift', 'printf "%s\\n" "$*" >> "$DIARY"\n')
        self.fake('cargo', 'echo "target=${CARGO_TARGET_DIR:-none}" >> "$DIARY"\n')
        self.project = self.folder('My App')
        self.data = self.folder('Volumes/My Disk')

    def add(self, name='data', folder=None, *options):
        self.berth('disk', 'add', name, folder or self.data, '--min-free', '0', *options)

    def ran(self, *args, lane='build', rc=0, **env):
        """The command as the tool received it."""
        self.put('diary', '')
        self.output = self.berth(lane, *args, cwd=self.project, rc=rc, **env)
        return self.get('diary').strip()

    def cache(self, disk=None):
        found = glob.glob(f'{disk or self.data}/berth-cache/default/My-App-*')
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_nothing_changes_without_disks(self):
        self.assertEqual(self.ran('--', 'swift', 'build'), 'build -j 5')

    def test_each_tool_writes_on_the_disk_and_keeps_its_folder(self):
        self.add()
        first = self.ran('--', 'swift', 'build')
        self.assertEqual(first, f'build --scratch-path {self.cache()}/swiftpm -j 5')
        self.assertEqual(self.ran('--', 'swift', 'build'), first)
        built = self.ran('--', 'xcodebuild', 'build', '-scheme', 'App', '-destination', 'generic/platform=iOS')
        self.assertIn(f'-derivedDataPath {self.cache()}/DerivedData', built)
        tested = self.ran('--', 'xcodebuild', 'test-without-building', '-scheme', 'App', lane='run')
        self.assertIn(f'-derivedDataPath {self.cache()}/DerivedData', tested)
        self.assertEqual(self.ran('--', 'cargo', 'build'), f'target={self.cache()}/cargo')
        self.assertEqual(self.ran('--', 'cargo', 'build', CARGO_TARGET_DIR='/mine'), 'target=/mine')
        self.assertEqual(self.ran('--', 'cargo', 'build', CARGO_TARGET_DIR=''), f'target={self.cache()}/cargo')

    def test_what_the_caller_chose_or_what_fails_elsewhere_is_left_alone(self):
        self.add()
        self.assertNotIn(self.data, self.ran('--', 'swift', 'build', '--scratch-path', '/mine'))
        self.assertNotIn(self.data, self.ran('--', 'xcodebuild', '-list'))
        self.assertNotIn(self.data, self.ran('--', 'xcodebuild', 'build', '-target', 'App'))
        self.assertNotIn(self.data, self.ran('--disk', 'none', '--', 'swift', 'build'))
        self.assertNotIn(self.data, self.ran('--disk', 'data', '--', 'xcodebuild', 'build', '-target', 'App'))
        self.assertIn(self.data, self.ran('--', 'swift', 'test'))
        self.assertIn(self.data, self.ran('--', 'xcodebuild', 'build', '-scheme', 'App', '-destination', 'platform=macOS'))
        self.assertNotIn(self.data, self.ran('--', 'cargo', 'build', CARGO_BUILD_TARGET_DIR='/mine'))

    def test_placeholders_work_for_any_command(self):
        self.add()
        self.fake('tool', 'echo "$*" >> "$DIARY"\n')
        self.assertEqual(self.ran('--', 'tool', 'a={disk}', 'b={dd}/x'), f'a={self.cache()} b={self.cache()}/DerivedData/x')
        self.ran('--disk', 'none', '--', 'tool', '{dd}', rc=2)
        self.assertEqual(self.ran('--', 'tool', '${dd}', '${disk}/{dd}'), f'${{dd}} ${{disk}}/{self.cache()}/DerivedData')

    def test_a_script_of_yours_is_untouched_without_disks(self):
        self.fake('tool', 'echo "$*" >> "$DIARY"\n')
        self.assertEqual(self.ran('--', 'tool', '{dd}', '${disk}'), '{dd} ${disk}')

    def test_the_first_disk_with_room_is_used_and_tests_follow_the_build(self):
        other = self.folder('second')
        self.add()
        self.add('second', other)
        self.assertIn(self.data, self.ran('--', 'swift', 'build'))
        self.berth('disk', 'add', 'data', self.data, '--min-free', '999999999')
        tested = self.ran('--', 'xcodebuild', 'test-without-building', '-scheme', 'App', lane='run')
        self.assertIn(self.data, tested)  # built there, even if it has filled up since
        self.assertIn(other, self.ran('--', 'swift', 'build'))
        self.ran('--disk', 'data', '--', 'swift', 'build', rc=2)
        self.ran('--disk', 'nope', '--', 'swift', 'build', rc=2)

    def test_an_unplugged_disk_is_skipped_with_a_warning(self):
        self.add()
        os.rename(self.data, self.data + ' away')
        self.assertEqual(self.ran('--', 'swift', 'build'), 'build -j 5')
        self.assertIn('no disk is available', self.output)
        self.assertFalse(os.path.exists(self.data))

    def test_folders_that_cannot_hold_the_cache(self):
        for folder in (self.env['HOME'], self.tmp + '/nope', self.env['BERTH_STATE'], '/'):
            self.berth('disk', 'add', 'x', folder, rc=1)
        self.assertIn('no disks', self.berth('disk'))

    def test_purge_deletes_only_old_folders_of_its_own_that_no_job_holds(self):
        self.add('data', None, '--purge-after', '1')
        self.ran('--', 'swift', 'build')
        cache = self.cache()
        self.put('Volumes/My Disk/berth-cache/default/not-ours/file', 'keep')
        self.assertIn('nothing to purge', self.berth('disk', 'purge', '--delete'))
        long_ago = time.time() - 7200
        os.utime(f'{cache}/.berth-cache', (long_ago, long_ago))
        self.assertIn('would delete', self.berth('disk', 'purge'))
        self.assertTrue(os.path.isdir(cache))
        self.launch('a', 'build', '--', *self.job('a', '{disk}'), cwd=self.project)
        self.wait_start('a')
        os.utime(f'{cache}/.berth-cache', (long_ago, long_ago))
        self.assertIn('nothing to purge', self.berth('disk', 'purge', '--delete'))
        self.open_gate('a')
        self.wait_for(lambda: 'end a' in self.get('diary'), 'a to end')
        self.processes[-1].wait(timeout=30)
        os.utime(f'{cache}/.berth-cache', (long_ago, long_ago))
        self.assertIn('deleted', self.berth('disk', 'purge', '--delete'))
        self.assertFalse(os.path.exists(cache))
        self.assertEqual(self.get('Volumes/My Disk/berth-cache/default/not-ours/file'), 'keep')

    def test_a_disk_without_settings_works(self):
        self.berth('disk', 'add', 'data', self.data, BERTH_DISK_RISK_GB='0')
        self.assertIn(self.data, self.ran('--', 'swift', 'build', BERTH_DISK_RISK_GB='0'))

    def test_tests_look_where_the_last_build_wrote(self):
        self.add()
        test = ('--', 'xcodebuild', 'test-without-building', '-scheme', 'App')
        self.ran('--disk', 'none', '--', 'xcodebuild', 'build', '-scheme', 'App')
        self.assertNotIn(self.data, self.ran(*test, lane='run'))
        self.ran('--', 'xcodebuild', 'build', '-scheme', 'App')
        os.rename(self.data, self.data + ' away')
        self.ran(*test, lane='run', rc=2)

    def test_tests_of_one_folder_still_run_together(self):
        self.add()
        self.fake('xcodebuild', 'echo "start $BERTH_OWNER" >> "$DIARY"; i=0\n'
                                'while [ ! -e "$GATES/all" ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done\n')
        for name in ('a', 'b'):
            self.launch(name, 'run', '--sim', 'iphone', '--', 'xcodebuild', 'test-without-building', '-scheme', 'App',
                        '-destination', 'id={udid}', cwd=self.project)
        self.wait_start('a')
        self.wait_start('b')

    def test_a_build_that_fails_does_not_move_the_tests(self):
        self.add()
        self.ran('--disk', 'none', '--', 'xcodebuild', 'build', '-scheme', 'App')
        self.fake('xcodebuild', 'printf "%s\\n" "$*" >> "$DIARY"; case "$*" in *broken*) exit 1 ;; esac\n')
        self.ran('--', 'xcodebuild', 'build', '-scheme', 'broken', rc=1)
        self.assertNotIn(self.data, self.ran('--', 'xcodebuild', 'test-without-building', '-scheme', 'App', lane='run'))

    def test_a_build_waits_for_the_tests_reading_its_folder(self):
        self.add()
        self.fake('xcodebuild', 'echo "start $BERTH_OWNER" >> "$DIARY"; i=0\n'
                                'while [ ! -e "$GATES/$BERTH_OWNER" ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done\n')
        self.launch('t', 'run', '--', 'xcodebuild', 'test-without-building', '-scheme', 'App', cwd=self.project)
        self.wait_start('t')
        self.launch('b', 'build', '--', 'xcodebuild', 'build', '-scheme', 'App', cwd=self.project)
        self.wait_queued('b')
        self.assertNotIn('start b', self.get('diary'))
        self.open_gate('t'), self.wait_start('b')
        # and the other way round
        self.launch('u', 'run', '--', 'xcodebuild', 'test-without-building', '-scheme', 'App', cwd=self.project)
        self.wait_for(lambda: 'waiting for the build writing this folder' in self.get('u.out'), 'u to wait')
        self.assertNotIn('start u', self.get('diary'))
        self.open_gate('b'), self.wait_start('u')
        self.open_gate('u')

    def test_a_test_inside_the_build_of_its_folder_does_not_wait_for_it(self):
        self.add()
        self.fake('xcodebuild', 'printf "%s\\n" "$*" >> "$DIARY"; case "$*" in *test-without*) ;;\n'
                                f'*) "{ROOT}/bin/berth" run -- xcodebuild test-without-building -scheme App ;; esac\n')
        self.assertIn('test-without-building', self.ran('--', 'xcodebuild', 'build', '-scheme', 'App'))

    def test_two_purges_do_not_delete_more_than_asked(self):
        self.add('data', None, '--max', '1')
        for n in range(3):
            path = f'{self.data}/berth-cache/default/job-{n}'
            os.makedirs(path)
            with open(f'{path}/.berth-cache', 'w'):
                pass
            with open(f'{path}/big', 'wb') as f:
                f.write(os.urandom(450_000_000 if n else 400_000_000))
            os.utime(f'{path}/.berth-cache', (1000 + n, 1000 + n))
        commands = [[f'{ROOT}/bin/berth', 'disk', 'purge', '--delete']] * 2
        running = [subprocess.Popen(c, env=self.env, cwd=self.tmp, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
                   for c in commands]
        for p in running:
            p.wait(timeout=60)
        self.assertEqual(sorted(os.listdir(f'{self.data}/berth-cache/default')), ['job-1', 'job-2'])

    def test_disks_are_listed_and_removed_without_deleting(self):
        self.add('data', None, '--max', '300GB', '--purge-after', '72h')
        self.add('second', self.folder('second'))
        self.assertRegex(self.berth('disk'), r'data: .*My Disk · \d+ GB free .*max_gb=300 · purge_hours=72')
        os.rename(self.data, self.data + ' away')
        self.assertIn('My Disk · not there', self.berth('disk', 'list'))
        os.rename(self.data + ' away', self.data)
        self.ran('--', 'swift', 'build')
        self.assertIn('stays', self.berth('disk', 'rm', 'data'))
        self.assertNotIn('data:', self.berth('disk'))
        self.assertIn('second:', self.berth('disk'))
        self.assertTrue(os.path.isdir(self.cache()))

    def test_wrong_use_is_refused(self):
        self.add()
        for args in (['add', 'x'], ['add', 'x', self.data, '--max'], ['add', 'x', self.data, '--max', 'lots'],
                     ['add', 'x', self.data, '--colour', '1'], ['add', 'none', self.data], ['add', 'a.b', self.data],
                     ['rm'], ['rm', 'nope'], ['purge', '--now'], ['format']):
            self.berth('disk', *args, rc=1)
        self.assertEqual(self.berth('disk').count('\n'), 1)

    def test_a_folder_that_cannot_be_used_stops_the_job_before_the_queue(self):
        self.add()
        self.put('Volumes/My Disk/berth-cache', 'a file where the folder should be')
        self.ran('--', 'swift', 'build', rc=2)
        self.assertIn('cannot use', self.output)

    def old_cache(self, name, disk=None):
        path = f'{disk or self.data}/berth-cache/default/{name}'
        os.makedirs(path)
        for file in ('.berth-cache', 'built'):
            with open(f'{path}/{file}', 'w') as f:
                f.write('x')
        os.utime(f'{path}/.berth-cache', (1000, 1000))
        return path

    @unittest.skipIf(os.geteuid() == 0, 'root deletes whatever the permissions say')
    def test_what_a_purge_cannot_delete_is_reported_and_tried_again(self):
        self.add('data', None, '--purge-after', '1')
        path = self.old_cache('stuck')
        os.mkdir(f'{path}/locked')
        with open(f'{path}/locked/file', 'w'):
            pass
        os.chmod(f'{path}/locked', 0o500)
        parent = os.path.dirname(path)
        self.addCleanup(lambda: [os.chmod(f, 0o700) for f in glob.glob(f'{parent}/*/locked')])
        os.chmod(parent, 0o500)
        try:
            self.assertIn('cannot delete', self.berth('disk', 'purge', '--delete'))
        finally:
            os.chmod(parent, 0o700)
        self.assertIn('could not delete all', self.berth('disk', 'purge', '--delete'))
        trash, = glob.glob(f'{parent}/.trash-*')
        self.assertIn('could not delete all', self.berth('disk', 'purge', '--delete'))
        os.chmod(f'{trash}/locked', 0o700)
        self.berth('disk', 'purge', '--delete')
        self.assertFalse(os.path.exists(trash))

    def test_the_watchdog_purges_once_an_hour_and_only_if_asked(self):
        self.add()
        path = self.old_cache('old')
        twice = ('import sys, time; sys.path.insert(0, sys.argv[1]); import watchdog\n'
                 'calls = []; watchdog.subprocess.Popen = lambda *a, **k: calls.append(a[0][-3:])\n'
                 'import os; os.makedirs(watchdog.STATE, exist_ok=True); watchdog.call_purge(); watchdog.call_purge()\n'
                 'print(len(calls), [c[1:] for c in calls])')

        def calls():
            return subprocess.run(['/usr/bin/python3', '-B', '-c', twice, f'{ROOT}/lib'], env=self.env, text=True,
                                  capture_output=True, timeout=60, check=True).stdout.strip()
        self.assertEqual(calls(), '0 []')
        self.add('data', None, '--purge-after', '1')
        self.assertEqual(calls(), "1 [['purge', '--delete']]")
        self.assertTrue(os.path.isdir(path))

