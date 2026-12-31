"""Projects: separate queues on one machine, and jobs of one asking another."""
import os, unittest

from harness import ROOT, Sandbox

BERTH = f'{ROOT}/bin/berth'


class Projects(Sandbox):
    def add(self, *args):
        return self.berth('project', 'add', *args)

    def test_each_has_its_own_queue_and_port(self):
        self.assertIn('port 8771', self.add('agents'))
        self.assertIn('port 8772', self.add('other'))
        one = {'BERTH_BUILD_SLOTS': '1'}
        self.launch('a', 'build', '--', *self.job('a'), **one), self.wait_start('a')
        self.launch('b', '--project', 'agents', 'build', '--', *self.job('b'), **one), self.wait_start('b')
        self.assertIn('build: b', self.berth('--project', 'agents', 'status'))
        self.assertIn('build: a', self.berth('status'))
        out = self.berth('project', 'list')
        self.assertIn('agents: port 8771 · dashboard off', out)
        self.assertIn('default: port 8770', out)

    def test_names_must_be_created_first(self):
        self.assertIn('unknown project', self.berth('--project', 'typo', 'build', '--', 'true', rc=2))
        self.assertIn('unknown project', self.berth('status', rc=2, BERTH_PROJECT='typo'))
        self.assertIn('invalid project name', self.berth('--project', '../x', 'status', rc=2))

    def test_settings_stay_in_the_project(self):
        self.add('agents')
        self.berth('--project', 'agents', 'config', 'set', 'run_slots', '7')
        self.assertIn('run_slots=7', self.get('conf/projects/agents/config'))
        self.assertNotIn('run_slots', self.get('conf/config'))
        self.assertNotIn('iphone', self.berth('--project', 'agents', 'status'))  # resources are not shared

    def test_your_rules_apply_in_every_project(self):
        self.add('agents')
        self.put('conf/rules/blocked.conf', 'programs=blocked\nforbidden=1\nreason=not here\n')
        self.assertIn('not here', self.berth('--project', 'agents', 'build', '--', 'blocked', rc=2))

    def test_a_job_can_send_builds_to_another_project(self):
        self.add('agents', '--jobs-use', 'default')
        out = self.berth('--project', 'agents', 'run', '--', 'bash', '-c',
                         f'"{BERTH}" build -- "{BERTH}" status; echo "rc=$?"')
        self.assertIn('rc=0', out)
        self.assertIn('\tbuild\t', self.get('state/history.tsv'))
        self.assertNotIn('\tbuild\t', self.get('state-agents/history.tsv'))

    def test_without_jobs_use_a_job_stays_in_its_project(self):
        self.add('agents')
        out = self.berth('--project', 'agents', 'run', '--', BERTH, 'build', '--', 'true', rc=2)
        self.assertIn('cannot ask for a build', out)

    def test_going_back_to_a_waiting_project_is_refused(self):
        self.add('agents', '--jobs-use', 'default')
        out = self.berth('--project', 'agents', 'run', '--', BERTH, 'build', '--',
                         BERTH, '--project', 'agents', 'run', '--', 'true', rc=2)
        self.assertIn('could deadlock', out)
        self.berth('--project', 'agents', 'run', '--', BERTH, 'build', '--', BERTH, '--project', 'agents', 'status')

    def test_remove_only_when_idle(self):
        self.add('agents')
        self.launch('a', '--project', 'agents', 'build', '--', *self.job('a')), self.wait_start('a')
        self.assertIn('has a job', self.berth('project', 'rm', 'agents', rc=1))
        self.open_gate('a')
        self.wait_for(lambda: 'free' in self.berth('--project', 'agents', 'status').split('\n')[0], 'the job to end')
        self.assertIn('removed', self.berth('project', 'rm', 'agents'))
        self.assertFalse(os.path.exists(f'{self.tmp}/conf/projects/agents'))


if __name__ == '__main__':
    unittest.main()
