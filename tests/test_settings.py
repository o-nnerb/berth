"""Reservations, adding/disabling/removing resources, disk limit and setup."""
import unittest

from harness import IPHONE1, IPHONE2, OLD, Sandbox, simctl_json, udid


class Reservation(Sandbox):
    def test_reserve_renew_release(self):
        self.assertEqual(self.berth('reserve', 'iphone', 's1').strip().splitlines()[-1], IPHONE1)
        self.assertEqual(self.berth('reserve', 'iphone', 's2').strip().splitlines()[-1], IPHONE2)
        status = self.berth('status')
        self.assertRegex(status, r'iphone: s1 pid=')
        self.assertRegex(status, r'iphone#2: s2 pid=')
        self.berth('renew', 's1')
        self.berth('release', 's1')
        self.wait_for(lambda: 'iphone: free' in self.berth('status'), 's1 to let go')
        self.assertIn(f'simctl shutdown {IPHONE1}', self.get('fakes/xcrun.log'))
        self.assertNotIn('erase', self.get('fakes/xcrun.log'))

    def test_who_reserved_uses_their_own_reservation_in_run(self):
        self.berth('reserve', 'iphone', 's1', BERTH_RUN_SLOTS='1')
        self.berth('run', '--sim', 'iphone', '--', 'bash', '-c', 'echo "$BERTH_UDID" >> "$DIARY"', BERTH_OWNER='s1', BERTH_RUN_SLOTS='1')
        self.assertIn(IPHONE1, self.get('diary'))
        self.berth('build', '--', 'true', rc=2, BERTH_OWNER='s1')

    def test_a_name_with_spaces_becomes_one_name(self):
        self.berth('reserve', 'iphone', 'my app')
        self.assertIn('iphone: my-app pid=', self.berth('status'))
        self.berth('release', 'my app')
        self.wait_for(lambda: 'iphone: free' in self.berth('status'), 'the release')

    def test_disposable_is_erased_before_and_after(self):
        self.put('conf/resources', f'old={OLD}\ndisposable=old\n')
        self.berth('run', '--sim', 'old', '--', 'bash', '-c', 'echo ran >> "$FAKES/xcrun.log"')
        log = self.get('fakes/xcrun.log')
        before, _, after = log.partition('ran')
        self.assertIn(f'simctl erase {OLD}', before)
        self.assertIn(f'simctl erase {OLD}', after)

    def test_android_shuts_the_emulator_down_and_says_how_to_start_it(self):
        self.put('conf/resources', 'android=emulator-5554\navd.emulator-5554=Pixel_9\n')
        self.assertIn('-avd Pixel_9 -port 5554', self.berth('reserve', 'android', 's1'))
        self.berth('release', 's1')
        self.wait_for(lambda: '-s emulator-5554 emu kill' in self.get('fakes/adb.log'), 'the emulator to shut down')

    def test_a_new_kind_of_device_is_only_a_file(self):
        self.put('conf/devices/headset.conf', 'title=Headsets\nmatch=hmd-*\nprelude=log="$DIARY"\n'
                 'shutdown=echo "off $id $port $name" >> "$log"\nname_key=model\n'
                 'start_hint=echo "boot $name on $port"\n')
        self.put('conf/resources', 'xr=hmd-7000\nmodel.hmd-7000=Glass\n')
        self.assertIn('boot Glass on 7000', self.berth('reserve', 'xr', 's1'))
        self.berth('release', 's1')
        self.wait_for(lambda: 'off hmd-7000 7000 Glass' in self.get('diary'), 'the headset to shut down')

    def test_your_file_replaces_the_sdk_commands(self):
        self.put('conf/devices/android.conf', 'match=emulator-*\nshutdown=echo "mine $id" >> "$DIARY"\n')
        self.put('conf/resources', 'android=emulator-5554\n')
        self.berth('run', '--sim', 'android', '--', 'true')
        self.assertIn('mine emulator-5554', self.get('diary'))
        self.assertEqual(self.get('fakes/adb.log'), '')

    def test_commands_before_and_after_use(self):
        self.put('conf/resources', 'database=test_1\nbefore.database=echo before {id} >> "$DIARY"\nafter.database=echo after {id} >> "$DIARY"\n')
        self.berth('run', '--resource', 'database', '--', 'bash', '-c', 'echo middle >> "$DIARY"')
        self.assertEqual(self.get('diary').split('\n')[:3], ['before test_1', 'middle', 'after test_1'])


