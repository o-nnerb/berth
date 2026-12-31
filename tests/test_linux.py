"""What only Linux does differently: reading the machine and measuring CPU from /proc."""
import json, os, subprocess, sys, time, unittest

from harness import ROOT, Sandbox

sys.path.insert(0, os.path.join(ROOT, 'lib'))
import common


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux only')
class Linux(Sandbox):
    def test_slots_come_from_this_machine(self):
        del self.env['BERTH_CORES'], self.env['BERTH_MEMORY_GB']
        out = self.berth('config')
        self.assertNotIn('invalid', out)
        self.assertNotIn('error', out)

    def test_cpu_is_the_use_since_the_last_reading(self):
        # busy for a second, then idle: ps would go on reporting a high average
        code = 'import time\nend = time.time() + 1\nwhile time.time() < end: pass\nprint(flush=True)\ntime.sleep(30)'
        p = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        p.stdout.readline()
        procs = {p.pid: {'cpu': 99.0}}
        common.measure_cpu(procs)
        time.sleep(0.5)
        common.measure_cpu(procs)
        self.assertLess(procs[p.pid]['cpu'], 10)

    def test_setup_without_xcode_does_not_warn_about_it(self):
        os.remove(f'{self.bin}/xcrun')
        self.assertNotIn('Xcode', self.berth('setup', '--dry-run'))


if __name__ == '__main__':
    unittest.main()
