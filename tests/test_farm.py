"""Farming over hours: a relaunch keeps the macro, farm health alerts, macro schedules, 'stop after' vs long waits."""

import time
import types
import unittest
from unittest import mock

from cellar import launcher, macros, schedule, store
from cellar.models import Account, Instance, Macro, MacroSchedule


def _macro(name="Berries", running=True, on_step=None):
    return types.SimpleNamespace(name=name, running=running, on_step=on_step, stop=lambda: None)


class KeepsTheMacro(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(store.settings, "macros", [Macro(name="Berries", text="tap f\nwait 100", resume=True),
                                                          Macro(name="Walk", text="key w 900\nwait 100")])
        p.start()
        self.addCleanup(p.stop)

    def test_a_running_saved_macro_is_kept(self):
        self.assertEqual(launcher.macro_to_keep(Instance(macro=_macro())), "Berries")

    def test_test_runs_step_by_step_and_finished_ones_are_not(self):
        self.assertEqual(launcher.macro_to_keep(Instance(macro=_macro("Berries (test)"))), "")
        self.assertEqual(launcher.macro_to_keep(Instance(macro=_macro(on_step=lambda *a: None))), "")
        self.assertEqual(launcher.macro_to_keep(Instance(macro=_macro(running=False))), "")
        self.assertEqual(launcher.macro_to_keep(Instance()), "")

    def test_only_macros_marked_to_start_again(self):
        self.assertEqual(launcher.macro_to_keep(Instance(macro=_macro("Walk"))), "")      # off by default

    def test_the_watcher_relaunches_with_it(self):
        L = launcher.Launcher()
        a = Account(username="alt1", cookie="c")
        inst = Instance(account=a, tracker=1, macro=_macro(), started=time.time())
        L.instances.append(inst)
        with mock.patch.object(L, "is_alive", lambda *a: False), \
                mock.patch.object(launcher.sober, "scan", lambda: []), \
                mock.patch.object(launcher.api, "internet_ok", lambda: True), \
                mock.patch.object(launcher.time, "sleep", lambda s: None), \
                mock.patch.object(store, "save_accounts", lambda *a, **k: True), \
                mock.patch.object(store.settings, "auto_relaunch", True), \
                mock.patch.object(store.settings, "watcher_use_presence", False), \
                mock.patch.object(store.settings, "low_ram_close_mb", 0), \
                mock.patch.object(L, "launch") as relaunch:
            L.watcher_tick(lambda m: None, lambda: None)
        self.assertEqual(relaunch.call_args[0][3], "Berries")


class CrashBreaker(unittest.TestCase):
    """Default limits: 3 relaunches within 3 minutes, then a 10 minute pause."""

    def relaunches(self, every_s, got_in, n=5):
        """How many of n clients in a row, each lost every_s after its launch, the watcher relaunches."""
        L, a, now, log = launcher.Launcher(), Account(username="alt1", cookie="c"), [1e9], []

        def add():
            L.instances.append(Instance(account=a, tracker=1, started=now[0], place_id=5 if got_in else 0,
                                        out_since=0.0 if got_in else now[0]))
        with mock.patch.object(L, "is_alive", lambda *a: False), \
                mock.patch.object(launcher.sober, "scan", lambda: []), \
                mock.patch.object(launcher.api, "internet_ok", lambda: True), \
                mock.patch.object(launcher.time, "sleep", lambda s: None), \
                mock.patch.object(launcher.time, "time", lambda: now[0]), \
                mock.patch.object(store.settings, "auto_relaunch", True), \
                mock.patch.object(store.settings, "watcher_use_presence", False), \
                mock.patch.object(store.settings, "low_ram_close_mb", 0), \
                mock.patch.object(store.settings, "crash_breaker", True), \
                mock.patch.object(store.settings, "crash_breaker_max", 3), \
                mock.patch.object(store.settings, "crash_breaker_window_min", 3), \
                mock.patch.object(store.settings, "crash_breaker_cooldown_min", 10), \
                mock.patch.object(store.settings, "webhook_crash", False), \
                mock.patch.object(store.settings, "webhook_relaunch", False), \
                mock.patch.object(L, "launch", side_effect=lambda *a: add() or True) as launch:
            add()
            for _ in range(n):
                now[0] += every_s
                L.watcher_tick(log.append, lambda: None)
            return launch.call_count

    def test_never_getting_into_a_game_stops_after_three(self):
        self.assertEqual(self.relaunches(200, got_in=False), 3)       # slower than the 3 minute window

    def test_quick_crashes_still_stop_after_three(self):
        self.assertEqual(self.relaunches(30, got_in=True), 3)

    def test_a_farm_that_crashes_now_and_then_is_always_brought_back(self):
        self.assertEqual(self.relaunches(3600, got_in=True), 5)

    def test_the_pause_ends(self):
        # "pauses relaunching for 10 min" used to mean for good: 3 tries, 10 min pause, then 3 more
        self.assertEqual(self.relaunches(200, got_in=False, n=6), 4)


class MacroOnlyOnceInAGame(unittest.TestCase):
    """A macro (Macro at launch / kept after a rejoin) starts only on a client whose Roblox log says it joined."""

    def setUp(self):
        self.L = launcher.Launcher()
        self.inst = Instance(account=Account(username="alt1"), tracker=1, out_since=1.0)
        self.L.instances.append(self.inst)
        self.started, self.log = [], []
        p = mock.patch.object(self.L, "start_macro", lambda i, name, logf: self.started.append(name))
        p.start()
        self.addCleanup(p.stop)

    def test_joined_gets_the_macro(self):
        self.inst.out_since = 0.0
        self.L._macro_once_in(self.inst, "Berries", self.log.append, wait_s=0, join_s=0)
        self.assertEqual(self.started, ["Berries"])

    def test_home_screen_or_join_error_does_not(self):
        self.L._macro_once_in(self.inst, "Berries", self.log.append, wait_s=0, join_s=0)
        self.assertEqual(self.started, [])
        self.assertIn("not in a game", self.log[0])

    def test_a_late_join_still_gets_it(self):
        def joined_meanwhile(_s):
            self.inst.out_since = 0.0
        with mock.patch.object(launcher.time, "sleep", joined_meanwhile):
            self.L._macro_once_in(self.inst, "Berries", self.log.append, wait_s=0, join_s=30)
        self.assertEqual(self.started, ["Berries"])

    def test_stopped_or_already_running_a_macro_is_left_alone(self):
        self.inst.out_since = 0.0
        self.inst.macro = _macro("Other")
        self.L._macro_once_in(self.inst, "Berries", self.log.append, wait_s=0, join_s=0)
        self.inst.macro, self.inst.user_closed = None, True
        self.L._macro_once_in(self.inst, "Berries", self.log.append, wait_s=0, join_s=0)
        self.assertEqual(self.started, [])


class FarmHealth(unittest.TestCase):
    def setUp(self):
        self.L = launcher.Launcher()
        self.sent = []
        self.L.notify = lambda kind, inst, text: self.sent.append((kind, text))
        self.inst = Instance(account=Account(username="alt1"), tracker=1, pid=10, started=0.0)
        for name, value in (("alert_idle_min", 5), ("alert_still_min", 10), ("webhook_crash", False)):
            p = mock.patch.object(store.settings, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(self.L, "alive_instances", lambda: [self.inst])
        p.start()
        self.addCleanup(p.stop)

    def test_out_of_a_game_is_reported_once_and_again_after_it_recovered(self):
        self.inst.out_since = 1000.0
        self.assertEqual(self.L.health_tick(lambda m: None, now=1000.0 + 4 * 60), [])
        self.assertEqual(len(self.L.health_tick(lambda m: None, now=1000.0 + 6 * 60)), 1)
        self.assertEqual(self.L.health_tick(lambda m: None, now=1000.0 + 9 * 60), [])     # once
        self.inst.out_since, self.inst.alerted = 0.0, ""                                  # joined again
        self.L.health_tick(lambda m: None, now=5000.0)
        self.inst.out_since = 5000.0                                                      # dropped again
        self.assertEqual(len(self.L.health_tick(lambda m: None, now=5000.0 + 6 * 60)), 1)
        self.assertEqual(self.sent[0][0], "farm")

    def test_a_frozen_or_stopped_client_is_left_alone(self):
        self.inst.out_since = 1.0
        self.inst.frozen = True
        self.assertEqual(self.L.health_tick(lambda m: None, now=10000.0), [])

    def test_a_still_picture_on_a_background_screen(self):
        self.inst.screen = object()
        pics = iter(["a", "b", "b", "b", "c"])
        with mock.patch.object(launcher.background, "picture_hash", lambda sc: next(pics)):
            t = 1000.0
            self.assertEqual(self.L.health_tick(lambda m: None, now=t), [])
            self.assertEqual(self.L.health_tick(lambda m: None, now=t + 60), [])          # "b" from here
            self.assertEqual(self.L.health_tick(lambda m: None, now=t + 5 * 60), [])
            out = self.L.health_tick(lambda m: None, now=t + 12 * 60)
            self.assertEqual([k for _, k, _ in out], ["still"])
            self.assertEqual(self.L.health_tick(lambda m: None, now=t + 13 * 60), [])     # moved again
            self.assertEqual(self.inst.alerted, "")

    def test_the_home_screen_is_not_a_frozen_screen(self):
        self.inst.screen = object()
        self.inst.out_since = 999.0
        with mock.patch.object(store.settings, "alert_idle_min", 0), \
                mock.patch.object(launcher.background, "picture_hash", lambda sc: "same"):
            for m in range(0, 30):
                self.assertEqual(self.L.health_tick(lambda m: None, now=1000.0 + m * 60), [])

    def test_the_log_tells_in_and_out_of_a_game(self):
        from cellar.robloxlog import Event
        self.inst.out_since = 50.0
        evs = {1: [Event(kind="joined", place_id=7, job_id="j", ts=60.0)]}
        with mock.patch.object(self.L.logs, "poll", lambda items: evs), \
                mock.patch.object(launcher.sober, "profile_app", lambda a: None), \
                mock.patch.object(launcher.robloxlog, "logs_folder", lambda app: "x"):
            self.L.log_tick(lambda m: None)
            self.assertEqual(self.inst.out_since, 0.0)
            evs[1] = [Event(kind="left", ts=70.0)]
            self.L.log_tick(lambda m: None)
            self.assertGreater(self.inst.out_since, 0.0)


class StopAfterEndsLongWaits(unittest.TestCase):
    def test_a_long_wait_ends_at_the_stop_time(self):
        r = macros.Runner(None, "m", "stop after 1s\ndown f\nwait 60000\nup f", False, lambda m: None, "alt1")
        r.deadline = time.time() + 0.05
        t = time.time()
        self.assertTrue(r._sleep(60000))
        self.assertLess(time.time() - t, 2)
        self.assertTrue(r.timed_out)


class MacroSchedules(unittest.TestCase):
    def test_same_rules_as_preset_schedules(self):
        sc = MacroSchedule(macro="Berries", accounts=["x"], start="18:00", stop="02:00")
        evening = time.mktime((2026, 12, 7, 18, 5, 0, 0, 0, -1))           # a Monday
        night = time.mktime((2026, 12, 8, 2, 1, 0, 0, 0, -1))
        self.assertEqual(schedule.due([sc], evening), [(sc, "start")])
        self.assertEqual(schedule.due([sc], evening), [])                   # once a day
        self.assertEqual(schedule.due([sc], night), [(sc, "stop")])

    def test_it_round_trips_through_the_settings_file(self):
        from cellar.models import AppSettings, from_dict, to_dict
        s = AppSettings()
        s.macro_schedules.append(MacroSchedule(macro="Berries", accounts=["a1", "a2"], start="07:30"))
        back = from_dict(AppSettings, to_dict(s)).macro_schedules[0]
        self.assertEqual((back.macro, back.accounts, back.start), ("Berries", ["a1", "a2"], "07:30"))


if __name__ == "__main__":
    unittest.main()
