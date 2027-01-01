"""Turns the traces of ci/bash_env.sh into a Cobertura report: python3 ci/bash_coverage.py <traces> <out.xml>

Bash has no list of the lines it can execute, so it is read from the source. A command that continues over
several lines (a quote, a heredoc or a backslash left open) counts once, on its first line."""
import glob, os, re, sys
from xml.sax.saxutils import quoteattr

FILES = ('bin/berth', 'lib/berth-core.sh', 'lib/remote.sh')
# only syntax: bash never reports these
SYNTAX = re.compile(r'^(then|do|else|fi|done|esac|\{|\}|\(|\)|;;)(\s*(;;|\d?[<>|&].*))?$'
                    r'|^[A-Za-z_]\w*\(\)\s*\{$'  # a function's first line
                    r'|^[^()$=]*\)\s*(;;)?$')  # a case pattern alone


def scan(line, quote):
    """The quote left open at the end of the line, and the heredoc words it starts."""
    i, docs = 0, []
    while i < len(line):
        c = line[i]
        if quote:
            if c == '\\' and quote != "'":
                i += 1
            elif c == quote[-1]:
                quote = ''
        elif c == '\\':
            i += 1
        elif c == '#' and (i == 0 or line[i - 1] in ' \t;('):
            break
        elif c == '$' and line[i + 1:i + 2] == "'":
            quote, i = "$'", i + 1
        elif c in '\'"':
            quote = c
        elif line.startswith('<<', i) and line[i + 2:i + 3] != '<' and line[i - 1:i] != '<':
            m = re.match(r'<<-?\s*[\'"]?([A-Za-z_]\w*)', line[i:])
            if m:
                docs.append(m[1])
        i += 1
    return quote, docs


def commands(path):
    """{first line of each command: its last line}"""
    found, start, quote, docs = {}, None, '', []
    with open(path) as f:
        for number, line in enumerate(f.read().split('\n'), 1):
            if docs:
                if line.strip() == docs[0]:
                    docs.pop(0)
                if start is not None:
                    found[start] = number
                    if not docs and not quote:
                        start = None
                continue
            text = line.strip()
            if start is None:
                if not text or text.startswith('#'):
                    continue
                bare = re.sub(r'\s+#.*$', '', text)
                if SYNTAX.match(bare):
                    docs = scan(line, '')[1]  # "done <<END": what follows is its input, not commands
                    continue
                start = number
            quote, more = scan(line, quote)
            docs += more
            found[start] = number
            if not quote and not docs and not (line.endswith('\\') or re.search(r'(\|\||&&|\|)\s*$', line)):
                start = None
    return found


def main(traces, out):
    hits = {name: set() for name in FILES}
    mark = re.compile(r'^\++@([^@]*)@(\d+)@ ')
    for trace in glob.glob(os.path.join(traces, 'trace.*')):
        with open(trace, errors='replace') as f:
            for line in f:
                m = mark.match(line)
                if m:
                    for name in FILES:  # installed copies run from other folders
                        if m[1] == name or m[1].endswith('/' + name):
                            hits[name].add(int(m[2]))
    xml, total, covered = [], 0, 0
    for name in FILES:
        lines = {first: int(any(n in hits[name] for n in range(first, last + 1)))
                 for first, last in commands(name).items()}
        total, covered = total + len(lines), covered + sum(lines.values())
        print(f'{name}: {sum(lines.values())}/{len(lines)}')
        body = ''.join(f'<line number="{n}" hits="{h}"/>' for n, h in sorted(lines.items()))
        xml.append(f'<class name={quoteattr(name)} filename={quoteattr(name)}><lines>{body}</lines></class>')
    with open(out, 'w') as f:
        f.write(f'<?xml version="1.0"?>\n<coverage line-rate="{covered / total:.4f}" lines-valid="{total}" '
                f'lines-covered="{covered}"><sources><source>.</source></sources><packages><package name="bash">'
                f'<classes>{"".join(xml)}</classes></package></packages></coverage>\n')
    print(f'bash: {covered}/{total} = {100 * covered / total:.1f}%')


if __name__ == '__main__':
    main(*sys.argv[1:])
