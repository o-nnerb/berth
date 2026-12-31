"""A job that calls berth again, projects waiting for each other, and where the state lives."""
import os, pwd, subprocess, unittest

from harness import IPHONE1, ROOT, Sandbox

BERTH = f'{ROOT}/bin/berth'
ONE = {'BERTH_BUILD_SLOTS': '1', 'BERTH_RUN_SLOTS': '1'}


class Nested(Sandbox):
    def test_a_build_inside_a_build_uses_the_same_slot(self):
        out = self.berth('build', '--', BERTH, 'build', '--', BERTH, 'status', **ONE)
        self.assertRegex(out, r'build: \S+ pid=')
        self.assertIn('build: free', self.berth('status', **ONE))

    def test_a_tool_that_runs_one_at_a_time_inside_itself(self):
        self.put('conf/rules/solo.conf', 'programs=solo\nexclusive=solo\n')
        self.put('bin/solo', f'#!/bin/sh\n[ -z "$1" ] || exec "{BERTH}" build -- solo\n"{BERTH}" status\n')
        os.chmod(f'{self.tmp}/bin/solo', 0o755)
        out = self.berth('build', '--', f'{self.tmp}/bin/solo', 'again', PATH=f'{self.tmp}/bin:{self.env["PATH"]}')
        self.assertIn('solo (one at a time): ', out)

    def test_a_run_inside_a_run_uses_the_same_device(self):
        out = self.berth('run', '--sim', 'iphone', '--', BERTH, 'run', '--sim', 'iphone', '--', 'echo', 'on {udid}', **ONE)
        self.assertIn(f'on {IPHONE1}', out)
        self.assertIn('iphone: free', self.berth('status', **ONE))

    def test_a_second_device_of_another_class_is_refused(self):
        out = self.berth('run', '--sim', 'iphone', '--', BERTH, 'run', '--sim', 'ipad', '--', 'true', rc=2)
        self.assertIn('could deadlock', out)

    def test_inside_a_job_a_busy_tool_is_not_waited_for(self):
        self.put('conf/rules/solo.conf', 'programs=solo\nexclusive=solo\n')
        self.put('bin/solo', '#!/bin/sh\nexec "$@"\n')
        os.chmod(f'{self.tmp}/bin/solo', 0o755)
        path = {'PATH': f'{self.tmp}/bin:{self.env["PATH"]}'}
        self.launch('a', 'build', '--', 'solo', *self.job('a'), **path), self.wait_start('a')
        out = self.berth('build', '--', BERTH, 'build', '--', 'solo', 'true', rc=2, BERTH_BUILD_SLOTS='2', **path)
        self.assertIn('could deadlock', out)
        self.open_gate('a')

    def test_reserve_inside_a_run_does_not_wait_for_its_own_slot(self):
        out = self.berth('run', '--', BERTH, 'reserve', 'iphone', 'inner', rc=2, **ONE)
        self.assertIn('could deadlock', out)

    def test_what_a_reservation_holds_is_used_by_a_job_inside_it(self):
        self.berth('reserve', 'iphone', 'me', **ONE)
        out = self.berth('run', '--sim', 'iphone', '--', 'env', 'BERTH_OWNER=other', BERTH, 'run', '--sim', 'iphone', '--',
                         'echo', 'on {udid}', BERTH_OWNER='me', **ONE)
        self.assertIn(f'on {IPHONE1}', out)
        self.berth('release', 'me')


class Projects(Sandbox):
    def test_two_projects_never_wait_for_each_other(self):
        self.berth('project', 'add', 'agents')
        for project in ('', 'agents'):  # a setting in the environment does not cross projects
            self.berth(*(['--project', project] if project else []), 'config', 'set', 'build_slots', '1')
        ask = 'while [ ! -e "$0" ]; do sleep 0.1; done; exec "$@"'
        for label, mine, other in (('a', 'default', 'agents'), ('b', 'agents', 'default')):
            self.launch(label, '--project', mine, 'build', '--', 'bash', '-c', ask, f'{self.tmp}/go-{label}',
                        BERTH, '--project', other, 'build', '--', 'true')
        self.wait_for(lambda: self.berth('status').startswith('build: a')
                      and self.berth('--project', 'agents', 'status').startswith('build: b'), 'both to start')
        self.put('go-a', '')
        self.wait_for(lambda: os.path.exists(f'{self.tmp}/state/waits'), 'a to wait')
        self.put('go-b', '')
        a, b = self.processes[-2:]
        self.assertEqual(b.wait(timeout=20), 2)
        self.assertIn('could deadlock', self.get('b.out'))
        self.assertEqual(a.wait(timeout=20), 0)


class Folders(Sandbox):
    def test_a_folder_written_two_ways_is_one_lock(self):
        self.put('conf/config', 'lock_options=--out\n')
        here = self.folder('here')
        self.launch('a', 'build', '--', *self.job('a', '--out', 'dd'), cwd=here), self.wait_start('a')
        self.launch('b', 'build', '--', *self.job('b', '--out', f'{here}/dd/'), BERTH_BUILD_SLOTS='2'), self.wait_queued('b')
        self.still_waiting('b')
        self.open_gate('a'), self.wait_start('b')


class State(Sandbox):
    def test_it_is_in_the_home_of_the_user_not_in_tmp(self):
        with open(f'{ROOT}/lib/berth-core.sh') as f:
            source = f.read()
        start = source.index('default_state() {')
        function = source[start:source.index('\n}\n', start) + 3]
        out = subprocess.run(['bash', '-c', function + 'default_state'], env={'HOME': '/elsewhere', 'PATH': os.environ['PATH']},
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, os.path.join(pwd.getpwuid(os.getuid()).pw_dir, '.local/state/berth'))


if __name__ == '__main__':
    unittest.main()
