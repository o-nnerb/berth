"""The Claude Code hook and `berth init`. The end-to-end init uses a stand-in folder name, so no test ever
writes a real Claude Code settings file."""
import json, os, subprocess, sys, textwrap, unittest

from harness import IPHONE1, ROOT, Sandbox

sys.path.insert(0, f'{ROOT}/lib')
import claude_code


def bash_event(command):
    return json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}})


class Hook(Sandbox):
    def ask(self, command):
        return self.berth('hook', 'pre-tool-use', stdin=bash_event(command))

    def test_heavy_commands_are_denied(self):
        for command in ('xcodebuild -scheme App build', 'cd app && swift test',
                        'DEVELOPER_DIR=/x xcrun xcodebuild test | tail -5', 'xcrun simctl boot ABC',
                        'berth status; swift build', "bash -c 'swift build'", 'timeout 600 ./gradlew assemble',
                        'if true; then cargo build; fi', 'mvn package', 'npx playwright test', 'go test ./...',
                        'cmake --build out', 'dotnet publish'):
            decision = json.loads(self.ask(command))['hookSpecificOutput']
            self.assertEqual(decision['permissionDecision'], 'deny', command)
            self.assertIn('berth', decision['permissionDecisionReason'])

    def test_other_commands_pass(self):
        for command in ('berth run -- xcodebuild test-without-building', 'xcodebuild -list', 'xcodebuild -version',
                        'swift package resolve', './gradlew --version', 'BERTH_SKIP=1 swift build',
                        'git commit -m "run swift build before"', 'echo xcodebuild', 'ls | grep swift', 'npm test',
                        "cat > notes.md <<'EOF'\nswift build\nxcodebuild test\nEOF\nwc -l notes.md",
                        'BERTH_OWNER=x berth build -- swift build', ''):
            self.assertEqual(self.ask(command), '', command)

    def test_booting_a_reserved_simulator_passes(self):
        self.berth('reserve', 'iphone', 's1')
        self.assertEqual(self.ask(f'xcrun simctl boot {IPHONE1}'), '')

    def test_a_disabled_rule_is_not_guarded_and_your_rule_is(self):
        self.put('conf/config', 'disabled_rules=cargo\n')
        self.put('conf/rules/vite.conf', 'programs=vite\nguard=build\n')
        self.assertEqual(self.ask('cargo build'), '')
        self.assertIn('deny', self.ask('npx vite build'))

    def test_never_blocks_by_accident(self):
        other_tool = json.dumps({'tool_name': 'Write', 'tool_input': {'command': 'swift build'}})
        self.assertEqual(self.berth('hook', 'pre-tool-use', stdin=other_tool), '')
        for broken in ('not json', '[]', '{}'):
            out = self.berth('hook', 'pre-tool-use', stdin=broken)  # exit code 0
            self.assertNotIn('deny', out)
        self.assertEqual(self.ask("echo 'unclosed"), '')


class Merge(unittest.TestCase):
    def test_keeps_other_settings_and_is_idempotent(self):
        mine = json.dumps({'model': 'x', 'hooks': {'PreToolUse': [{'matcher': 'Write', 'hooks': [{'type': 'command', 'command': 'lint'}]}],
                                                   'Stop': []}})
        once = claude_code.merge_settings(mine)
        self.assertEqual(claude_code.merge_settings(once), once)
        root = json.loads(once)
        self.assertEqual(root['model'], 'x')
        self.assertEqual(root['hooks']['Stop'], [])
        commands = [h['command'] for m in root['hooks']['PreToolUse'] for h in m['hooks']]
        self.assertEqual(commands, ['lint', claude_code.HOOK_COMMAND])

    def test_refuses_what_it_does_not_understand(self):
        for text in ('{', '[]', '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}', '{"hooks": {"PreToolUse": [1]}}'):
            with self.assertRaises(claude_code.SetupError, msg=text):
                claude_code.merge_settings(text)

    def test_memory_block_is_added_then_replaced_in_place(self):
        first = claude_code.merge_memory('# Mine\nkeep\n')
        self.assertTrue(first.startswith('# Mine\nkeep\n\n' + claude_code.BEGIN))
        self.assertIn('berth build', first)
        edited = first.replace('berth build', 'old text') + 'after\n'
        again = claude_code.merge_memory(edited)
        self.assertNotIn('old text', again)
        self.assertEqual(again.count(claude_code.BEGIN), 1)
        self.assertTrue(again.endswith(claude_code.END + '\nafter\n'))

    def test_the_real_folder_name(self):
        self.assertEqual(claude_code.CLAUDE_DIR, '.claude')


class Init(Sandbox):
    def init(self, project, rc=0):
        code = textwrap.dedent("""
            import sys
            sys.path.insert(0, sys.argv[1])
            import claude_code
            claude_code.CLAUDE_DIR = 'stand-in'
            claude_code.main(['init', '--project', sys.argv[2]])
        """)
        r = subprocess.run([sys.executable, '-B', '-c', code, f'{ROOT}/lib', project], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_writes_both_files_and_can_run_again(self):
        project = self.folder('project')
        out = self.init(project)
        self.assertIn('wrote', out)
        settings, memory = self.get('project/stand-in/settings.json'), self.get('project/CLAUDE.md')
        self.assertIn(claude_code.HOOK_COMMAND, settings)
        self.assertIn(claude_code.BEGIN, memory)
        self.init(project)
        self.assertEqual((self.get('project/stand-in/settings.json'), self.get('project/CLAUDE.md')), (settings, memory))

    def test_a_bad_settings_file_leaves_everything_as_it_was(self):
        self.put('project/stand-in/settings.json', '{broken')
        self.put('project/CLAUDE.md', 'mine\n')
        self.assertIn('not valid JSON', self.init(f'{self.tmp}/project', rc=1))
        self.assertEqual(self.get('project/stand-in/settings.json'), '{broken')
        self.assertEqual(self.get('project/CLAUDE.md'), 'mine\n')


if __name__ == '__main__':
    unittest.main()
