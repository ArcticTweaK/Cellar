"""Right-drag in the screen viewer -> the measured camera-turn form (see screen_viewer.MouseLook)."""

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from cellar import background
from cellar.ui.screen_viewer import MouseLook, ScreenViewer

CX, CY, S = 640, 360, MouseLook.STEP
H = CX + MouseLook.PARK            # HOME: where the lock lands (or 1 px from it)
SETUP = 3                           # centre, press, 1 px to HOME


class _Inp:
    """Records pointer events like VNC.pointer: no mask = the buttons stay as last sent."""

    def __init__(self):
        self.sent, self.mask = [], 0

    def pointer(self, x, y, buttons=None):
        if buttons is not None:
            self.mask = buttons
        self.sent.append((x, y, self.mask))


def wait_for(cond, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.001)
    raise AssertionError("the mouse-look worker did not get there in time")


class MouseLookForm(unittest.TestCase):
    def setUp(self):
        self.inp = _Inp()
        self.look = MouseLook(self.inp, 1280, 720, sleep=lambda s: None)

    def tearDown(self):
        self.look.close()

    def pairs(self, n):
        wait_for(lambda: len(self.inp.sent) >= SETUP + 2 * n)

    def test_drag_right_parks_1px_then_sends_pairs_to_the_right(self):
        # measured: the lock lands on the press point or the first motion - 1 px apart, so pairs around HOME turn
        # the same way on every alt (24 of 24 drags)
        self.look.start(0, 4)
        self.look.move(5 * MouseLook.PX_PER_PAIR)
        self.pairs(5)
        self.look.stop(0)
        wait_for(lambda: self.inp.sent[-1] == (CX, CY, 0) and len(self.inp.sent) > SETUP)
        self.assertEqual(self.inp.sent, [(CX, CY, 0), (CX, CY, 4), (H, CY, 4)] + [(H + S, CY, 4), (H, CY, 4)] * 5
                         + [(H, CY, 0), (CX, CY, 0)])        # let go, then back to the centre (measured)

    def test_drag_left_sends_pairs_to_the_right(self):
        self.look.start(0, 4)
        self.look.move(-2 * MouseLook.PX_PER_PAIR)
        self.pairs(2)
        self.assertEqual(self.inp.sent[SETUP:], [(H - S, CY, 4), (H, CY, 4)] * 2)

    def test_small_moves_add_up_and_back_and_forth_cancels(self):
        self.look.start(0, 4)
        for _ in range(3):
            self.look.move(MouseLook.PX_PER_PAIR * 0.4)     # 1.2 pairs -> 1 pair, 0.2 kept
        self.look.move(MouseLook.PX_PER_PAIR * -0.2)        # back to exactly 1 pair: nothing more
        self.pairs(1)
        time.sleep(0.05)
        self.assertEqual(len(self.inp.sent), SETUP + 2)

    def test_a_fast_swipe_is_capped_so_the_turn_stops_with_the_hand(self):
        self.look.start(0, 4)
        self.look.move(1000 * MouseLook.PX_PER_PAIR)
        self.pairs(MouseLook.MAX_PENDING)
        time.sleep(0.05)
        self.assertEqual(len(self.inp.sent), SETUP + 2 * MouseLook.MAX_PENDING)
        asked, turned = self.look.stop(0)                   # the viewer tells you how much was cut off
        self.assertAlmostEqual(asked, 1000 * MouseLook.DEG_PER_PAIR)
        self.assertAlmostEqual(turned, MouseLook.MAX_PENDING * MouseLook.DEG_PER_PAIR)

    def test_a_slow_drag_turns_all_of_it(self):
        self.look.start(0, 4)
        self.look.move(3 * MouseLook.PX_PER_PAIR)
        self.pairs(3)
        asked, turned = self.look.stop(0)
        self.assertAlmostEqual(asked, 3 * MouseLook.DEG_PER_PAIR)
        self.assertAlmostEqual(turned, asked)

    def test_left_click_while_turning_stays_on_the_lock_point(self):
        self.look.start(0, 4)
        wait_for(lambda: len(self.inp.sent) >= SETUP)
        self.look.buttons(5)                                # attack while the right button is down
        wait_for(lambda: len(self.inp.sent) >= SETUP + 1)
        self.look.move(MouseLook.PX_PER_PAIR)
        wait_for(lambda: len(self.inp.sent) >= SETUP + 3)
        self.assertEqual(self.inp.sent[SETUP:], [(H, CY, 5), (H + S, CY, 5), (H, CY, 5)])

    def test_moves_without_the_right_button_send_nothing(self):
        self.look.move(100)
        time.sleep(0.05)
        self.assertEqual(self.inp.sent, [])

    def test_release_drops_the_rest_of_the_turn(self):
        self.look._sleep = lambda s: time.sleep(0.01)
        self.look.start(0, 4)
        self.look.move(MouseLook.MAX_PENDING * MouseLook.PX_PER_PAIR)
        self.look.stop(0)
        wait_for(lambda: len(self.inp.sent) > SETUP and self.inp.sent[-1] == (CX, CY, 0))
        self.assertLess(len(self.inp.sent), SETUP + 2 * MouseLook.MAX_PENDING)


def fake_look():
    look = mock.Mock(cx=CX, cy=CY, home=H, active=False)
    look.start.side_effect = lambda before, mask: setattr(look, "active", True)
    look.stop.side_effect = lambda mask: setattr(look, "active", False) or (12.0, 12.0)
    return look


def target(name):
    return SimpleNamespace(inst=SimpleNamespace(account=SimpleNamespace(name=name)), inp=mock.Mock(), look=fake_look())


