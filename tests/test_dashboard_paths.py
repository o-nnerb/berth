"""The parts of the dashboard a browser does not reach: the macOS counters and the ways it can fail to start."""
from test_watchdog_cleanup import InProcess

SETUP = '''
import fcntl, json, os, sys, time, types, common, dashboard
def path(name):
    return os.path.join(dashboard.STATE, name)
def left(call):
    try:
        call()
    except SystemExit as e:
        return str(e.code)
'''


class Dashboard(InProcess):
    def run_it(self, code, **env):
        return self.python(SETUP + code, **env)

    def test_macos_memory_and_cpu(self):
        out = self.run_it('''
answers = {'vm_stat': 'Mach Virtual Memory Statistics: (page size of 16384 bytes)\\nAnonymous pages: 65536.\\n'
                      'Pages purgeable: 0.\\nPages wired down: 65536.\\n"Pages occupied by compressor": 0.\\n',
           'vm.swapusage': 'total = 2048.00M  used = 1024.00M', 'hw.memsize': str(16 * 2**30),
           'kern.memorystatus_vm_pressure_level': '2'}
common.MAC = True
dashboard.output = lambda *cmd: answers[cmd[-1]]
print(json.dumps(dashboard.memory()))
dashboard.libc = types.SimpleNamespace(host_statistics=lambda *a: 0, mach_host_self=lambda: 0)
dashboard.ctypes.byref = lambda x: x
print(dashboard.cpu_total())
''')
        memory, cpu = out.strip().split('\n')
        self.assertEqual(memory, '{"used": 2.0, "peak": 2.0, "total": 16, "swap": 1.0, "pressure": 2}')
        self.assertEqual(cpu, '0')

    def test_what_is_in_the_state_folder(self):
        self.put('conf/resources', 'ipad=one two\ndisabled=two\n')
        out = self.run_it('''
for name in ('tool-gradle.lock', 'build.lock'):
    open(path(name), 'w').close()
print([r[0] for r in dashboard.slot_rows()])
print(dashboard.alive('x'), dashboard.alive(10**8), dashboard.locked('build'))
f = open(path('build.lock'), 'a'); fcntl.flock(f, fcntl.LOCK_EX); print(dashboard.locked('build'))
print(dashboard.watchdog(time.time())['running'], dashboard.summary('bash /x/build.sh'))
''')
        rows, alive, locked, rest = out.strip().split('\n')
        for label in ('gradle (one at a time)', 'ipad', 'ipad#2 · off'):
            self.assertIn(label, rows)
        self.assertEqual((alive, locked, rest), ('False False False', 'True', 'False build.sh'))

    def test_a_reservation_and_a_waiting_request(self):
        out = self.run_it('''
core = f'/bin/bash {dashboard.CORE}'
procs = {10: {'ppid': 1, 'cpu': 0, 'etime': '1', 'cmd': core + ' _hold run 0 15'},
         11: {'ppid': 1, 'cpu': 0, 'etime': '1', 'cmd': core + ' _hold build 20 15'},
         20: {'ppid': 1, 'cpu': 50.0, 'etime': '1', 'cmd': 'xcodebuild build -scheme App'},
         30: {'ppid': 1, 'cpu': 0, 'etime': '1', 'cmd': core + ' run -- x'}}
dashboard.processes = lambda: (procs, {})
dashboard.alive = lambda pid: str(pid) in ('10', '11', '30')
open(path('run.owner'), 'w').write('ann pid=10 since=00:00:00 v1')
open(path('build.owner'), 'w').write('bob pid=11 since=00:00:00 v1')
open(path('run.ticket.oops.30'), 'w').write('cy v1')
open(path('history.tsv'), 'w').write('1000\\trun\\tann\\t3\\t0\\ttool\\n')
s = dashboard.state()
slots = {x['label'] if 'label' in x else x['name']: x for x in s['slots']}
assert s['version'] == dashboard.VERSION and dashboard.VERSION.count('.') == 2, s['version']
assert dashboard.lower('0.9.0') and not dashboard.lower(dashboard.VERSION) and not dashboard.lower('999.0.0') and not dashboard.lower('')
print(json.dumps([slots['run']['reserved'], slots['run']['waiting'][0]['who'], slots['build']['command'], len(s['history'])]))
''', BERTH_RUN_SLOTS='1')
        self.assertEqual(out.strip(), '[true, "cy", "xcodebuild build App", 1]')

    def test_the_ways_it_fails_to_start_or_stop(self):
        out = self.run_it('''
def taken(*a):
    raise OSError
dashboard.ThreadingHTTPServer = taken
print(left(dashboard.serve))
dashboard.PORT = 0; print(left(dashboard.ports)); dashboard.PORT = 8770
dashboard.running = lambda: None
dashboard.subprocess.Popen = lambda *a, **k: types.SimpleNamespace(poll=lambda: 1)
print(left(dashboard.start))
dashboard.stop()
dashboard.running = lambda: (8770, os.getpid(), 'x')
dashboard.output = lambda *a: 'something else'
print(left(dashboard.stop))
seen = [(8770, 1, 'old'), None, (8771, 2, dashboard.CODE)]
dashboard.running = lambda: seen.pop(0)
dashboard.stop = lambda: print('stopped the old one')
print(dashboard.start())
print(dashboard.spend('nothing'))
''')
        self.assertEqual(out.strip().split('\n'), [
            'berth: ports 8770 to 8779 are taken; change with: berth config set port N',
            'berth: port must be between 1 and 65535; change with: berth config set port N',
            'berth: the dashboard did not start; try: berth dashboard --foreground', 'the dashboard is not running',
            'berth: that process does not look like the dashboard; not stopping it', 'stopped the old one', '8771', 'False'])
