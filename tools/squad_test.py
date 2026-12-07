"""Squad-mode test: can one person's input drive several background alts at once?

Answers three questions before any squad feature goes into the app:
  1. keys    - does a key held on every screen at the same moment move every alt?
  2. camera  - does a right-drag sent over VNC turn the Roblox camera, and in which form?
               wayvnc only sends absolute pointer positions; sway turns them into relative motion. If Sober locks
               the pointer during a right-drag, a normal drag path does nothing useful and a "jitter" path
               (+N px, back, +N px, back ...) is what turns the camera - so both are tried.
  3. drift   - two alts stacked on one spot get the same walking pattern for 60 s: how far apart do their
               views get? (Cellar cannot read positions - that would mean reading game memory - so the
               measure is how different the two screens look, plus side-by-side pictures to check by eye.)

Numbers are mean absolute pixel differences (0-255) over every 8th pixel; "idle" = the same screen 1 s apart with
no input (animations, other players), the noise floor every other number is compared to.

    nix develop -c python tools/squad_test.py list [--out DIR]
        running background screens + one picture each (picture only: sends no input)
    nix develop -c python tools/squad_test.py run ID1 ID2 [--out DIR] [--phases keys,camera,drift] [--wait 15]
        IDs = the start of the screen names `list` prints (cellar-xxxx). Only the screens you name get input.
        --wait = seconds to stack the alts before the drift phase. Pictures go to ~/.cache/cellar/squad-test.
        More phases (not in the default run): click (left-click the centre 3x; --equip 1 presses hotbar key 1
        first), aim (mouse-look retest: wait for the pointer lock, then turn right and left) and look (calibration
        for the viewer's mouse look: turn per pair for several step sizes / gaps, then a full 360 on the first alt).

Before `run`: both alts in the same game, standing still, nothing open (chat, menus). For drift: stand them on the
same spot facing the same way, in an open area (no collisions), with room to walk ~3 s in every direction.
Note: this test is its own VNC connection = its own virtual keyboard, so each alt gets one keymap change
(the 2026-11-24 chat bug: walking keeps working, typing in chat may stop until that alt is relaunched).
"""

import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cellar import background, paths  # noqa: E402
from cellar.background import VNC, W, H, keysym  # noqa: E402

STEP = 8                    # sample every 8th pixel in x and y: 160x90 points, ~5 ms per compare
RIGHT = 4                   # VNC button mask of the right mouse button


# ------------------------------------------------------------------ screens
def screens() -> Dict[str, Path]:
    """name (cellar-xxxx) -> vnc socket, for every background screen that still accepts connections."""
    out = {}
    for d in sorted(paths.runtime_dir().glob("cellar-*")):
        sock = d / "screen" / "vnc.sock"
        if background._is_socket(sock) and any(p.name.startswith("wayland-") for p in (d / "screen").iterdir()):
            out[d.name] = sock
    return out


def place_of(name: str) -> str:
    try:
        import json
        return str(json.loads((paths.runtime_dir() / name / "launch.json").read_text())["spec"].get("place_id", ""))
    except Exception:
        return "?"


