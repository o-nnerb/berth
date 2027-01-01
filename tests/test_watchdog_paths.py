"""What the watchdog does with each kind of leftover, with the process table made up."""
import os

from test_watchdog_cleanup import InProcess

# a process table of our own: {pid: (command, cpu, age, state)}, all children of nobody unless said
TABLE = '''
import fcntl, json, os, shutil, sys, time, watchdog, common
def table(entries, children=None):
    procs = {p: {'ppid': 1, 'stat': s, 'cpu': c, 'age': a, 'cmd': cmd} for p, (cmd, c, a, s) in entries.items()}
    watchdog.processes = lambda: (procs, dict(children or {}))
    return procs
def berth(cpu=0.0, args='run -- x'):
    return (f'/bin/bash {watchdog.CORE} {args}', cpu, 10**9, 'S')
def path(name):
    return os.path.join(watchdog.STATE, name)
def write(name, text='', age=0):
    with open(path(name), 'w') as f:
        f.write(text)
    if age:
        os.utime(path(name), (time.time() - age,) * 2)
held = []
def hold(name, owner):
    held.append(open(path(name + '.lock'), 'a'))
    fcntl.flock(held[-1], fcntl.LOCK_EX)
    write(name + '.owner', owner)
def twice():
    watchdog.check()
    return watchdog.check()
'''


class Check(InProcess):
    def run_table(self, code, **env):
        return self.python(TABLE + code, **env)

    def test_stalled_and_waiting_jobs_are_reported(self):
        out = self.run_table('''
hold('build', 'ann pid=100 since=00:00:00')
write('run.ticket.0000000001.000000.200', 'bob', age=3600)
table({100: berth(), 200: berth(), 300: ('xcodebuild build', 0.0, 3600, 'S')})
watchdog.stalled_since['build'] = time.time() - 10**6
print([a['text'] for a in twice()[0]])
''', BERTH_DISK_FREE_GB='1')
        for text in ('job of ann has used no CPU', 'bob has waited 60 min', 'outside the queue for 60 min', 'free on disk'):
            self.assertIn(text, out)

    def test_a_job_left_without_its_queue_keeps_its_slot_and_other_leftovers_do_not(self):
        out = self.run_table('''
hold('build', 'ann pid=100 since=00:00:00')
hold('run', 'bob pid=101 since=00:00:00')
write('job.100', '500'); write('helper.101', '0')
table({500: ('xcodebuild', 9.0, 10, 'S'), 501: ('/bin/sleep 99', 0.0, 10, 'S')})
watchdog.holders = lambda p: [500] if 'build' in p else [501]
alerts, _, fixes = twice()
print([a['text'] for a in alerts], fixes)
''')
        self.assertIn('a job without its queue is still running (from ann)', out)
        self.assertIn('freed run, held by leftovers (sleep)', out)

    def test_marks_notes_and_old_files_of_the_dead_are_removed(self):
        out = self.run_table('''
week = 10**7
write('build.owner', 'gone pid=999 since=00:00:00'); open(path('build.lock'), 'w').close()
write('active.gone.run', 'x'); write('job.998', '997'); write('helper.996', '995')
os.makedirs(path('waits')); write('waits/wait.994', 'x')
write('q.ticket.0000000001.000000.993', '', age=week); write('q.only.992', '', age=week)
open(path('dir-1.lock'), 'w').close(); os.utime(path('dir-1.lock'), (1, 1))
write('dir-1.owner', '')
code = os.environ['BERTH_CODE']
for name, age in (('1.0-1', week), ('1.0-2', week), ('1.0-3', 1000), ('.new.5', week), ('.other', week)):
    os.makedirs(os.path.join(code, name)); os.utime(os.path.join(code, name), (time.time() - age,) * 2)
open(os.path.join(code, '.current'), 'w').write('1.0-2 1')
table({})
twice()
print(sorted(os.listdir(watchdog.STATE))); print(sorted(os.listdir(code))); print(os.listdir(path('waits')))
''')
        state, code, waits = out.strip().split('\n')
        for name in ('build.owner', 'active.gone.run', 'job.998', 'helper.996', 'q.ticket', 'q.only', 'dir-1'):
            self.assertNotIn(name, state)
        self.assertEqual(code, "['.current', '.other', '1.0-2', '1.0-3']")
        self.assertEqual(waits, '[]')

    def test_cpu_of_daemons_and_devices_counts_for_the_job(self):
        self.put('conf/rules/odd.conf', 'programs=odd\ndaemons=OddDaemon\ndaemons_when=odd\n')
        self.put('conf/rules/bad.conf', 'programs=bad\ndaemons=(\ndaemons_when=odd\n')
        self.put('conf/devices/whole.conf', 'match=whole-*\nprocess=boot {id}\n')
        self.put('conf/devices/inner.conf', 'match=inner-*\nprocess=emu -port {port}\nprocess_child=guest\n')
        self.put('conf/devices/broken.conf', 'match=broken-*\nprocess=(\n')
        out = self.run_table('''
procs = table({1: ('OddDaemon', 5.0, 1, 'S'), 2: ('boot whole-1', 3.0, 1, 'S'), 3: ('emu -port 7', 0.0, 1, 'S'),
               4: ('guest', 2.0, 1, 'S')})
print(watchdog.daemon_cpu(['odd build'], procs), watchdog.device_cpu(['whole-1', 'inner-7', 'broken-1', 'none'], procs, {3: [4]}))
''')
        self.assertEqual(out.split(), ['5.0', '5.0'])
        self.assertIn('bad daemon pattern', self.get('state/watchdog.log'))
        self.assertIn('bad process pattern', self.get('state/watchdog.log'))

    def test_names_of_locks_and_open_files(self):
        self.put('conf/resources', 'ipad=one two\n')
        out = self.run_table('''
print([watchdog.label(n) for n in ('dev-two', 'q-ipad', 'tool-gradle', 'dir-9', 'build')])
print([watchdog.queue_of(n) for n in ('build.2', 'dev-one', 'dev-none', 'dir-9')])
f = open(path('open'), 'w')
print(os.getpid() in watchdog.holders(path('open')), watchdog.number_in('nothing'), watchdog.group_of(10**8))
''')
        self.assertEqual(out.strip().split('\n'), ["['ipad#2', 'ipad', 'gradle (one at a time)', 'same output folder', 'build']",
                                                   "['build', 'q-ipad', 'dev-none', 'dir-9']", 'True 0 0'])


