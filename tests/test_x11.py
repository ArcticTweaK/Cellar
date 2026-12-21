"""Window control on X11 desktops (cellar/x11.py).

The live tests need an X server with an EWMH window manager and run only when CELLAR_TEST_X11_DISPLAY names one,
e.g. a hidden one: Xvfb :56 -screen 0 3840x1080x24 & DISPLAY=:56 xfwm4 &
(xfwm4 needs xfconfd on a D-Bus; dbus-run-session gives it a private one).
"""

import os
import subprocess
import sys
import textwrap
import time
import unittest
from unittest import mock

from cellar import x11

DISPLAY = os.environ.get("CELLAR_TEST_X11_DISPLAY", "")


class WorkAreas(unittest.TestCase):
    def test_one_monitor_uses_the_window_managers_work_area(self):
        s, = x11.work_areas([("eDP-1", 0, 0, 1920, 1080)], [], 1920, 1080, [0, 28, 1920, 1052])
        self.assertEqual((s.wx, s.wy, s.ww, s.wh), (0, 28, 1920, 1052))

    def test_a_panel_only_shrinks_the_monitor_it_is_on(self):
        mons = [("DP-1", 0, 0, 1920, 1080), ("HDMI-1", 1920, 0, 2560, 1440)]
        # bottom panel of 30 px on the left monitor only: EWMH struts count from the edge of the whole screen
        # (1440 high here), so it reserves 1440 - 390 = 1050 .. 1080 - just the bottom of DP-1
        bottom = [0, 0, 0, 390, 0, 0, 0, 0, 0, 0, 0, 1919]
        left, right = x11.work_areas(mons, [bottom], 4480, 1440, [0, 0, 4480, 1050])
        self.assertEqual((left.wx, left.wy, left.ww, left.wh), (0, 0, 1920, 1050))
        # _NET_WORKAREA (one box) would have cut the right monitor at 1050 too
        self.assertEqual((right.wx, right.wy, right.ww, right.wh), (1920, 0, 2560, 1440))

    def test_a_top_panel_across_both_monitors(self):
        mons = [("B", 1920, 0, 1920, 1080), ("A", 0, 0, 1920, 1080)]
        top = [0, 0, 24, 0, 0, 0, 0, 0, 0, 3839, 0, 0]
        a, b = x11.work_areas(mons, [top], 3840, 1080, [])
        self.assertEqual([a.name, b.name], ["A", "B"])                    # sorted left to right
        self.assertEqual([(a.wy, a.wh), (b.wy, b.wh)], [(24, 1056), (24, 1056)])

    def test_a_left_dock(self):
        s, = x11.work_areas([("M", 0, 0, 1920, 1080)], [[64, 0, 0, 0, 0, 1079, 0, 0, 0, 0, 0, 0]], 1920, 1080, [])
        self.assertEqual((s.wx, s.ww), (64, 1856))


