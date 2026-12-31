"""Jobs on another machine. The "other machine" is this computer with another HOME, state and
configuration: ssh and rsync are fakes that never open a connection."""
import glob, os, signal, unittest

from harness import ROOT, Sandbox, executable, udid

FAKE_SSH = """#!/bin/bash
echo "ssh $*" >> "$FAKES/ssh.log"
while [ "${1:-}" = -o ]; do shift 2; done
address=$1; shift
echo $$ > "$FAKES/ssh.pid"
case "$address" in *down*) exit 255 ;; esac
for v in $(compgen -v BERTH_); do unset "$v"; done
export HOME=$FAKE_REMOTE/home BERTH_STATE=$FAKE_REMOTE/state BERTH_CONFIG=$FAKE_REMOTE/conf BERTH_RESOURCES=$FAKE_REMOTE/conf/resources
export BERTH_WATCHDOG=0 BERTH_WAIT_FOR_XCODE=0 BERTH_POLL=0.1 BERTH_DISK_FREE_GB=100 BERTH_CORES=10 BERTH_MEMORY_GB=32
export PATH=$FAKE_REMOTE/bin:$PATH
cd "$HOME" || exit 255
# like a real connection, killing the client does not kill what runs on the other side
"$@" <&0 &
wait $!
"""

FAKE_RSYNC = """#!/bin/bash
echo "rsync $*" >> "$FAKES/rsync.log"
args=()
while [ $# -gt 0 ]; do
  case "$1" in
    -e) shift 2; continue ;;
    *@*:*) args+=("${1#*:}") ;;
    *) args+=("$1") ;;
  esac
  shift
done
exec /usr/bin/rsync "${args[@]}"
"""


