"""When a device is prepared, what happens when that fails, and when the last use never tidied it."""
import os, signal

from harness import Sandbox


class Lifecycle(Sandbox):
    def hooks(self, before='true', after='true'):
        self.put('conf/resources', f'thing=one\nbefore.thing={before}\nafter.thing={after}\n')

    def noted(self):
        return [x for x in self.get('diary').splitlines() if x.split()[0] in ('before', 'after', 'ran')]

    def test_a_failing_before_ends_the_job(self):
        self.hooks(before='exit 3', after='echo after >> "$DIARY"')
        out = self.berth('run', '--resource', 'thing', '--', 'sh', '-c', 'echo ran >> "$DIARY"', rc=2)
        self.assertIn("'before.' failed for one", out)
        self.assertEqual(self.noted(), ['after'])
        self.assertIn('thing: free', self.berth('status'))
        self.assertFalse(os.path.exists(f'{self.tmp}/state/dirty.one'))

    def test_a_reservation_is_refused_when_before_fails(self):
        self.hooks(before='exit 3')
        self.assertIn("'before.' failed for one", self.berth('reserve', 'thing', 'me', rc=2))
        self.assertIn('thing: free', self.berth('status'))

    def test_nothing_is_prepared_while_waiting_for_a_slot(self):
        self.hooks(before='echo before >> "$DIARY"')
        one = {'BERTH_RUN_SLOTS': '1'}
        self.launch('a', 'run', '--', *self.job('a'), **one)
        self.wait_start('a')
        self.launch('b', 'run', '--resource', 'thing', '--', *self.job('b'), **one)
        self.wait_for(lambda: 'thing: b' in self.berth('status'), 'b to hold the device')
        self.assertEqual(self.noted(), [])
        self.open_gate('a'), self.wait_start('b')
        self.assertEqual(self.noted(), ['before'])

    def test_what_a_killed_use_left_is_done_by_the_next(self):
        self.hooks(before='echo before >> "$DIARY"', after='echo after >> "$DIARY"')
        a = self.launch('a', 'run', '--resource', 'thing', '--', *self.job('a'), BERTH_WATCHDOG='0')
        self.wait_start('a')
        a.send_signal(signal.SIGKILL)  # berth only: its job ends when the gate opens, nobody tidies
        a.wait(timeout=10)
        self.open_gate('a')
        self.wait_for(lambda: 'end a' in self.get('diary'), 'the orphan job to end')
        out = self.berth('run', '--resource', 'thing', '--', 'sh', '-c', 'echo ran >> "$DIARY"')
        self.assertIn('was not tidied after its last use', out)
        self.assertEqual(self.noted(), ['before', 'after', 'before', 'ran', 'after'])
        self.assertNotIn('was not tidied', self.berth('run', '--resource', 'thing', '--', 'true'))


class Android(Sandbox):
    def test_the_job_talks_to_its_emulator_which_is_reset_after(self):
        self.put('conf/resources', 'android=emulator-5554\n')
        self.berth('run', '--sim', 'android', '--', 'sh', '-c', 'echo "serial=$ANDROID_SERIAL" >> "$DIARY"',
                   ANDROID_SERIAL='another')
        self.assertIn('serial=emulator-5554', self.get('diary'))
        adb = self.get('fakes/adb.log')
        self.assertIn('-s emulator-5554 shell cmd uimode night no; settings put system font_scale 1.0', adb)
        self.assertIn('-s emulator-5554 logcat -c', adb)

    def test_gradle_tasks_that_use_a_device_are_refused(self):
        self.fake('gradlew')
        for task in (':app:connectedCheck', 'installDebug', 'uninstallAll installFreeRelease',
                     'pixelDebugDeviceAndroidTest', 'connectedAndroidDeviceTest'):
            self.assertIn('use a device', self.berth('build', '--', 'gradlew', *task.split(), rc=2), task)
        for task in ('assembleDebugAndroidTest', 'assembleAndroidDeviceTest', 'installDist', 'check'):
            self.berth('build', '--', 'gradlew', task)
