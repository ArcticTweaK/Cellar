"""A relaunch that fails is tried again, Stop during the preparation stops the launch, times around midnight."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cellar import launcher, paths, schedule, store
from cellar.models import Account, Instance, LaunchSpec, Schedule


class Retry(unittest.TestCase):
    def setUp(self):
        self.L = launcher.Launcher()
        self.a = Account(username='alt1', cookie='c')
        self.log = []
        for p in (mock.patch.object(store, 'accounts', [self.a]),
                  mock.patch.object(self.L, 'is_alive', lambda *a: False),
                  mock.patch.object(launcher.sober, 'scan', lambda: []),
                  mock.patch.object(launcher.api, 'internet_ok', lambda: True),
                  mock.patch.object(launcher.time, 'sleep', lambda s: None),
                  mock.patch.object(store.settings, 'auto_relaunch', True),
                  mock.patch.object(store.settings, 'watcher_use_presence', False),
                  mock.patch.object(store.settings, 'low_ram_close_mb', 0),
                  mock.patch.object(store.settings, 'webhook_crash', False),
                  mock.patch.object(store.settings, 'webhook_relaunch', False)):
            p.start()
            self.addCleanup(p.stop)
        self.L.instances.append(Instance(account=self.a, tracker=1, started=time.time(), place_id=5,
                                         spec=LaunchSpec(place_id=5)))

    def tick(self):
        self.L.watcher_tick(self.log.append, lambda: None)

    def test_a_failed_relaunch_is_tried_again(self):
        with mock.patch.object(self.L, 'launch', return_value=False) as launch:
            self.tick()
            self.tick()
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(launch.call_args[0][1].place_id, 5)            # the same game

    def test_stop_ends_it(self):
        with mock.patch.object(self.L, 'launch', return_value=False) as launch:
            self.tick()
            self.L.stop_account(self.a)
            self.tick()
        self.assertEqual(launch.call_count, 1)

    def test_a_dead_login_is_not_tried_again(self):
        store.live(self.a).cookie_bad = True
        self.addCleanup(setattr, store.live(self.a), 'cookie_bad', False)
        with mock.patch.object(self.L, 'launch', return_value=False) as launch:
            self.tick()
            self.tick()
        self.assertEqual(launch.call_count, 1)

    def test_stop_while_the_launch_is_prepared(self):
        L = self.L
        L.instances.clear()

        def ticket(*_a, **_k):
            L.stop_account(self.a)
            return mock.DEFAULT
        seen = []
        with mock.patch.object(L, '_launch', side_effect=lambda a, *r: (ticket(), seen.append(a.id in L._cancelled))):
            L.launch(self.a, LaunchSpec(place_id=5), self.log.append)
        self.assertEqual(seen, [True])


class Midnight(unittest.TestCase):
    def test_a_start_just_before_midnight_checked_just_after(self):
        sc = Schedule(preset='x', start='23:55', days=[5])                      # Saturday
        sunday = time.mktime((2026, 12, 27, 0, 5, 0, 0, 0, -1))
        self.assertEqual(schedule.due([sc], sunday), [(sc, 'start')])
        self.assertEqual(schedule.due([sc], sunday + 60), [])
        sc.days, sc.last_start = [6], ''                                        # Sunday only: Saturday's did not run
        self.assertEqual(schedule.due([sc], sunday), [])


class BrokenSettings(unittest.TestCase):
    def test_the_unreadable_file_is_kept(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, 'settings', store.settings), \
                mock.patch.object(store, 'notices', []), \
                mock.patch.object(paths, 'SETTINGS_FILE', Path(d) / 'settings.json'):
            paths.SETTINGS_FILE.write_text('{"macros": [')
            store.load_settings()
            self.assertEqual((Path(d) / 'settings.json.broken').read_text(), '{"macros": [')
            self.assertEqual(len(store.notices), 1)
            with self.assertRaises(ValueError):
                json.loads((Path(d) / 'settings.json.broken').read_text())
