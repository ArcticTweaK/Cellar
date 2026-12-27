"""Known problems: numbered (C1, C2, ...) so a user, the log and docs/PROBLEMS.md all name the same thing.

When a launch fails, match() reads Sober's last output and names the known problem it shows, with a link to its fix
in docs/PROBLEMS.md (the code in lower case is the anchor: PROBLEMS.md#c1). A problem gets patterns only when its
exact text has been seen - a guessed pattern would send people to the wrong fix. Add new ones at the end and never
reuse a code: old Cellar versions and old Discord messages still point at it.
"""

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Optional, Tuple

from . import paths, sober

DOC = "https://github.com/ArcticTweaK/Cellar/blob/main/docs/PROBLEMS.md"


@dataclass(frozen=True)
class Problem:
    code: str
    title: str
    patterns: Tuple[str, ...] = ()        # regexes (case-insensitive) over a failed launch's output

    @property
    def url(self) -> str:
        return f"{DOC}#{self.code.lower()}"


KNOWN = (
    # Fedora's SELinux policy for pasta refused its /proc/PID/ns watch (fixed in 1.2.0 with --no-netns-quit; any
    # other pasta failure lands here too - the entry says what to send)
    Problem("C1", "pasta could not connect an account to the internet",
            (r"pasta could not connect the network namespace",)),
    # Sober's "Permission Update Required" window: the override never reached the accounts (fixed in 1.3.2). What
    # Sober prints then has not been seen yet, so no pattern.
    Problem("C2", "Sober keeps asking for a permission (Permission Update Required)"),
    # Ubuntu 23.10+ AppArmor: user namespaces are created but may not map the user (seen on GitHub's Ubuntu 24.04
    # runners, 2026-12-07)
    Problem("C3", "Ubuntu blocks running several accounts at once (user namespaces)",
            (r"write failed /proc/self/uid_map",)),
    # `flatpak install --user`: the accounts' HOME is their profile, so Flatpak did not see it (fixed in 1.3.5). The
    # words around the name are translated ("não instalado" in the report), the name is not; Flatpak only falls
    # back to "master" when it found no installed branch.
    Problem("C4", "Flatpak can't find Sober for Cellar's accounts",
            (r"app/org\.vinegarhq\.Sober/[^/\s]+/master\b",)),
)


def match(text: str) -> Optional[Problem]:
    """The known problem this launch output shows, if any."""
    # The earliest error in the output wins: the cause comes first, its knock-on effects after it. On Ubuntu (C3)
    # unshare fails, then pasta finds no namespace to join and prints C1's line - first match in KNOWN order named
    # C1 in 16 of 20 runs on a real Ubuntu 24.04 (2026-12-13).
    best: Optional[Tuple[int, Problem]] = None
    for p in KNOWN:
        for rx in p.patterns:
            m = re.search(rx, text or "", re.I)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), p)
    return best[1] if best else None


def by_code(code: str) -> Optional[Problem]:
    return next((p for p in KNOWN if p.code.lower() == code.strip().lower()), None)


def probe_isolation(timeout: float = 15.0) -> Tuple[bool, str]:
    """Runs the step every isolated launch goes through first - its own user + network namespace, joined to the
    internet by pasta (sober.NETNS_SCRIPT) - with `true` in place of Sober. That is where C1 and C3 broke, so System
    check and the first-run setup find them before a launch does. Returns (worked, its output). Leaves nothing
    running: the wrapper stops pasta when the command ends (tests/test_netns.py). Needs pasta + unshare."""
    unshare, pasta = sober.which("unshare"), sober.which("pasta")
    if not (unshare and pasta):
        return False, "pasta or unshare is missing"
    base = paths.runtime_dir() if paths.runtime_dir().is_dir() else None
    with tempfile.TemporaryDirectory(prefix="cellar-probe-", dir=base) as d:
        argv = [sober.which("sh") or "sh", "-c", sober.NETNS_SCRIPT, "cellar-netns", os.path.join(d, "ready"),
                str(os.getuid()), str(os.getgid()), unshare, pasta, *sober.pasta_args(), "--",
                sober.which("true") or "true"]
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    stdin=subprocess.DEVNULL)
        except OSError as ex:
            return False, str(ex)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.terminate()                # SIGTERM: the wrapper's trap stops unshare's child (SIGKILL would not)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
            return False, f"the test did not finish within {timeout:.0f} s"
    return proc.returncode == 0, (out or "").strip()
