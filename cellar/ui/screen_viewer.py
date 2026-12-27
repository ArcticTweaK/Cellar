"""Live view of a background account's invisible screen (VNC), with input and macro recording."""

import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, List, Optional

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QInputDialog, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from .. import background, camsync, log, macros, store, util
from ..models import Instance, Macro
from .common import Dialog, bg

_QT_KEYS = {
    Qt.Key_Space: "space", Qt.Key_Return: "enter", Qt.Key_Enter: "enter", Qt.Key_Escape: "esc", Qt.Key_Tab: "tab",
    Qt.Key_Backspace: "backspace", Qt.Key_Delete: "delete", Qt.Key_Insert: "insert", Qt.Key_Home: "home",
    Qt.Key_End: "end", Qt.Key_PageUp: "pageup", Qt.Key_PageDown: "pagedown", Qt.Key_Left: "left", Qt.Key_Up: "up",
    Qt.Key_Right: "right", Qt.Key_Down: "down", Qt.Key_Shift: "shift", Qt.Key_Control: "ctrl", Qt.Key_Alt: "alt",
    Qt.Key_CapsLock: "capslock",
}
_QT_KEYS.update({getattr(Qt, f"Key_F{i}"): f"f{i}" for i in range(1, 13)})


def key_name(ev) -> Optional[str]:
    k = ev.key()
    if Qt.Key_A <= k <= Qt.Key_Z:
        return chr(ord("a") + k - Qt.Key_A)
    if Qt.Key_0 <= k <= Qt.Key_9:
        return chr(ord("0") + k - Qt.Key_0)
    if k in _QT_KEYS:
        return _QT_KEYS[k]
    t = ev.text()
    return t if len(t) == 1 and 0x20 < ord(t) < 0x7F else None


