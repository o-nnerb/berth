#!/usr/bin/env python3
"""Claude Code integration.

  berth init [--project <dir>]   add the PreToolUse hook and the CLAUDE.md notes; safe to run again
  berth hook pre-tool-use        called by Claude Code before each shell command

The hook only denies, and never rewrites or approves a command, so it cannot widen what Claude Code's
own permission rules allow. It is a guard rail, not a sandbox.
"""
import argparse, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common

HOOK_COMMAND = 'berth hook pre-tool-use'
CLAUDE_DIR = '.claude'
BEGIN, END = '<!-- berth:begin -->', '<!-- berth:end -->'
WRAPPERS = ('env', 'time', 'timeout', 'gtimeout', 'nice', 'nohup', 'xcrun', 'caffeinate', 'command', 'exec',
            'sudo', 'doas', 'xargs', 'stdbuf', 'if', 'then', 'else', 'elif', 'while', 'until', 'do', '!', '{')
# the options of a wrapper whose value is the next word, which is then not the program
VALUE_OPTIONS = {
    'env': ('-u', '-C', '--unset', '--chdir'), 'sudo': ('-u', '-g', '-h', '-p', '-C', '-D', '-r', '-t', '-T', '-U'),
    'doas': ('-u', '-C'), 'xargs': ('-I', '-n', '-P', '-L', '-d', '-s', '-E', '-a'), 'nice': ('-n',),
    'xcrun': ('--sdk', '--toolchain', '-sdk', '-toolchain'), 'timeout': ('-s', '-k', '--signal', '--kill-after'),
    'gtimeout': ('-s', '-k', '--signal', '--kill-after'), 'time': ('-o', '-f'), 'exec': ('-a',),
}
DURATION = re.compile(r'\d+(\.\d+)?[smhd]?')
SHELL_COMMAND = re.compile(r'-[A-Za-z]*c[A-Za-z]*')  # -c, -lc, -ec, -euxc...
HEREDOC = re.compile(r'(?<!<)<<(?!<)-?\s*(["\'\\]?)([A-Za-z_]\w*)["\']?')
NOT_A_HEREDOC = re.compile(r'\$?\(\(.*?\)\)|"[^"$`]*<<[^"]*"|\'[^\']*<<[^\']*\'')  # a shift, or text in quotes


class SetupError(Exception):
    pass


# ---------------------------------------------------------------- hook

def segments(line):
    """Split a shell line into commands and words, keeping quoted text together."""
    result, words, word, quote, escaped = [], [], '', None, False

    def end_word():
        nonlocal word
        if word:
            words.append(word)
        word = ''

    def end_segment():
        nonlocal words
        end_word()
        if words:
            result.append(words)
        words = []

    for c in line:
        if escaped:
            if c != '\n':
                word += c
            escaped = False
        elif c == '\\' and quote != "'":
            escaped = True
        elif quote:
            if c == quote:
                quote = None
            else:
                word += c
        elif c in '"\'':
            quote = c
        elif c in ' \t':
            end_word()
        elif c in ';|&\n()':
            end_segment()
        else:
            word += c
    end_segment()
    return result


def without_heredocs(line):
    """The body of a heredoc is text being written, not commands, unless a shell is reading it."""
    kept, ends = [], []
    for text in line.split('\n'):
        if ends:
            if text.strip() == ends[0]:
                ends.pop(0)
            continue
        kept.append(text)
        if not re.match(r'\s*(bash|sh|zsh)\b', text):
            # a quoted delimiter (<<"EOF") stays: the quotes dropped are those around a << of its own
            ends = [m.group(2) for m in HEREDOC.finditer(NOT_A_HEREDOC.sub(' ', text))]
    return '\n'.join(kept)


def guard_rules():
    return [r for r in (common.pairs(path) for name, path, _ in common.rules() if name not in common.disabled_rules())
            if r.get('guard')]


def reserved(args):
    """Is one of the arguments a resource that someone is holding through the queue?"""
    return any(common.ID_PATTERN.fullmatch(a) and os.path.exists(os.path.join(common.STATE, f'dev-{a}.owner')) for a in args)


def heavy(program, args, rules):
    for rule in rules:
        if program not in rule.get('programs', '').split():
            continue
        if any(a in rule.get('guard_except', '').split() for a in args):
            continue
        wanted = rule['guard'].split()
        matched = [a for a in args if a in wanted]
        if wanted == ['*'] or matched:
            if rule.get('allow_reserved') == '1' and reserved(args):
                continue
            return ' '.join([program] + matched[:1])


