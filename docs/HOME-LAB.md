# Try It on Your Mac. Live on a Home Lab.

Steer now delivers phone replies directly to local coding agents on macOS, so you can try the whole loop on your MacBook today with zero extra hardware.

That is the trial run, not the setup we want you to live in. Once the workflow clicks, move the always-on agents to a small Ubuntu box at home (roughly USD 200 to 400 used) and turn your laptop into a calm, cool thin client.

## Why a laptop is only the trial

Running agents directly on your MacBook is great for a weekend test because there is nothing to buy or wire up. Run it for more than a few days and the tradeoffs show up fast:

- **Lid sleep breaks continuity.** Close the laptop, walk away, and every agent session, scheduled check, and queued reply pauses until you open it again.
- **Thermals, battery, and RAM.** Coding agents, language servers, test suites, and headless browsers chew through memory and spin fans. A laptop built for portability is a bad 24/7 server.
- **Network churn.** Moving between Wi-Fi networks interrupts background watchers, push delivery, and long-running builds.

If you are trying Steer on your MacBook first, treat it as a bounded trial:

- Keep 1 or 2 workspaces active instead of a whole fleet.
- Leave comfortable headroom on your laptop: try to keep agent processes well below a quarter of your machine's RAM and stop heavy workers when you step away.
- Expect replies made while the lid is shut to wait until the Mac wakes.

## Why the thin-client home-lab model feels completely different

A USD 200 to 400 used mini PC (a Dell OptiPlex Micro, Beelink, Intel NUC, or similar small x86 box with 16 to 32 GB of RAM and an NVMe drive) sitting quietly on Ethernet in a closet changes how the entire system feels:

- **Your MacBook stays cool, quiet, and fast.** You barely tap into local CPU or memory. Herdr Desktop on the laptop connects over SSH and Tailscale to the Linux box, and Steer on your phone talks to the same box. Your laptop battery lasts all day because the heavy work happens elsewhere.
- **True 24/7 reliability.** Agents keep working while your laptop lid is closed, while you commute, or overnight. Scheduled Playbooks and background watchers run without waiting on a laptop wake. Agents can come back after a reboot too, once you set up the pieces you own: a user boot unit (`hc-boot.service`), linger, kept terminals that recorded how to resume, and one passive check after a real reboot.
- **Full Linux host depth.** On Linux, Steer reads `/proc` and `/sys` directly for memory pressure (PSI), swap health, thermal headroom, per-user UID isolation across separate projects, and verified reboot recovery.
- **A place to self-host more.** Once you have a reliable Ubuntu box on your tailnet, you stop cramming tools onto your laptop or paying SaaS fees for simple internal services. Backups, local archives, dashboards, and background workers all have a home.

## What works on macOS today

On macOS, Steer runs the same core loop as Linux:

- The mobile PWA deck, SQLite WAL ledger, offline outbox, and Web Push notifications.
- Native reply delivery to local agents in Herdr (`hc`): Herdr must report the agent, the foreground must not be a shell, and macOS `libproc` (`proc_pidinfo`) proves the foreground process is yours and unchanged. No installer layout is read, so agent updates do not break delivery. Gate sockets check the peer with `LOCAL_PEERCRED`.
- `steer init --service`, which writes rootless `launchd` LaunchAgents for the server and sync timer.
- Optional Herdr Desktop Mission Control (`steer init --herdr-mods`).

Two platform checks stay Linux-only and degrade quietly on macOS:

- Host health reports load and disk usage, while memory pressure (PSI), swap, thermal, and per-process checks require Linux `/proc` and `/sys`.
- `steer doctor` cannot prove unattended reboot recovery for kept terminals on macOS.

## Two-step path

### Step 1: Feel the loop on your MacBook today (10 minutes)