class Management(Sandbox):
    def pick(self):
        return self.berth('run', '--sim', 'iphone', '--', 'bash', '-c', 'echo "$BERTH_UDID"').strip().splitlines()[-1]

    def test_off_and_on(self):
        self.berth('resource', 'off', IPHONE1)
        self.assertEqual(self.pick(), IPHONE2)
        self.assertIn('iphone: off', self.berth('status'))
        self.berth('resource', 'off', 'iphone')
        self.assertIn('is off', self.berth('run', '--sim', 'iphone', '--', 'true', rc=2))
        self.berth('resource', 'on', 'iphone')
        self.assertEqual(self.pick(), IPHONE1)

    def test_add_and_remove(self):
        self.berth('resource', 'add', 'port', '3000', '3001')
        self.assertIn('port=3000 3001', self.get('conf/resources'))
        self.berth('resource', 'add', 'port', '3000', rc=1)
        self.berth('resource', 'add', 'port', 'a/b', rc=1)
        self.berth('resource', 'add', 'port', 'x$(id)', rc=1)
        self.berth('resource', 'rm', '3000')
        self.assertIn('port=3001\n', self.get('conf/resources'))
        self.berth('resource', 'rm', 'port')
        self.assertNotIn('port=', self.get('conf/resources'))
        self.assertIn(f'iphone={IPHONE1} {IPHONE2}', self.get('conf/resources'))
        self.assertNotIn('delete', self.get('fakes/xcrun.log'))

    def test_group_is_set_listed_and_removed(self):
        self.berth('resource', 'add', 'tv', 'berth-tmp-tv', '--group', 'Other Apple simulators')
        self.berth('resource', 'add', 'linux', 'swift-linux:6.4', '--group', 'Other Swift Simulators')
        self.berth('resource', 'add', 'watch', 'berth-tmp-watch')
        self.berth('resource', 'add', 'watch', '--group', 'Other Apple simulators')
        self.assertIn('group.watch=Other Apple simulators', self.get('conf/resources'))
        self.assertIn('group: Other Swift Simulators', self.berth('resource', 'list'))
        status = self.berth('status')
        apple, swift = status.index('== Other Apple simulators =='), status.index('== Other Swift Simulators ==')
        self.assertLess(status.index('iphone: free'), apple)
        self.assertTrue(apple < status.index('tv: free') < status.index('watch: free') < swift < status.index('linux: free'))
        self.berth('resource', 'add', 'watch', '--group', '')
        self.assertNotIn('group.watch', self.get('conf/resources'))
        self.berth('resource', 'rm', 'tv')
        self.assertNotIn('group.tv', self.get('conf/resources'))
        self.berth('resource', 'rm', 'linux', '--group', 'x', rc=1)

    def test_add_creating_the_simulator(self):
        self.put('fakes/simctl.json', simctl_json())
        self.berth('resource', 'add', 'iphone', '--create')
        self.assertIn('simctl create berth-iphone-1 t.18pro', self.get('fakes/xcrun.log'))
        self.assertIn(f'iphone={IPHONE1} {IPHONE2} {udid(101)}', self.get('conf/resources'))

    def test_config_set_unset_and_invalid_value(self):
        self.berth('config', 'set', 'build_slots', '3')
        self.assertIn('build_slots = 3  (yours)', self.berth('config'))
        self.berth('config', 'set', 'build_slots', '0', rc=1)
        self.berth('config', 'set', 'build_slot', '2', rc=1)
        self.berth('config', 'unset', 'build_slots')
        self.assertIn('build_slots = 2  (default)', self.berth('config'))

    def test_a_broken_config_can_still_be_fixed(self):
        self.put('conf/config', '# mine\nbuild_slots=abc\n')
        self.assertIn('build_slots', self.berth('build', '--', 'true', rc=2))
        self.berth('config', 'set', 'build_slots', '2')
        self.berth('build', '--', 'true')
        self.assertIn('# mine', self.get('conf/config'))


