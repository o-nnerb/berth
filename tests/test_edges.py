"""Smaller things: leftovers, odd input, the order across queues, the hook, the dashboard's key."""
import glob, json, os, socket, subprocess, sys, threading, time, unittest

from harness import IPAD, IPHONE1, ROOT, Sandbox

ONE = {'BERTH_BUILD_SLOTS': '1', 'BERTH_RUN_SLOTS': '1'}


class Leftovers(Sandbox):
    def watchdog(self):
        code = 'import sys; sys.path.insert(0, sys.argv[1]); import watchdog; watchdog.check(); watchdog.check()'
        subprocess.run([sys.executable, '-B', '-c', code, f'{ROOT}/lib'], env=self.env, check=True, capture_output=True)

    def test_a_served_ticket_and_an_old_folder_lock_go_away(self):
        self.put('conf/config', 'lock_options=--out\n')
        self.berth('build', '--', 'true', '--out', 'dd')
        state = self.env['BERTH_STATE']
        self.assertEqual(glob.glob(f'{state}/*.ticket.*'), [])
        lock = glob.glob(f'{state}/dir-*.lock')[0]
        self.watchdog()
        self.assertTrue(os.path.exists(lock))
        os.utime(lock, (1, 1))
        self.watchdog()
        self.assertFalse(os.path.exists(lock))
        self.berth('build', '--', 'true', '--out', 'dd')


class Settings(Sandbox):
    def test_a_leading_zero_and_a_space_before_the_key(self):
        self.put('conf/config', '  build_slots = 08\n')
        self.berth('build', '--', 'true')
        self.assertIn('build.8: free', self.berth('status'))

    def test_reset_twice_keeps_both_files(self):
        self.put('conf/resources', 'port=3000\n')
        self.berth('setup', '--reset')
        self.put('conf/resources', 'port=4000\n')
        self.berth('setup', '--reset')
        self.assertIn('port=4000', self.get('conf/resources.previous'))
        self.assertIn('port=3000', self.get('conf/resources.previous.1'))

    def test_an_owner_name_cannot_fake_the_process_number(self):
        self.launch('x pid=1', 'build', '--', *self.job('a'), **ONE), self.wait_start('a')
        self.assertEqual(self.berth('status', **ONE).count('pid='), 1)
        self.open_gate('a')

    def test_projects(self):
        self.berth('project', 'add', 'agents')
        self.assertIn('already exists', self.berth('project', 'add', 'Agents', rc=1))
        self.assertIn('unknown project', self.berth('config', 'set', 'jobs_use', 'nothing', rc=1))
        self.berth('config', 'set', 'jobs_use', 'agents')
        self.assertIn('jobs_use', self.berth('project', 'rm', 'agents', rc=1))
        self.berth('config', 'set', 'port', '99999', rc=1)

    def test_reading_settings_starts_no_programs(self):
        self.put('fake-bin/sed', '#!/bin/sh\necho x >> "$FAKES/sed"\nexec /usr/bin/sed "$@"\n')
        os.chmod(f'{self.bin}/sed', 0o755)
        self.berth('build', '--', 'true')
        self.assertLess(len(self.get('fakes/sed').split()), 15)


class Order(Sandbox):
    def test_asking_by_id_does_not_pass_those_who_asked_for_the_class(self):
        self.launch('a', 'run', '--sim', 'ipad', '--', *self.job('a'), **ONE), self.wait_start('a')
        self.launch('b', 'run', '--sim', 'ipad', '--', *self.job('b'), **ONE), self.wait_queued('b')
        self.launch('c', 'run', '--sim', IPAD, '--', *self.job('c'), **ONE), self.wait_queued('c')
        self.open_gate('a'), self.wait_start('b')
        self.still_waiting('c')
        self.open_gate('b'), self.wait_start('c')


class Hook(Sandbox):
    def ask(self, command):
        event = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}})
        return self.berth('hook', 'pre-tool-use', stdin=event)

    def test_wrappers_with_options(self):
        for command in ('timeout 10m swift build', 'xcrun --sdk iphoneos swift build', 'env -u HOME swift build',
                        'sudo -u me swift build', 'ls | xargs -n 1 swift build', "bash -ec 'swift build'",
                        "bash -e -c 'swift build'", 'timeout -k 5 1.5h swift test'):
            self.assertIn('deny', self.ask(command), command)
        for command in ('sudo -u swift ls', 'env -u swift ls', 'timeout 10m ls'):
            self.assertEqual(self.ask(command), '', command)


class Terminal(Sandbox):
    def test_a_job_run_from_a_terminal_gets_no_input_instead_of_being_suspended(self):
        master, slave = os.openpty()
        try:
            p = subprocess.run([f'{ROOT}/bin/berth', 'build', '--', 'bash', '-c', 'read -r x; echo "got:$x"'], stdin=slave,
                               env=self.env, cwd=self.tmp, capture_output=True, text=True, timeout=30, start_new_session=True)
        finally:
            os.close(master), os.close(slave)
        self.assertIn('got:', p.stdout)

    def test_a_pipe_still_reaches_it(self):
        self.assertIn('got:hi', self.berth('build', '--', 'bash', '-c', 'read -r x; echo "got:$x"', stdin='hi\n'))


if __name__ == '__main__':
    unittest.main()
