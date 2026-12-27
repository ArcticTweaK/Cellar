"""Known problems: a failed launch names its numbered problem, and every number has its entry in docs/PROBLEMS.md."""

import os
import re
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from cellar import launcher, problems, requirements, sober
from cellar.models import LaunchSpec
from tests.test_launcher import OneRecordPerAccount
from tests.test_netns import _user_namespaces_allowed

DOC = Path(__file__).resolve().parent.parent / "docs" / "PROBLEMS.md"

# real output, as users and CI reported it
C1_OUT = ("===== 2026-12-07 00:10:09 launch =====\n"
          "cellar-netns: pasta could not connect the network namespace: netns dir open: Permission denied, exiting")
C3_OUT = "unshare: write failed /proc/self/uid_map: Operation not permitted"
C4_OUT = "erro: app/org.vinegarhq.Sober/x86_64/master não instalado"      # user report, 2026-12-26


class Match(unittest.TestCase):
    def test_reported_outputs_name_their_problem(self):
        self.assertEqual(problems.match(C1_OUT).code, "C1")
        self.assertEqual(problems.match(C3_OUT).code, "C3")
        self.assertEqual(problems.match(C4_OUT).code, "C4")
        self.assertEqual(problems.match("error: app/org.vinegarhq.Sober/x86_64/master not installed").code, "C4")

    def test_the_first_error_is_the_cause(self):
        # real Ubuntu 24.04 output (2026-12-13): unshare fails, then pasta has no namespace to join - this is C3
        out = ("unshare: write failed /proc/self/uid_map: Operation not permitted\n"
               "cellar-netns: pasta could not connect the network namespace: Couldn't open user namespace "
               "/proc/1933/ns/user: No such file or directory")
        self.assertEqual(problems.match(out).code, "C3")

    def test_other_output_names_nothing(self):
        # the line under geto's permission window: harmless, not a known problem by itself
        self.assertIsNone(problems.match('I/O warning : failed to load "/home/x/.local/share/cellar/profiles/0d8f/.v'))
        self.assertIsNone(problems.match(""))

    def test_codes_are_unique_and_link_to_their_entry(self):
        codes = [p.code for p in problems.KNOWN]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(problems.by_code("c2").url, problems.DOC + "#c2")

    def test_every_problem_has_its_entry_in_the_docs(self):
        text = DOC.read_text(encoding="utf-8")
        anchors = set(re.findall(r'<a id="(c\d+)"></a>', text))
        self.assertEqual(anchors, {p.code.lower() for p in problems.KNOWN})
        for p in problems.KNOWN:
            self.assertIn(f"## {p.code} - ", text)


