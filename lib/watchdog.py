#!/usr/bin/env python3
"""Queue watchdog. It only fixes what is safe (orphan ticket, owner note or mark; a slot held by
leftovers) and reports the rest. It never kills a process.

With cleanup=1 in the configuration it calls cleanup.py when the disk reaches the risk limit.

  watchdog.py          stays in the background while there is activity (one per state folder)
  watchdog.py --once   check now and print
"""
import fcntl, json, os, re, shutil, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
import events
from common import CORE, STATE, read

INTERVAL = float(os.environ.get('BERTH_WATCHDOG_SEC', 30))
MAX_WAIT = float(os.environ.get('BERTH_WATCHDOG_WAIT', 60))  # free slot with someone waiting longer than this
KEEP = 24 * 3600  # seconds that leftover files stay
STALLED = {'build': 600, 'run': 900}  # job using no CPU
MAX_IDLE = 1800  # exits after this long with nobody queued

seen = {}  # key -> consecutive rounds in which the condition showed up
stalled_since = {}
notified = {}  # key -> when


def remove(p):
    try:
        os.remove(p)
    except OSError:
        pass


def log(text):
    with open(os.path.join(STATE, 'watchdog.log'), 'a') as f:
        f.write(f"{time.strftime('%F %T')} {text}\n")


def seconds(etime):
    days, _, rest = etime.rpartition('-')
    t = 0
    for p in rest.split(':'):
        t = t * 60 + int(p)
    return t + int(days or 0) * 86400


def processes():
    # only this user's own: each user has a queue of their own
    out = subprocess.run(['ps', '-ww', '-xo', 'pid=,ppid=,stat=,%cpu=,etime=,command='], capture_output=True, text=True).stdout
    procs, children = {}, {}
    for line in out.splitlines():
        c = line.split(None, 5)
        if len(c) < 6:
            continue
        pid, ppid = int(c[0]), int(c[1])
        procs[pid] = {'ppid': ppid, 'stat': c[2], 'cpu': float(c[3].replace(',', '.')), 'age': seconds(c[4]), 'cmd': c[5]}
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


def is_tool(cmd):
    # every rule, off ones too: a slot is only freed if nothing that looks like a job holds it
    known = common.rule_words('processes', every=True) | common.rule_words('compilers', every=True)
    extra = common.rule_pattern('process_match', every=True)
    return name_of(cmd) in known or bool(extra and extra.search(cmd))


def is_berth(pid, procs):
    return pid in procs and CORE in procs[pid]['cmd']


def is_owner(pid, procs):
    """A queue process, or a cleanup, which takes the same locks."""
    return is_berth(pid, procs) or (pid in procs and '/lib/cleanup.py' in procs[pid]['cmd'])  # of any version


def daemon_cpu(job, procs):
    """CPU of the daemons that compile for the job from outside its tree, as the rules say."""
    total = 0.0
    for rule in common.enabled_definitions('rules'):
        try:
            if rule.get('daemons') and any(re.search(rule.get('daemons_when', ''), c) for c in job):
                total += sum(p['cpu'] for p in procs.values() if re.search(rule['daemons'], p['cmd']))
        except re.error as e:
            log(f"bad daemon pattern in {rule['file']}: {e}")
    return total


def device_cpu(ids, procs, children):
    """CPU of what runs inside the job's devices (it does not descend from the queue), as each kind says."""
    total = 0.0
    for i in ids:
        kind = common.kind_of(i)
        if not kind or not kind.get('process'):
            continue
        try:
            own = re.compile(kind['process'].replace('{id}', re.escape(i)).replace('{port}', re.escape(i.rsplit('-', 1)[-1])))
            inside = re.compile(kind.get('process_child', ''))
        except re.error as e:
            log(f"bad process pattern in {kind['file']}: {e}")
            continue
        for p, d in procs.items():
            if not own.search(d['cmd']):
                continue
            if not kind.get('process_child'):
                total += d['cpu']
                continue
            total += sum(procs[c]['cpu'] for c in tree(p, children) if c in procs and inside.search(procs[c]['cmd']))
    return total