class MouseLook:
    """Right-drag in the viewer -> turns the Roblox camera of a background account.

    Measured 2026-12-05 (tools/squad_test.py + lock tests, two alts): Sober locks the pointer on right-click, and the
    camera then turns by (pointer - lock point) for every pointer event sway passes on - the cursor itself stays on
    the lock point. A normal drag path (absolute positions running away from it) does not turn the camera.
    The lock point is where the cursor is when Sober engages the lock: on one alt that was the press, on the other
    the first motion after it - so the first jitter form (+16 / back, no wait) turned one alt right and the other
    left, and the "inverted" turn measured first was only where the lock happened to land. The fix: press at the
    centre, move 1 px (HOME = centre + 1), wait 150 ms: the lock is on the centre or HOME, 1 px apart, whichever way
    Sober does it. Then each pair (HOME + sign(dx) * STEP, HOME) turns with dx: 24 of 24 drags right on both alts
    (pairs paced like a hand, ~1 per frame). Only sideways turns were measured: up / down drag is not sent.
    Calibrated (squad_test.py --phases look): one pair = 1.20 degrees (a full turn every 300 pairs). Keep 16 px /
    16 ms: shorter gaps barely turned. So the fastest turn is ~31 pairs/s = ~37 degrees/s. The two alts did not turn
    by quite the same amount (~220 vs ~290 px per 20 pairs), so squad accounts slowly end up facing apart.

    A worker thread sends the pairs and owns the pointer while the right button is down: other buttons pressed
    meanwhile (attacking while turning) are applied at HOME between pairs, so the lock point never jumps."""

    STEP = 16           # px out from HOME per pair (measured)
    GAP = 0.016         # s between the halves of a pair (measured: shorter gaps are unreliable)
    PARK = 1            # HOME = centre + PARK: the first motion after the press, where the lock may land
    SETTLE = 0.15       # s to wait at HOME before the first pair, so the lock has landed
    DEG_PER_PAIR = 1.2  # measured (see above)
    PX_PER_PAIR = 3.0   # gain: 3 px of hand movement = one pair = 0.4 degrees/px. Was 4 (0.3/px): the user found
                        # that turned "a bit little" (2026-12-05)
    MAX_PENDING = 8     # backlog cap (~0.25 s of pairs): the camera stops soon after the hand does

    def __init__(self, inp, width: int = background.W, height: int = background.H, sleep=time.sleep):
        self.inp = inp
        self.cx, self.cy = width // 2, height // 2
        self.home = self.cx + self.PARK
        self._sleep = sleep
        self._cv = threading.Condition()
        self._ops: deque = deque()          # (x, button mask, wait after) sent in order, before any pair
        self._pending = 0                   # signed number of pairs still to send (+ = turn right)
        self._carry = 0.0                   # hand movement not yet worth a whole pair
        self._closed = False
        self.active = False
        self._thread: Optional[threading.Thread] = None
        self.wanted = self.dropped = 0      # pairs this drag asked for / threw away (faster than the camera turns)

    def start(self, before: int, mask: int) -> None:
        """The right button went down: pointer to the centre with the old buttons, press, then 1 px to HOME and
        wait there so the lock lands on the centre or HOME (see the class comment)."""
        with self._cv:
            self.start_locked(before, mask)

    def start_locked(self, before: int, mask: int) -> None:
        self.active, self._pending, self._carry = True, 0, 0.0
        self.wanted = self.dropped = 0
        self._ops.extend([(self.cx, before, 0.05), (self.cx, mask, 0.05), (self.home, mask, self.SETTLE)])
        self._wake()

    def move(self, dx: float) -> None:
        """Hand movement in viewer px (+ = right = turn right)."""
        with self._cv:
            if not self.active:
                return
            self._carry += dx
            n = int(self._carry / self.PX_PER_PAIR)
            self._carry -= n * self.PX_PER_PAIR
            want = self._pending + n
            self._pending = max(-self.MAX_PENDING, min(self.MAX_PENDING, want))
            self.wanted += abs(n)
            self.dropped += abs(want - self._pending)
            self._cv.notify_all()

    def buttons(self, mask: int) -> None:
        """Another button changed during the drag: send it at HOME, between pairs."""
        with self._cv:
            self._ops.append((self.home, mask, self.GAP))
            self._wake()

    def stop(self, mask: int) -> tuple:
        """The right button went up: drop what is left of the turn, let go at HOME, then back to the centre.
        Returns (degrees asked for, degrees turned) for this drag.
        The move back matters (measured 2026-12-05, R R R L L L x2 on both alts): staying on HOME after letting go
        made 4 of 12 drags on one alt turn the wrong way or not at all; moving back to the centre: 24 of 24 right."""
        with self._cv:
            self.dropped += abs(self._pending)
            self.active, self._pending = False, 0
            self._ops.extend([(self.home, mask, 0.05), (self.cx, mask, 0.0)])
            self._wake()
            return self.wanted * self.DEG_PER_PAIR, (self.wanted - self.dropped) * self.DEG_PER_PAIR

    def turn(self, pairs: int, timeout: float = 15.0) -> bool:
        """Turns by exactly this many pairs (+ = right) as one right-drag, and waits until it is sent: camera sync.
        Worker threads only (it blocks ~33 ms a pair). False if it could not finish (closed / timed out)."""
        end = time.time() + timeout
        with self._cv:
            self.start_locked(0, 4)
            self._pending = pairs
            self._cv.notify_all()
            while (self._pending or self._ops) and not self._closed and time.time() < end:
                self._cv.wait(0.05)
            finished = not self._pending and not self._closed
            self.active, self._pending = False, 0
            self._ops.extend([(self.home, 0, 0.05), (self.cx, 0, 0.0)])
            self._wake()
            while self._ops and not self._closed and time.time() < end:
                self._cv.wait(0.05)
            return finished and not self._ops

    def close(self) -> None:
        """Stops the worker. Button changes already queued (a let-go from stop()) are still sent first; the rest of
        a turn is not."""
        with self._cv:
            self._closed = True
            self.active, self._pending = False, 0
            self._cv.notify_all()
        if self._thread:
            self._thread.join(0.5)

    def _wake(self) -> None:
        if self._thread is None and not self._closed:
            self._thread = threading.Thread(target=self._run, daemon=True, name="mouse look")
            self._thread.start()
        self._cv.notify_all()

    def _run(self) -> None:
        home, cy = self.home, self.cy
        while True:
            with self._cv:
                while not self._closed and not self._ops and not (self.active and self._pending):
                    self._cv.wait()
                if self._closed and not self._ops:
                    return
                if self._ops:
                    op, side = self._ops.popleft(), 0
                else:
                    op, side = None, 1 if self._pending > 0 else -1
                    self._pending -= side
                self._cv.notify_all()
            try:
                if op:
                    self.inp.pointer(op[0], cy, op[1])
                    self._sleep(op[2])
                else:                       # no mask: the buttons stay as last sent (right + any others)
                    self.inp.pointer(home + side * self.STEP, cy)
                    self._sleep(self.GAP)
                    self.inp.pointer(home, cy)
                    self._sleep(self.GAP)
            except Exception as ex:
                log.write(f"screen viewer: mouse look input failed: {ex}")
                with self._cv:
                    self._pending = 0


class _Frames(QObject):
    frame = Signal(QImage)
    failed = Signal(str)