class Loop(InProcess):
    def run_table(self, code, **env):
        return self.python(TABLE + code, **env)

    def test_alerts_are_notified_once_and_published(self):
        out = self.run_table('''
shown = []
watchdog.subprocess.run = lambda command, **k: shown.append(command[0])
for mac, found in ((True, None), (False, '/usr/bin/notify-send'), (False, None)):
    common.MAC, shutil.which = mac, lambda name: found
    watchdog.show_notification('hello')
common.MAC, shutil.which = False, lambda name: '/usr/bin/notify-send'
alerts = [{'key': 'k', 'text': 'stuck', 'notify': True}]
watchdog.publish(alerts, ['fixed one']); watchdog.publish(alerts, ['fixed two'])
d = json.load(open(path('watchdog.json')))
print(shown, d['alerts'], [f.split(' ', 1)[1] for f in d['fixes']])
''')
        self.assertEqual(out.strip(), "['osascript', 'notify-send', 'notify-send'] ['stuck'] ['fixed one', 'fixed two']")

    def test_one_pass_and_the_loop(self):
        out = self.run_table('''
table({})
sys.argv = ['watchdog.py', '--once']; watchdog.main()
sys.argv = ['watchdog.py']
watchdog.MAX_IDLE, watchdog.INTERVAL = -1, 0
watchdog.check = lambda: ([], False, [])
watchdog.main(); print('idle, left')
rounds = []
def failing():
    rounds.append(1)
    if len(rounds) == 1:
        raise ValueError('one bad read')
    if len(rounds) == 2:
        raise FileNotFoundError
    return [], False, []
watchdog.check = failing
watchdog.main(); print('after errors, left', len(rounds))
watchdog.check = lambda: (_ for _ in ()).throw(FileNotFoundError())
watchdog.os.path.isdir, watchdog.os.makedirs = lambda p: False, lambda *a, **k: None
watchdog.main(); print('state gone, left')
busy = open(path('watchdog.lock'), 'a'); fcntl.flock(busy, fcntl.LOCK_EX)
watchdog.main(); print('one is enough')
''')
        self.assertEqual(out.strip().split('\n'),
                         ['nothing wrong', 'idle, left', 'after errors, left 3', 'state gone, left', 'one is enough'])
        self.assertIn('one bad read', self.get('state/watchdog.log'))
