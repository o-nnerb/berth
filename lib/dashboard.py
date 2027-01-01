#!/usr/bin/env python3
"""Dashboard: a local, read-only web page.

  berth dashboard                starts it in the background and opens the browser
  berth dashboard --no-open      starts it and only prints the address
  berth dashboard --foreground   runs in this terminal until Ctrl+C
  berth dashboard --stop         stops it
"""
import argparse, ctypes, fcntl, hashlib, hmac, json, os, re, secrets, signal, subprocess, sys, tempfile, time, urllib.parse, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
from common import CORE, STATE, read

PORT = int(common.number('BERTH_PORT', 'port', 8770))
VERSION = next((x.partition('=')[2] for x in read(os.path.join(common.LIB, CORE)).splitlines() if x.startswith('VERSION=')), '')
active_at = {}  # lock -> last time the job used CPU
peak = {'ram': 0.0}  # highest memory use since the dashboard started


def output(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout


libc = None
if common.MAC:
    libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    libc.mach_host_self.restype = ctypes.c_uint
ticks_before = []


def ticks():
    """System CPU counters (user, system, idle, nice)."""
    if not libc:  # /proc/stat: user nice system idle iowait irq softirq steal
        c = [int(x) for x in read('/proc/stat').split('\n', 1)[0].split()[1:9]]
        return [c[0], c[2] + sum(c[5:]), c[3] + c[4], c[1]]
    info, n = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
    libc.host_statistics(libc.mach_host_self(), 3, info, ctypes.byref(n))  # 3 = HOST_CPU_LOAD_INFO
    return list(info)


def cpu_total():
    """Use of all cores since the last reading. Adding up ps %cpu underestimates a lot."""
    before = ticks_before[0] if ticks_before else ticks()
    if not ticks_before:
        time.sleep(0.5)
    current = ticks()
    ticks_before[:] = [current]
    d = [(a - b) % 2 ** 32 for a, b in zip(current, before)]
    return round(100 * (1 - d[2] / sum(d))) if sum(d) else 0


def linux_pressure():
    """1 normal, 2 high, 4 critical, as macOS numbers it; from the share of time stalled on memory."""
    stalled = {kind: float(v) for kind, v in re.findall(r'^(some|full) avg10=([\d.]+)', read('/proc/pressure/memory'), re.M)}
    return 4 if stalled.get('full', 0) > 10 else 2 if stalled.get('some', 0) > 10 else 1


def linux_memory():
    v = {k: int(n) for k, n in re.findall(r'^(\w+):\s+(\d+)', read('/proc/meminfo'), re.M)}  # in kB
    gb = 2.0 ** 20
    ram = round((v['MemTotal'] - v['MemAvailable']) / gb, 1)
    peak['ram'] = max(peak['ram'], ram)
    return {'used': ram, 'peak': peak['ram'], 'total': round(v['MemTotal'] / gb),
            'swap': round((v['SwapTotal'] - v['SwapFree']) / gb, 1), 'pressure': linux_pressure()}


def memory():
    """Same math as Activity Monitor: app memory + wired + compressed."""
    if not common.MAC:
        return linux_memory()
    vm = output('vm_stat')
    page = int(re.search(r'page size of (\d+)', vm).group(1))
    v = {k.strip('"'): int(n) for k, n in re.findall(r'^(.+?):\s+(\d+)\.', vm, re.M)}
    used = v['Anonymous pages'] - v.get('Pages purgeable', 0) + v['Pages wired down'] + v['Pages occupied by compressor']
    gb = 2.0 ** 30
    ram = round(used * page / gb, 1)
    peak['ram'] = max(peak['ram'], ram)
    swap = re.search(r'used = ([\d.,]+)M', output('sysctl', '-n', 'vm.swapusage'))
    return {
        'used': ram, 'peak': peak['ram'], 'total': round(int(output('sysctl', '-n', 'hw.memsize')) / gb),
        'swap': round(float(swap.group(1).replace(',', '.')) / 1024, 1) if swap else 0,
        'pressure': int(output('sysctl', '-n', 'kern.memorystatus_vm_pressure_level') or 1),
    }


def alive(pid):
    # process numbers get reused: it only counts if the pid is still a queue process
    try:
        os.kill(int(pid), 0)
        cmd = output('ps', '-ww', '-p', str(int(pid)), '-o', 'command=')
    except (OSError, ValueError):
        return False
    return CORE in cmd


def locked(lock):
    """Only used when the noted owner is already dead: try the lock and release it at once."""
    try:
        with open(os.path.join(STATE, lock + '.lock'), 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def processes():
    out = output('ps', '-ww', '-axo', 'pid=,ppid=,%cpu=,etime=,command=')
    procs, children = {}, {}
    for line in out.splitlines():
        c = line.split(None, 4)
        if len(c) < 5:
            continue
        pid, ppid = int(c[0]), int(c[1])
        procs[pid] = {'ppid': ppid, 'cpu': float(c[2].replace(',', '.')), 'etime': c[3], 'cmd': c[4]}
        children.setdefault(ppid, []).append(pid)
    common.measure_cpu(procs)
    return procs, children


def tree(root, children):
    todo, found = [root], []
    while todo:
        p = todo.pop()
        found.append(p)
        todo += children.get(p, [])
    return found


def name_of(cmd):
    return os.path.basename(cmd.split(' ', 1)[0])


def summary(cmd):
    """xcodebuild build-for-testing · scheme X, as far as the rules say what to show."""
    p = cmd.split()
    prog = os.path.basename(p[0])
    for rule in common.enabled_definitions('rules'):
        option = rule.get('label_option')
        if option and prog in rule.get('programs', '').split():
            action = next((a for a in p if a in rule.get('shows', '').split()), 'build')
            value = p[p.index(option) + 1] if option in p and p.index(option) + 1 < len(p) else ''
            return ' '.join(x for x in (prog, action, value) if x)
    if prog in ('bash', 'zsh', 'sh') and len(p) > 1 and not p[1].startswith('-'):
        return os.path.basename(p[1])
    return ' '.join([prog] + p[1:2])


def activity(root, procs, children):
    ids = [i for i in tree(root, children) if i in procs]
    cmds = [procs[i]['cmd'] for i in ids]
    mains, compilers = common.rule_words('processes'), common.rule_words('compilers')
    target = next((c for c in cmds if name_of(c) in mains), None)
    if not target:
        target = next((c for c in cmds[1:] if name_of(c) not in ('bash', 'sleep', 'perl', 'zsh', 'sh')), None)
    testing = common.rule_words('testing')
    return {
        'command': summary(target) if target else '',
        'testing': bool(target) and any(a in testing for a in target.split()),
        'cpu': round(sum(procs[i]['cpu'] for i in ids)),
        'compilers': sum(name_of(c) in compilers for c in cmds),
    }, ids


def slot_rows():
    """(label, lock, waiting queue, group), in the order they show on screen."""
    rows = []
    for lane in ('build', 'run'):
        # the file first: the dashboard stays up and follows berth config set
        current = common.pairs(common.config_file()).get(lane + '_slots', '')
        total = int(current if current.isdigit() else os.environ.get(f'BERTH_{lane.upper()}_SLOTS', '1'))
        for i in range(1, total + 1):
            lock = f'{lane}.{i}' if i > 1 else lane
            rows.append((f'{lane} {i}' if i > 1 else lane, lock, lock, ''))
    for n in sorted(os.listdir(STATE) if os.path.isdir(STATE) else []):
        if n.startswith('tool-') and n.endswith('.lock'):
            rows.append((n[5:-5] + ' (one at a time)', n[:-5], n[:-5], ''))
    off = common.disabled()
    values = common.pairs(common.RESOURCES)
    for cls, ids in common.resources().items():
        on = [i for i in ids if i not in off]
        for n, i in enumerate(ids):
            title = values.get('group.' + cls) or (common.kind_of(i) or {}).get('title')
            group = 'group:' + title if title else 'other'
            label = f'{cls}#{n + 1}' if n else cls
            if i in off:
                rows.append((label + ' · off', None, None, group))
            else:
                rows.append((label, 'dev-' + i, 'q-' + cls if i == on[0] else 'dev-' + i, group))
    return rows


def lower(version):
    """Whether a job of that version is older than this dashboard."""
    try:
        return [int(x) for x in version.split('.')] < [int(x) for x in VERSION.split('.')]
    except ValueError:  # no version recorded
        return False


def watchdog(now):
    try:
        d = json.loads(read(os.path.join(STATE, 'watchdog.json')))
        return {'running': now - d['when'] < 120, 'alerts': d['alerts'], 'fixes': d['fixes'][::-1][:5]}
    except (ValueError, KeyError):
        return {'running': False, 'alerts': [], 'fixes': []}


def state():
    now = time.time()
    procs, children = processes()
    in_slots = set()
    older = set()  # processes of the queue, holding or waiting, on a lower version
    names = os.listdir(STATE) if os.path.isdir(STATE) else []
    slots = []
    for label, lock, queue, group in slot_rows():
        v = {'name': label, 'owner': None, 'waiting': [], 'group': group}
        if lock is None:
            slots.append(v)
            continue
        note = os.path.join(STATE, lock + '.owner')
        text = read(note)
        if text:
            parts = text.split()
            pid = next((p[4:] for p in parts if p.startswith('pid=')), '')
            if alive(pid) or locked(lock):
                v['owner'] = parts[0]
                v['version'] = next((x[1:] for x in parts[1:] if x.startswith('v')), '')
                if lower(v['version']):
                    older.add(pid)
                v['age'] = int(now - os.path.getmtime(note)) if os.path.exists(note) else 0
                root = int(pid) if pid.isdigit() else 0
                c = procs.get(root, {}).get('cmd', '').split()
                if '_hold' in c:  # reservation: look at the watched process
                    i = c.index('_hold')
                    watched = c[i + 2] if len(c) > i + 2 else '0'
                    if watched != '0':
                        in_slots.update(tree(root, children))
                        root = int(watched)
                    else:
                        v['reserved'] = True
                a, ids = activity(root, procs, children)
                in_slots.update(ids)
                v.update(a)
                if a['cpu'] > 5 or lock not in active_at:
                    active_at[lock] = now
                v['idle'] = int(now - active_at[lock])
        if not v['owner']:
            active_at.pop(lock, None)
        for n in sorted(x for x in names if x.startswith(queue + '.ticket.')):
            who, _, version = read(os.path.join(STATE, n)).partition(' v')
            pid = n.rsplit('.', 1)[1]
            if who and alive(pid):
                try:
                    since = float(n[len(queue + '.ticket.'):].rsplit('.', 1)[0])
                except ValueError:
                    since = now
                v['waiting'].append({'who': who, 'version': version, 'age': int(now - since)})
                if lower(version):
                    older.add(pid)
                in_slots.update(tree(int(pid), children))
        slots.append(v)
    outside, compilers = [], common.rule_words('compilers')
    for i, p in procs.items():
        if CORE in p['cmd']:
            in_slots.update(tree(i, children))
    is_outside = common.outside_checker()
    for i, p in procs.items():
        if i not in in_slots and is_outside(name_of(p['cmd']), p['cmd']):
            outside.append({'command': summary(p['cmd']), 'age': p['etime'], 'parent': summary(procs.get(p['ppid'], p)['cmd'])})
    history = []
    for line in read(os.path.join(STATE, 'history.tsv')).splitlines()[-12:]:
        c = line.split('\t')
        if len(c) == 6 and c[0].isdigit():
            history.append({'time': time.strftime('%H:%M', time.localtime(int(c[0]))), 'lane': c[1], 'who': c[2],
                            'seconds': int(c[3]), 'rc': int(c[4]), 'command': c[5]})
    return {
        'time': time.strftime('%H:%M:%S'), 'version': VERSION,
        'project': os.environ.get('BERTH_PROJECT', 'default'),
        'load': round(os.getloadavg()[0]), 'cores': os.cpu_count(),
        'compilers': sum(name_of(p['cmd']) in compilers for p in procs.values()),
        'cpu': cpu_total(),
        'memory': memory(),
        'disk': round(common.disk_free_gb()), 'risk': common.risk_gb(),
        'slots': slots, 'outside': outside, 'history': history[::-1], 'watchdog': watchdog(now), 'older': len(older),
    }


PAGE = """<!doctype html><html lang="en-US"><meta charset="utf-8"><title>Berth</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#f5f5f7;--c:#fff;--t:#1d1d1f;--s:#6e6e73;--l:#e5e5ea;--ok:#1a7f37;--al:#9a6700;--er:#c62828}
@media(prefers-color-scheme:dark){:root{--bg:#161618;--c:#232326;--t:#f2f2f7;--s:#98989d;--l:#38383a;--ok:#4cd964;--al:#ffd60a;--er:#ff6961}}
body{margin:0;padding:20px;background:var(--bg);color:var(--t);font:14px/1.45 -apple-system,system-ui,sans-serif;max-width:860px;margin:auto}
h1{font-size:19px;margin:0}h2{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--s);margin:22px 0 8px}
.top{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}
.muted{color:var(--s)}.ok{color:var(--ok)}.warn{color:var(--al)}.bad{color:var(--er)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.grid.pairs{grid-template-columns:repeat(2,minmax(0,1fr))}
.card{background:var(--c);border:1px solid var(--l);border-radius:12px;padding:12px 14px;min-width:0;overflow-wrap:anywhere}
h1 span{font-size:13px;font-weight:400}
.who{font-size:17px;font-weight:600}.bar{height:6px;border-radius:3px;background:var(--l);margin:6px 0;overflow:hidden}.bar i{display:block;height:100%;background:currentColor}ol{margin:8px 0 0;padding-left:20px}
table{width:100%;border-collapse:collapse}td{padding:5px 8px 5px 0;border-bottom:1px solid var(--l);vertical-align:top}
</style>
<div class="top"><h1>Berth</h1><span class="muted" id="top">loading…</span></div>
<h2>Machine</h2><div class="grid" id="machine"></div>
<h2>Watchdog</h2><div class="card" id="watchdog"></div>
<h2>Slots</h2><div class="grid" id="slots"></div>
<div id="block-other" hidden><h2>Other resources</h2><div class="grid pairs" id="other"></div></div>
<div id="groups"></div>
<div id="block-outside" hidden><h2>Outside the queue</h2><div class="card" id="outside"></div></div>
<h2>Finished</h2><div class="card"><table id="history"></table></div>
<script>
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e};
const $=id=>document.getElementById(id);
let mine=''; // the dashboard's version: a request shows its own only when it differs
const other=(node,version)=>{if(version&&version!==mine)node.append(el('span','muted',' · v'+version))};
const dur=s=>s<60?s+' s':s<3600?Math.floor(s/60)+' min '+(s%60)+' s':Math.floor(s/3600)+' h '+Math.floor(s%3600/60)+' min';
function card(v){
  const d=el('div','card');d.append(el('div','muted',v.name+(v.waiting.length?' · '+v.waiting.length+' waiting':'')));
  if(!v.owner){d.append(el('div','who muted','free'))}else{
    const w=el('div','who',v.owner);other(w,v.version);d.append(w);
    d.append(el('div','muted',(v.command||(v.reserved?'reserved for interactive use':'between commands'))+' · for '+dur(v.age)));
    if(v.testing){
      d.append(el('div','ok','● tests running'));
    }else if(!v.reserved){
      const moving=v.idle<60;
      d.append(el('div',moving?'ok':'warn',moving?'● working · CPU '+v.cpu+'%'+(v.compilers?' · '+v.compilers+' compilers':''):'● no CPU use for '+dur(v.idle)));
    }
  }
  if(v.waiting.length){const o=el('ol');v.waiting.forEach(e=>{const i=el('li','',e.who);other(i,e.version);i.append(el('span','muted',' · waiting '+dur(e.age)));o.append(i)});d.append(o)}
  return d}
function meter(title,value,fraction,kind,detail){
  const d=el('div','card');d.append(el('div','muted',title),el('div','who',value));
  const b=el('div','bar '+kind),i=el('i');i.style.width=Math.min(100,Math.round(fraction*100))+'%';b.append(i);
  d.append(b,el('div','muted',detail));return d}
async function refresh(){
  try{
    const r=await fetch('state'+location.search,{cache:'no-store'});
    if(r.status===403){const t=$('top');t.textContent='open the address that berth dashboard prints';t.className='bad';return}
    const e=await r.json();
    const high=e.load>e.cores*3,m=e.memory;
    const pressure={1:['normal pressure','ok'],2:['high pressure','warn'],4:['critical pressure','bad']}[m.pressure]||['pressure ?','muted'];
    $('machine').replaceChildren(
      meter('CPU',e.cpu+'%',e.cpu/100,high?'warn':'ok','load '+e.load+' on '+e.cores+' cores · '+e.compilers+' compilers'),
      meter('Memory',m.used.toLocaleString('en-US')+' of '+m.total+' GB',m.used/m.total,pressure[1],pressure[0]+' · swap '+m.swap.toLocaleString('en-US')+' GB · peak '+m.peak.toLocaleString('en-US')+' GB'));
    const name=e.project==='default'?'Berth':'Berth · '+e.project;document.title=name;document.querySelector('h1').textContent=name;
    mine=e.version;if(mine)document.querySelector('h1').append(el('span','muted',' v'+mine));
    const t=$('top');t.textContent=e.disk+' GB free on disk'+(e.disk<e.risk?' · AT RISK (limit '+e.risk+' GB)':'')+' · '+e.time;t.className=e.disk<e.risk?'bad':'muted';
    for(const g of ['','other']){const c=e.slots.filter(v=>v.group===g);$(g||'slots').replaceChildren(...c.map(card));if(g)$('block-'+g).hidden=!c.length}
    const names=[...new Set(e.slots.map(v=>v.group).filter(g=>g.startsWith('group:')))];
    $('groups').replaceChildren(...names.map(g=>{const b=el('div'),grid=el('div','grid pairs');grid.append(...e.slots.filter(v=>v.group===g).map(card));b.append(el('h2','',g.slice(6)),grid);return b}));
    const w=e.watchdog;
    $('watchdog').replaceChildren(
      el('div',w.alerts.length?'bad':w.running?'ok':'muted',w.alerts.length?'● '+w.alerts.length+' alert(s)':w.running?'● nothing wrong':'○ stopped (it starts with the next request to the queue)'),
      ...w.alerts.map(a=>el('div','bad',a)),
      ...(e.older?[el('div','warn','● '+e.older+(e.older>1?' jobs are':' job is')+' on a lower version than the dashboard')]:[]),...w.fixes.map(c=>el('div','muted','fixed '+c)));
    $('block-outside').hidden=!e.outside.length;
    $('outside').replaceChildren(...e.outside.map(f=>el('div','warn',f.command+' · for '+f.age+' · started by '+f.parent)));
    const h=$('history');
    h.replaceChildren(...e.history.map(x=>{const r=el('tr');r.append(el('td','muted',x.time),el('td','',x.who),el('td','muted',x.lane+' · '+x.command),el('td','',dur(x.seconds)),el('td',x.rc?'bad':'ok',x.rc?'failed ('+x.rc+')':'ok'));return r}));
    if(!e.history.length){const r=el('tr');r.append(el('td','muted','nothing finished since the history started'));h.append(r)}
  }catch(_){const t=$('top');t.textContent='dashboard stopped: run berth dashboard again';t.className='bad'}
  setTimeout(refresh,3000)}
refresh();
</script></html>"""


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get('Host', '').split(':')[0] not in ('localhost', '127.0.0.1'):
            return self.send_error(403)
        address = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(address.query)
        if self.path == '/whoami':
            body, kind = json.dumps(identity()).encode(), 'application/json'
        elif address.path == '/' and 'once' in query:
            # the browser gets an address that works one time, so the key never shows up in a process list
            if not spend(query['once'][0]):
                return self.send_error(403)
            self.send_response(302)
            self.send_header('Location', '/?key=' + key())
            self.send_header('Content-Length', '0')
            return self.end_headers()
        elif address.path == '/':
            body, kind = PAGE.encode(), 'text/html; charset=utf-8'
        elif address.path == '/state':
            # other users of this computer reach the port too: the key is in the state folder, only yours to read
            secret, given = key(), query.get('key', [''])[0]
            if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
                return self.send_error(403)
            body, kind = json.dumps(state()).encode(), 'application/json'
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def code():
    """Changes with every release, so that a dashboard left from an earlier one is replaced."""
    with open(os.path.abspath(__file__), 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


CODE = code()


def identity():
    return {'app': 'berth', 'state': STATE, 'pid': os.getpid(), 'code': CODE}


def key(state=STATE):
    """The dashboard's key, made on first use; empty if it cannot be written, and then nothing is served."""
    path = os.path.join(state, 'dashboard.key')
    if not read(path):
        try:
            os.makedirs(state, mode=0o700, exist_ok=True)
            fd, new = tempfile.mkstemp(dir=state)  # complete before it has the name
            try:
                with os.fdopen(fd, 'w') as f:
                    f.write(secrets.token_urlsafe(16))
                if os.path.exists(path) and not read(path):
                    os.replace(new, path)  # left empty by a full disk
                else:
                    os.link(new, path)
            finally:
                if os.path.exists(new):
                    os.remove(new)
        except OSError:
            pass
    return read(path)


def one_time_url(port):
    token = secrets.token_urlsafe(16)
    path = os.path.join(STATE, 'dashboard.once')
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        f.write(token)
    return f'http://localhost:{port}/?once={token}'


def spend(token):
    """Is it the address that was just opened? It counts once, and for a minute."""
    path = os.path.join(STATE, 'dashboard.once')
    try:
        fresh = time.time() - os.path.getmtime(path) < 60
        if not fresh or not hmac.compare_digest(token.encode(), read(path).encode()):
            return False
        os.remove(path)
    except OSError:
        return False
    return True


def ports():
    if not 0 < PORT < 65536:
        sys.exit('berth: port must be between 1 and 65535; change with: berth config set port N')
    return range(PORT, min(PORT + 10, 65536))


def whoami(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/whoami', timeout=2) as r:
            d = json.load(r)
        return d if isinstance(d, dict) else {}
    except Exception:  # whatever is on the port, HTTP or not
        return {}


def running():
    """(port, pid, code) of this user's own dashboard, or None. Another user or program does not count."""
    for port in ports():
        d = whoami(port)
        if d.get('app') == 'berth' and d.get('state') == STATE:
            return port, d.get('pid'), d.get('code')


def url(port, state=STATE):
    return f'http://localhost:{port}/?key={key(state)}'


def serve():
    for port in ports():
        try:
            server = ThreadingHTTPServer(('127.0.0.1', port), Page)
        except OSError:
            continue
        print('dashboard at', url(port), '(Ctrl+C to stop)', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    sys.exit(f'berth: ports {PORT} to {PORT + 9} are taken; change with: berth config set port N')


def start():
    """The port of the dashboard, starting one in the background if needed."""
    found = running()
    if found and found[2] == CODE:
        return found[0]
    if found:  # from another version: its page does not take this one's key
        stop()
        for _ in range(100):
            if not running():
                break
            time.sleep(0.1)
    child = subprocess.Popen([sys.executable, '-I', '-B', os.path.abspath(__file__), '--foreground'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    for _ in range(100):
        found = running()
        if found:
            return found[0]
        if child.poll() is not None:
            break
        time.sleep(0.1)
    sys.exit('berth: the dashboard did not start; try: berth dashboard --foreground')


def stop():
    found = running()
    if not found:
        return print('the dashboard is not running')
    pid = found[1]
    if 'dashboard.py' not in output('ps', '-ww', '-p', str(int(pid)), '-o', 'command='):
        sys.exit('berth: that process does not look like the dashboard; not stopping it')
    os.kill(int(pid), signal.SIGTERM)
    print('dashboard stopped')


def main():
    ap = argparse.ArgumentParser(prog='berth dashboard', description='Local web dashboard.')
    group = ap.add_mutually_exclusive_group()
    group.add_argument('--no-open', action='store_true', help='do not open the browser')
    group.add_argument('--foreground', action='store_true', help='run in this terminal')
    group.add_argument('--stop', action='store_true', help='stop it')
    o = ap.parse_args()
    if o.foreground:
        return serve()
    if o.stop:
        return stop()
    port = start()
    print('dashboard at', url(port))
    if not o.no_open:
        webbrowser.open(one_time_url(port))


if __name__ == '__main__':
    main()