1. Install [Herdr](https://github.com/herdrdev/herdr-core) (`hc`) and clone Steer:
   ```bash
   git clone https://github.com/dmthepm/steer.git
   cd steer
   python3 -m venv ~/.local/share/steer-venv
   . ~/.local/share/steer-venv/bin/activate   # also before later steer commands
   python3 -m pip install cryptography
   ./steer init --workspace app:App:app-orchestrator --service
   ```
2. Load the LaunchAgents printed by `steer init`, expose loopback over Tailscale (`tailscale serve --bg 8787`), and run `steer doctor --phase all`.
3. Pair your phone from [`skills/steer-setup/references/phone.md`](../skills/steer-setup/references/phone.md) and answer a card from across the room.

### Step 2: Graduate to an always-on Linux box (an afternoon, then the drills)

Plan an afternoon for Ubuntu, Tailscale and Steer. The first backup and the restore drills come on top, and how long they take depends on how much data you have.

1. Put Ubuntu and Tailscale on a small mini PC plugged into Ethernet. Install the push library from Ubuntu's own packages, because `pip install --user` is refused on Ubuntu 24.04 and later (never force it with `--break-system-packages`):
   ```bash
   sudo apt-get install -y python3-cryptography
   ```
   Run Steer with that same system `python3`. A Python from a version manager cannot see the package; use a virtual environment as in Step 1 instead.
2. Hand [`skills/steer-setup/SKILL.md`](../skills/steer-setup/SKILL.md) to a coding agent on that box and choose the always-on server plus thin-client laptop path in [`skills/steer-setup/references/topology.md`](../skills/steer-setup/references/topology.md).
3. Point Herdr Desktop on your MacBook and the Steer PWA on your phone at the Linux box, unload the temporary Mac LaunchAgents (`launchctl bootout`), and let your laptop go back to being a laptop.
4. Work through the checklist below before you rely on the box.

## Is my Ubuntu home lab strong?

A pass/fail list to finish before you trust the box with real work. Run each line as the account that runs your agents, unless it starts with `sudo`, and replace the `<...>` values. A result you cannot measure is unknown, not a pass. Keep the raw output private: it names your disks, accounts and network. Steer only reads and reports; every change here is yours to make.

### 1. Disk, TPM and boot

| Check | Pass |
| --- | --- |
| `lsblk -sno TYPE "$(findmnt -no SOURCE /)" \| grep -c crypt` | `1` or more |
| `sudo cryptsetup isLuks --type luks2 <luks-partition>; echo $?` | `0` |
| Ubuntu 24.04: `sudo clevis luks list -d <luks-partition>` | a `tpm2` line with `"pcr_ids":"7"` |
| Ubuntu 26.04: `sudo systemd-cryptenroll <luks-partition>` | a `password` line and a `tpm2` line |
| `sudo cryptsetup open --test-passphrase --disable-external-tokens <luks-partition>; echo $?` | `0` after you type the passphrase |
| `cat /proc/sys/kernel/random/boot_id` before and after a reboot nobody attends | two different values, and SSH answers |

- **Installer:** it may preselect the largest disk, which is often the backup drive. Match the model and size, or unplug that drive until the install is done.
- **TPM unlock depends on the release.** 24.04 boots with `initramfs-tools`, so use Clevis (`tpm2`, PCR 7). 26.04 boots with dracut, so use `systemd-cryptenroll` with `tpm2-tools` installed.
- **Keep the way back in off the box:** the passphrase, and a header copy from `sudo cryptsetup luksHeaderBackup`. TPM unlock hides a lost passphrase until the day you need it.
- **Update firmware only at the keyboard.** A Secure Boot database update can change PCR 7, and the box then waits for the passphrase.

### 2. Security patches and Ubuntu Pro

| Check | Pass |
| --- | --- |
| `apt-config dump APT::Periodic::Unattended-Upgrade` | `"1"` |
| `apt-config dump Unattended-Upgrade::Automatic-Reboot` | `"false"`, or no output (the default) |
| `apt-config dump Unattended-Upgrade::Allowed-Origins Unattended-Upgrade::Origins-Pattern` | only `-security` and ESM entries |
| `systemctl is-enabled apt-daily-upgrade.timer` | `enabled` |
| `stat -c %y /var/run/reboot-required` | `No such file`; otherwise its date is how long a reboot has waited, so plan one within 14 days |
| Optional: `pro status` | `esm-infra`, `esm-apps` and `livepatch` show `enabled` |

Livepatch covers some kernel fixes between reboots. It does not replace them.

### 3. Network, firewall and SSH

Stay at the machine for the firewall change, keep one SSH session open, and arm a rollback first:

```bash
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow in on tailscale0 to any port 22 proto tcp
sudo systemd-run --unit=ufw-rescue --on-active=10min /usr/sbin/ufw disable
sudo ufw --force enable
# From another device, open a NEW connection: ssh -o ControlPath=none <box> true
sudo systemctl stop ufw-rescue.timer   # only after that connection worked
sudo ufw status numbered               # then delete older, broader port 22 rules
```

| Check | Pass |
| --- | --- |
| `sudo ufw status verbose` | `active`, `deny (incoming)`, and port 22 only on `tailscale0` |
| `sudo sshd -T \| grep -E '^(password\|kbdinteractive\|pubkey)authentication '` | `no`, `no`, and `yes` for `pubkeyauthentication` |
| `ss -Hltn 'sport = :8787'` | only `127.0.0.1:8787` |
| `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8787/api/state` | `401` |
| `tailscale debug prefs \| grep RunSSH` | `false` |
| `tailscale funnel status` | no line says `Funnel on` |
| From a LAN device with Tailscale off: `nc -vz -w 5 <lan-ip> 22` | refused or timed out |
| From a tailnet device you did not approve: `nc -vz -w 5 <tailnet-name> 22` | refused or timed out |

- **UFW does not guard the tailnet.** Tailscale by default accepts tailnet traffic before UFW sees it. Tighten the tailnet policy to approved devices and ports (22 and 443), and bind every other service to `127.0.0.1`.
- **Turn off key expiry for the box** in the Tailscale admin console, or an expired key locks you out of a tailnet-only machine. Keep Tailscale SSH and Funnel off.
- Run the two `nc` lines from devices that can otherwise reach the network. A timeout from a disconnected device proves nothing.

### 4. Accounts and the office display

| Check | Pass |
| --- | --- |
| `stat -c '%a' "$HOME"` | `700` |
| `umask` | `0077` |
| `stat -c '%a %U' "$TMPDIR"` and `findmnt -no FSTYPE -T "$TMPDIR"` | `700`, your account, and a disk file system (not `tmpfs`) |
| `id -nG \| tr ' ' '\n' \| grep -cE '^(sudo\|docker\|lxd\|incus\|disk)$'` | `0` |
| `sudo -u <display-account> ls /home/<agent-account>` | `Permission denied` |
| `sudo -l -U <display-account>` | not allowed to run sudo |
| `sudo sshd -T \| grep '^denyusers '` | names the display account |

- Set `TMPDIR` to a private `0700` folder on disk in both `~/.config/environment.d/` (services) and `~/.profile` (logins).
- **Never sign a display or kiosk account into Steer.** The token has full control and there is no view-only mode. Show a sanitized, read-only status page that another account writes.
- Do not turn on `/proc` hiding (`hidepid`) before you have tested that `systemctl --user` still works in every account.

### 5. Agents that stay up

After a reboot, run the first two lines **before any `hc` command and before opening Herdr Desktop**. Either one starts Herdr if it was down, which hides a broken boot unit.

| Check | Pass |
| --- | --- |
| `systemctl --user is-active hc-boot.service` | `active` |
| `systemctl --user list-units 'hc-serve-*' --no-legend` | one running unit |
| `systemctl --user is-enabled hc-boot.service` | `enabled` |
| `loginctl show-user "$USER" -p Linger` | `Linger=yes` |
| `systemctl is-enabled sleep.target suspend.target` | `masked` twice |
| `sysctl -n vm.swappiness` and `swapon --show` | `10`, and at least one swap device |
| `systemd-run --user --scope --quiet -p MemoryMax=256M -- sh -c 'cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.max'` | `268435456` |

- **Boot unit:** use `ExecStart=%h/.local/bin/hc server status`, or the verified absolute path of a shared install. Boot services do not search `~/.local/bin`. The full unit is in [multi-user.md](../skills/steer-setup/references/multi-user.md#2-unattended-cold-boot-startup-without-opening-herdr-desktop).
- **Cap heavy jobs** (`systemd-run --user --scope -p MemoryMax=8G -- <command>`), so one build dies instead of every agent.
- **`systemd-oomd`** is not installed on a default Ubuntu Server. Its drop-in helps only where it is active and jobs are capped: see [day-2.md](../skills/steer-setup/references/day-2.md#native-recovery-memory-and-scratch).
- **Pin tools with one updater each.** With mise, set `auto_prune = false`, so an update never deletes the version a live agent runs from.

### 6. Two backups you have restored

| Check | Pass |
| --- | --- |
| `findmnt -no TARGET <backup-mount> && cat <backup-mount>/<known-file>` | both print |
| `systemctl show <backup-unit> -p RequiresMountsFor` (`--user` for a user unit) | names the backup mount |
| `restic -r <repo> snapshots --no-lock --latest 1`, for each repository | a snapshot from the last 36 hours |
| `restic -r <repo> restore latest --no-lock --target <empty-dir> --include <folder>`, then `diff -r <folder> <empty-dir>/<folder>`, for each repository | `diff` prints nothing |
| Open the off-site backup password on your phone with the box off | you can read it |

- **Local drive:** mount it by UUID with `nofail`, so a dead drive cannot stop a boot. Give the backup unit `RequiresMountsFor=<backup-mount>`, so it cannot fill the system disk. Read a known file first: a USB drive that dropped off can still look mounted.
- **Off-site:** a separate encrypted restic repository, with a credential limited to its one bucket.
- **Do not probe with `forget --dry-run`.** It takes an exclusive lock, and a stale one stops the next backup.
- **Back up the live Steer database** with `sqlite_backup.py`, never a plain copy: see [day-2.md](../skills/steer-setup/references/day-2.md#consistent-sqlite-backup-and-restore-proof).
- A list of snapshots is not a restore. Restore from **both** layers before business data depends on them.

### 7. Steer, routes and the phone

| Check | Pass |
| --- | --- |
| `steer doctor --phase <phase>` for `preflight`, `core`, `service`, `expose`, `phone` and `herdr` | `Result: PASS` each time; read every `WARN` |
| `steer doctor --phase alerts --json` | the `alerts.secrets` row reads `pass` |
| `steer doctor --phase phone --test-push` | the notification reaches the phone |
| Answer one test card per workspace from the phone | each reply appears in the right agent's terminal |

### 8. Power, failures and silence

| Check | Pass |
| --- | --- |
| `systemctl --failed --no-legend \| wc -l`, and again with `--user` | `0` and `0` |
| BIOS set to power on after AC loss, then pull the box's plug for 10 seconds | SSH answers with nobody at the keyboard |
| Pull the UPS from the wall | the box reports it is on battery |
| Turn the box off for 20 minutes | an alert arrives from somewhere else |

A box cannot report its own outage. Something with separate power and network has to notice the silence, such as the optional [off-host watchdog](../edge/watchdog/README.md).
