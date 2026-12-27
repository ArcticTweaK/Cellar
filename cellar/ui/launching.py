"""MainWindow part: Launching, stopping and joining: launch sequences, Bring-here, website Play links, the command line.

A mixin of ui.main_window.MainWindow - `self` is the main window."""

import threading
import time
from typing import List, Optional


from .. import api, playlink, sessions, sober, specs, store, usage, util, webhook
from ..launcher import again_spec
from ..models import Account, GameEntry, Instance, LaunchSpec
from .common import ask, bg, choose, ui, warn
from .dialogs import PlayLinkDialog
from .widgets import _size


class LaunchMixin:
    def run_command(self, args: List[str]) -> str:
        """A command from the command line (cli.py), on the UI thread. Returns the text the terminal shows;
        'ERR ...' makes the command fail."""
        from .. import cli
        if not args:
            return cli.usage()
        cmd, rest = args[0], args[1:]
        if cmd == "show":
            self.showNormal()
            self.raise_()
            self.activateWindow()
            return ""
        if cmd == "list":
            alive = {i.account.id for i in self.launcher.alive_instances()}
            rows = [f"{a.name:<24} {self.model.status(a)[0] or ('running' if a.id in alive else '-'):<40} {a.group}"
                    for a in store.accounts]
            return "\n".join(rows) or "No accounts."
        if cmd == "preset":
            p = self.presets_page.find(" ".join(rest))
            if not p:
                return "ERR no preset called '" + " ".join(rest) + "'"
            self.presets_page.run(p)
            return f"Running preset '{p.name}'."
        if cmd == "stop":
            # closing waits up to 3 s per client: on a worker, the window must not freeze meanwhile
            if rest == ["all"]:
                n = len(self.launcher.alive_instances())
                bg(self.launcher.stop_all, self.log, done=lambda _: self.update_running())
                return f"Closing {n} window(s)."
            accs, err = cli.pick_accounts(rest)
            if err:
                return "ERR " + err
            bg(lambda: [self.launcher.stop_account(a, self.log) for a in accs], done=lambda _: self.update_running())
            return f"Stopping {len(accs)} account(s)."
        if cmd == "launch":
            names, spec, err = cli.parse_launch(rest)
            if err:
                return "ERR " + err
            accs, err = cli.pick_accounts(names)
            if err:
                return "ERR " + err
            if self.launching:
                return "ERR a launch is already running in Cellar"
            if isinstance(spec, tuple):         # needs the network: resolve on a worker, then launch
                kind, val = spec
                form = specs.LaunchForm(mode="Private" if kind == "private" else "Follow",
                                        private=val if kind == "private" else "", follow=val if kind == "follow" else "")
                bg(specs.resolve_form, form, accs[0], self.log,
                   done=lambda sp: sp and self.start_launch(accs, fixed=sp, allow_saved=False))
            else:
                self.start_launch(accs, fixed=spec, allow_saved=spec is None)
            return f"Launching {len(accs)} account(s)."
        return "ERR unknown command - try: cellar help"

    def joined(self, inst: Instance, place_id: int, job_id: str, ts: float = 0.0):
        """An account entered a server (its Roblox log said so, at `ts`): recent games + a new session."""
        s = store.settings
        if not s.recent or s.recent[0].place_id != place_id:
            self.add_recent(place_id)
        if sessions.start(s.history, inst.account.id, inst.account.name, place_id, job_id, now=ts or None):
            store.save_settings()

    def session_ended(self, inst: Instance, ts: float = 0.0):
        """It left its server or was disconnected: its session ends (a rejoin starts a new one)."""
        if sessions.end(store.settings.history, inst.account.id, now=ts or None):
            store.save_settings()

    def open_servers(self, place_id: int):
        """A game's servers: the Launch tab's server picker for it (Server)."""
        lp = self.launch_page
        lp.set_place(place_id)
        lp.rb_job.setChecked(True)
        self.show_page(lp)
        lp.pick_server()

    def bring_here(self, leader: Account, accs: List[Account]):
        """'Bring my alts here': accounts join the exact server another account is in. Its server comes from its
        Roblox log when Cellar runs it, otherwise from Roblox's presence (its own login can always see it)."""
        def find():
            for i in self.launcher.instances_of(leader):
                if i.job_id and i.place_id and self.launcher.is_alive(i):
                    return LaunchSpec(kind="Job", place_id=i.place_id, job_id=i.job_id)
            if leader.user_id and leader.cookie:
                pr = api.presence(leader.cookie, [leader.user_id]).get(leader.user_id)
                if pr and pr.type == 2:
                    if pr.place_id and util.looks_like_guid(pr.game_id):
                        return LaunchSpec(kind="Job", place_id=pr.place_id, job_id=pr.game_id)
                    return LaunchSpec(kind="Follow", follow_user_id=leader.user_id, follow_name=leader.name)
            return None

        def done(spec):
            if spec is None:
                return warn(self, "Bring accounts", f"{leader.name} is not in a game right now.")
            same = {i.account.id for i in self.launcher.alive_instances()
                    if spec.kind == "Job" and i.job_id == spec.job_id}
            go = [a for a in accs if a.id not in same]
            if not go:
                return self.log(f"Everyone is already in {leader.name}'s server.")
            self.log(f"Bringing {len(go)} account(s) to {leader.name}'s server...")
            self.start_launch(go, fixed=spec, allow_saved=False)
        bg(find, done=done)

    def add_recent(self, place_id: int, name: str = ""):
        s = store.settings
        e = next((x for x in s.recent if x.place_id == place_id), None)
        if e is None:
            e = GameEntry(place_id=place_id)
            s.recent.insert(0, e)
        e.ts = time.time()
        if name:
            e.name = name
        s.recent = sorted(s.recent, key=lambda x: -x.ts)[:25]
        store.save_settings()
        self.launch_page.refresh_recent()
        if not e.name:
            def done(n):
                if n:
                    e.name = n
                    store.save_settings()
                    self.launch_page.refresh_recent()
                    self.model.refresh_status()
            bg(api.place_name, place_id, done=done)

    def set_launching(self, on: bool, cancel: Optional[threading.Event] = None):
        self.launching = on
        self.cancel = cancel if on else None
        self.launch_page.set_launching(on)
        self.refresh_launch_action()

    def launch_selected(self):
        sel = self.selected_accounts()
        if not sel:
            self.log("Select one or more accounts in the list first.")
            self.show_page(self.launch_page)
            return
        self.start_launch(sel)

    def launch_all_listed(self):
        accs = self.filtered_accounts()
        if not accs:
            self.log("There are no accounts in the list.")
            return
        missing = [a for a in accs if a.id not in self.model.running]
        if len(missing) < len(accs):
            # some already farm: relaunching them too would throw them out of their servers
            if not missing:
                self.log(f"All {len(accs)} listed accounts are running already.")
                return
            pick = choose(self, "Launch all listed",
                          f"{len(accs) - len(missing)} of the {len(accs)} listed accounts are running already.",
                          [f"Launch the {len(missing)} not running", f"Relaunch all {len(accs)}"])
            if pick < 0:
                return
            self.start_launch(missing if pick == 0 else accs)
            return
        if len(accs) > 3 and not ask(self, "Launch all", f"Launch all {len(accs)} listed accounts?"):
            return
        self.start_launch(accs)

    def launch_missing(self, accs: List[Account], what: str = "") -> None:
        """Starts the accounts that are not running (the ones running are left alone). what: "group 'Farm'", or
        "" for every account - only for the message."""
        missing = [a for a in accs if a.id not in self.model.running]       # refreshed every 2 s (tick)
        if not missing:
            self.log(f"Every account{' of ' + what if what else ''} is running already.")
            return
        self.start_launch(missing)

    def stop_launch(self):
        if self.cancel:
            self.cancel.set()
            self.log("Stopping after the current account...")

    def join_server(self, place_id: int, job: str):
        sel = self.selected_accounts()
        if not sel:
            self.log("Select one or more accounts in the list first.")
            return
        self.start_launch(sel, LaunchSpec(kind="Job", place_id=place_id, job_id=job), allow_saved=False)

    def restart_screen_modes(self, accs: List[Account]):
        if self.launching:
            self.toast("Wait for the current launch to finish before restarting clients.")
            return
        targets, restart = {}, []
        for inst in self.screen_mode_pending(accs):
            a = inst.account
            spec = again_spec(inst).copy()
            if not (spec.place_id or spec.follow_user_id):
                self.log(f"[{a.name}] choose a game on the Launch tab and relaunch to apply its screen mode.")
                continue
            if a.id not in targets:
                restart.append(a)
                targets[a.id] = spec
        if restart:
            # Each client returns to its own launch target, even when the Launch tab points somewhere else.
            self.start_launch(restart, fixed=targets[restart[0].id], allow_saved=False, targets=targets)
        else:
            self.toast("No running clients can be switched here. Choose a game and relaunch from the Launch tab.")

    def start_launch(self, accs: List[Account], fixed: Optional[LaunchSpec] = None, allow_saved: bool = True,
                     targets: Optional[dict] = None):
        if not accs:
            self.log("Select one or more accounts first.")
            return
        if self.launching:
            self.log("A launch is already running. Press Cancel to stop it.")
            return
        form = self.launch_page.read_form()
        cancel = threading.Event()
        self.set_launching(True, cancel)
        s = store.settings

        def work():
            if fixed is not None:
                spec = fixed
            elif s.use_saved_per_account and all(specs.saved_spec(a) for a in accs):
                spec = specs.saved_spec(accs[0])
            else:
                spec = specs.resolve_form(form, accs[0], self.log)
            if spec is None:
                return
            if targets is None:
                self.run_sequence(accs, spec, allow_saved, cancel)
            else:
                self.run_sequence(accs, spec, allow_saved, cancel, targets=targets)

        bg(work, done=lambda _: self.set_launching(False), err=lambda _: self.set_launching(False))

    def run_sequence(self, accs: List[Account], spec: LaunchSpec, allow_saved: bool, cancel: threading.Event,
                     targets: Optional[dict] = None):
        """Worker thread."""
        s = store.settings
        q = self.launch_page.queue
        ui(lambda: q.start(accs, spec, allow_saved, targets=targets))
        where = "their previous games" if targets is not None else spec.describe()
        self.log(f"Launching {len(accs)} account(s): {where}")
        if spec.place_id:
            pid = spec.place_id
            ui(lambda: self.add_recent(pid))
        failed = 0
        for i, a in enumerate(accs):
            if cancel.is_set():
                break
            if store.find_by_id(a.id) is None:      # removed while the sequence was running
                ui(lambda a=a: q.set(a, "skip", "removed"))
                continue
            ui(lambda a=a: q.set(a, "go"))
            last = []                       # what the launcher said about this account: the reason if it fails

            def logf(m, last=last):
                last.append(m)
                self.log(m)
            self.launcher.breaker_clear(a)
            own = specs.saved_spec(a) if targets is None and allow_saved and s.use_saved_per_account else None
            per = (targets[a.id] if targets is not None else own or spec).copy()
            if per.kind == "Private" and per.share_code and not per.link_code:
                if not specs.resolve_saved_share(a, per, logf, save=own is not None):
                    failed += 1
                    ui(lambda a=a: q.set(a, "fail", "could not open its private server link"))
                    continue
            if s.min_free_ram_mb > 0 and not self._wait_for_ram(a, s.min_free_ram_mb, cancel):
                break
            ok = self.launcher.launch(a, per, logf)
            if not ok:
                failed += 1
            why = _reason(last[-1], a.name) if last and not ok else ""
            ui(lambda a=a, ok=ok, why=why: q.set(a, "ok" if ok else "fail", why))
            ui(self.update_running)
            if i < len(accs) - 1 and not cancel.is_set():
                cancel.wait(max(0, s.launch_delay_sec))
        ui(lambda c=cancel.is_set(): q.finish(c))
        self.log("Launch cancelled." if cancel.is_set() else
                 "Launch sequence finished." + (f" {failed} account(s) failed - Retry failed on the Launch tab."
                                                if failed else ""))
        started = len(accs) - failed
        text = (f"Launched {started} of {len(accs)} account(s)" if failed else f"Launched {len(accs)} account(s)") \
            + f": {where}."
        if not cancel.is_set():
            ui(lambda: self.desktop_notify("done" if not failed else "crash", text))
        if not cancel.is_set() and s.webhook_batch:
            webhook.send("Launch finished", text, webhook.YELLOW if failed else webhook.GREEN)

    def _wait_for_ram(self, a: Account, need_mb: int, cancel: threading.Event) -> bool:
        """Worker thread. False = cancelled. Gives up waiting after 3 minutes and launches anyway."""
        end, told = time.time() + 180, False
        while usage.mem_available() < need_mb * 2**20 and time.time() < end:
            if not told:
                self.log(f"[{a.name}] waiting for free memory ({_size(usage.mem_available())} free, the setting "
                         f"wants {need_mb} MB)...")
                told = True
            if cancel.wait(3):
                return False
        if told and usage.mem_available() < need_mb * 2**20:
            self.log(f"[{a.name}] still not enough free memory after 3 minutes - launching anyway.")
        return True

    def stop_selected(self):
        sel = self.selected_accounts()
        if sel:
            bg(lambda: [self.launcher.stop_account(a, self.log) for a in sel], done=lambda _: self.update_running())

    def stop_instances(self, insts: List[Instance]):
        bg(lambda: [self.launcher.stop_instance(i, self.log) for i in insts], done=lambda _: self.update_running())

    def stop_all(self):
        self.stop_launch()
        bg(self.launcher.stop_all, self.log, done=lambda _: self.update_running())

    def focus_account(self, a: Account):
        if not self.kwin or not a.tracker_id:
            return
        for w in self.kwin.windows():
            if sober.tracker_of_pid(w.pid) == a.tracker_id:
                self.kwin.activate(w.id)
                return
        self.log(f"[{a.name}] has no open window.")

    def open_play_link(self, uri: str):
        """A roblox-player: / roblox: link the browser gave Cellar (Settings > Open the website's Play button)."""
        if self.locked:                 # the dialog lists your accounts: after the password
            self._link_after_unlock = uri
            self.lock_err.setText("Unlock Cellar to choose who joins the game from the website.")
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self.locked:
            return
        spec = playlink.parse(uri)
        d = PlayLinkDialog(self, spec, {a.id for a in self.selected_accounts()})
        if not d.exec():
            return
        accs = d.chosen()
        if d.use_sober.isChecked() or not accs:
            playlink.forward_to_sober(uri)
            self.log("Opened the website's link in your normal Sober.")
        else:
            self.log(f"Website link: {spec.describe()} with {len(accs)} account(s).")
            self.start_launch(accs, fixed=spec, allow_saved=False)


def _reason(msg: str, name: str) -> str:
    """'[alt2] could not get a login ticket: ...' -> 'could not get a login ticket: ...' (for the queue line)."""
    msg = msg.replace(f"[{name}] ", "", 1).strip()
    return msg[:1].lower() + msg[1:] if msg else ""
