"""A new SDK or compiler is only files: finding and creating devices, and what the tools look like."""
import unittest

from harness import Sandbox
from test_watchdog_cleanup import InProcess

HEADSET = r'''title=Headsets
match=hmd-*
creates=xr*
detect=printf 'resource\txr\thmd-1\nset\tmodel.hmd-1\tGlass\nsay\tfound Glass\n'
create=printf 'say\tmade one for %s %s\nresource\t%s\thmd-9\n' "$BERTH_CLASS" "$BERTH_VERSION" "$BERTH_CLASS"
'''


class Devices(Sandbox):
    def setUp(self):
        super().setUp()
        self.put('conf/devices/headset.conf', HEADSET)

    def test_setup_and_create_use_your_commands(self):
        self.assertIn('found Glass', self.berth('setup'))
        self.assertIn('xr=hmd-1\n', self.get('conf/resources'))
        self.assertIn('model.hmd-1=Glass\n', self.get('conf/resources'))
        self.assertIn('made one for xr 2', self.berth('resource', 'add', 'xr', '--create', '--version', '2'))
        self.assertIn('xr=hmd-1 hmd-9\n', self.get('conf/resources'))

    def test_a_failing_command_is_reported(self):
        self.put('conf/devices/headset.conf', 'match=hmd-*\ncreates=xr\ncreate=echo "no licence" >&2; exit 1\n')
        self.assertIn('no licence', self.berth('resource', 'add', 'xr', '--create', rc=1))


class Tools(InProcess):
    def test_what_is_outside_the_queue_comes_from_the_rules(self):
        self.put('conf/rules/zig.conf', 'programs=zig\nprocesses=zig\ncompilers=zig-cc\noutside=zig\noutside_except=version\n')
        out = self.python("""
            import common, watchdog
            outside = common.outside_checker()
            print(outside('zig', 'zig build'), outside('zig', 'zig version'),
                  outside('xcodebuild', 'xcodebuild -list'), outside('xcodebuild', 'xcodebuild build'),
                  watchdog.is_tool('/x/zig-cc a.c'), watchdog.is_tool('java GradleWrapperMain'), watchdog.is_tool('sleep 1'))
        """)
        self.assertEqual(out.split(), ['True', 'False', 'False', 'True', 'True', 'True', 'False'])

    def test_the_history_and_dashboard_name_the_action(self):
        self.fake('xcodebuild')
        self.berth('build', '--', 'xcodebuild', 'build-for-testing', '-scheme', 'App')
        self.assertIn('xcodebuild build-for-testing', self.get('state/history.tsv'))
        out = self.python("""
            import dashboard
            print(dashboard.summary('xcodebuild archive -scheme App'))
        """)
        self.assertEqual(out.strip(), 'xcodebuild archive App')

    def test_a_rule_appends_to_the_command(self):
        self.put('conf/rules/zig.conf', 'programs=zig\nappend=-Dfast -j1\nappend_when=build* -t+native*\nappend_unless=--release\n')
        self.fake('zig')
        for args in (['build'], ['-t', 'native-linux'], ['native'], ['build', '--release']):
            self.berth('build', '--', 'zig', *args)
        lines = [line.split(' ', 1)[1] for line in self.get('diary').splitlines()]
        self.assertEqual(lines, ['build -Dfast -j1', '-t native-linux -Dfast -j1', 'native', 'build --release'])

    def test_the_old_name_of_wait_for_ide_still_works(self):
        self.put('conf/config', 'wait_for_xcode=0\n')
        self.assertIn('wait_for_ide = 0  (yours)', self.berth('config'))
        self.berth('config', 'set', 'wait_for_xcode', '1')
        self.assertIn('wait_for_ide=1', self.get('conf/config'))
        self.assertNotIn('wait_for_xcode', self.get('conf/config'))


del InProcess  # imported only as a base: its own tests run from their file

if __name__ == '__main__':
    unittest.main()
