"""Arrival order, slots, folder and resource locks."""
import unittest

from harness import IPHONE1, IPHONE2, Sandbox


class ArrivalOrder(Sandbox):
    def build(self, owner, **env):
        return self.launch(owner, 'build', '--', *self.job(owner), **env)

    def test_one_slot_serves_in_order(self):
        one = {'BERTH_BUILD_SLOTS': '1'}
        self.build('a', **one), self.wait_start('a')
        self.build('b', **one), self.wait_queued('b')
        self.build('c', **one), self.wait_queued('c')
        self.open_gate('a'), self.wait_start('b')
        self.still_waiting('c')
        self.open_gate('b'), self.wait_start('c')
        self.assertEqual(self.started(), ['a', 'b', 'c'])

    def test_two_slots_and_the_next_one_goes_to_who_came_first(self):
        self.build('a'), self.wait_start('a')
        self.build('b'), self.wait_start('b')
        self.build('c'), self.wait_queued('c')
        self.build('d'), self.wait_queued('d')
        self.open_gate('b'), self.wait_start('c')
        self.still_waiting('d')
        self.open_gate('a'), self.wait_start('d')

    def test_urgent_jumps_ahead_of_those_waiting(self):
        one = {'BERTH_BUILD_SLOTS': '1'}
        self.build('a', **one), self.wait_start('a')
        self.build('b', **one), self.wait_queued('b')
        self.build('u', BERTH_URGENT='1', **one), self.wait_queued('u')
        self.open_gate('a'), self.wait_start('u')
        self.still_waiting('b')

    def test_number_of_slots_comes_from_the_file(self):
        self.put('conf/config', 'build_slots=3\n')
        for owner in 'abc':
            self.build(owner), self.wait_start(owner)
        self.build('d'), self.wait_queued('d')
        self.still_waiting('d')

    def test_build_and_run_have_separate_slots(self):
        one = {'BERTH_BUILD_SLOTS': '1', 'BERTH_RUN_SLOTS': '1'}
        self.build('a', **one), self.wait_start('a')
        self.launch('r', 'run', '--', *self.job('r'), **one), self.wait_start('r')


class FolderLock(Sandbox):
    def with_folder(self, owner, lane, folder='/x/dd', sim=None):
        extra = ['--sim', sim] if sim else []
        return self.launch(owner, lane, *extra, '--', *self.job(owner, '-derivedDataPath', folder))

    def test_same_folder_one_at_a_time_even_with_a_free_slot(self):
        self.with_folder('a', 'build'), self.wait_start('a')
        self.with_folder('b', 'build', '/x/dd/'), self.wait_queued('b')  # the trailing slash is the same folder
        self.still_waiting('b')
        self.with_folder('c', 'build', '/x/other'), self.wait_start('c')
        self.open_gate('a'), self.wait_start('b')

    def test_folder_lock_comes_before_the_simulator(self):
        self.put('conf/resources', f'iphone={IPHONE1}\n')
        self.with_folder('compile', 'build'), self.wait_start('compile')
        self.with_folder('b', 'run', sim='iphone'), self.wait_queued('b')  # wants the folder in use
        self.with_folder('c', 'run', '/x/other', sim='iphone'), self.wait_start('c')  # b did not hold the device
        self.still_waiting('b')
        self.open_gate('compile')
        self.still_waiting('b')  # the folder is free, but c has the device
        self.open_gate('c'), self.wait_start('b')

    def test_locked_option_is_configurable(self):
        self.put('conf/config', 'lock_options=-derivedDataPath --outDir\n')
        self.launch('a', 'build', '--', *self.job('a', '--outDir', 'dist')), self.wait_start('a')
        self.launch('b', 'build', '--', *self.job('b', '--outDir', 'dist')), self.wait_queued('b')
        self.still_waiting('b')


class Resources(Sandbox):
    def run_sim(self, owner, *extra):
        return self.launch(owner, 'run', '--sim', 'iphone', '--', *self.job(owner, *extra), BERTH_RUN_SLOTS='4')

    def test_with_udid_takes_any_free_one(self):
        self.run_sim('a', '{udid}'), self.wait_start('a')
        self.run_sim('b', '{udid}'), self.wait_start('b')
        self.assertEqual({self.resource_of('a'), self.resource_of('b')}, {IPHONE1, IPHONE2})

    def test_who_only_takes_the_first_does_not_hold_the_second(self):
        self.run_sim('a', '{udid}'), self.wait_start('a')
        self.run_sim('fixed'), self.wait_queued('fixed')  # no {udid}: only the first one serves
        self.run_sim('c', '{udid}'), self.wait_start('c')  # came later and takes the second
        self.assertEqual(self.resource_of('c'), IPHONE2)
        self.still_waiting('fixed')
        self.open_gate('c')
        self.still_waiting('fixed')  # the second, now free, still does not serve
        self.open_gate('a'), self.wait_start('fixed')
        self.assertEqual(self.resource_of('fixed'), IPHONE1)

    def test_arrival_order_on_the_same_resource(self):
        self.put('conf/resources', f'iphone={IPHONE1}\n')
        self.run_sim('a', '{udid}'), self.wait_start('a')
        self.run_sim('b'), self.wait_queued('b')
        self.run_sim('c', '{udid}'), self.wait_queued('c')
        self.open_gate('a'), self.wait_start('b')
        self.still_waiting('c')

    def test_generic_resource_for_web_and_backend(self):
        self.put('conf/resources', 'port=3000 3001\n')
        for owner in ('a', 'b'):
            self.launch(owner, 'run', '--resource', 'port', '--', *self.job(owner, '{id}')), self.wait_start(owner)
        self.assertEqual({self.resource_of('a'), self.resource_of('b')}, {'3000', '3001'})

    def test_unknown_class_says_which_exist(self):
        out = self.berth('run', '--sim', 'iphon', '--', 'true', rc=2)
        self.assertIn('iphone ipad', out)


if __name__ == '__main__':
    unittest.main()
