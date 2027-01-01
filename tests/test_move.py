"""A request that is still waiting moves to the version installed meanwhile; a job that runs does not."""
import fcntl, glob, os, re, shutil, signal, subprocess, unittest

from harness import ROOT, Sandbox

ONE = {'BERTH_BUILD_SLOTS': '1', 'BERTH_RUN_SLOTS': '1'}


class Move(Sandbox):
    def install(self, version, edit=None, launcher=None):
        """What brew does: the new version replaces the old one. Runs it once, as the first command after would."""
        root = f'{self.tmp}/Cellar/berth/{version}/libexec'
        for name in ('bin', 'lib', 'share'):
            shutil.copytree(f'{ROOT}/{name}', f'{root}/{name}')
        for path, change in ((f'{root}/lib/berth-core.sh', lambda s: re.sub(r'(?m)^VERSION=.*', f'VERSION={version}',
                                                                           edit(s) if edit else s)),
                             (f'{root}/bin/berth', launcher or (lambda s: s))):
            with open(path) as f:
                text = f.read()
            with open(path, 'w') as f:
                f.write(change(text))
        self.command = f'{root}/bin/berth'
        self.berth('version', command=self.command, rc=None)

    def queue(self, owner, *args, **env):
        p = self.launch(owner, *args, command=self.command, **ONE, **env)
        self.wait_queued(owner)
        return p

    def start(self, owner, *args):
        self.launch(owner, *args, command=self.command, **ONE)
        self.wait_start(owner)

    def status(self):
        return self.berth('status', command=self.command, **ONE)

    def moved(self, version, *owners):
        for owner in owners:
            self.wait_for(lambda: f'waiting: {owner} v{version}' in self.status(), f'{owner} in v{version}')

    def tickets(self, pattern='*.ticket.*'):
        return sorted(os.path.basename(p) for p in glob.glob(f'{self.tmp}/state/{pattern}'))

    def test_waiting_requests_move_and_keep_their_place_and_arguments(self):
        self.install('1.1.1')
        self.fake('go', 'echo "start go [$*] GOFLAGS=$GOFLAGS moved=${BERTH_MOVED-none}" >> "$DIARY"\n')
        self.start('a', 'build', '--', *self.job('a'))
        b = self.queue('b', 'build', '--', *self.job('b', 'x  y'))
        self.queue('go', 'build', '--', 'go', 'build', 'c  d')
        before = self.tickets()
        self.install('1.2.0')
        self.moved('1.2.0', 'b', 'go')
        self.assertEqual(self.tickets(), before)
        self.assertRegex(self.status(), r'build: a pid=\d+ since=[\d:]+ v1\.1\.1')  # it runs: it stays
        self.open_gate('a'), self.wait_start('b')
        self.assertRegex(self.status(), rf'build: b pid={b.pid} since=[\d:]+ v1\.2\.0')
        self.open_gate('b'), self.wait_start('go')
        self.assertEqual(self.started(), ['a', 'b', 'go'])
        self.assertIn('[build c  d] GOFLAGS=-p=10 moved=none', self.get('diary'))  # added once, and nothing leaks

    def build_out(self):
        self.fake('xcodebuild', 'echo "start $BERTH_OWNER" >> "$DIARY"; while [ ! -e "$GATES/$BERTH_OWNER" ]; '
                                'do sleep 0.05; done\n')
        return ['build', '--', 'xcodebuild', '-derivedDataPath', f'{self.tmp}/DD']

    def holding_folder(self, out):
        """b holds the output folder and waits for the build slot."""
        p = self.launch('b', *out, command=self.command, **ONE)
        self.wait_for(lambda: self.tickets(f'build.ticket.*.{p.pid}'), 'b to hold the folder and wait for a slot')
        return p

    def test_folder_locks_go_along_even_with_someone_urgent_behind(self):
        self.install('1.1.1')
        out = self.build_out()
        self.start('a', 'build', '--', *self.job('a'))
        p = self.holding_folder(out)
        self.queue('u', *out, BERTH_URGENT='1')
        for version in ('1.2.0', '1.2.1'):
            self.install(version)
            self.moved(version, 'u')
            self.wait_for(lambda: any(f' v{version}' in self.get(f'state/{n}')
                                      for n in self.tickets(f'build.ticket.*.{p.pid}')), f'b in v{version}')
        self.open_gate('a'), self.wait_start('b')
        self.assertNotIn('u', self.started())
        self.open_gate('b'), self.wait_start('u')
        self.open_gate('u')

    def test_a_lock_the_new_version_does_not_want_is_let_go(self):
        self.install('1.1.1')
        out = self.build_out()
        self.start('a', 'build', '--', *self.job('a'))
        p = self.holding_folder(out)
        self.install('1.2.0', edit=lambda s: s.replace(
            'local lock_options=${LOCK_OPTIONS:-$(every_rule_words lock_options)}', 'local lock_options=-none'))

        def free():
            with open(glob.glob(f'{self.tmp}/state/dir-*.lock')[0], 'a') as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except OSError:
                    return False
        self.wait_for(free, 'the folder to be free')
        self.open_gate('a'), self.wait_start('b')
        self.assertEqual(self.tickets(f'*.ticket.*.{p.pid}'), [])
        self.open_gate('b')

    def test_a_version_that_cannot_take_the_request_leaves_it_where_it_is(self):
        self.install('1.1.1')
        self.start('a', 'build', '--', *self.job('a'))
        p = self.queue('b', 'build', '--', *self.job('b'))
        broken = {'1.2.0': lambda s: 'if then\n' + s,
                  '1.2.1': lambda s: s.replace('  prog=${1##*/}\n', "  die 'no longer accepted'\n", 1)}
        for version, edit in broken.items():
            self.install(version, edit=edit)
            self.wait_for(lambda: f'{version}-' in self.get('b.out'), f'b to look at {version}')
        self.assertIn('no longer accepted', self.get('b.out'))
        self.install('1.3.0', launcher=lambda s: s.replace('$stamp 1"', '$stamp 2"'))  # another hand-over
        self.still_waiting('b', 1.5)
        self.assertIn('waiting: b v1.1.1', self.status())
        self.install('1.0.9')  # going back counts too
        self.moved('1.0.9', 'b')
        self.assertIsNone(p.poll())
        self.open_gate('a'), self.wait_start('b'), self.open_gate('b')

    def test_who_holds_a_device_stays_and_a_reservation_moves(self):
        self.install('1.1.1')
        self.start('a', 'run', '--sim', 'ipad', '--', *self.job('a'))
        self.queue('b', 'run', '--sim', 'ipad', '--', *self.job('b'))
        n = self.launch('n', 'run', '--sim', 'iphone', '--', *self.job('n'), command=self.command, **ONE)
        self.wait_for(lambda: self.tickets(f'run.ticket.*.{n.pid}'), 'n to have a device and wait for a slot')
        r = self.queue('r', 'reserve', 'ipad', 'r')
        self.install('1.2.0')
        self.moved('1.2.0', 'b', 'r')
        self.assertIn('waiting: n v1.1.1', self.status())
        self.open_gate('a'), self.wait_start('n'), self.open_gate('n')
        self.wait_start('b'), self.open_gate('b')
        self.assertEqual(r.wait(timeout=30), 0)
        self.assertRegex(self.status(), r'ipad: r pid=\d+ since=[\d:]+ v1\.2\.0')
        self.berth('release', 'r', command=self.command)

    def test_what_the_new_version_would_refuse_stays(self):
        self.install('1.1.1')
        self.start('a', 'run', '--sim', 'ipad', '--', *self.job('a'))
        r = self.queue('r', 'reserve', 'ipad', 'r')
        self.queue('s', 'run', '--sim', 'ipad', '--', *self.job('s'))
        self.berth('reserve', 'iphone', 's', command=self.command, **{**ONE, 'BERTH_RUN_SLOTS': '2'})
        self.berth('resource', 'off', 'ipad', command=self.command)
        self.install('1.2.0')
        for log in ('state/guardian.r.run.log', 's.out'):
            self.wait_for(lambda: 'does not take this request' in self.get(log), f'a refusal in {log}')
        self.assertIn('r v1.1.1', [self.get(f'state/{n}').strip() for n in self.tickets('q-ipad.ticket.*')])
        self.berth('release', 's', command=self.command)
        self.open_gate('a')
        self.assertEqual(r.wait(timeout=30), 0)  # the reservation asked first
        self.berth('release', 'r', command=self.command)
        self.wait_start('s'), self.open_gate('s')

    def test_names_the_caller_exported_reach_the_job_unchanged(self):
        names = ('SKIP CHECK MOVE MOVED ASKED SETTLED HELD PREV OPENED copy base home version stamp new now was root f d '
                 'x t lane class device slot rule locks mark held use fd prog reason pattern previous children job count '
                 'holds niced cancelled start what timer over args extra CONF STATE OWNER DIR SELF VERSION RESOURCES '
                 'project cmd machine LANE QUEUE TAKEN DECLARED POLL JOBS RULE DETECTED')
        mine = {n: f'mine-{n}' for n in names.split()}
        show = ['build', '--', 'bash', '-c', 'for n in "$@"; do echo "$n=${!n}"; done', 'show', *mine]
        self.install('1.1.1')
        for command in (self.command, None):  # installed by brew, and run from the repository
            seen = dict(line.split('=', 1) for line in self.berth(*show, command=command, **mine).splitlines() if '=' in line)
            self.assertEqual({n: seen.get(n) for n in mine}, mine)

    def test_a_request_that_moved_still_has_the_variables_of_its_caller(self):
        mine = {'VERSION': 'two words', 'DIR': '/mine', 'x': "a'b", 'lane': 'l1\nl2'}
        self.install('1.1.1')
        self.start('a', 'build', '--', *self.job('a'))
        self.queue('b', 'build', '--', 'bash', '-c', 'printf "%s|" "$VERSION" "$DIR" "$x" "$lane" "${BERTH_WAS_DIR-unset}" '
                   '> "$DIARY.env"', **mine)
        self.install('1.2.0')
        self.moved('1.2.0', 'b')
        self.open_gate('a')
        self.wait_for(lambda: self.get('diary.env').endswith('unset|'), 'b to run')
        self.assertEqual(self.get('diary.env'), "two words|/mine|a'b|l1\nl2|unset|")

    def test_the_rule_as_it_was_when_the_request_was_made(self):
        self.put('conf/rules/go.conf', 'programs=go\nenv=FOO=limit\nenv_default=1X=2\n')
        self.fake('go', 'echo "start go FOO=${FOO:-}" >> "$DIARY"\n')
        self.install('1.1.1')
        self.start('a', 'build', '--', *self.job('a'))
        self.queue('b', 'build', '--', 'go', 'build')
        os.remove(f'{self.tmp}/conf/rules/go.conf')
        self.open_gate('a')
        self.wait_for(lambda: 'start go' in self.get('diary'), 'go to run')
        self.assertIn('start go FOO=limit', self.get('diary'))
        self.assertIn("ignoring '1X'", self.get('b.out'))

    def test_descriptors_of_the_caller_reach_the_job(self):
        self.install('1.1.1')
        self.start('a', 'build', '--', *self.job('a'))
        p = subprocess.Popen(['bash', '-c', 'exec 3>"$1"; exec "$2" build -- bash -c "echo kept >&3"', 'x',
                              f'{self.tmp}/three', self.command], env={**self.env, **ONE, 'BERTH_OWNER': 'b'},
                             cwd=self.tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.wait_queued('b')
        self.install('1.2.0')
        self.moved('1.2.0', 'b')
        self.open_gate('a')
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.get('three'), 'kept\n')

    def test_a_request_that_moved_is_cancelled_as_any_other(self):
        self.install('1.1.1')
        self.start('a', 'build', '--', *self.job('a'))
        b = self.queue('b', 'build', '--', *self.job('b'))
        self.queue('c', 'build', '--', *self.job('c'))
        self.install('1.2.0')
        self.moved('1.2.0', 'b', 'c')
        b.send_signal(signal.SIGTERM), b.wait(timeout=10)
        self.open_gate('a'), self.wait_start('c'), self.open_gate('c')
        self.assertEqual(self.started(), ['a', 'c'])


if __name__ == '__main__':
    unittest.main()
