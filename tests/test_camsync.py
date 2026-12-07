"""Camera sync: reading how far two cameras are turned apart from their pictures, and turning one onto the other."""

import random
import unittest
from types import SimpleNamespace
from unittest import mock

from cellar import camsync
from cellar.background import H, W
from cellar.ui import screen_viewer
from cellar.ui.screen_viewer import MouseLook

random.seed(7)
_SCENE = [random.randrange(256) for _ in range(W + 1200)]     # a scene wider than the screen: vertical stripes


def frame(off: int) -> bytes:
    """The scene with its scenery `off` px further right (= the camera turned off/12.3 pairs to the left)."""
    row = bytearray()
    for x in range(W):
        g = _SCENE[x + 600 - off]
        row += bytes((g // 2, g, g // 3, 0))
    return bytes(row) * H


class Shift(unittest.TestCase):
    def test_known_offsets_both_ways(self):
        base = frame(0)
        for off in (0, 38, -38, 246, -400):
            s, clear = camsync.shift(base, frame(off))
            self.assertEqual(s, off)
            self.assertLess(clear, camsync.CLEAR)

    def test_unrelated_pictures_are_not_a_match(self):
        noise = bytes(random.randrange(256) for _ in range(W * 4)) * H
        _, clear = camsync.shift(frame(0), noise)
        self.assertGreater(clear, camsync.CLEAR)

    def test_scenery_to_the_right_means_turn_right(self):
        # its camera points further left, so its scenery sits to the right of the leader's -> + pairs (right)
        self.assertEqual(camsync.pairs_to_match(123), 10)
        self.assertEqual(camsync.pairs_to_match(-123), -10)
        self.assertEqual(camsync.pairs_to_match(5), 0)          # under half a pair: leave it


class _Inp:
    def __init__(self):
        self.sent, self.mask = [], 0

    def pointer(self, x, y, buttons=None):
        if buttons is not None:
            self.mask = buttons
        self.sent.append((x, y, self.mask))


class Turn(unittest.TestCase):
    def test_turn_sends_exactly_n_pairs_as_one_drag(self):
        inp = _Inp()
        look = MouseLook(inp, 1280, 720, sleep=lambda s: None)
        try:
            self.assertTrue(look.turn(-12))         # more than MAX_PENDING: sync is not capped like a hand
        finally:
            look.close()
        h, cx, cy = 640 + MouseLook.PARK, 640, 360
        self.assertEqual(inp.sent, [(cx, cy, 0), (cx, cy, 4), (h, cy, 4)] + [(h - 16, cy, 4), (h, cy, 4)] * 12
                         + [(h, cy, 0), (cx, cy, 0)])


class SyncOne(unittest.TestCase):
    """A simulated squad account: its scenery offset changes by 12.3 px per pair it is turned."""

    def follower(self, off):
        state = {"off": off, "turns": []}

        def turn(n):
            state["turns"].append(n)
            state["off"] -= round(n * camsync.SCENE_PX_PER_PAIR)
            return True
        tg = SimpleNamespace(inst=SimpleNamespace(screen="scr"), look=SimpleNamespace(turn=turn))
        return tg, state

    def run_sync(self, off):
        tg, state = self.follower(off)
        with mock.patch.object(screen_viewer.background, "grab_frame", side_effect=lambda scr: frame(state["off"])), \
                mock.patch.object(screen_viewer.time, "sleep"):
            result = screen_viewer.sync_one(frame(0), tg)
        return result, state

    def test_a_drifted_account_is_turned_back_onto_the_leader(self):
        result, state = self.run_sync(250)                     # ~24 degrees off to the left
        self.assertLessEqual(abs(state["off"]), 6)             # within half a pair
        self.assertEqual(state["turns"][0], 20)                # one big turn right, then at most small fixes
        self.assertIn("lined up", result)

    def test_already_lined_up_sends_nothing(self):
        result, state = self.run_sync(2)
        self.assertEqual(state["turns"], [])
        self.assertIn("lined up", result)

    def test_too_different_is_reported_not_guessed(self):
        tg, state = self.follower(0)
        noise = bytes(random.randrange(256) for _ in range(W * 4)) * H
        with mock.patch.object(screen_viewer.background, "grab_frame", return_value=noise):
            result = screen_viewer.sync_one(frame(0), tg)
        self.assertEqual(state["turns"], [])
        self.assertIn("too different", result)


if __name__ == "__main__":
    unittest.main()
