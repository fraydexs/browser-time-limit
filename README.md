# Browser Time Limit

A daily time limit for web browsers on Linux.

- The default limit is 2 hours a day and refills at 00:00.
- Time only runs while a browser is open.
- Turning the computer off neither resets nor uses up the time.
- When the time is up the browser is closed without asking, and it is closed
  again every time it is reopened until the next day.
- Plain Python, no third-party packages.

## Screenshots

The dashboard while a browser is open:

![Dashboard counting down while Firefox ESR is open](docs/dashboard.png)

When the time is up:

![Dashboard showing that the time is up](docs/time-up.png)

The test sandbox with its checklist:

![Test mode with the guided checklist](docs/test-mode.png)

## Requirements

| Needed | Why |
|---|---|
| Python 3.9 or newer | runs the tool, standard library only, nothing to `pip install` |
| `sudo` | installing and opening the dashboard |
| `flock`, `pkill` | used by the cron job and the uninstaller (packages `util-linux` and `procps`) |
| cron | only if you boot with s6-rc or s6-66 |
| `git` | only to clone the repository |

Most systems already have these. If something is missing:

```sh
# antiX, Debian
sudo apt update && sudo apt install python3 sudo git util-linux procps cron

# Arch Linux
sudo pacman -S --needed python sudo git util-linux procps-ng
```

## Installation

1. Get the code.

   ```sh
   git clone https://github.com/fraydexs/browser-time-limit.git
   cd browser-time-limit
   ```

2. Install.

   ```sh
   sudo sh install.sh
   ```

   This closes browsers when the time is up. To only log what would be closed,
   use `sudo sh install.sh --dry-run` on a first install.

3. Reboot.

   ```sh
   sudo reboot
   ```

4. Check that it is running.

   ```sh
   browser-time-limit
   ```

   The top of the screen should show the time left. If it says
   `SERVICE NOT RUNNING`, see [Logs](#logs).

To update later, run `git pull`, then `sudo sh install.sh` and reboot. Your
quota and the time left are kept.

| Init system | How it is started |
|---|---|
| systemd | native service |
| runit | native service |
| sysVinit | init script |
| dinit | native service |
| s6-rc, s6-66 | cron job, starts within a minute of booting |

## Try it without installing

No root needed:

```sh
python3 browser_time_limit.py test
```

This opens a sandbox with a short guided checklist. It starts in dry-run mode,
so nothing gets closed until you switch it off with `d`.

## Changing the time

```sh
browser-time-limit
```

It asks for your sudo password every time. Accounts without sudo cannot change
anything.

| Key | Action |
|---|---|
| `+` / `-` | add or remove one minute |
| `t` | leave 10 seconds |
| `e` | set the time left for today (`30s`, `5m`, `1h30m`) |
| `u` | set the daily quota |
| `f` | refill |
| `d` | toggle dry-run |
| `n` | pretend it is the next day |
| `x` | quit |

The sandbox has two more: `r` simulates a reboot and `g` restarts the checklist.
Keys can also be clicked with the mouse.

## Restoring tabs

The browser is closed by force, so turn on session restore once:

- Firefox: Settings, General, "Open previous windows and tabs"
- Brave: Settings, Get started, On startup, "Continue where you left off"

Private windows cannot be restored.

## What counts

Firefox, Brave, Chromium, Chrome, gtk-pipe-viewer and pipe-viewer. `mpv`, `vlc`
and `celluloid` count only while they are playing a YouTube stream.

To use your own list, create `/etc/browser-time-limit/config.json`. It replaces the
default list, so include everything you want limited. The YouTube player rule
still applies.

```json
{ "browsers": ["firefox-esr", "gtk-pipe-viewer"] }
```

## Logs

| Init system | Log |
|---|---|
| systemd | `journalctl -u browser-time-limit` |
| runit | `/var/log/browser-time-limit/current` |
| dinit | `/var/log/browser-time-limit/dinit.log` |
| cron | `/var/log/browser-time-limit/cron.log` |

If the dashboard says `SERVICE NOT RUNNING`, time is not being counted.

## Uninstall

```sh
sudo sh uninstall.sh
```

## Limitations

- The system clock has to be right.
- Up to 10 seconds of usage can be lost if the power is cut.
- Anyone with sudo can change or remove the limit.
- A browser set to keep running in the background still counts as open.
- Tested with stand-in processes, not yet on a real antiX installation. The
  s6 setups in particular depend on cron running there.
