"""Your events/*.conf: a command of yours for something that happened. They only watch: nothing waits for
them, and neither their output (kept in events.log) nor their exit status changes anything.

  events.py <event> NAME=value...    runs them; the command gets BERTH_EVENT and BERTH_EVENT_<NAME>
"""
import os, signal, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common


def wanted(event):
    return [d for d in common.enabled_definitions('events') if d.get('command') and event in d.get('on', '').split()]


def start(event, **facts):
    """Runs them from a process of their own, for who cannot wait."""
    if not os.environ.get('BERTH_IN_EVENT') and wanted(event):
        with open(os.path.join(common.STATE, 'events.log'), 'a') as out:
            subprocess.Popen([sys.executable, '-I', '-B', os.path.abspath(__file__), event]
                             + [f'{k}={v}' for k, v in facts.items()],
                             stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)


def run(event, facts):
    limit = common.number('BERTH_COMMAND_TIMEOUT_S', 'command_timeout_s', 300)
    # BERTH_IN_EVENT: a berth command in there makes no events, or one could set off itself for ever
    env = dict(os.environ, BERTH_IN_EVENT='1', BERTH_EVENT=event)
    env.update({'BERTH_EVENT_' + k: v for k, v in facts.items()})
    for d in wanted(event):
        # the values arrive as variables, never written into the command
        child = subprocess.Popen(['/bin/sh', '-c', d['command']], env=dict(env, dir=os.path.dirname(d['file'])),
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            child.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            print(f"event {d['key']} did not return in {limit:g} s and was stopped", flush=True)


if __name__ == '__main__':
    try:
        os.setsid()  # whoever stops what called berth does not take this along
    except OSError:
        pass  # it already leads a session
    run(sys.argv[1], dict(a.split('=', 1) for a in sys.argv[2:]))
