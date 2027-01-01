"""A command that never returns, setup next to other projects, writes at the same time, a bad project name."""
import json, time, unittest

from harness import Sandbox, simctl_json, udid


class Hangs(Sandbox):
    """What berth runs around a job has a time limit, or the slot would be held for good."""
    LIMIT = {'BERTH_COMMAND_TIMEOUT_S': '1'}

    def test_your_command_before_and_after(self):
        self.put('conf/resources', 'port=3000\nbefore.port=sleep 40\nafter.port=sh -c "sleep 40"; true\n')
        start = time.time()
        out = self.berth('run', '--sim', 'port', '--', 'echo', 'r-a-n'.replace('-', ''), rc=2, **self.LIMIT)
        self.assertLess(time.time() - start, 30)
        self.assertIn("'before.' failed for 3000", out)  # stopped is failed: nothing runs on it
        self.assertNotIn('\nran\n', out)
        self.assertIn('did not return in 1 s', out)
        self.assertIn('port: free', self.berth('status'))

    def test_the_simulator_tool(self):
        self.put('fake-bin/xcrun', '#!/bin/bash\n[ "$2" != ui ] || sleep 40\n')
        start = time.time()
        out = self.berth('run', '--sim', 'iphone', '--', 'true', **self.LIMIT)
        self.assertLess(time.time() - start, 30)
        self.assertIn('did not return in 1 s', out)
        self.assertIn('iphone: free', self.berth('status'))

    def test_a_server_it_starts_is_left_running(self):
        self.put('conf/resources', f'port=3000\nbefore.port=(sleep 4; echo alive > {self.tmp}/server) >/dev/null 2>&1 &\n')
        self.berth('run', '--sim', 'port', '--', 'true', **self.LIMIT)
        self.wait_for(lambda: self.get('server'), 'what was started to go on')


class SetupNextToProjects(Sandbox):
    RESOURCES = ''

    def test_it_leaves_the_devices_of_other_projects_alone(self):
        self.put('fakes/simctl.json', simctl_json([('27.3', udid(10), 'My iPhone', 't.18pro')]))
        self.put('fakes/avds', 'Pixel_9\n')
        self.berth('project', 'add', 'agents')
        self.berth('setup')
        self.berth('--project', 'agents', 'setup')
        theirs = self.get('conf/projects/agents/resources')
        self.assertNotIn(udid(10), theirs)
        self.assertNotIn('Pixel_9', theirs)
        self.assertIn(udid(10), self.get('conf/resources'))


class SameTime(Sandbox):
    def all_end(self):
        for p in self.processes:
            self.assertEqual(p.wait(timeout=60), 0)

    def test_nothing_written_is_lost(self):
        self.put('conf/resources', '')
        for n in range(12):
            self.launch(f'r{n}', 'resource', 'add', 'port', str(3000 + n))
        keys = ('timeout_min', 'kill_after_s', 'disk_risk_gb', 'port', 'notify', 'cleanup', 'jobs', 'run_slots')
        for k in keys:
            self.launch(k, 'config', 'set', k, '1')
        for n in range(6):
            self.launch(f'm{n}', 'remote', 'add', f'mac{n}', f'me@mac{n}')
        self.all_end()
        ports = next(x for x in self.get('conf/resources').splitlines() if x.startswith('port=')).split('=')[1].split()
        self.assertEqual(sorted(ports), [str(3000 + n) for n in range(12)])
        for k in keys:
            self.assertIn(f'{k}=1', self.get('conf/config'))
        self.assertEqual(len(self.get('conf/remotes').splitlines()), 6)


class BadProject(Sandbox):
    def test_the_hook_does_not_block_everything(self):
        def ask(command):
            event = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}})
            return self.berth('hook', 'pre-tool-use', stdin=event, BERTH_PROJECT='no good')  # exit code 0
        self.assertEqual(ask('ls'), '')
        self.assertIn('deny', ask('swift build'))
        self.assertIn('invalid project name', self.berth('status', rc=2, BERTH_PROJECT='no good'))


if __name__ == '__main__':
    unittest.main()