class Detected(unittest.TestCase):
    def check(self, env):
        with mock.patch.dict(os.environ, env, clear=True):
            return x11.detected()

    def test_sessions(self):
        self.assertTrue(self.check({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}))
        self.assertTrue(self.check({"DISPLAY": ":0"}))                    # started without a login manager
        # Wayland sessions have DISPLAY for Xwayland, but Sober is a Wayland window there
        self.assertFalse(self.check({"DISPLAY": ":0", "XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"}))
        self.assertFalse(self.check({"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}))
        self.assertFalse(self.check({"XDG_SESSION_TYPE": "x11"}))


_FAKE = textwrap.dedent("""
    # one window that looks like Sober's game window to the window manager, in its own X connection
    import sys
    from Xlib import display, X, Xatom
    d = display.Display(sys.argv[1]); scr = d.screen()
    w = scr.root.create_window(100, 100, 800, 600, 0, scr.root_depth, X.InputOutput, X.CopyFromParent,
                               background_pixel=scr.white_pixel)
    w.set_wm_class("sober", "org.vinegarhq.Sober")
    w.change_property(d.intern_atom("_NET_WM_NAME"), d.intern_atom("UTF8_STRING"), 8, sys.argv[2].encode())
    w.change_property(d.intern_atom("_NET_WM_PID"), Xatom.CARDINAL, 32, [3])        # Flatpak: the sandbox pid
    w.change_property(d.intern_atom("_MOTIF_WM_HINTS"), d.intern_atom("_MOTIF_WM_HINTS"), 32, [2, 0, 1, 0, 0])
    w.set_wm_protocols([d.intern_atom("WM_DELETE_WINDOW")])
    w.map(); d.flush()
    while True:
        e = d.next_event()
        if e.type == X.ClientMessage and e.data[1][0] == d.intern_atom("WM_DELETE_WINDOW"):
            break
""")


@unittest.skipUnless(DISPLAY, "set CELLAR_TEST_X11_DISPLAY to an X display with a window manager")
class Live(unittest.TestCase):
    def setUp(self):
        self.b = x11.X11(DISPLAY)
        self.assertTrue(self.b.available())
        self.procs = {}
        for name in ("alt1", "alt2"):
            p = subprocess.Popen([sys.executable, "-c", _FAKE, DISPLAY, name])
            self.addCleanup(lambda p=p: (p.kill(), p.wait()))
            self.procs[name] = p
        self.wins = self.wait(lambda: len(self.mine()) == 2 and self.mine())

    def mine(self):
        return {w.caption: w for w in self.b.windows() if w.caption in self.procs}

    def wait(self, ok, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            r = ok()
            if r:
                return r
            time.sleep(0.05)
        self.fail("the window manager did not get there in time")

    def test_the_real_pid_not_the_sandbox_one(self):
        for name, p in self.procs.items():
            self.assertEqual(self.wins[name].pid, p.pid)                  # what tracker_of_pid needs

    def test_grid_border_minimize_raise_close(self):
        a, b = self.wins["alt1"].id, self.wins["alt2"].id
        self.b.place([dict(id=a, x=0, y=0, w=1280, h=720), dict(id=b, x=1280, y=0, w=640, h=360, noBorder=True)])
        got = self.wait(lambda: (w := self.mine()) and (w["alt1"].x, w["alt1"].w, w["alt2"].x, w["alt2"].w)
                        == (0, 1280, 1280, 640) and w)
        self.assertEqual((got["alt1"].y, got["alt1"].h, got["alt1"].no_border), (0, 720, False))
        self.assertEqual((got["alt2"].y, got["alt2"].h, got["alt2"].no_border), (0, 360, True))

        self.b.minimize([b])
        self.wait(lambda: self.mine()["alt2"].minimized)
        self.b.place([dict(id=b, x=640, y=360, w=1280, h=720, noBorder=False)])     # back, with its frame
        w = self.wait(lambda: (w := self.mine()["alt2"]) and not w.minimized and w.x == 640 and w)
        self.assertEqual((w.y, w.w, w.h, w.no_border), (360, 1280, 720, False))

        self.b.set_flags([a], keepAbove=True)
        self.wait(lambda: self.mine()["alt1"].keep_above)
        self.b.set_flags([a], keepAbove=False)
        self.wait(lambda: not self.mine()["alt1"].keep_above)

        self.b.activate(a)
        self.wait(lambda: self.b.active_id() == a)
        self.b.place([{"id": b, "raise": True}])
        self.wait(lambda: self.stacking().index(int(b)) > self.stacking().index(int(a)))

        self.b.close([a])                                                 # asks politely: only that one closes
        self.procs["alt1"].wait(timeout=3)
        self.wait(lambda: list(self.mine()) == ["alt2"])

    def stacking(self):
        with self.b.lock:
            return self.b._prop(self.b._root(), "_NET_CLIENT_LIST_STACKING")

    def test_screens(self):
        screens = self.b.screens()
        self.assertTrue(screens)
        self.assertEqual(sum(s.active for s in screens), 1)


if __name__ == "__main__":
    unittest.main()