def locked(path):
    try:
        with open(path, 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def holders(path):
    """The processes that have the file open: /proc on Linux, lsof on macOS."""
    if not os.path.isdir('/proc/self/fd'):
        return [int(p) for p in subprocess.run(['lsof', '-t', path], capture_output=True, text=True).stdout.split()]
    real, found = os.path.realpath(path), []
    for pid in filter(str.isdigit, os.listdir('/proc')):
        folder = f'/proc/{pid}/fd'
        try:
            if any(os.readlink(f'{folder}/{n}') == real for n in os.listdir(folder)):
                found.append(int(pid))
        except OSError:  # gone, or someone else's
            continue
    return found


def number_in(name):
    try:
        return int(read(os.path.join(STATE, name)))
    except ValueError:
        return 0


def job_group(berth):
    """The process group of the job that a queue process started."""
    return number_in(f'job.{berth}')


def group_of(pid):
    try:
        return os.getpgid(pid)
    except OSError:
        return 0


def queue_of(lock):
    """The waiting queue that feeds a lock."""
    if re.fullmatch(r'(build|run)\.\d+', lock):
        return lock.split('.')[0]
    if lock.startswith('dev-'):
        for cls, ids in common.enabled().items():
            if lock[4:] in ids:
                return 'q-' + cls
    return lock


def label(lock):
    if lock.startswith('dev-'):
        for cls, ids in common.resources().items():
            if lock[4:] in ids:
                i = ids.index(lock[4:])
                return f'{cls}#{i + 1}' if i else cls
    if lock.startswith('q-'):
        return lock[2:]
    if lock.startswith('tool-'):
        return lock[5:] + ' (one at a time)'
    return 'same output folder' if lock.startswith('dir-') else lock


def persists(key, condition, rounds=2):
    seen[key] = seen.get(key, 0) + 1 if condition else 0
    return seen[key] >= rounds


def check():
    """One pass: returns (alerts, there is activity, fixes)."""
    now = time.time()
    # tickets are listed before processes: a request born between the two reads would be missing from
    # `procs`, be taken for dead and lose its turn
    names = os.listdir(STATE)
    procs, children = processes()
    alerts, fixes = [], []

    def alert(key, text, notify=True):
        alerts.append({'key': key, 'text': text, 'notify': notify})

    # 1. tickets of the dead, including a process number reused by another queue job
    queued = {}
    for n in sorted(names):
        m = re.fullmatch(r'(.+?)\.ticket\.\d+\.\d+\.(\d+)', n)
        if not m:
            continue
        p = os.path.join(STATE, n)
        who = read(p)
        if not who:
            continue
        pid = int(m.group(2))
        try:
            created = os.path.getmtime(p)
        except OSError:
            continue
        reused = pid in procs and now - procs[pid]['age'] > created + 5
        if not is_berth(pid, procs) or reused:
            open(p, 'w').close()
            fixes.append(f'emptied the orphan ticket of {who} ({m.group(1)})')
            continue
        queued.setdefault(m.group(1), []).append({'who': who, 'pid': pid, 'age': now - created})

    locks = [n[:-5] for n in names if n.endswith('.lock') and n not in ('watchdog.lock', 'cleanup.lock')]
    active = bool(queued)
    for t in locks:
        path, note = os.path.join(STATE, t + '.lock'), os.path.join(STATE, t + '.owner')
        text = read(note)
        held = locked(path)
        who = text.split()[0] if text else ''
        m = re.search(r' pid=(\d+)', text)  # the owner name has no space
        pid = int(m.group(1)) if m else 0
        active = active or held

        # 2. leftover owner note
        if persists('note:' + t, bool(text) and not held):
            remove(note)
            fixes.append(f'removed a leftover owner note on {label(t)}')

        # 3. slot held with no live queue process behind it
        if persists('stuck:' + t, held and not is_owner(pid, procs)):
            holding = [p for p in holders(path) if p != os.getpid()]
            behind = [i for p in holding for i in tree(p, children) if i in procs]
            group = job_group(pid)
            helper = number_in(f'helper.{pid}')  # an erase or before. command, which ends by its own limit
            # the job itself is never a leftover, whatever it is; the rest is judged by what it looks like
            if helper in holding or any((group and group_of(i) == group) or is_tool(procs[i]['cmd']) for i in behind):
                alert('orphan:' + t, f'{label(t)}: a job without its queue is still running (from {who or "?"}); the slot frees when it ends')
            else:
                # the new file starts unlocked; whoever held it keeps the old one, to no effect
                remove(path)
                remove(note)
                left = ', '.join(sorted({name_of(procs[i]['cmd']) for i in behind})) or 'nobody identified'
                fixes.append(f'freed {label(t)}, held by leftovers ({left})')
                alert('freed:' + t, f'Freed slot {label(t)}, which was held by leftovers ({left})')

        # 4. stalled job
        lane = 'run' if t.startswith('run') else 'build' if t.startswith('build') else None
        stalled = False
        if lane and held and is_berth(pid, procs) and ' _hold ' not in procs[pid]['cmd'] + ' ':
            ids = tree(pid, children)
            cpu = sum(procs[i]['cpu'] for i in ids if i in procs)
            cpu += daemon_cpu([procs[i]['cmd'] for i in ids if i in procs], procs)
            mine = [o[4:] for o in locks if o.startswith('dev-') and f'pid={pid} ' in read(os.path.join(STATE, o + '.owner')) + ' ']
            cpu += device_cpu(mine, procs, children)
            stalled = cpu < 2
        if stalled:
            since = stalled_since.setdefault(t, now)
            if now - since > STALLED[lane]:
                alert('stalled:' + t, f'{t}: the job of {who} has used no CPU for {int((now - since) / 60)} min')
        else:
            stalled_since.pop(t, None)

    for n in names:  # what a killed queue process left about a job that has since ended
        m = re.fullmatch(r'job\.(\d+)', n)
        if m and persists('job:' + n, not is_berth(int(m.group(1)), procs)
                          and not any(group_of(i) == job_group(int(m.group(1))) for i in procs)):
            remove(os.path.join(STATE, n))
        m = re.fullmatch(r'helper\.(\d+)', n)
        if m and persists('helper:' + n, not is_berth(int(m.group(1)), procs) and number_in(n) not in procs):
            remove(os.path.join(STATE, n))

    # R7: waits between projects whose request is gone
    waits = os.path.join(os.environ.get('BERTH_ROOT_STATE') or STATE, 'waits')
    for n in os.listdir(waits) if os.path.isdir(waits) else []:
        m = re.fullmatch(r'wait\.(\d+)', n)
        if m and persists('wait:' + n, not is_berth(int(m.group(1)), procs)):
            remove(os.path.join(waits, n))

    # copies of versions (bin/berth) that no process runs; the newest one stays, it is the installed one
    base = os.environ.get('BERTH_CODE') or os.path.join(os.environ.get('BERTH_ROOT_STATE') or STATE, 'code')
    copies = []
    for n in os.listdir(base) if os.path.isdir(base) else []:
        path = os.path.join(base, n)
        try:
            copies.append((os.path.getmtime(path), n, path))
        except OSError:
            continue
    newest = max((c for c in copies if not c[1].startswith('.')), default=None)
    current = read(os.path.join(base, '.current')).split()[:1]  # the installed one, where waiting requests go
    for c in copies:
        if c[1].startswith('.') and not c[1].startswith('.new.'):
            continue
        paths = (c[2] + os.sep, os.path.realpath(c[2]) + os.sep)  # a moved request names the resolved one
        used = c == newest or [c[1]] == current or any(x in d['cmd'] for d in procs.values() for x in paths)
        if persists('code:' + c[1], not used and now - c[0] > 600):
            shutil.rmtree(c[2], ignore_errors=True)

    # what nothing uses any more: empty tickets (kept a day, their name has the time for BERTH_TICKET) and the
    # locks of output folders. A lock is removed only while held here; whoever had it open notices
    for n in names:
        p = os.path.join(STATE, n)
        try:
            old = now - os.path.getmtime(p) > KEEP
        except OSError:
            continue
        if old and '.ticket.' in n and os.path.getsize(p) == 0:
            remove(p)
        elif old and (m := re.search(r'\.(?:only|for)\.(\d+)$', n)) and not is_berth(int(m.group(1)), procs):
            remove(p)
        elif old and n.startswith('dir-') and n.endswith('.lock') and not queued.get(n[:-5]):
            with open(p, 'a') as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue
                remove(p)
                remove(p[:-5] + '.owner')

    # 5. free slot with people waiting (one alert per queue)
    firsts = {'dev-' + ids[0] for ids in common.enabled().values() if ids}
    told = set()
    for t in sorted(set(locks) | {'build', 'run'} | firsts):
        q = queue_of(t)
        people = queued.get(q, [])
        if q.startswith('q-') and t not in firsts:  # the second resource does not serve a command without {udid}
            continue
        free = bool(people) and people[0]['age'] > MAX_WAIT and not locked(os.path.join(STATE, t + '.lock'))
        if persists('free:' + t, free) and q not in told:
            told.add(q)
            p = people[0]
            suspended = ' (process suspended)' if 'T' in procs.get(p['pid'], {}).get('stat', '') else ''
            alert('free:' + q, f"{label(q)} is free and {p['who']} has waited {int(p['age'] / 60)} min{suspended}: the queue may be stuck")

    # 6. reservation mark without a guardian
    live = set()
    for n in os.listdir(STATE):
        if n.endswith('.owner'):
            c = read(os.path.join(STATE, n)).split()
            if len(c) > 1 and c[1].startswith('pid=') and is_berth(int(c[1][4:]), procs):
                live.add(c[0])
    for n in names:
        m = re.fullmatch(r'active\.(.+)\.(run|build)', n)
        if m and persists('active:' + n, m.group(1) not in live):
            remove(os.path.join(STATE, n))
            fixes.append(f'removed the orphan reservation of {m.group(1)}')

    # 7. outside the queue, and disk
    inside = {i for p, d in procs.items() if CORE in d['cmd'] for i in tree(p, children)}
    is_outside = common.outside_checker()
    for pid, d in procs.items():
        if pid not in inside and d['age'] > 60 and is_outside(name_of(d['cmd']), d['cmd']):
            alert(f'outside:{pid}', f"{name_of(d['cmd'])} running outside the queue for {int(d['age'] / 60)} min", notify=False)
    free_gb = common.disk_free_gb()
    if free_gb < common.risk_gb():
        alert('disk', f'Only {int(free_gb)} GB free on disk (risk limit: {common.risk_gb():g} GB)')

    for c in fixes:
        log('fix: ' + c)
    return alerts, active, fixes


last_cleanup = [0.0]
last_purge = [0.0]


def call_purge():
    """Only for disks added with --purge-after or --max; at most once an hour."""
    if time.time() - last_purge[0] < 3600:
        return
    entries = common.pairs(os.path.join(common.ROOT_CONF, 'disks'))
    if not any(key.endswith(('.purge_hours', '.max_gb')) for key in entries):
        return
    last_purge[0] = time.time()
    with open(os.path.join(STATE, 'cleanup.log'), 'a') as out:
        subprocess.Popen([sys.executable, '-I', '-B', os.path.join(common.LIB, 'disks.py'), 'purge', '--delete'], stdout=out, stderr=out)


def call_cleanup():
    """Only with cleanup turned on by the user; at most once every 15 min."""
    if common.config('BERTH_CLEANUP', 'cleanup', '0') != '1':
        return False
    if common.disk_free_gb() >= common.risk_gb() or time.time() - last_cleanup[0] < 900:
        return False
    last_cleanup[0] = time.time()
    log('cleanup: the disk reached the risk limit')
    with open(os.path.join(STATE, 'watchdog.log'), 'a') as out:
        subprocess.Popen([sys.executable, '-I', '-B', os.path.join(common.LIB, 'cleanup.py'), '--delete'], stdout=out, stderr=out)
    return True


def show_notification(text):
    if common.MAC:
        command = ['osascript', '-e', 'on run argv', '-e',
                   'display notification (item 1 of argv) with title "Berth"', '-e', 'end run', text]
    elif shutil.which('notify-send'):
        command = ['notify-send', '--', 'Berth', text]
    else:
        return  # a server without a desktop: the alert stays in status, the dashboard and the log
    subprocess.run(command, capture_output=True)


def publish(alerts, fixes):
    now = time.time()
    notify = common.config('BERTH_NOTIFY', 'notify', '1') == '1'
    for a in alerts:
        if a['key'] not in notified or now - notified[a['key']] > 1800:
            notified[a['key']] = now
            log('alert: ' + a['text'])
            if a['notify']:
                events.start('alert', TEXT=a['text'])
                if notify:
                    show_notification(a['text'])
    previous = []
    try:
        previous = json.loads(read(os.path.join(STATE, 'watchdog.json')))['fixes']
    except (ValueError, KeyError):
        pass
    tmp = os.path.join(STATE, 'watchdog.json.tmp')
    with open(tmp, 'w') as f:
        json.dump({'when': now, 'alerts': [a['text'] for a in alerts],
                   'fixes': (previous + [f"{time.strftime('%H:%M')} {c}" for c in fixes])[-10:]}, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(STATE, 'watchdog.json'))


def main():
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    if '--once' in sys.argv:
        alerts, _, fixes = check()
        print('\n'.join([a['text'] for a in alerts] + fixes) or 'nothing wrong')
        return
    single = open(os.path.join(STATE, 'watchdog.lock'), 'a')
    try:
        fcntl.flock(single, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return  # there is one already
    try:
        os.setsid()  # survives the cancellation of the command that started it
    except OSError:
        pass
    idle_since = time.time()
    while True:
        try:
            alerts, active, fixes = check()
            publish(alerts, fixes)
            call_cleanup()
            call_purge()
        except FileNotFoundError:
            if not os.path.isdir(STATE):  # the state is gone: nothing to watch
                return
            active = True
        except Exception as e:  # one failed read does not bring the watchdog down
            log(f'watchdog error: {type(e).__name__}: {e}')
            active = True
        if active:
            idle_since = time.time()
        elif time.time() - idle_since > MAX_IDLE:
            return
        time.sleep(INTERVAL)


if __name__ == '__main__':
    main()