class Disk(Sandbox):
    def test_risk_limit(self):
        little = {'BERTH_DISK_FREE_GB': '25'}
        self.assertNotIn('AT RISK', self.berth('status', **little))
        self.berth('config', 'set', 'disk_risk_gb', '30')
        self.assertIn('AT RISK: below 30 GB', self.berth('status', **little))
        self.assertIn('WARNING: only 25 GB', self.berth('build', '--', 'true', **little))  # warns, does not block


class Setup(Sandbox):
    RESOURCES = ''
    MINE = ('27.3', udid(10), 'My iPhone', 't.18pro')
    MY_OLD = ('18.6', udid(11), 'My old iPhone', 't.17pro')

    def setUp(self):
        super().setUp()
        self.put('fakes/simctl.json', simctl_json([self.MINE, self.MY_OLD]))

    def never_deletes(self):
        for forbidden in ('erase', 'delete'):
            self.assertNotIn(forbidden, self.get('fakes/xcrun.log'))

    def test_dry_run_writes_and_creates_nothing(self):
        out = self.berth('setup', '--create', '--dry-run')
        self.assertIn('would create', out)
        self.assertNotIn('simctl create', self.get('fakes/xcrun.log'))
        self.assertEqual(self.get('conf/resources'), '')
        self.assertEqual(self.get('conf/config'), '')

    def test_detects_what_exists_and_says_what_is_missing(self):
        self.put('fakes/avds', 'Pixel_9\nPixel_9_b\nPixel_9_Pro_Fold\nPixel_Tablet\n')
        out = self.berth('setup')
        r = self.get('conf/resources')
        self.assertIn(f'iphone={udid(10)}\n', r)
        self.assertIn('1 simulator(s) missing', out)
        self.assertIn('android=emulator-5554 emulator-5556\n', r)
        self.assertIn('fold=emulator-5558\n', r)
        self.assertIn('avd.emulator-5560=Pixel_Tablet\n', r)
        self.assertIn('# build_slots=2', self.get('conf/config'))
        self.never_deletes()

    def test_create_makes_simulators_just_for_the_queue(self):
        self.berth('setup', '--create')
        r = self.get('conf/resources')
        self.assertNotIn(udid(10), r)
        log = self.get('fakes/xcrun.log')
        for name in ('berth-iphone-1', 'berth-iphone-2', 'berth-ipad-1', 'berth-duo-1'):
            self.assertIn(f'simctl create {name} ', log)
        self.assertIn('simctl create berth-ipad-1 t.air11 ', log)  # the newest Air, although M2 is listed after it
        self.never_deletes()

    def test_disposable_never_adopts_your_simulator(self):
        self.berth('setup', '--old-ios', '18.6')
        self.assertNotIn(udid(11), self.get('conf/resources'))
        self.assertNotIn('disposable=', self.get('conf/resources').replace('#   disposable=', ''))
        self.berth('setup', '--create', '--old-ios', '18.6')
        r = self.get('conf/resources')
        self.assertIn('\ndisposable=iphone18\n', r)
        self.assertNotIn(udid(11), r)

    def test_setup_again_does_not_touch_what_you_changed(self):
        self.berth('resource', 'add', 'iphone', udid(10))
        self.berth('setup', '--create')
        self.assertIn(f'iphone={udid(10)}\n', self.get('conf/resources'))
        self.berth('setup', '--create', '--reset')
        self.assertNotIn(udid(10), self.get('conf/resources'))
        self.assertIn(udid(10), self.get('conf/resources.previous'))


if __name__ == '__main__':
    unittest.main()
