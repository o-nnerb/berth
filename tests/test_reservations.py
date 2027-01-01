"""One owner at a time, through cancellation and reservations."""
import glob, os, signal, time, unittest

from harness import IPHONE1, IPHONE2, IPAD, Sandbox

# told to stop, it takes a while (or never does)
SLOW = 'trap \'echo "term $0" >> "$DIARY"; sleep 1; echo "end $0" >> "$DIARY"; exit 0\' TERM; echo "start $0" >> "$DIARY"; while :; do sleep 0.1; done'
DEAF = 'trap "" TERM; echo "start $0" >> "$DIARY"; while :; do sleep 0.1; done'


class Cancel(Sandbox):
    def next_in_line(self):
        self.launch('b', 'run', '--sim', 'ipad', '--', *self.job('b', '{udid}'))
        self.wait_queued('b')

    def test_nothing_is_released_before_the_job_is_gone(self):
        a = self.launch('a', 'run', '--sim', 'ipad', '--', 'bash', '-c', SLOW, 'a', '{udid}')
        self.wait_start('a'), self.next_in_line()
        a.send_signal(signal.SIGTERM)
        self.wait_start('b')
        lines = self.get('diary').splitlines()
        self.assertLess(lines.index('end a'), next(i for i, x in enumerate(lines) if x.startswith('start b')))
        self.assertEqual(a.wait(timeout=10), 143)

    def test_a_job_that_ignores_term_is_killed(self):
        a = self.launch('a', 'run', '--sim', 'ipad', '--', 'bash', '-c', DEAF, 'a', '{udid}', BERTH_KILL_AFTER_S='1')
        self.wait_start('a'), self.next_in_line()
        a.send_signal(signal.SIGINT)
        self.wait_start('b')
        self.assertNotEqual(a.wait(timeout=10), 0)


class Reservation(Sandbox):
    def mark(self, owner='me'):
        return f'{self.tmp}/state/active.{owner}.run'

    def reserve(self, *args, **kw):
        return self.berth('reserve', *args, **kw).strip().splitlines()[-1]

    def free(self, label):
        return f'{label}: free' in self.berth('status')

    def test_it_only_serves_what_it_holds(self):
        self.assertEqual(self.reserve('iphone', 'me'), IPHONE1)
        out = self.berth('run', '--sim', 'ipad', '--', 'true', rc=2, BERTH_OWNER='me')
        self.assertIn("not 'ipad'", out)
        self.assertIn("not 'ipad'", self.berth('reserve', 'ipad', 'me', rc=2))
        self.assertEqual(self.reserve('iphone', 'me'), IPHONE1)
        out = self.berth('run', '--sim', 'iphone', '--', 'echo', '{udid}', BERTH_OWNER='me')
        self.assertIn(IPHONE1, out)
        self.berth('release', 'me')

    def test_it_does_not_expire_while_a_job_uses_it(self):
        self.reserve('ipad', 'me')
        self.launch('me', 'run', '--sim', 'ipad', '--', *self.job('a', '{udid}')), self.wait_start('a')
        os.utime(self.mark(), (1, 1))  # long past its time
        time.sleep(0.8)
        self.assertFalse(self.free('ipad'))
        self.assertGreater(os.path.getmtime(self.mark()), 1)
        self.open_gate('a')
        self.wait_for(lambda: not glob.glob(f'{self.tmp}/state/user.*'), 'the job to end')
        os.utime(self.mark(), (1, 1))
        self.wait_for(lambda: self.free('ipad'), 'the reservation to expire')

    def test_a_release_in_the_middle_of_the_expiry_check_is_not_undone(self):
        # the mark goes away just as the guardian looks at its age, which then reads as expired
        self.fake('find', 'if [ -e "$GATES/vanish" ] && [ "${1##*/}" = active.me.run ]; then mv "$1" "$GATES/gone"; fi\n'
                          'exec /usr/bin/find "$@"\n')
        self.reserve('ipad', 'me')
        self.launch('me', 'run', '--sim', 'ipad', '--', *self.job('a', '{udid}')), self.wait_start('a')
        self.open_gate('vanish')
        self.wait_for(lambda: os.path.exists(f'{self.gates}/gone'), 'the release')
        time.sleep(0.5)
        self.assertFalse(os.path.exists(self.mark()))
        self.open_gate('a')
        self.wait_for(lambda: self.free('ipad'), 'the device to be free')

    def test_released_during_a_job_the_device_waits_for_the_job(self):
        self.reserve('ipad', 'me')
        self.launch('me', 'run', '--sim', 'ipad', '--', *self.job('a', '{udid}')), self.wait_start('a')
        self.berth('release', 'me')
        self.launch('b', 'run', '--sim', 'ipad', '--', *self.job('b', '{udid}')), self.wait_queued('b')
        self.still_waiting('b')
        self.open_gate('a'), self.wait_start('b')
        self.assertEqual(self.resource_of('b'), IPAD)

    def test_reserving_again_at_once_leaves_only_one(self):
        slow = {'BERTH_POLL': '1'}
        self.reserve('iphone', 'me', **slow)
        self.berth('release', 'me')
        self.assertIn(self.reserve('iphone', 'me', **slow), (IPHONE1, IPHONE2))
        self.wait_for(lambda: self.berth('status').count(': me ') == 2, 'one slot and one device held')  # run + iphone
        self.berth('release', 'me')
        self.wait_for(lambda: self.berth('status').count(': me ') == 0, 'everything to be free')


if __name__ == '__main__':
    unittest.main()