class FailedLaunch(unittest.TestCase):
    """The launcher setup of test_launcher, with a Sober that exits right away."""

    setUp = OneRecordPerAccount.setUp

    def test_sober_exiting_with_a_known_problem_names_it(self):
        seen, log = [], []
        self.L.on_problem = lambda p, a: seen.append((p.code, a))
        dead = types.SimpleNamespace(pid=4_999_999, poll=lambda: 1, returncode=1)
        with mock.patch.object(launcher.sober, "spawn", lambda *a: dead), \
                mock.patch.object(launcher.sober, "window_pid", lambda *a: 0), \
                mock.patch.object(launcher, "_tail", lambda f: C3_OUT):
            self.assertFalse(self.L.launch(self.a, LaunchSpec(), log.append))
        self.assertEqual(seen, [("C3", self.a)])
        self.assertIn("known problem C3", log[-1])
        self.assertIn(problems.DOC + "#c3", log[-1])

    def test_an_earlier_launchs_error_is_not_blamed(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "sober-output.log"
            f.write_text(f"\n===== 2026-12-26 19:25:19 launch =====\n{C4_OUT}\n"
                         "\n===== 2026-12-26 19:27:13 launch =====\nfirst\nsecond\n", encoding="utf-8")
            self.assertEqual(launcher._tail(f), "first | second")
            f.write_text("no header\n")
            self.assertEqual(launcher._tail(f), "no header")

    def test_an_unknown_exit_is_reported_as_before(self):
        seen, log = [], []
        self.L.on_problem = lambda p, a: seen.append(p)
        dead = types.SimpleNamespace(pid=4_999_999, poll=lambda: 1, returncode=1)
        with mock.patch.object(launcher.sober, "spawn", lambda *a: dead), \
                mock.patch.object(launcher.sober, "window_pid", lambda *a: 0), \
                mock.patch.object(launcher, "_tail", lambda f: "something new"):
            self.L.launch(self.a, LaunchSpec(), log.append)
        self.assertEqual(seen, [])
        self.assertNotIn("known problem", log[-1])



class IsolationCheck(unittest.TestCase):
    """System check / first-run setup: the per-account sandbox is tried once, before any launch."""

    def fake(self, name, script):
        """A stand-in program: which(name) finds it, the real ones stay as they are."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        exe = Path(d.name) / name
        exe.write_text("#!/bin/sh\n" + script)
        exe.chmod(0o755)
        real = sober.which
        p = mock.patch.object(sober, "which", lambda n: str(exe) if n == name else real(n))
        p.start()
        self.addCleanup(p.stop)
        return exe

    def leftovers(self):
        """Processes still running from a probe: one of their arguments is its ready file. (Matching the text
        anywhere also caught the shell that ran these tests, whose command contained it.)"""
        ready = re.compile(rb"^/.*/cellar-probe-[^/]+/ready$")
        out = []
        for pid in os.listdir("/proc"):
            try:
                if pid.isdigit() and any(ready.match(a) for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")):
                    out.append(pid)
            except OSError:
                pass
        return out

    @unittest.skipUnless(sober.which("pasta") and _user_namespaces_allowed(), "needs pasta + user namespaces")
    def test_the_real_sandbox_works_here(self):
        c = requirements.isolation_check()
        self.assertTrue(c.ok, c.note)
        self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(_user_namespaces_allowed(), "needs user namespaces")
    def test_fedora_pasta_failure_is_named_c1(self):
        self.fake("pasta", 'echo "netns dir open: Permission denied, exiting" >&2\nexit 1\n')
        c = requirements.isolation_check()
        self.assertFalse(c.ok)
        self.assertIn("known problem <b>C1</b>", c.note)
        self.assertIn(problems.DOC + "#c1", c.note)
        self.assertEqual(self.leftovers(), [])

    def test_ubuntu_unshare_failure_is_named_c3(self):
        self.fake("unshare", 'echo "unshare: write failed /proc/self/uid_map: Operation not permitted" >&2\nexit 1\n')
        if not sober.which("pasta"):
            self.fake("pasta", "exit 0\n")
        c = requirements.isolation_check()
        self.assertFalse(c.ok)
        self.assertIn("known problem <b>C3</b>", c.note)
        self.assertIn(problems.DOC + "#c3", c.note)

    def test_an_unknown_failure_shows_its_own_text_escaped(self):
        self.fake("unshare", 'echo "unshare: <something> new" >&2\nexit 1\n')
        if not sober.which("pasta"):
            self.fake("pasta", "exit 0\n")
        c = requirements.isolation_check()
        self.assertFalse(c.ok)
        self.assertIn("&lt;something&gt; new", c.note)
        self.assertIn("Copy report", c.note)

    def test_a_hang_times_out_and_leaves_nothing_running(self):
        self.fake("unshare", "exec sleep 60\n")             # never makes a namespace
        if not sober.which("pasta"):
            self.fake("pasta", "exit 0\n")
        t = time.time()
        ok, out = problems.probe_isolation(timeout=1)
        self.assertLess(time.time() - t, 8)
        self.assertFalse(ok)
        self.assertIn("did not finish", out)
        time.sleep(0.3)
        self.assertEqual(self.leftovers(), [])

del OneRecordPerAccount         # imported for its setUp only: don't run its tests here too

if __name__ == "__main__":
    unittest.main()