class Remote(Sandbox):
    def setUp(self):
        super().setUp()
        self.fake_remote = self.folder('other-mac')
        for name in ('home', 'state', 'conf', 'bin'):
            self.folder(f'other-mac/{name}')
        os.chmod(f'{self.fake_remote}/state', 0o700)
        os.symlink(f'{ROOT}/bin/berth', f'{self.fake_remote}/bin/berth')
        executable(f'{self.bin}/ssh', FAKE_SSH)
        executable(f'{self.bin}/rsync', FAKE_RSYNC)
        self.env.update(FAKE_REMOTE=self.fake_remote, BERTH_REMOTE_MIN_DISK_GB='0', BERTH_OWNER='me')
        self.project = self.folder('project')
        self.put('project/code.txt', 'hello\n')
        self.berth('remote', 'add', 'mini', 'dev@cable.test')

    def copies(self, name):
        return glob.glob(f'{self.fake_remote}/home/berth-remote/*/src/{name}')

    def on(self, *args, rc=0, **env):
        return self.berth(*args, cwd=self.project, rc=rc, **env)

    def test_add_list_check_rm(self):
        self.assertIn('mini: dev@cable.test', self.berth('remote', 'list'))
        self.assertIn('reachable at dev@cable.test', self.berth('remote', 'check', 'mini'))
        self.berth('remote', 'add', 'bad', '-oProxyCommand=x', rc=2)
        self.berth('remote', 'add', 'bad', 'a b', rc=2)
        self.berth('remote', 'add', 'no/name', 'dev@x', rc=2)
        self.berth('remote', 'rm', 'mini')
        self.assertIn('unknown machine', self.on('build', '--on', 'mini', '--', 'true', rc=2))

    def test_addresses_are_tried_in_order(self):
        self.berth('remote', 'add', 'mini', 'dev@down.test', 'dev@wifi.test')
        self.assertIn('reachable at dev@wifi.test', self.berth('remote', 'check', 'mini'))
        self.berth('remote', 'add', 'mini', 'dev@down.test')
        self.assertIn('cannot reach', self.berth('remote', 'check', 'mini', rc=2))

    def test_runs_over_there_on_a_copy_of_the_folder(self):
        for name in ('.env', 'secret.pem', 'id.key', '.git/config', 'skip/me', 'DerivedData/x'):
            self.put(f'project/{name}', 'x')
        self.put('project/.berthignore', 'skip\n')
        out = self.on('build', '--on', 'mini', '--', 'bash', '-c', 'cat code.txt; pwd; echo "$0"; exit 7', '{dd}/out', rc=7)
        self.assertIn('hello', out)
        self.assertRegex(out, r'other-mac/home/berth-remote/me-\d+/src')
        self.assertRegex(out, r'other-mac/home/berth-remote/me-\d+/dd/out')
        self.assertTrue(self.copies('code.txt'))
        for name in ('.env', 'secret.pem', 'id.key', '.git', 'skip', 'DerivedData'):
            self.assertEqual(self.copies(name), [], name)
        self.assertIn('\tbuild\tme\t', self.get('other-mac/state/history.tsv'))  # queued over there
        self.assertEqual(self.get('state/history.tsv'), '')

    def test_simulator_of_the_other_machine(self):
        self.put('other-mac/conf/resources', f'iphone={udid(50)}\n')
        out = self.on('run', '--sim', 'iphone', '--on', 'mini', '--', 'echo', 'device={udid}')
        self.assertIn(f'device={udid(50)}', out)

    def test_interrupting_here_stops_the_job_there(self):
        p = self.launch('me', 'build', '--on', 'mini', '--', *self.job('far'), cwd=self.project)
        self.wait_start('far')
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        self.wait_for(lambda: '\tbuild\tme\t' in self.get('other-mac/state/history.tsv'), 'the job over there to be stopped')
        self.assertNotIn('end far', self.get('diary'))

    def test_fetch_and_clean(self):
        self.on('build', '--on', 'mini', '--', 'bash', '-c', 'mkdir -p "$0" && echo built > "$0/app"', '{dd}/Products')
        self.on('remote', 'fetch', 'mini', '{dd}/Products/app', f'{self.tmp}/app')
        self.assertEqual(self.get('app'), 'built\n')
        self.assertIn('copy removed', self.on('remote', 'clean', 'mini'))
        self.assertEqual(self.copies('code.txt'), [])
        self.assertIn('nothing to clean', self.on('remote', 'clean', 'mini'))

    def test_clean_refuses_while_a_job_runs(self):
        self.launch('me', 'build', '--on', 'mini', '--', *self.job('far'), cwd=self.project)
        self.wait_start('far')
        self.assertIn('still running', self.on('remote', 'clean', 'mini', rc=2))
        self.open_gate('far')

    def test_a_job_left_running_there_keeps_its_copy(self):
        p = self.launch('me', 'build', '--on', 'mini', '--', *self.job('far'), cwd=self.project)
        self.wait_start('far')
        os.kill(int(self.get('fakes/ssh.pid')), signal.SIGKILL)  # the connection drops
        p.wait(timeout=20)
        self.put('project/code.txt', 'changed\n')
        self.launch('next', 'build', '--on', 'mini', '--', 'cat', 'code.txt', cwd=self.project, BERTH_OWNER='me')
        self.wait_for(lambda: 'still running' in self.get('next.out'), 'the next one to wait')
        with open(self.copies('code.txt')[0]) as f:
            self.assertEqual(f.read(), 'hello\n')
        self.open_gate('far')
        self.assertEqual(self.processes[-1].wait(timeout=20), 0)
        self.assertIn('changed', self.get('next.out'))
        self.assertNotIn('unbound', self.get('next.out'))

    def test_waiting_here_for_the_copy_is_quiet(self):
        self.launch('me', 'build', '--on', 'mini', '--', *self.job('far'), cwd=self.project)
        self.wait_start('far')
        self.launch('next', 'build', '--on', 'mini', '--', 'true', cwd=self.project, BERTH_OWNER='me')
        self.wait_for(lambda: 'waiting in queue' in self.get('next.out'), 'the next one to wait')
        self.still_waiting('next')
        self.open_gate('far')
        self.assertEqual(self.processes[-1].wait(timeout=20), 0)
        self.assertNotIn('unbound', self.get('next.out'))

    def test_each_project_has_its_own_copy(self):
        self.berth('project', 'add', 'agents')
        self.folder('other-mac/conf/projects/agents')
        self.berth('--project', 'agents', 'remote', 'add', 'mini', 'dev@cable.test')
        self.on('build', '--on', 'mini', '--', 'true')
        self.on('--project', 'agents', 'build', '--on', 'mini', '--', 'true')
        self.assertEqual(len(self.copies('code.txt')), 2)

    def test_status_of_the_other_machine(self):
        self.assertIn('build: free', self.berth('status', '--on', 'mini'))

    def test_no_copy_when_the_other_disk_is_full(self):
        self.assertIn('GB free on that machine', self.on('build', '--on', 'mini', '--', 'true', rc=2, BERTH_REMOTE_MIN_DISK_GB='999999'))
        self.assertEqual(self.copies('code.txt'), [])

    def test_never_copies_the_home_folder_or_above(self):
        for folder in (self.env['HOME'], self.tmp, '/'):
            self.assertIn('project folder', self.berth('build', '--on', 'mini', '--', 'true', rc=2, cwd=folder))
        self.assertEqual(self.get('fakes/rsync.log'), '')


if __name__ == '__main__':
    unittest.main()
