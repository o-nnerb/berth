"""Your event commands, the folder of a definition, and the notice about a configuration that is not yours."""
import os, time

from test_watchdog_cleanup import InProcess


class Events(InProcess):
    def event(self, name, text):
        self.put(f'conf/events/{name}.conf', text)

    def lines(self, name='seen'):
        return self.get(name).splitlines()

    def test_the_end_of_a_job_reaches_your_command_and_nothing_waits_for_it(self):
        self.event('tell', 'on=finished\ncommand=echo "$BERTH_EVENT $BERTH_EVENT_LANE $BERTH_EVENT_OWNER $BERTH_EVENT_RC '
                           f'$BERTH_EVENT_TEXT" >> {self.tmp}/seen; sleep 5; cat "$dir/tell.conf" | wc -l >> {self.tmp}/seen\n')
        started = time.time()
        self.berth('build', '--', 'false', rc=1, BERTH_OWNER='ann')
        self.assertLess(time.time() - started, 4)
        self.assertIn('build: free', self.berth('status'))
        self.wait_for(lambda: len(self.lines()) == 2, 'the command to end')
        self.assertEqual([x.strip() for x in self.lines()], ['finished build ann 1 false', '2'])

    def test_what_does_not_run(self):
        self.event('other', f'on=alert\ncommand=echo other >> {self.tmp}/seen\n')
        self.event('off', f'on=finished\ncommand=echo off >> {self.tmp}/seen\n')
        self.put('conf/config', 'disabled_events=off\ncommand_timeout_s=1\n')
        # a berth command inside an event makes none, or it would set itself off for ever
        self.event('again', f'on=finished\ncommand=echo once >> {self.tmp}/seen; "{self.berth_path()}" build -- true\n')
        self.event('slow', 'on=finished\ncommand=sleep 30\n')
        self.berth('build', '--', 'true')
        self.wait_for(lambda: 'did not return in 1 s' in self.get('state/events.log'), 'the slow one to be stopped')
        time.sleep(1)
        self.assertEqual(self.lines(), ['once'])

    def berth_path(self):
        return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'bin', 'berth')

    def test_a_new_alert_reaches_your_command_once(self):
        self.event('tell', f'on=alert\ncommand=echo "$BERTH_EVENT_TEXT" >> {self.tmp}/seen\n')
        self.python('''
            import watchdog
            watchdog.show_notification = lambda text: None
            alerts = [{'key': 'k', 'text': 'stuck $(false)', 'notify': True}, {'key': 'q', 'text': 'quiet', 'notify': False}]
            watchdog.publish(alerts, []); watchdog.publish(alerts, [])
        ''', BERTH_NOTIFY='0')
        self.wait_for(lambda: self.lines() == ['stuck $(false)'], 'the alert')


class Folder(InProcess):
    def test_definition_commands_get_the_folder_of_their_file(self):
        self.put('conf/devices/mine.conf', f'match=hmd-*\nreset=echo "$dir" >> {self.tmp}/seen\n')
        self.put('conf/resources', 'headset=hmd-1\n')
        self.berth('run', '--resource', 'headset', '--', 'true')
        self.assertEqual(self.get('seen').strip(), f'{self.tmp}/conf/devices')
        out = self.python('''
            import common
            kind = common.kind_of('hmd-1')
            print(common.run_command(dict(kind, x='echo "$dir"'), 'x').stdout)
        ''')
        self.assertEqual(out.strip(), f'{self.tmp}/conf/devices')


class Notice(InProcess):
    def test_status_says_when_the_configuration_is_not_the_usual_one(self):
        self.assertIn(f'configuration: {self.tmp}/conf (not the default)', self.berth('status'))
        out = self.berth('status', BERTH_CONFIG='', BERTH_RESOURCES='', HOME=self.tmp)
        self.assertNotIn('resources file', out)
        self.assertNotIn('(not the default)', out)
        self.assertIn('resources file: ', self.berth('status', BERTH_RESOURCES=f'{self.tmp}/elsewhere'))