class Alt:
    def __init__(self, name: str, sock: Path, inputs: bool):
        self.name = name
        self.pic = VNC(sock, frames=True)
        self.inp: Optional[VNC] = None
        if inputs:
            self.inp = VNC(sock, frames=False)
            threading.Thread(target=self.inp.drain, daemon=True).start()
        self.sent_at = 0.0
        self.keys = True            # False: only the mouse is used, so closing sends no key-ups either

    def snap(self, timeout: float = 5.0) -> bytes:
        self.pic.request(False)
        end = time.time() + timeout
        while time.time() < end:
            if self.pic.read_update():
                return bytes(self.pic.fb)
        raise TimeoutError(f"{self.name}: no picture in {timeout:.0f} s")

    def release_all(self) -> None:
        if not self.inp:
            return
        for k in ("w", "a", "s", "d", "space", "shift") if self.keys else ():   # no key = no keymap change
            try:
                self.inp.key(keysym(k), False)
            except OSError:
                pass
        try:
            self.inp.pointer(W // 2, H // 2, 0)
        except OSError:
            pass

    def close(self) -> None:
        self.release_all()
        self.pic.close()
        if self.inp:
            self.inp.close()


# ------------------------------------------------------------------ measuring
def diff(a: bytes, b: bytes) -> float:
    """Mean absolute difference (0-255) over every STEP-th pixel, B G R channels."""
    stride, total, n = W * 4, 0, 0
    for y in range(0, H, STEP):
        o = y * stride
        ra, rb = a[o:o + stride], b[o:o + stride]
        for c in range(3):
            xa, xb = ra[c::4 * STEP], rb[c::4 * STEP]
            total += sum(abs(p - q) for p, q in zip(xa, xb))
            n += len(xa)
    return total / n


def save(path: Path, *frames: bytes) -> None:
    """One PNG; several frames go side by side."""
    if len(frames) == 1:
        path.write_bytes(background.encode_png(frames[0], W, H))
        return
    stride, rows = W * 4, bytearray()
    for y in range(H):
        for f in frames:
            rows += f[y * stride:(y + 1) * stride]
    path.write_bytes(background.encode_png(bytes(rows), W * len(frames), H))


def together(alts: List[Alt], act: Callable[[Alt], None]) -> float:
    """Runs act on every alt at the same moment (one thread each). Returns the spread of start times in ms."""
    gate = threading.Barrier(len(alts))
    errors: List[BaseException] = []

    def one(a: Alt) -> None:
        try:
            gate.wait()
            a.sent_at = time.perf_counter()
            act(a)
        except BaseException as ex:
            errors.append(ex)
    ts = [threading.Thread(target=one, args=(a,)) for a in alts]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    if errors:
        raise errors[0]
    starts = [a.sent_at for a in alts]
    return (max(starts) - min(starts)) * 1000


def hold(key: str, secs: float) -> Callable[[Alt], None]:
    def act(a: Alt) -> None:
        a.inp.key(keysym(key), True)
        time.sleep(secs)
        a.inp.key(keysym(key), False)
    return act


def idle(alts: List[Alt]) -> Dict[str, float]:
    first = {a.name: a.snap() for a in alts}
    time.sleep(1.0)
    return {a.name: diff(first[a.name], a.snap()) for a in alts}


def show(label: str, values: Dict[str, float], floor: Dict[str, float]) -> None:
    parts = [f"{n}: {v:5.1f} (idle {floor[n]:4.1f}, x{v / max(floor[n], 0.1):.1f})" for n, v in values.items()]
    print(f"  {label:<30}" + "   ".join(parts))


# ------------------------------------------------------------------ phases
def phase_keys(alts: List[Alt], out: Path, floor: Dict[str, float]) -> None:
    print("\n[keys] hold W 1 s on every alt at once, then S 1 s to walk back")
    before = {a.name: a.snap() for a in alts}
    spread = together(alts, hold("w", 1.0))
    time.sleep(0.3)
    after = {a.name: a.snap() for a in alts}
    together(alts, hold("s", 1.0))
    show("W moved the view", {n: diff(before[n], after[n]) for n in before}, floor)
    print(f"  start-time spread between alts: {spread:.1f} ms")
    for a in alts:
        save(out / f"keys-{a.name}.png", before[a.name], after[a.name])


def drag(path: List[int], gap: float = 0.016) -> Callable[[Alt], None]:
    """Right button down at the centre, pointer through x offsets, button up where the path ends, then back to the
    centre with no button (the first version went back with the button still down = turned the camera back)."""
    def act(a: Alt) -> None:
        cx, cy = W // 2, H // 2
        a.inp.pointer(cx, cy, 0)
        time.sleep(0.05)
        a.inp.pointer(cx, cy, RIGHT)
        time.sleep(0.05)
        for dx in path:
            a.inp.pointer(cx + dx, cy, RIGHT)
            time.sleep(gap)
        time.sleep(0.05)
        a.inp.pointer(cx + path[-1], cy, 0)
        time.sleep(0.05)
        a.inp.pointer(cx, cy, 0)
    return act


def phase_camera(alts: List[Alt], out: Path, floor: Dict[str, float]) -> None:
    print("\n[camera] four ways to turn the camera right (waits for the characters to stand still first)")
    methods = [
        ("smooth", "right-drag 400 px, 25 steps", drag([16 * i for i in range(1, 26)])),
        ("slow", "right-drag 300 px, 60 steps", drag([5 * i for i in range(1, 61)])),      # like a real hand, 1 s
        ("jitter", "right-drag +16/back x25", drag([16 if i % 2 == 0 else 0 for i in range(50)])),  # pointer locked
        ("arrows", "hold the Right arrow 0.5 s", hold("right", 0.5)),                     # Roblox: arrows turn
    ]
    for key, label, act in methods:
        time.sleep(1.5)                                     # walking / the last turn has stopped
        before = {a.name: a.snap() for a in alts}
        together(alts, act)
        time.sleep(0.5)
        after = {a.name: a.snap() for a in alts}
        show(label, {n: diff(before[n], after[n]) for n in before}, floor)
        for a in alts:
            save(out / f"camera-{key}-{a.name}.png", before[a.name], after[a.name])
    print("  (the numbers can't tell a turned camera from a moving character - the camera-*.png pairs decide:\n"
          "   left = before, right = after; the buildings move sideways if the camera turned)")


def phase_drift(alts: List[Alt], out: Path, wait: int) -> None:
    print(f"\n[drift] stack the alts on one spot, same facing. Starting in {wait} s ...")
    for s in range(wait, 0, -1):
        print(f"  {s} ", end="\r", flush=True)
        time.sleep(1)
    a0, a1 = alts[0], alts[1]
    pattern = [("w", 3.0), ("d", 1.5), ("s", 3.0), ("a", 1.5)]   # a box: in theory ends where it started
    start = {a.name: a.snap() for a in alts}
    base = diff(start[a0.name], start[a1.name])
    print(f"  t=  0 s  alt-vs-alt view difference {base:5.1f}  (the reference: same spot, same facing)")
    save(out / "drift-00s.png", start[a0.name], start[a1.name])
    t0 = time.time()
    for rnd in range(1, 7):                                     # 6 boxes x 9 s = 54 s, checked after each
        for key, secs in pattern:
            together(alts, hold(key, secs))
        time.sleep(0.4)                                         # let them stop sliding
        now = {a.name: a.snap() for a in alts}
        t = int(time.time() - t0)
        d = diff(now[a0.name], now[a1.name])
        home = "   ".join(f"{a.name} vs its start {diff(start[a.name], now[a.name]):5.1f}" for a in alts)
        print(f"  t={t:3d} s  alt-vs-alt {d:5.1f}  (x{d / max(base, 0.1):.1f})   {home}")
        save(out / f"drift-{t:02d}s.png", now[a0.name], now[a1.name])
    print("  (drift-*.png: the two alts side by side after each box)")


def phase_click(alts: List[Alt], out: Path, floor: Dict[str, float], equip: str) -> None:
    """Left-click the centre on every alt at once (the weapon swing / shot should show right after)."""
    print("\n[click] left-click the screen centre on every alt at once, 3 times"
          + (f" (equip: key {equip} first)" if equip else ""))
    if equip:
        together(alts, lambda a: a.inp.tap(keysym(equip), 0.08))
        time.sleep(1.0)                                     # the equip animation
    for n in range(1, 4):
        time.sleep(1.5)                                     # the last swing has finished
        before = {a.name: a.snap() for a in alts}
        spread = together(alts, lambda a: a.inp.click(W // 2, H // 2))
        time.sleep(0.12)
        soon = {a.name: a.snap() for a in alts}
        time.sleep(0.35)
        later = {a.name: a.snap() for a in alts}
        show(f"click {n} (+0.1 s)", {k: diff(before[k], soon[k]) for k in before}, floor)
        show(f"click {n} (+0.5 s)", {k: diff(before[k], later[k]) for k in before}, floor)
        print(f"  start-time spread between alts: {spread:.1f} ms")
        for a in alts:
            save(out / f"click{n}-{a.name}.png", before[a.name], soon[a.name], later[a.name])
    print("  (click*.png: before / +0.1 s / +0.5 s - look for the swing, the shot or damage numbers)")


def phase_aim(alts: List[Alt], out: Path, floor: Dict[str, float]) -> None:
    """The camera test found that only +16/back moves turn it (Sober locks the pointer on right-click) and that it
    turned the wrong way - most likely the lock starts late, after the first move. So: press, wait, then move.
    Right should turn right and left should turn left; if so, mouse-look = (lock point + dx) then back."""
    print("\n[aim] right-click, wait 150 ms for the pointer lock, then +-16 px / back x25")
    for key, step in (("right", 16), ("left", -16)):
        time.sleep(1.5)
        before = {a.name: a.snap() for a in alts}

        def act(a: Alt, s: int = step) -> None:
            cx, cy = W // 2, H // 2
            a.inp.pointer(cx, cy, 0)
            time.sleep(0.05)
            a.inp.pointer(cx, cy, RIGHT)
            time.sleep(0.15)
            for _ in range(25):
                a.inp.pointer(cx + s, cy, RIGHT)
                time.sleep(0.016)
                a.inp.pointer(cx, cy, RIGHT)
                time.sleep(0.016)
            time.sleep(0.05)
            a.inp.pointer(cx, cy, 0)
        together(alts, act)
        time.sleep(0.5)
        after = {a.name: a.snap() for a in alts}
        show(f"turn {key}", {n: diff(before[n], after[n]) for n in before}, floor)
        for a in alts:
            save(out / f"aim-{key}-{a.name}.png", before[a.name], after[a.name])
    print("  (aim-*.png: before / after - which way did the buildings move?)")


def shift(a: bytes, b: bytes, most: int = 480) -> int:
    """How far the scene moved sideways from a to b, in px (+ = moved right = the camera turned left).
    Green channel of the upper-middle band (sky / buildings, no HUD), the centre third left out (the character
    stays put while the camera turns); the shift with the smallest mean difference wins. ~1-3 s in pure Python."""
    stride, rows = W * 4, range(170, 320, 10)
    xs = [x for x in range(0, W, 2) if not W // 3 <= x < 2 * W // 3]
    best, best_s = None, 0
    for s in range(-most, most + 1, 2):
        total = n = 0
        for y in rows:
            o = y * stride + 1
            for x in xs:
                if 0 <= x + s < W:
                    total += abs(a[o + x * 4] - b[o + (x + s) * 4])
                    n += 1
        if n > len(xs) * len(rows) // 3:            # enough overlap to mean something
            m = total / n
            if best is None or m < best:
                best, best_s = m, s
    return best_s


def look_pairs(a: Alt, n: int, dx: int, gap: float) -> None:
    """The measured mouse-look form with the right button already down: (centre + dx, centre) n times."""
    cx, cy = W // 2, H // 2
    for _ in range(n):
        a.inp.pointer(cx + dx, cy, RIGHT)
        time.sleep(gap)
        a.inp.pointer(cx, cy, RIGHT)
        time.sleep(gap)


def right_down(a: Alt) -> None:
    a.inp.pointer(W // 2, H // 2, 0)
    time.sleep(0.05)
    a.inp.pointer(W // 2, H // 2, RIGHT)
    time.sleep(0.05)


def right_up(a: Alt) -> None:
    time.sleep(0.05)
    a.inp.pointer(W // 2, H // 2, 0)


def phase_look(alts: List[Alt], out: Path) -> None:
    """Calibration for the screen viewer's mouse look (screen_viewer.MouseLook): how much one pair turns, whether
    a bigger step turns more, whether a shorter gap still works (= how fast the camera can turn), and a full 360
    for an exact degrees-per-pair number. Turns right with -dx (the measured inversion), then back."""
    print("\n[look] mouse-look calibration (scene shift: + = the scene moved right)")
    configs = [(16, 0.016), (16, 0.008), (16, 0.004), (16, 0.0), (8, 0.016), (32, 0.016), (64, 0.016)]
    n = 25
    for step, gap in configs:
        time.sleep(1.0)
        before = {a.name: a.snap() for a in alts}
        t0 = time.perf_counter()
        together(alts, lambda a, s=step, g=gap: (right_down(a), look_pairs(a, n, -s, g), right_up(a)))
        took = time.perf_counter() - t0 - 0.15
        time.sleep(0.4)
        after = {a.name: a.snap() for a in alts}
        together(alts, lambda a, s=step, g=gap: (right_down(a), look_pairs(a, n, s, g), right_up(a)))   # back
        res = {nm: shift(before[nm], after[nm]) for nm in before}
        print(f"  step {step:2d} gap {gap * 1000:4.1f} ms: {n} pairs in {took:.2f} s ({n / took:5.1f} pairs/s)   "
              + "   ".join(f"{nm}: {s:+4d} px ({s / n:+.1f}/pair)" for nm, s in res.items()))
        for a in alts:
            save(out / f"look-s{step}-g{int(gap * 1000)}-{a.name}.png", before[a.name], after[a.name])

    print("  full turn: step 16, gap 16 ms, a picture every 10 pairs until the view comes back")
    a = alts[0]
    time.sleep(1.0)
    start = a.snap()
    right_down(a)
    seen = []
    try:
        for k in range(1, 81):                           # up to 800 pairs (~26 s)
            look_pairs(a, 10, -16, 0.016)
            seen.append((k * 10, diff(start, a.snap())))
    finally:
        right_up(a)
    half = 5                                             # skip the first 50 pairs: still close to the start
    k, d = min(seen[half:], key=lambda p: p[1])
    print(f"  {a.name}: closest to the start after {k} pairs (difference {d:.1f}; first 10 pairs: {seen[0][1]:.1f})"
          f" -> about {360 / k:.2f} degrees per pair, if that was one full turn")
    print("  (" + " ".join(f"{p}:{v:.0f}" for p, v in seen) + ")")
    save(out / f"look-360-{a.name}.png", start, a.snap())
    print("  (look-*.png: before / after; look-360: the start and the end of the full turn)")


# ------------------------------------------------------------------ main
def main(argv: List[str]) -> int:
    if not argv or argv[0] not in ("list", "run"):
        print(__doc__)
        return 2
    ids: List[str] = []
    opts: Dict[str, str] = {}
    rest = argv[1:]
    while rest:
        x = rest.pop(0)
        if x.startswith("--"):
            opts[x] = rest.pop(0) if rest else ""
        else:
            ids.append(x)
    out = Path(opts.get("--out") or paths.CACHE_DIR / "squad-test").expanduser()
    phases = opts.get("--phases", "keys,camera,drift").split(",")
    wait = int(opts.get("--wait", "15"))
    found = screens()
    if argv[0] == "list":
        out.mkdir(parents=True, exist_ok=True)
        if not found:
            print("no running background screens")
            return 1
        for name, sock in found.items():
            try:
                a = Alt(name, sock, inputs=False)
                save(out / f"{name}.png", a.snap())
                a.close()
                ok = f"picture: {out / (name + '.png')}"
            except Exception as ex:
                ok = f"no picture ({ex})"
            print(f"{name}   place {place_of(name):<12} {ok}")
        return 0

    if len(ids) < 2:
        print("name at least two screens (see: list)")
        return 2
    chosen = {}
    for i in ids:
        hits = [n for n in found if n.startswith(i if i.startswith("cellar-") else "cellar-" + i)]
        if len(hits) != 1:
            print(f"'{i}' matches {len(hits)} running screens: {', '.join(hits) or 'none'}")
            return 2
        chosen[hits[0]] = found[hits[0]]
    places = {place_of(n) for n in chosen}
    if len(places) > 1:
        print(f"note: the alts are in different places ({', '.join(places)}); drift numbers will mean nothing")
    out.mkdir(parents=True, exist_ok=True)
    alts = [Alt(n, s, inputs=True) for n, s in chosen.items()]
    for a in alts:
        a.keys = bool({"keys", "drift", "click", "camera"} & set(phases))
    try:
        print("idle noise (no input, 1 s apart) ...")
        floor = idle(alts)
        print("  " + "   ".join(f"{n}: {v:.1f}" for n, v in floor.items()))
        if "keys" in phases:
            phase_keys(alts, out, floor)
        if "camera" in phases:
            phase_camera(alts, out, floor)
        if "drift" in phases:
            phase_drift(alts, out, wait)
        if "click" in phases:
            phase_click(alts, out, floor, opts.get("--equip", ""))
        if "aim" in phases:
            phase_aim(alts, out, floor)
        if "look" in phases:
            phase_look(alts, out)
        print(f"\npictures in {out.resolve()}")
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        for a in alts:
            a.close()           # lets go of every key and the mouse button, so no alt keeps walking
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
