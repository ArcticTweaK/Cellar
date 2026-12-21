"""Window control on X11 desktops (XFCE, Cinnamon, MATE, GNOME on Xorg, ...) - the interface of kwin.KWin, through
the window manager's standard EWMH messages, so the Windows page, presets and anti-AFK work there too.

Unlike Wayland, X11 lets any program ask the window manager to move, raise or minimize another program's window.
Measured with Sober 1.8.0 under XFCE's xfwm4 4.20 (2026-12-21):
- Sober's game window has WM_CLASS ("sober", "org.vinegarhq.Sober") and draws no frame of its own; xfwm4 adds a 24 px
  title bar (_NET_FRAME_EXTENTS 0, 0, 24, 0).
- Its _NET_WM_PID is Sober's pid inside the Flatpak sandbox (3), useless outside it. The X server knows the real pid of
  every connection (X-Resource extension): that is Sober's "Main" process, the one the account lookup
  (sober.tracker_of_pid) reads - the same pid KWin reports on Wayland.
- Sober only uses X11 when SDL_VIDEODRIVER is not forced to wayland (some distros set that for the whole session).

Window ids are the X window ids as decimal strings. python-xlib is imported here only, so Wayland desktops never load it.
"""

import os
import threading
import time
from typing import Dict, List, Optional, Tuple

from . import log
from .kwin import SOBER_CLASS, Screen, Win

_REMOVE, _ADD = 0, 1
_PAGER = 2                  # EWMH source indication: a pager / taskbar acting for the user (xfwm4 obeys it at once)


def detected() -> bool:
    """An X11 session (Wayland sessions also set DISPLAY for Xwayland, but Sober runs on Wayland there)."""
    if not os.environ.get("DISPLAY"):
        return False
    kind = os.environ.get("XDG_SESSION_TYPE", "")
    return kind == "x11" or (not kind and not os.environ.get("WAYLAND_DISPLAY"))


