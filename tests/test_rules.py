"""Tool rules: what goes in each lane, core limits and one-at-a-time."""
import platform, unittest

from harness import Sandbox

ARGS = 'echo "$(basename "$0") $*" >> "$DIARY"\n'
GENERIC = ['-destination', 'generic/platform=iOS Simulator']


class Xcode(Sandbox):
    def setUp(self):
        super().setUp()
        self.fake('xcodebuild', ARGS)
        self.fake('swift', ARGS)

    def test_build_gets_jobs_and_arm64(self):
        self.berth('build', '--', 'xcodebuild', 'build-for-testing', *GENERIC)
        line = self.get('diary')
        self.assertIn('-jobs 5', line)
        self.assertEqual('ARCHS=arm64' in line, platform.machine() == 'arm64')

    def test_your_own_jobs_stay(self):
        self.berth('build', '--', 'xcodebuild', 'build', '-jobs', '3')
        self.assertEqual(self.get('diary').count('-jobs'), 1)
        self.assertNotIn('ARCHS', self.get('diary'))

    def test_tests_in_run_without_parallel_testing(self):
        self.berth('run', '--', 'xcodebuild', 'test-without-building')
        self.assertIn('-parallel-testing-enabled NO', self.get('diary'))
        self.assertNotIn('-jobs', self.get('diary'))

    def test_mixing_lanes_is_refused(self):
        for lane, args in (('build', ['test']), ('run', ['test']), ('run', ['build']), ('build', ['test-without-building'])):
            self.berth(lane, '--', 'xcodebuild', *args, rc=2)
        self.berth('run', '--', 'swift', 'build', rc=2)
        self.berth('build', '--sim', 'iphone', '--', 'xcodebuild', 'build', rc=2)
        self.assertEqual(self.get('diary'), '')

    def test_swift_gets_jobs_right_after_the_verb(self):
        self.berth('build', '--', 'swift', 'test', '--filter', 'X')
        self.assertIn('swift test -j 5 --filter X', self.get('diary'))
        self.berth('run', '--', 'swift', 'package', 'describe')


class Gradle(Sandbox):
    def setUp(self):
        super().setUp()
        self.fake('gradlew', 'echo "$(basename "$0") $* opts=${GRADLE_OPTS:-}" >> "$DIARY"\n')

    def test_gradlew_limits_workers_and_daemon(self):
        self.berth('build', '--', 'gradlew', ':app:assemble', GRADLE_OPTS='-Xmx1g')
        line = self.get('diary')
        self.assertIn('--max-workers=5', line)
        self.assertIn('opts=-Xmx1g -Dorg.gradle.workers.max=5 -Dorg.gradle.daemon.idletimeout=600000', line)

    def test_one_gradle_at_a_time_even_through_a_script(self):
        self.fake('gradle-ci', ARGS)
        self.launch('a', 'build', '--', *self.job('a', 'gradle')), self.wait_start('a')
        self.launch('b', 'build', '--', 'gradle-ci'), self.wait_queued('b')  # a slot is free, but it is another gradle
        self.assertIn('gradle (one at a time): a', self.berth('status'))
        self.assertNotIn('gradle-ci', self.get('diary'))
        self.open_gate('a'), self.wait_for(lambda: 'gradle-ci' in self.get('diary'), 'the second gradle to run')

    def test_refusals(self):
        self.berth('run', '--', 'gradlew', 'test', rc=2)
        out = self.berth('build', '--', 'gradlew', 'connectedDebugAndroidTest', rc=2)
        self.assertIn('am instrument', out)


class WebAndBackend(Sandbox):
    def call(self, program, *args, lane='build', **env):
        self.fake(program, 'echo "$(basename "$0") $* CARGO=${CARGO_BUILD_JOBS:-} GOFLAGS=${GOFLAGS:-}" >> "$DIARY"\n')
        self.put('diary', '')
        self.berth(lane, '--', program, *args, **env)
        return self.get('diary')

    def test_core_limit_per_tool(self):
        self.assertIn('CARGO=5', self.call('cargo', 'build'))
        self.assertIn('-T 5', self.call('mvn', 'package'))
        self.assertIn('GOFLAGS=-mod=vendor -p=5', self.call('go', 'test', './...', GOFLAGS='-mod=vendor'))
        self.assertIn('--maxWorkers=5', self.call('npx', 'jest', lane='run'))
        self.assertIn('--workers=5', self.call('playwright', 'test', lane='run'))
        self.assertIn('-maxcpucount:5', self.call('dotnet', 'build'))

    def test_a_number_you_set_is_left_alone(self):
        self.assertIn('CARGO=4 ', self.call('cargo', 'build', CARGO_BUILD_JOBS='4'))

    def test_your_own_option_stays(self):
        self.assertNotIn('--maxWorkers=5', self.call('jest', '--maxWorkers=1', lane='run'))
        self.assertNotIn('-maxcpucount', self.call('dotnet', 'build', '-m:2'))

    def test_your_rule_and_a_disabled_rule(self):
        self.put('conf/rules/vite.conf', 'programs=vite\nactions=build\nlane=build\nenv=VITE_WORKERS={jobs}\n')
        self.fake('vite', 'echo "w=${VITE_WORKERS:-}" >> "$DIARY"\n')
        self.berth('build', '--', 'vite', 'build')
        self.assertIn('w=5', self.get('diary'))
        self.berth('run', '--', 'vite', 'build', rc=2)
        self.berth('rule', 'off', 'vite')
        self.berth('run', '--', 'vite', 'build')
        self.berth('rule', 'on', 'vite')
        self.assertIn('vite (yours): vite (build) → build', self.berth('rule'))

    def test_your_rule_replaces_the_packaged_one(self):
        self.put('conf/rules/cargo.conf', 'programs=cargo\nenv=CARGO_BUILD_JOBS=2\n')
        self.assertIn('CARGO=2', self.call('cargo', 'build'))


class Defaults(Sandbox):
    def test_slots_and_jobs_by_machine_size(self):
        cases = {('11', '36'): (2, 6), ('8', '16'): (1, 8), ('8', '8'): (1, 4), ('24', '128'): (4, 6), ('4', '8'): (1, 4)}
        for (cores, memory), (slots, jobs) in cases.items():
            out = self.berth('config', BERTH_CORES=cores, BERTH_MEMORY_GB=memory)
            self.assertIn(f'build_slots = {slots} ', out, (cores, memory))
            self.assertIn(f'jobs = {jobs} ', out, (cores, memory))


if __name__ == '__main__':
    unittest.main()
