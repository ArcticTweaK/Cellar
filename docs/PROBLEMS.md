# Known problems

Each problem has a number. When Cellar recognises one - after a failed launch, or in **Settings > System check**
and the first-start setup, which try Cellar's per-account sandbox once - it names the number and links here.
You can also share a link to an entry, for example `…/PROBLEMS.md#c2`.

Not listed here? Ask on [Discord](https://discord.gg/GyTB3wsnPK) or open an
[issue](https://github.com/ArcticTweaK/Cellar/issues), and paste the full error from Cellar's log.

| # | Problem | Distros seen on | Fixed in |
|---|---|---|---|
| [C1](#c1) | pasta could not connect an account to the internet | Fedora | 1.2.0 |
| [C2](#c2) | Sober keeps asking for a permission (*Permission Update Required*) | CachyOS | 1.3.2 |
| [C3](#c3) | Ubuntu blocks running several accounts at once | Ubuntu 23.10+ | needs a setting (below) |
| [C4](#c4) | Flatpak can't find Sober for Cellar's accounts | CachyOS | 1.3.5 |

---

<a id="c1"></a>
## C1 - pasta could not connect an account to the internet

**What you see:** accounts close right after you launch them, and the log says
*Sober exited right away (code 1). Last output: … cellar-netns: pasta could not connect the network namespace*.

**Why:** Cellar gives every account its own private network so several Sobers can run at once, and a small tool
called `pasta` connects that network to the internet. On Fedora, a security policy update (SELinux) blocked part of
what `pasta` does, so it gave up.

**Fix:** update Cellar to **1.2.0 or newer**. It avoids the blocked step.

**Still happening on 1.2.0 or newer?** The log line now ends with `pasta`'s own reason. Send that whole line, plus
the output of this command, in an issue or on Discord:

```sh
sudo ausearch -m avc -ts today | grep pasta
```

Until it's fixed you can launch one account at a time: turn off **Multi-instance** in Cellar's Settings.

---

<a id="c2"></a>
## C2 - Sober keeps asking for a permission (*Permission Update Required*)

**What you see:** a Sober window titled **Permission Update Required** with a command like
`flatpak override --user --device=input org.vinegarhq.Sober`. You run it, restart, and the window comes back.

**Why:** Sober asks because a setting in your normal Sober needs that permission, and Cellar copies your Sober
settings to every account. Each account runs from its own folder, so before Cellar 1.3.2 the permission you gave
never reached them.

**Fix:**

1. Update Cellar to **1.3.2 or newer**.
2. Run the command Sober shows you once, in a terminal, **without** `sudo`.
3. Launch the account again. Cellar passes the permission to every account at each launch.

**The command says `Unknown device type input`?** Your Flatpak is older than 1.15.6 (Ubuntu 24.04 ships 1.14.6),
which doesn't know that permission yet. Use the broader one instead, which includes input devices:

```sh
flatpak override --user --device=all org.vinegarhq.Sober
```

(Checked: Ubuntu 24.04's Flatpak accepts this. Whether Sober then stops asking hasn't been confirmed yet - please
tell us if it does.)

---

<a id="c3"></a>
## C3 - Ubuntu blocks running several accounts at once

**What you see:** with Multi-instance on, accounts close right after launching, and the log mentions
*unshare: write failed /proc/self/uid_map: Operation not permitted*.

**Why:** to run several Sobers at once, Cellar gives each account its own "user namespace" (a Linux feature, no
root needed). Ubuntu 23.10 and newer block that by default for programs without a special AppArmor rule.

**Check:** if this prints `1`, your system has the block on:

```sh
cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns
```

**Fix:** turn the block off. Note that this applies to every program on your computer, which is how most Linux
distros work anyway:

```sh
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/60-cellar-userns.conf
```

The first line turns it off now, the second keeps it off after a restart. To undo it, delete
`/etc/sysctl.d/60-cellar-userns.conf` and restart.

Don't want to change it? Turn off **Multi-instance** in Cellar's Settings to launch one account at a time.

Tested on Ubuntu 24.04.5: before the fix Cellar's System check names C3; after these two commands each account's
sandbox starts, and inside it Sober's Flatpak resolves and reaches roblox.com. The fix stays after a restart, and
the undo brings the block (and C3) back.

---

<a id="c4"></a>
## C4 - Flatpak can't find Sober for Cellar's accounts

**What you see:** Sober is installed and works by itself, but accounts launched from Cellar close right away, and the
log says *Sober exited right away (code 1). Last output: … app/org.vinegarhq.Sober/x86_64/master not installed*
(the words around the name are in your system's language).

**Why:** Sober was installed for your user only (`flatpak install --user`). Each account runs from its own folder, and
before Cellar 1.3.5 Flatpak looked for Sober in that folder instead of yours.

**Fix:** update Cellar to **1.3.5 or newer**. You don't need to reinstall Sober.

**Can't update, or still happening?** Install Sober for the whole system too, and keep the one you have:

```sh
flatpak remote-add --if-not-exists --system flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --system flathub org.vinegarhq.Sober
```

Still not working after that? Send the log line and the output of this command, in an issue or on Discord:

```sh
flatpak list --app --columns=application,installation
```