class Canvas(QWidget):
    """Draws the remote screen scaled to fit and turns mouse / keys into VNC input."""

    def __init__(self, parent, on_event: Callable[[str, object], None]):
        super().__init__(parent)
        self.img: Optional[QImage] = None
        self.on_event = on_event
        self.on_pos: Optional[Callable[[tuple], None]] = None
        self.on_blur: Optional[Callable[[], None]] = None
        self.mouse_look: Callable[[], bool] = lambda: False     # right-drag -> MouseLook (squad mode only)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(640, 360)
        self._last_move = 0.0
        self._look_x: Optional[float] = None    # set while the right button is down (MouseLook)
        self._last_xy: Optional[tuple] = None   # last position on the picture: a button let go outside it is
                                                # let go there, or it would stay held down in the game

    def target(self) -> QRect:
        if not self.img:
            return self.rect()
        s = self.img.size().scaled(self.size(), Qt.KeepAspectRatio)
        return QRect(QPoint((self.width() - s.width()) // 2, (self.height() - s.height()) // 2), s)

    def map(self, p) -> Optional[tuple]:
        r = self.target()
        if not self.img or not r.contains(p.toPoint()):
            return None
        return (int((p.x() - r.x()) * self.img.width() / r.width()),
                int((p.y() - r.y()) * self.img.height() / r.height()))

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(20, 20, 20))
        if self.img:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(self.target(), self.img)
        else:
            p.setPen(QColor(200, 200, 200))
            p.drawText(self.rect(), Qt.AlignCenter, "Connecting to its screen...")

    def focusNextPrevChild(self, _next):        # Tab goes to the game, not to the next button
        return False

    def focusOutEvent(self, ev):
        # a key held while the focus leaves (another window, a button in the bar) never gets its release event:
        # the account would keep walking - every account at once in squad mode
        self._look_x = None
        if self.on_blur:
            self.on_blur()
        super().focusOutEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._look_x is not None:        # right-drag: hand movement in viewer px, unthrottled, also outside
            x = ev.position().x()           # the picture (Qt keeps sending moves while a button is down)
            self.on_event("look", x - self._look_x)
            self._look_x = x
            return
        xy = self.map(ev.position())
        if xy:
            self._last_xy = xy
        if xy and self.on_pos:
            self.on_pos(xy)
        if xy and time.time() - self._last_move > 0.02:
            self._last_move = time.time()
            self.on_event("move", xy)

    def mousePressEvent(self, ev):
        self.setFocus()
        xy = self.map(ev.position())
        if xy:
            self._last_xy = xy
            if ev.button() == Qt.RightButton and self.mouse_look():
                self._look_x = ev.position().x()
            self.on_event("press", (xy, {Qt.LeftButton: 1, Qt.MiddleButton: 2, Qt.RightButton: 3}.get(ev.button(), 1)))

    def mouseReleaseEvent(self, ev):
        b = {Qt.LeftButton: 1, Qt.MiddleButton: 2, Qt.RightButton: 3}.get(ev.button(), 1)
        if b == 3 and self._look_x is not None:
            self._look_x = None             # let go even outside the picture, or the button stays down
            self.on_event("release", ((0, 0), 3))
            return
        xy = self.map(ev.position()) or self._last_xy
        if xy:
            self.on_event("release", (xy, b))

    def wheelEvent(self, ev):
        xy = self.map(ev.position())
        if xy:
            self.on_event("scroll", (xy, ev.angleDelta().y() > 0))

    def keyPressEvent(self, ev):
        n = key_name(ev)
        if n and not ev.isAutoRepeat():
            self.on_event("down", n)

    def keyReleaseEvent(self, ev):
        n = key_name(ev)
        if n and not ev.isAutoRepeat():
            self.on_event("up", n)


def sync_one(lead: bytes, tg: "_Target", rounds: int = 3) -> str:
    """Turns one squad account onto the leader's heading: picture, offset, turn, check again (worker thread).
    Returns a short result for the status line. Stops when it is within half a pair (0.6 degrees)."""
    for i in range(rounds):
        frame = background.grab_frame(tg.inst.screen)
        s, clear = camsync.shift(lead, frame)
        if clear > camsync.CLEAR:
            return ("pictures too different - stand closer or turn it nearer by hand"
                    if i == 0 else f"about {abs(camsync.degrees(s)):.0f}° off (no clearer match)")
        n = camsync.pairs_to_match(s)
        if n == 0:
            return f"lined up ({abs(camsync.degrees(s)):.1f}° off)"
        if not tg.look.turn(n):
            return "could not turn it"
        time.sleep(0.25)                    # the turn shows on its screen
    s, clear = camsync.shift(lead, background.grab_frame(tg.inst.screen))
    return f"{abs(camsync.degrees(s)):.1f}° off" + ("" if clear <= camsync.CLEAR else " (unclear)")


class _Target:
    """One account the viewer's input goes to: its shared input connection + its own mouse-look worker."""

    def __init__(self, inst: Instance, inp):
        self.inst, self.inp, self.look = inst, inp, MouseLook(inp)


class SquadDialog(Dialog):
    """Pick the accounts that copy everything you do in the viewer. The warning is the opt-in."""

    def __init__(self, parent, leader: Instance, peers: List[Instance]):
        super().__init__(parent)
        from PySide6.QtWidgets import QDialogButtonBox
        self.setWindowTitle("Squad mode")
        self.chosen: List[Instance] = []
        v = QVBoxLayout(self)
        warn = QLabel(
            f"<b>Everything you do in {leader.account.name}'s picture - keys, clicks and the camera - also goes to "
            "the accounts you tick, at the same moment.</b><ul>"
            "<li>Each one does exactly what you do, from where it stands: put them close together, facing the same "
            "way, before you walk.</li>"
            "<li>They drift apart while walking (about 15-20 studs in a minute, measured) - stop now and then and "
            "line them up again.</li>"
            "<li>Chat, menus and shops get the same keys and clicks: typing in chat types on every account.</li>"
            "<li>Accounts running a macro or frozen can't join.</li></ul>"
            "Click <b>Stop squad</b>, close the window or click outside the picture and every account lets go of "
            "every key.")
        warn.setWordWrap(True)
        warn.setTextFormat(Qt.RichText)
        v.addWidget(warn)
        self.boxes = []
        for i in sorted(peers, key=lambda i: i.account.order):
            why = ("a macro is running" if i.macro and i.macro.running else "frozen" if i.frozen else "")
            b = QCheckBox(i.account.name + (f"  ({why})" if why else ""))
            b.setEnabled(not why)
            b.setChecked(not why)
            self.boxes.append((b, i))
            v.addWidget(b)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Start squad")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def accept(self):
        self.chosen = [i for b, i in self.boxes if b.isChecked() and b.isEnabled()]
        super().accept()


class ScreenViewer(Dialog):
    def __init__(self, parent, inst: Instance, logf: Callable[[str], None], macros_changed: Callable[[], None],
                 peers: Optional[Callable[[], List[Instance]]] = None):
        """peers: the running instances that could join a squad (None = no Squad button)."""
        super().__init__(parent)
        self.inst, self.logf, self.macros_changed, self.peers = inst, logf, macros_changed, peers
        self.setWindowTitle(f"{inst.account.name} - background screen")
        self.resize(1000, 640)
        self.vnc: Optional[background.VNC] = None       # the picture only; input goes through self.inp
        self.inp = background.Input(inst.screen)         # shared with macros + anti-AFK (background.input_of)
        self.xy = (0, 0)
        self._stop = threading.Event()
        self.recording: Optional[List[tuple]] = None
        self.buttons = 0
        self.held: set = set()                           # keys down now (to let go of them on every account)
        self.targets = [_Target(inst, self.inp)]         # [0] = this account; squad accounts after it
        self.look = self.targets[0].look                 # right-drag turns the camera

        v = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.rec = QPushButton("Record a macro")
        self.rec.setCheckable(True)
        self.rec.toggled.connect(self._toggle_record)
        macro_on = bool(inst.macro and inst.macro.running)
        self.control = QCheckBox("Control it")
        self.control.setToolTip("Off = only watch: your mouse and keys are not sent, so a running macro\n"
                                "(and its mouse position) is left alone. The picture shows the account's own cursor.")
        # Your last choice for this client sticks: untick it once (the character is where you want it) and the
        # next viewer stays watch-only, so looking in on a macro can't nudge its mouse. A running macro also
        # starts it unticked.
        self.control.setChecked(inst.viewer_control and not macro_on)
        self.control.toggled.connect(self._control_changed)
        self.control.toggled.connect(lambda on: setattr(inst, "viewer_control", on))
        self.used_input = False
        self.status = QLabel("")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # long text is cut, never widens
        bar.addWidget(self.control)
        bar.addWidget(self.rec)
        shot = QPushButton("Screenshot")
        shot.setToolTip("Saves what this screen shows now to your Pictures folder (Cellar)")
        shot.clicked.connect(self.screenshot)
        bar.addWidget(shot)
        self.squad = QPushButton("Squad...")
        self.squad.setToolTip("Squad mode: your keys, clicks and camera here also go to other background accounts,\n"
                              "all at once - e.g. to fight a boss with all of them.")
        self.squad.clicked.connect(self._squad_clicked)
        self.squad.setVisible(peers is not None)
        bar.addWidget(self.squad)
        self.sync = QPushButton("Sync cameras")
        self.sync.setToolTip("Turns every squad account to face the way this one faces, by comparing their pictures\n"
                             "with this one (works in any game with scenery). Use it whenever they drift apart.")
        self.sync.clicked.connect(self.sync_cameras)
        self.sync.setVisible(False)
        self.syncing = False
        bar.addWidget(self.sync)
        bar.addWidget(self.status, 1)
        self.pos = QLabel("mouse: -")
        self.pos.setToolTip("Where the mouse is on this account's 1280x720 screen.\n"
                            "Use the numbers in macros:  move X Y  /  click X Y  /  rclick X Y")
        self.pos.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bar.addWidget(self.pos)
        v.addLayout(bar)
        self.canvas = Canvas(self, self._input)
        self.canvas.on_pos = lambda xy: self.pos.setText(f"mouse: x {xy[0]}  y {xy[1]}")
        self.canvas.on_blur = self._blur
        # One account: right-drag goes to the game as it is (both ways, any speed), like before squad mode - the
        # user could steer much better that way (2026-12-06). MouseLook's measured pairs are only needed when
        # several accounts must turn the same way, and they turn sideways only, at ~37 degrees/s at most.
        self.canvas.mouse_look = self._squad_look
        v.addWidget(self.canvas, 1)

        self._control_changed(self.control.isChecked())
        self.sig = _Frames()
        self.sig.frame.connect(self._show)
        self.sig.failed.connect(lambda m: self.status.setText("No connection to its screen: " + m))
        threading.Thread(target=self._reader, daemon=True, name="screen viewer").start()

    # ---- frames (worker thread)
    def _reader(self):
        try:
            self.vnc = background.VNC(self.inst.screen.vnc, timeout=10)
            v = self.vnc
            v.request(False)
            last = 0.0
            while not self._stop.is_set():
                if v.read_update():
                    now = time.time()
                    if now - last > 0.03:                   # up to ~30 fps, the alts' default cap
                        last = now
                        self.sig.frame.emit(QImage(bytes(v.fb), v.width, v.height, v.width * 4,
                                                   QImage.Format_RGB32).copy())
                    v.request(True)
        except Exception as ex:
            if not self._stop.is_set():
                log.write(f"screen viewer: {ex}")
                self.sig.failed.emit(str(ex))

    def _show(self, img: QImage):
        self.canvas.img = img
        self.canvas.update()

    def screenshot(self):
        from PySide6.QtCore import QStandardPaths
        img = self.canvas.img
        if img is None:
            self.status.setText("No picture yet.")
            return
        base = Path(QStandardPaths.writableLocation(QStandardPaths.PicturesLocation) or Path.home()) / "Cellar"
        base.mkdir(parents=True, exist_ok=True)
        f = base / f"{util.file_name(self.inst.account.name)}-{time.strftime('%Y-%m-%d_%H-%M-%S')}.png"
        if img.save(str(f)):
            self.status.setText(f"Saved {f.name}")
            self.logf(f"[{self.inst.account.name}] screenshot saved: {f}")
        else:
            self.status.setText("Could not save the screenshot.")

    # ---- input
    def _control_changed(self, on: bool):
        if on:
            self.status.setText("Controlling it: your mouse and keys in the picture go to this account "
                                "(your own desktop is not touched).")
        else:
            running = self.inst.macro and self.inst.macro.running
            self.status.setText(("Watching only - the macro keeps control, the cursor you see is the account's own. "
                                 if running else "Watching only. ") + "Tick 'Control it' to take over.")
        if not on and self.rec.isChecked():
            self.rec.setChecked(False)
        if not on and getattr(self, "targets", None):   # nothing more is sent: let go of what is held, everywhere
            self._release(self.targets)

    def _squad_look(self) -> bool:
        return len(self.targets) > 1

    def _input(self, kind: str, data):
        """One event from the picture -> the viewed account and, in squad mode, every account in the squad.
        Shared state (buttons, held keys, recording) changes once; _send applies it to each account."""
        if not self.vnc or not self.control.isChecked() or self.syncing:
            return
        self.used_input = True
        t = time.time()
        look = self.look
        before = self.buttons
        if kind == "move":
            if look.active:                 # the workers own the pointer during a right-drag
                return
            self.xy = data
        elif kind in ("press", "release"):
            (x, y), b = data
            mask = {1: 1, 2: 2, 3: 4}[b]
            self.buttons = before | mask if kind == "press" else before & ~mask
            if b == 3 and kind == "press" and self._squad_look():
                self.xy = (look.home, look.cy)
            elif b == 3 and look.active:
                self.xy = (look.cx, look.cy)        # MouseLook goes back to the centre after letting go
            elif not look.active:
                self.xy = (x, y)
            if self.recording is not None and kind == "press" and b in (1, 3):
                self.recording.append((t, "click" if b == 1 else "rclick", (x, y)))
        elif kind in ("down", "up"):
            (self.held.add if kind == "down" else self.held.discard)(data)
            if self.recording is not None:
                self.recording.append((t, kind, data))
        for tg in list(self.targets):
            try:
                turned = self._send(tg, kind, data, before)
            except Exception as ex:
                if tg is self.targets[0]:
                    self.status.setText(f"Input failed: {ex}")
                else:
                    self._drop(tg, ex)
                continue
            if turned and tg is self.targets[0] and turned[0]:
                asked, done = turned
                self.status.setText(f"Camera turned {done:.0f}°" + (
                    f" of {asked:.0f}° - drag slower to turn further." if done < asked else "."))
                self.status.setToolTip("The camera can turn about 37° a second at most; a faster drag "
                                       "is cut off so it stops when your hand does.")

    def _send(self, tg: "_Target", kind: str, data, before: int) -> Optional[tuple]:
        """Applies one event to one account. Returns MouseLook.stop()'s (asked, turned) when a right-drag ends."""
        look, v = tg.look, tg.inp
        if kind == "look":
            look.move(data)
        elif kind == "move":
            v.pointer(*data)
        elif kind in ("press", "release"):
            (x, y), b = data
            if b == 3 and kind == "press" and self._squad_look():
                look.start(before, self.buttons)
            elif b == 3 and look.active:
                return look.stop(self.buttons)
            elif look.active:
                look.buttons(self.buttons)
            else:
                v.pointer(x, y, self.buttons)
        elif kind == "scroll":
            (x, y), up = data
            if look.active:                 # zoom while turning: stay on the lock point
                x, y = look.home, look.cy
            v.scroll(x, y, up)
        elif kind in ("down", "up"):
            v.key(background.keysym(data), kind == "down")
        return None

    def _release(self, targets: List["_Target"]) -> None:
        """Lets go of every held key and button on these accounts (squad stop, focus lost, Control off, close)."""
        keys = self.held | {"shift", "ctrl", "alt"}
        for tg in targets:
            try:
                if tg.look.active:
                    tg.look.stop(0)
                elif self.buttons:
                    tg.inp.pointer(*self.xy, 0)
                for k in keys:
                    tg.inp.key(background.keysym(k), False)
            except Exception:
                pass                        # its screen is gone: nothing is held there any more
        if targets is self.targets:
            self.held.clear()
            self.buttons = 0

    def _blur(self):
        if self.used_input and (self.held or self.buttons):
            self._release(self.targets)

    # ---- squad mode
    def _squad_clicked(self):
        if len(self.targets) > 1:
            self.stop_squad()
            return
        peers = [i for i in (self.peers() if self.peers else [])
                 if i.screen and i.account.id != self.inst.account.id]
        if not peers:
            self.status.setText("Squad mode needs other accounts running in the background (Edit account > "
                                "Run in the background).")
            return
        d = SquadDialog(self, self.inst, peers)
        if d.exec() and d.chosen:
            self.start_squad(d.chosen)
        self.canvas.setFocus()

    def start_squad(self, insts: List[Instance]) -> None:
        joined, failed = [], []
        for i in insts:
            try:
                background.input_of(i.screen)       # connect now, not in the middle of your first key
                self.targets.append(_Target(i, background.Input(i.screen)))
                joined.append(i.account.name)
            except Exception as ex:
                failed.append(f"{i.account.name} ({ex})")
        if not joined:
            self.status.setText("No account could join: " + ", ".join(failed))
            return
        self.control.setChecked(True)
        self.squad.setText(f"Stop squad ({len(self.targets)})")
        self.sync.setVisible(True)
        self.status.setText(f"Squad: everything you do here also goes to {', '.join(joined)}."
                            + (f" Could not join: {', '.join(failed)}." if failed else ""))
        self.logf(f"[{self.inst.account.name}] squad mode on with {', '.join(joined)}.")

    def stop_squad(self) -> None:
        followers, self.targets = self.targets[1:], self.targets[:1]
        self._release(followers)                    # nobody keeps walking or holding a button
        for tg in followers:
            tg.look.close()
        self.squad.setText("Squad...")
        self.sync.setVisible(False)
        self.status.setText("Squad mode off: your input goes to this account only.")
        self.logf(f"[{self.inst.account.name}] squad mode off.")

    def sync_cameras(self) -> None:
        """Turns every squad account onto this account's heading, judged from their pictures (camsync)."""
        img = self.canvas.img
        if self.syncing or len(self.targets) < 2:
            return
        if img is None or img.width() != background.W or img.height() != background.H:
            self.status.setText("No picture of this account yet - try again in a moment.")
            return
        if self.held or self.buttons:
            self._release(self.targets)
        lead = bytes(img.constBits())[:background.W * background.H * 4]
        self.syncing = True
        self.sync.setEnabled(False)
        self.status.setText("Syncing cameras...")
        followers = list(self.targets[1:])

        def run():
            results = [None] * len(followers)

            def one(n, tg):
                results[n] = sync_one(lead, tg)
            ts = [threading.Thread(target=one, args=(n, tg), daemon=True) for n, tg in enumerate(followers)]
            for th in ts:
                th.start()
            for th in ts:
                th.join(30)
            return [(tg.inst.account.name, r) for tg, r in zip(followers, results)]

        def done(results):
            self.syncing = False
            self.sync.setEnabled(True)
            text = "Cameras: " + "; ".join(f"{name} {r or 'no answer'}" for name, r in results)
            self.status.setText(text)
            self.status.setToolTip(text)
            self.logf(f"[{self.inst.account.name}] {text}")
            self.canvas.setFocus()

        def failed(ex):
            done([(tg.inst.account.name, f"failed ({ex})") for tg in followers])
        bg(run, done=done, err=failed)

    def _drop(self, tg: "_Target", ex: Exception) -> None:
        """A squad account's screen stopped answering: it leaves the squad, the others carry on."""
        if tg in self.targets:
            self.targets.remove(tg)
        tg.look.close()
        if len(self.targets) == 1:
            self.squad.setText("Squad...")
            self.sync.setVisible(False)
        else:
            self.squad.setText(f"Stop squad ({len(self.targets)})")
        self.status.setText(f"{tg.inst.account.name} left the squad: its screen stopped answering ({ex}).")
        log.write(f"[{tg.inst.account.name}] left the squad: {ex}")

    # ---- recording
    def _toggle_record(self, on: bool):
        if on:
            self.control.setChecked(True)          # recording means you are playing it
            self.recording = []
            self.rec.setText("Stop recording")
            self.status.setText("Recording: everything you do in the picture (keys, clicks, timing) becomes a macro.")
            self.canvas.setFocus()
            return
        events, self.recording = self.recording or [], None
        self.rec.setText("Record a macro")
        text = macros.from_recording(events)
        if not text.strip():
            self.status.setText("Nothing was recorded.")
            return
        name, ok = QInputDialog.getText(self, "Save macro", f"Recorded {len(events)} actions. Name of the macro:",
                                        text=f"Recorded {time.strftime('%H:%M')}")
        if not ok or not name.strip():
            self.status.setText("Recording thrown away.")
            return
        base = name = name.strip()
        n = 2                                   # a taken name replaced that macro without a word
        while any(m.name == name for m in store.settings.macros):
            name, n = f"{base} {n}", n + 1
        store.settings.macros.append(Macro(name=name, text=text + "wait 1000\n", loop=True))
        store.save_settings()
        self.macros_changed()
        self.status.setText(f"Saved macro '{name}' - edit or run it in the Macros tab.")
        self.logf(f"Saved macro '{name}' ({len(events)} recorded actions).")

    def done(self, r):
        self._stop.set()
        if self.used_input:                             # only clean up input you actually sent: every held key,
            self._release(self.targets)                 # modifier and button, on every squad account too
        if len(self.targets) > 1:
            self.logf(f"[{self.inst.account.name}] squad mode off (viewer closed).")
        for tg in self.targets:
            tg.look.close()                             # sends a queued let-go first, then no more pairs
        if self.vnc:
            self.vnc.close()
        super().done(r)
        self.deleteLater()          # shown, not exec()'d: free it (its last frame alone is 3.7 MB)


class _Tile(QWidget):
    """One background account on the screen wall: a small live picture, about one frame a second."""

    clicked = Signal()
    FPS = 1.0

    def __init__(self, inst: Instance):
        super().__init__()
        self.inst = inst
        self.img: Optional[QImage] = None
        self.error = ""
        self._stop = threading.Event()
        self.sig = _Frames()
        self.sig.frame.connect(self._show)
        self.sig.failed.connect(self._failed)
        self.setMinimumSize(256, 168)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click to open its screen")
        threading.Thread(target=self._reader, daemon=True, name="screen wall").start()

    def _reader(self):
        v = None
        try:
            v = background.VNC(self.inst.screen.vnc, timeout=10)
            v.request(False)
            while not self._stop.is_set():
                if v.read_update():
                    # scaled down here, on the worker thread: the UI thread only draws small pictures
                    self.sig.frame.emit(QImage(bytes(v.fb), v.width, v.height, v.width * 4, QImage.Format_RGB32)
                                        .scaled(480, 270, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    if self._stop.wait(1.0 / self.FPS):
                        break
                    v.request(True)
        except Exception as ex:
            if not self._stop.is_set():
                self.sig.failed.emit(str(ex))
        finally:
            if v:
                v.close()

    def stop(self):
        self._stop.set()

    def _show(self, img: QImage):
        self.img, self.error = img, ""
        self.update()

    def _failed(self, msg: str):
        self.error = msg
        self.update()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()

    def paintEvent(self, _):
        from .. import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        bar = 26
        r = self.rect().adjusted(0, 0, -1, -1)
        p.setPen(theme.qc("border"))
        p.setBrush(theme.qc("surface"))
        p.drawRoundedRect(r, 8, 8)
        pic = QRect(r.x() + 6, r.y() + 6, r.width() - 12, r.height() - bar - 12)
        if self.img:
            s = self.img.size().scaled(pic.size(), Qt.KeepAspectRatio)
            p.drawImage(QRect(QPoint(pic.x() + (pic.width() - s.width()) // 2,
                                     pic.y() + (pic.height() - s.height()) // 2), s), self.img)
        else:
            p.fillRect(pic, QColor(12, 12, 14))
            p.setPen(theme.qc("muted"))
            p.drawText(pic, Qt.AlignCenter | Qt.TextWordWrap,
                       "No picture: " + self.error if self.error else "Connecting...")
        p.setPen(theme.qc("text"))
        f = p.font()
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRect(r.x() + 10, r.bottom() - bar, r.width() - 20, bar - 4), Qt.AlignVCenter | Qt.AlignLeft,
                   self.inst.account.name)
        badge = "❄ frozen" if self.inst.frozen else ("● macro" if self.inst.macro and self.inst.macro.running else "")
        if badge:
            f.setBold(False)
            p.setFont(f)
            p.setPen(theme.qc("warn" if self.inst.frozen else "accent"))
            p.drawText(QRect(r.x() + 10, r.bottom() - bar, r.width() - 20, bar - 4),
                       Qt.AlignVCenter | Qt.AlignRight, badge)


class ScreenWall(Dialog):
    """Every background account's screen in one window. Click one to open it (watch, control, record)."""

    def __init__(self, mw):
        super().__init__(mw)
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QGridLayout, QScrollArea
        self.mw = mw
        self.setWindowTitle("Screen wall - background accounts")
        self.resize(1180, 760)
        v = QVBoxLayout(self)
        self.info = QLabel()
        shots = QPushButton("Screenshot all")
        shots.setToolTip("Saves a picture of every background screen in one new folder (Pictures/Cellar)")
        shots.clicked.connect(mw.screenshot_all)
        top = QHBoxLayout()
        top.addWidget(self.info, 1)
        top.addWidget(shots)
        v.addLayout(top)
        area = QScrollArea()
        area.setWidgetResizable(True)
        inner = QWidget()
        self.grid = QGridLayout(inner)
        self.grid.setSpacing(10)
        area.setWidget(inner)
        v.addWidget(area, 1)
        self.tiles: dict = {}
        self.cols = 0
        self.timer = QTimer(self, interval=2000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self):
        insts = [i for i in self.mw.launcher.alive_instances() if i.screen]
        live = {id(i) for i in insts}
        for key in [k for k in self.tiles if k not in live]:
            t = self.tiles.pop(key)
            t.stop()
            t.deleteLater()
        for i in insts:
            if id(i) not in self.tiles:
                t = _Tile(i)
                t.clicked.connect(lambda inst=i: self.mw.view_screen(inst))
                self.tiles[id(i)] = t
        order = sorted(insts, key=lambda i: i.account.order)
        cols = max(1, min(4, (self.width() - 40) // 280))
        for t in self.tiles.values():
            self.grid.removeWidget(t)
        tile_w = (self.width() - 60 - 10 * (cols - 1)) // cols
        for n, i in enumerate(order):
            t = self.tiles[id(i)]
            t.setFixedHeight(max(168, tile_w * 9 // 16 + 38))      # 16:9 picture + name bar
            self.grid.addWidget(t, n // cols, n % cols)
        self.grid.setRowStretch(self.grid.rowCount(), 1)
        for t in self.tiles.values():
            t.update()                      # badges (macro / frozen)
        self.info.setText(f"{len(insts)} background account(s) - about one picture a second each. Click one to open "
                          "its screen." if insts else
                          "No account runs in the background. Edit an account > Run in the background, then launch it.")

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.refresh()

    def done(self, r):
        self.timer.stop()
        for t in self.tiles.values():
            t.stop()
        super().done(r)
        self.deleteLater()