def unqueued(line, rules, depth=0):
    """The first heavy command in a shell line that does not go through berth."""
    for words in segments(line):
        skip, wrapper, asking = False, None, False
        while words:
            first = words[0]
            if first.startswith('BERTH_SKIP='):
                skip = True
            name = os.path.basename(first)
            used = 1
            if name in WRAPPERS:
                wrapper = name
            elif wrapper == 'command' and first in ('-v', '-V'):  # only asks where it is
                asking = True
            elif first.startswith('-') and wrapper:
                used = 2 if first in VALUE_OPTIONS.get(wrapper, ()) else 1
            elif not ((not first.startswith('-') and '=' in first) or (wrapper and DURATION.fullmatch(first))):
                break
            words = words[used:]
        if skip or asking or not words:
            continue
        program, args = os.path.basename(words[0]), words[1:]
        if program in ('bash', 'sh', 'zsh'):
            options = 0
            while options < len(args) and args[options].startswith(('-', '+')) and not SHELL_COMMAND.fullmatch(args[options]):
                options += 2 if args[options].endswith(('o', 'O')) else 1  # -o pipefail
            if options < len(args) and SHELL_COMMAND.fullmatch(args[options]):
                options += 2 if args[options].endswith(('o', 'O')) else 1
                if len(args) > options and depth < 3:
                    found = unqueued(args[options], rules, depth + 1)
                    if found:
                        return found
                continue
            if options < len(args):
                program, args = os.path.basename(args[options]), args[options + 1:]
        if program in ('npx', 'bunx') and args:
            program, args = os.path.basename(args[0]), args[1:]
        if program == 'berth':
            continue
        found = heavy(program, args, rules)
        if found:
            return found


def response(data):
    """The JSON to print for a PreToolUse event, or None to let the command through."""
    event = json.loads(data)
    command = (event.get('tool_input') or {}).get('command') if event.get('tool_name') == 'Bash' else None
    if not isinstance(command, str):
        return None
    offender = unqueued(without_heredocs(command), guard_rules())
    if not offender:
        return None
    reason = (f'`{offender}` must go through the berth queue so parallel sessions do not fight over this machine. '
              'Run it as `berth build -- <command>` if it compiles, or `berth run -- <command>` to test or execute; '
              'add `--sim <class>` when it needs a simulator and write {udid} where the device id goes '
              "(for example -destination 'id={udid}'). For an interactive simulator use `berth reserve`. "
              'Waiting in the queue can outlast the Bash timeout, so use run_in_background.')
    return json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                              'permissionDecisionReason': reason}})


# ---------------------------------------------------------------- init

def merge_settings(text):
    """settings.json with the hook added and everything else kept."""
    try:
        root = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise SetupError(f'settings.json is not valid JSON ({e})')
    if not isinstance(root, dict):
        raise SetupError('settings.json is not a JSON object')
    hooks = root.get('hooks', {})
    matchers = hooks.get('PreToolUse', []) if isinstance(hooks, dict) else None
    if not isinstance(matchers, list) or not all(isinstance(m, dict) for m in matchers):
        raise SetupError('settings.json has an unexpected `hooks` shape')
    installed = any(h.get('command') == HOOK_COMMAND for m in matchers for h in m.get('hooks', []) if isinstance(h, dict))
    if not installed:
        matchers.append({'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': HOOK_COMMAND}]})
    hooks['PreToolUse'] = matchers
    root['hooks'] = hooks
    return json.dumps(root, indent=2, ensure_ascii=False) + '\n'


def merge_memory(text):
    """CLAUDE.md with the berth block added or refreshed."""
    with open(os.path.join(common.LIB, '..', 'share', 'CLAUDE.snippet.md')) as f:
        block = f'{BEGIN}\n{f.read().strip()}\n{END}'
    start = text.find(BEGIN)
    stop = text.find(END, start + len(BEGIN)) if start >= 0 else -1
    if stop >= 0:
        return text[:start] + block + text[stop + len(END):]
    if not text:
        return block + '\n'
    return text + ('\n' if text.endswith('\n') else '\n\n') + block + '\n'


def read(path):
    """A missing file is fine; an unreadable one must not be overwritten."""
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        return ''
    except (OSError, UnicodeError) as e:
        raise SetupError(f'cannot read {path}: {e}')


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    target = os.path.realpath(path)  # keep a symlinked CLAUDE.md a symlink
    with open(target + '.tmp', 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(target + '.tmp', target)


def install(project):
    """Read and merge both files before writing either one."""
    if not os.path.isdir(project):
        raise SetupError(f'not a folder: {project}')
    settings = os.path.join(project, CLAUDE_DIR, 'settings.json')
    memory = os.path.join(project, 'CLAUDE.md')
    merged = [(settings, merge_settings(read(settings))), (memory, merge_memory(read(memory)))]
    for path, text in merged:
        write(path, text)
    return [path for path, _ in merged]


def main(argv):
    command, rest = (argv[0] if argv else ''), argv[1:]
    if command == 'hook':
        try:
            if rest == ['pre-tool-use']:
                out = response(sys.stdin.read())
                if out:
                    print(out)
        except Exception as e:  # a broken hook must not get in the way of every command
            print(f'berth hook: {type(e).__name__}: {e}', file=sys.stderr)
        return
    ap = argparse.ArgumentParser(prog='berth init', description='Add the berth hook and notes to a Claude Code project.')
    ap.add_argument('--project', default=os.getcwd(), help='project folder (default: the current one)')
    o = ap.parse_args(rest)
    try:
        for path in install(o.project):
            print('wrote', path)
    except (SetupError, OSError) as e:
        sys.exit(f'berth: {e}')
    print(f'The hook runs `{HOOK_COMMAND}`, so `berth` must be on the PATH of whoever uses this project.')


if __name__ == '__main__':
    main(sys.argv[1:])
