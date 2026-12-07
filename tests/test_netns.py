"""The network-namespace launch wrapper (sober.NETNS_SCRIPT) and the pasta options it gets."""

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cellar import sober


class PastaArgs(unittest.TestCase):
    def setUp(self):
        sober._cache.pop("pasta_quit", None)
        self.addCleanup(sober._cache.pop, "pasta_quit", None)

    def args_with_help(self, text):
        with mock.patch.object(sober, "which", return_value="/usr/bin/pasta"), \
                mock.patch.object(sober.subprocess, "run", return_value=SimpleNamespace(stdout=text, stderr="")) as run:
            first, second = sober.pasta_args(), sober.pasta_args()
        self.assertEqual(run.call_count, 1)                 # asked once, not at every launch
        self.assertEqual(first, second)
        return first

    def test_no_netns_quit_when_pasta_knows_it(self):
        # Fedora's SELinux policy refuses the /proc/PID/ns watch this option turns off (bugs.passt.top bug 81)
        self.assertEqual(self.args_with_help("  --no-netns-quit\tDon't quit ..."), sober.PASTA_ARGS + ["--no-netns-quit"])

    def test_an_older_pasta_gets_the_plain_options(self):
        self.assertEqual(self.args_with_help("  --config-net\tConfigure tap"), sober.PASTA_ARGS)


def _user_namespaces_allowed() -> bool:
    """GitHub's Ubuntu 24.04 runners refuse them (AppArmor: "unshare: write failed /proc/self/uid_map")."""
    exe = sober.which("unshare")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "--user", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}", "--net",
                               "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(_user_namespaces_allowed(), "unprivileged user namespaces are not allowed here")
class FailedPasta(unittest.TestCase):
    def test_pastas_own_reason_is_shown_and_nothing_is_left_running(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "pasta"
            fake.write_text('#!/bin/sh\necho "netns dir open: Permission denied, exiting" >&2\nexit 1\n')
            fake.chmod(0o755)
            ready = Path(d) / "ready"
            try:
                r = subprocess.run(["sh", "-c", sober.NETNS_SCRIPT, "cellar-netns", str(ready), str(os.getuid()),
                                    str(os.getgid()), sober.which("unshare"), str(fake), "-q", "--", "sleep", "30"],
                                   capture_output=True, text=True, timeout=20)
            except subprocess.TimeoutExpired:
                self.fail("the wrapper kept running after pasta failed")
            self.assertEqual(r.returncode, 1)
            self.assertIn("pasta could not connect the network namespace: netns dir open: Permission denied",
                          r.stderr)
            time.sleep(0.3)
            left = []
            for p in os.listdir("/proc"):
                try:
                    if p.isdigit() and str(ready).encode() in Path(f"/proc/{p}/cmdline").read_bytes():
                        left.append(p)
                except OSError:
                    pass
            self.assertEqual(left, [])                      # unshare + its waiting loop used to stay forever
            self.assertEqual(sorted(os.listdir(d)), ["pasta"])


if __name__ == "__main__":
    unittest.main()