def viewer(n=1):
    """ScreenViewer's input methods on a plain object: no window, no screens."""
    tgs = [target(f"alt{i}") for i in range(n)]
    v = SimpleNamespace(vnc=object(), control=mock.Mock(isChecked=lambda: True), targets=tgs, look=tgs[0].look,
                        recording=None, buttons=0, held=set(), xy=(0, 0), used_input=False, status=mock.Mock(),
                        squad=mock.Mock(), syncing=False)
    for name in ("_send", "_drop", "_release", "_input", "_squad_look"):
        setattr(v, name, getattr(ScreenViewer, name).__get__(v))
    v.inp = tgs[0].inp
    return v


class ViewerRouting(unittest.TestCase):
    """ScreenViewer._input: which events go to MouseLook and which straight to the screen."""

    def test_one_account_gets_the_right_drag_as_it_is(self):
        # like before squad mode: both ways, any speed (the user steered better that way, 2026-12-06)
        v = viewer()
        v._input("press", ((100, 100), 3))
        v._input("move", (180, 60))
        v._input("release", ((180, 60), 3))
        self.assertEqual(v.inp.pointer.call_args_list, [mock.call(100, 100, 4), mock.call(180, 60),
                                                        mock.call(180, 60, 0)])
        v.look.start.assert_not_called()
        self.assertEqual((v.buttons, v.xy), (0, (180, 60)))

    def test_squad_right_drag_with_a_left_click(self):
        v = viewer(2)
        v._input("press", ((100, 100), 3))
        v.look.start.assert_called_once_with(0, 4)
        v._input("look", 7.0)
        v.look.move.assert_called_once_with(7.0)
        v._input("move", (200, 100))                        # no absolute move breaks the lock
        v._input("press", ((200, 100), 1))
        v.look.buttons.assert_called_once_with(5)
        v._input("release", ((200, 100), 1))
        v._input("release", ((0, 0), 3))
        v.look.stop.assert_called_once_with(0)
        v.inp.pointer.assert_not_called()
        self.assertEqual((v.buttons, v.xy), (0, (CX, CY)))
        self.assertIn("Camera turned 12°", v.status.setText.call_args[0][0])

    def test_left_click_alone_is_unchanged(self):
        v = viewer()
        v._input("press", ((100, 120), 1))
        v._input("release", ((100, 120), 1))
        self.assertEqual(v.inp.pointer.call_args_list, [mock.call(100, 120, 1), mock.call(100, 120, 0)])
        v.look.start.assert_not_called()


class Squad(unittest.TestCase):
    """Squad mode: one person's input goes to every account in the squad, and every key is let go at the end."""

    def test_keys_clicks_and_camera_reach_every_account(self):
        v = viewer(3)
        v._input("down", "w")
        v._input("press", ((300, 200), 1))
        v._input("release", ((300, 200), 1))
        v._input("press", ((300, 200), 3))
        v._input("look", 9.0)
        v._input("release", ((0, 0), 3))
        v._input("up", "w")
        w = background.keysym("w")
        for tg in v.targets:
            self.assertEqual(tg.inp.key.call_args_list, [mock.call(w, True), mock.call(w, False)])
            self.assertEqual(tg.inp.pointer.call_args_list, [mock.call(300, 200, 1), mock.call(300, 200, 0)])
            tg.look.start.assert_called_once_with(0, 4)
            tg.look.move.assert_called_once_with(9.0)
            tg.look.stop.assert_called_once_with(0)
        self.assertEqual(v.held, set())

    def test_an_account_whose_screen_breaks_leaves_and_the_rest_carry_on(self):
        v = viewer(3)
        broken = v.targets[1]
        broken.inp.key.side_effect = BrokenPipeError("gone")
        with mock.patch("cellar.ui.screen_viewer.log"):
            v._input("down", "space")
        self.assertNotIn(broken, v.targets)
        broken.look.close.assert_called_once()
        v.targets[1].inp.key.assert_called_once_with(background.keysym("space"), True)
        self.assertIn("alt1 left the squad", v.status.setText.call_args[0][0])

    def test_letting_go_releases_held_keys_and_buttons_everywhere(self):
        v = viewer(2)
        v.used_input = True
        v._input("down", "w")
        v._input("down", "d")
        v._input("press", ((10, 10), 1))
        for tg in v.targets:
            tg.inp.reset_mock()
        v._release(v.targets)
        for tg in v.targets:
            ups = {c.args[0] for c in tg.inp.key.call_args_list if c.args[1] is False}
            self.assertTrue({background.keysym(k) for k in ("w", "d", "shift")} <= ups)
            tg.inp.pointer.assert_called_once_with(10, 10, 0)
        self.assertEqual((v.held, v.buttons), (set(), 0))

    def test_letting_go_mid_drag_ends_the_turn(self):
        v = viewer(2)
        v._input("press", ((10, 10), 3))
        v._release(v.targets)
        for tg in v.targets:
            tg.look.stop.assert_called_once_with(0)

    def test_input_waits_while_cameras_sync(self):
        v = viewer(2)
        v.syncing = True                                    # a sync is turning them: nothing may fight it
        v._input("down", "w")
        v._input("press", ((10, 10), 3))
        for tg in v.targets:
            tg.inp.key.assert_not_called()
            tg.look.start.assert_not_called()

    def test_closing_mouse_look_still_sends_the_queued_let_go(self):
        inp = _Inp()
        look = MouseLook(inp, 1280, 720, sleep=lambda s: time.sleep(0.005))
        look.start(0, 4)
        look.move(MouseLook.MAX_PENDING * MouseLook.PX_PER_PAIR)
        look.stop(0)
        look.close()
        self.assertEqual(inp.sent[-2:], [(H, CY, 0), (CX, CY, 0)])


if __name__ == "__main__":
    unittest.main()