class X11:
    name = "X11"

    @staticmethod
    def detected() -> bool:
        return detected()

    def __init__(self, display_name: Optional[str] = None):
        self.display_name = display_name
        self.d = None
        self.lock = threading.RLock()       # one X connection; the Windows page and timers may call from different threads
        self._atoms: Dict[str, int] = {}
        self.wm = ""

    # ------------------------------------------------------------ plumbing
    def _conn(self):
        if self.d is None:
            from Xlib import display
            self.d = display.Display(self.display_name)
            # Errors from requests without a reply (a window that closed meanwhile) arrive later: ignore them, the
            # next windows() simply won't list that window
            self.d.set_error_handler(lambda *a: None)
            self._atoms.clear()
        return self.d

    def _drop(self) -> None:
        try:
            if self.d is not None:
                self.d.close()
        except Exception:
            pass
        self.d = None

    def _a(self, name: str) -> int:
        if name not in self._atoms:
            self._atoms[name] = self._conn().intern_atom(name)
        return self._atoms[name]

    def _root(self):
        return self._conn().screen().root

    def _win(self, wid):
        return self._conn().create_resource_object("window", int(wid))

    def _prop(self, w, name: str) -> list:
        from Xlib import X
        try:
            p = w.get_full_property(self._a(name), X.AnyPropertyType)
        except Exception:
            return []
        return list(p.value) if p is not None and p.value is not None else []

    def _msg(self, wid, atom: str, data: List[int]) -> None:
        from Xlib import X
        from Xlib.protocol import event
        ev = event.ClientMessage(window=self._win(wid), client_type=self._a(atom),
                                 data=(32, (list(data) + [0] * 5)[:5]))
        self._root().send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)

    def _state(self, wid, action: int, *names: str) -> None:
        atoms = [self._a(n) for n in names][:2]
        self._msg(wid, "_NET_WM_STATE", [action] + atoms + [0] * (2 - len(atoms)) + [_PAGER])

    def available(self) -> bool:
        with self.lock:
            try:
                check = self._prop(self._root(), "_NET_SUPPORTING_WM_CHECK")
                if not check:
                    return False            # no EWMH window manager (or a bare X server)
                name = self._prop(self._win(check[0]), "_NET_WM_NAME")
                self.wm = bytes(name).decode(errors="replace") if name else ""
                return True
            except Exception as ex:
                log.write(f"X11 window control is not available: {ex}")
                self._drop()
                return False

    def _guard(self, fn, default):
        """Runs fn under the lock; a lost connection is reopened on the next call."""
        with self.lock:
            try:
                return fn()
            except Exception as ex:
                from Xlib import error
                if isinstance(ex, (error.ConnectionClosedError, OSError)):
                    self._drop()
                else:
                    log.error("X11 window control", ex)
                return default

    # ------------------------------------------------------------ queries
    def _pid(self, wid: int) -> int:
        """The real pid behind a window. _NET_WM_PID is only the fallback: under Flatpak it is the sandbox's own pid."""
        d = self._conn()
        if d.has_extension("X-Resource"):
            from Xlib.ext import res
            try:
                r = d.res_query_client_ids([{"client": wid, "mask": res.LocalClientPIDMask}])
                for i in r.ids:
                    if i.spec.mask & res.LocalClientPIDMask and i.value:
                        return int(i.value[0])
            except Exception:
                pass
        p = self._prop(self._win(wid), "_NET_WM_PID")
        return int(p[0]) if p else 0

    def _sober_ids(self) -> List[int]:
        out = []
        for wid in self._prop(self._root(), "_NET_CLIENT_LIST"):
            try:
                cls = self._win(wid).get_wm_class() or ()
            except Exception:
                continue
            if any(c.lower() == SOBER_CLASS.lower() for c in cls):
                out.append(int(wid))
        return out

    def _frame(self, wid: int) -> Tuple[int, int, int, int]:
        """(x, y, w, h) of the whole window with the window manager's frame, like KWin's frameGeometry."""
        w = self._win(wid)
        g = w.get_geometry()
        pos = self._root().translate_coords(w, 0, 0)       # python-xlib: dst.translate_coords(src, x, y)
        left, right, top, bottom = (self._prop(w, "_NET_FRAME_EXTENTS") + [0, 0, 0, 0])[:4]
        return pos.x - left, pos.y - top, g.width + left + right, g.height + top + bottom

    def _no_border(self, w) -> bool:
        hints = self._prop(w, "_MOTIF_WM_HINTS")
        return len(hints) >= 3 and bool(hints[0] & 2) and hints[2] == 0

    def windows(self) -> List[Win]:
        def go():
            act = (self._prop(self._root(), "_NET_ACTIVE_WINDOW") or [0])[0]
            screens = self._screens()
            out = []
            for wid in self._sober_ids():
                w = self._win(wid)
                try:
                    x, y, ww, hh = self._frame(wid)
                    caption = self._prop(w, "_NET_WM_NAME")
                    caption = bytes(caption).decode(errors="replace") if caption else (w.get_wm_name() or "")
                except Exception:
                    continue                    # closed while we looked
                state = set(self._prop(w, "_NET_WM_STATE"))
                cx, cy = x + ww // 2, y + hh // 2
                out_name = next((s.name for s in screens if s.x <= cx < s.x + s.w and s.y <= cy < s.y + s.h), "")
                out.append(Win(str(wid), self._pid(wid), caption, x, y, ww, hh,
                               self._a("_NET_WM_STATE_HIDDEN") in state, wid == act, out_name, self._no_border(w),
                               self._a("_NET_WM_STATE_ABOVE") in state))
            return out
        return self._guard(go, [])

    def _monitors(self) -> List[Tuple[str, int, int, int, int]]:
        d = self._conn()
        root = self._root()
        mons: List[Tuple[str, int, int, int, int]] = []
        if d.has_extension("RANDR"):
            try:
                for m in root.xrandr_get_monitors(True).monitors:
                    mons.append((d.get_atom_name(m.name), m.x, m.y, m.width_in_pixels, m.height_in_pixels))
            except Exception:
                mons = []
        # Xinerama (multi-screen setups without RandR monitors) when it knows more screens than RandR does; on
        # RandR desktops it lists the same monitors without names
        if d.has_extension("XINERAMA"):
            try:
                if d.xinerama_is_active():
                    heads = d.xinerama_query_screens().screens
                    if len(heads) > len(mons):
                        mons = [(f"Screen {i + 1}", h.x, h.y, h.width, h.height) for i, h in enumerate(heads)]
            except Exception:
                pass
        if not mons:
            g = root.get_geometry()
            mons = [("Screen 1", 0, 0, g.width, g.height)]
        return mons

    def _struts(self) -> List[List[int]]:
        """Space panels keep for themselves, as _NET_WM_STRUT_PARTIAL (12 numbers)."""
        root = self._root()
        ids = set(self._prop(root, "_NET_CLIENT_LIST"))
        try:
            ids.update(c.id for c in root.query_tree().children)    # docks the window manager doesn't list
        except Exception:
            pass
        out = []
        for wid in ids:
            w = self._win(wid)
            p = self._prop(w, "_NET_WM_STRUT_PARTIAL")
            if len(p) < 12:
                old = self._prop(w, "_NET_WM_STRUT")
                if len(old) < 4:
                    continue
                g = root.get_geometry()
                p = list(old[:4]) + [0, g.height, 0, g.height, 0, g.width, 0, g.width]
            if any(p[:4]):
                out.append([int(v) for v in p[:12]])
        return out

    def _screens(self) -> List[Screen]:
        root = self._root()
        g = root.get_geometry()
        desk = (self._prop(root, "_NET_CURRENT_DESKTOP") or [0])[0]
        wa = self._prop(root, "_NET_WORKAREA")
        wa = wa[desk * 4:desk * 4 + 4] if len(wa) >= desk * 4 + 4 else [0, 0, g.width, g.height]
        return work_areas(self._monitors(), self._struts(), g.width, g.height, wa)

    def screens(self) -> List[Screen]:
        def go():
            out = self._screens()
            act = (self._prop(self._root(), "_NET_ACTIVE_WINDOW") or [0])[0]
            try:
                x, y, w, h = self._frame(act) if act else (0, 0, 0, 0)
                px, py = (x + w // 2, y + h // 2) if act else (None, None)
            except Exception:
                px = py = None
            if px is None:
                p = self._root().query_pointer()
                px, py = p.root_x, p.root_y
            for s in out:
                s.active = s.x <= px < s.x + s.w and s.y <= py < s.y + s.h
            return out
        return self._guard(go, [])

    def active_id(self) -> Optional[str]:
        def go():
            a = (self._prop(self._root(), "_NET_ACTIVE_WINDOW") or [0])[0]
            return str(a) if a else None
        return self._guard(go, None)

    # ------------------------------------------------------------ actions
    def _extents_settled(self, ids: List[int], want_zero: Dict[int, bool], timeout: float = 0.3) -> None:
        """Waits until the window manager has redrawn the frames we changed (it answers asynchronously), so the
        size we ask for next counts the new title bar - or none."""
        end = time.monotonic() + timeout
        while ids and time.monotonic() < end:
            self.d.sync()
            pending = [i for i in ids if (not any(self._prop(self._win(i), "_NET_FRAME_EXTENTS"))) != want_zero[i]]
            if not pending:
                return
            ids = pending
            time.sleep(0.01)

    def place(self, items: List[dict]) -> None:
        """items: {id, x, y, w, h, noBorder, keepAbove, skipTaskbar, raise} - geometry keys optional; x/y/w/h are
        the whole window with its frame (as windows() reports)."""
        def go():
            hidden = self._a("_NET_WM_STATE_HIDDEN")
            changed_border: Dict[int, bool] = {}
            for it in items:
                wid = int(it["id"])
                w = self._win(wid)
                state = set(self._prop(w, "_NET_WM_STATE"))
                if hidden in state:
                    w.map()                                 # ICCCM: mapping an iconic window restores it
                if "x" in it:
                    self._state(wid, _REMOVE, "_NET_WM_STATE_FULLSCREEN")
                    self._state(wid, _REMOVE, "_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ")
                if "noBorder" in it and it["noBorder"] != self._no_border(w):
                    # Motif hints: flags=decorations, decorations=0 (none) or 1 (all). Sober sets 2, 0, 1 itself.
                    w.change_property(self._a("_MOTIF_WM_HINTS"), self._a("_MOTIF_WM_HINTS"), 32,
                                      [2, 0, 0 if it["noBorder"] else 1, 0, 0])
                    changed_border[wid] = bool(it["noBorder"])
                if "keepAbove" in it:
                    self._state(wid, _ADD if it["keepAbove"] else _REMOVE, "_NET_WM_STATE_ABOVE")
                if "skipTaskbar" in it:
                    self._state(wid, _ADD if it["skipTaskbar"] else _REMOVE,
                                "_NET_WM_STATE_SKIP_TASKBAR", "_NET_WM_STATE_SKIP_PAGER")
            self._extents_settled(list(changed_border), changed_border)
            for it in items:
                wid = int(it["id"])
                if "x" in it:
                    left, right, top, bottom = (self._prop(self._win(wid), "_NET_FRAME_EXTENTS") + [0, 0, 0, 0])[:4]
                    # gravity NorthWest: x / y place the frame's corner; width / height are the window inside it
                    flags = 1 | (0xF << 8) | (_PAGER << 12)
                    self._msg(wid, "_NET_MOVERESIZE_WINDOW",
                              [flags, it["x"], it["y"], max(1, it["w"] - left - right), max(1, it["h"] - top - bottom)])
                if it.get("raise"):
                    # a plain restack request: xfwm4 4.20 ignored EWMH's _NET_RESTACK_WINDOW (measured); it also
                    # focuses the window it raises
                    from Xlib import X
                    self._win(wid).configure(stack_mode=X.Above)
            self.d.flush()
        self._guard(go, None)

    def set_flags(self, ids: List[str], **flags) -> None:
        self.place([dict(id=i, **flags) for i in ids])

    def activate(self, wid: str) -> None:
        def go():
            self._msg(wid, "_NET_ACTIVE_WINDOW", [_PAGER, 0, 0])            # also restores a minimized window
            self.d.flush()
        self._guard(go, None)

    def minimize(self, ids: List[str]) -> None:
        def go():
            for i in ids:
                self._msg(i, "WM_CHANGE_STATE", [3])                         # ICCCM IconicState
            self.d.flush()
        self._guard(go, None)

    def close(self, ids: List[str]) -> None:
        def go():
            for i in ids:
                self._msg(i, "_NET_CLOSE_WINDOW", [0, _PAGER])
            self.d.flush()
        self._guard(go, None)


def work_areas(monitors: List[Tuple[str, int, int, int, int]], struts: List[List[int]], root_w: int, root_h: int,
               workarea: List[int]) -> List[Screen]:
    """Each monitor minus the panels on it. _NET_WORKAREA alone is one box over all monitors (EWMH has no
    per-monitor work area), so the panels' struts are applied to each monitor they touch."""
    out = []
    for name, x, y, w, h in monitors:
        left, top, right, bottom = x, y, x + w, y + h
        if len(workarea) == 4 and len(monitors) == 1:       # one box over all monitors: only exact for a single one
            left, top = max(left, workarea[0]), max(top, workarea[1])
            right, bottom = min(right, workarea[0] + workarea[2]), min(bottom, workarea[1] + workarea[3])
        for s in struts:
            sl, sr, st, sb, ly1, ly2, ry1, ry2, tx1, tx2, bx1, bx2 = s
            if st and tx1 < x + w and tx2 >= x and y < st < y + h:
                top = max(top, st)
            if sb and bx1 < x + w and bx2 >= x and y < root_h - sb < y + h:
                bottom = min(bottom, root_h - sb)
            if sl and ly1 < y + h and ly2 >= y and x < sl < x + w:
                left = max(left, sl)
            if sr and ry1 < y + h and ry2 >= y and x < root_w - sr < x + w:
                right = min(right, root_w - sr)
        if right <= left or bottom <= top:
            left, top, right, bottom = x, y, x + w, y + h
        out.append(Screen(name, x, y, w, h, left, top, right - left, bottom - top))
    out.sort(key=lambda s: (s.x, s.y))
    return out
