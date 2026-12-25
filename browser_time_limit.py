#!/usr/bin/python3 -S
"""Daily browser time limit for Linux (standard library only).

Usage:
  browser-time-limit          Dashboard of the installed service (asks for sudo)
  browser-time-limit test     Sandbox with guided tests, dry-run ON
  browser-time-limit daemon   Run the limiter (started by the init system, root)
"""
import contextlib
import datetime
import fcntl
import json
import os
import signal
import stat
import sys
import tempfile
import threading
import time

LIVE_CONFIG_DIR = "/etc/browser-time-limit"
LIVE_STATE_DIR = "/var/lib/browser-time-limit"
DAEMON_LOCK = "/run/browser-time-limit.lock"

DEFAULT_CONFIG = {
    "quota_seconds": 7200,
    "dry_run": False,
    "save_interval_seconds": 10,
    "grace_seconds": 5,
    "browsers": [
        "firefox", "firefox-esr", "firefox-bin",
        "brave", "brave-browser",
        "chromium", "chromium-browser", "chrome",
        "gtk-pipe-viewer", "pipe-viewer",
    ],
}
# Video players count only while they stream YouTube (gtk-pipe-viewer uses them).
PLAYERS = ("mpv", "vlc", "celluloid")
YOUTUBE_HOSTS = ("youtube.com/", "youtu.be/", "googlevideo.com/")
USER_KEYS = ("quota_seconds", "dry_run")
MAX_SECONDS = 86400
MIN_VALID_YEAR = 2025  # an older year means the hardware clock is broken
MAX_TICK_SECONDS = 5.0  # never charge more than this for a single tick


def write_json(path, data):
    """Atomic write, so a sudden power cut cannot leave a half-written file.

    The temporary file is new and unpredictable, so it never follows a link.
    """
    descriptor, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), 0o644)
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def read_json(path):
    """Read a small regular file; refuse links, pipes and devices."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor) as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            data = json.loads(handle.read(65536))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def is_seconds(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= MAX_SECONDS)


class Store:
    """All files are owned by root and only readable by other users."""

    def __init__(self, config_dir, state_dir):
        self.config_path = os.path.join(config_dir, "config.json")
        self.settings_path = os.path.join(state_dir, "settings.json")
        self.state_path = os.path.join(state_dir, "state.json")
        self.lock_path = os.path.join(state_dir, "state.lock")

    @contextlib.contextmanager
    def locked(self):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            descriptor = os.open(self.lock_path, flags)
        except FileNotFoundError:
            descriptor = os.open(self.lock_path, flags | os.O_CREAT, 0o644)
            os.fchmod(descriptor, 0o644)  # ignore a strict umask
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def config(self):
        config = dict(DEFAULT_CONFIG)
        # The dashboard may only change USER_KEYS (settings.json).
        sources = ((self.config_path, DEFAULT_CONFIG), (self.settings_path, USER_KEYS))
        for path, allowed in sources:
            for key, value in (read_json(path) or {}).items():
                if key not in allowed:
                    continue
                if key == "dry_run":
                    valid = isinstance(value, bool)
                elif key == "browsers":
                    valid = (isinstance(value, list)
                             and all(isinstance(name, str) for name in value))
                else:
                    valid = is_seconds(value)
                if valid:
                    config[key] = value
        return config

    def set_user(self, **changes):
        data = read_json(self.settings_path) or {}
        write_json(self.settings_path, dict(data, **changes))

    def state(self):
        data = read_json(self.state_path)
        try:
            datetime.date.fromisoformat(data["date"])
            remaining = float(data["remaining_seconds"])
        except (TypeError, KeyError, ValueError, OverflowError):
            return None
        if not is_seconds(remaining):
            return None
        data["remaining_seconds"] = remaining
        return data

    def signature(self):
        """Changes whenever the state file is rewritten by anyone."""
        try:
            info = os.lstat(self.state_path)
            return (info.st_ino, info.st_mtime_ns, info.st_size)
        except OSError:
            return None


def apply_day(state, today, quota):
    """Return (state, changed). Refill on a new day or when the quota changes."""
    fresh = {"date": today.isoformat(), "remaining_seconds": float(quota),
             "quota_seconds": quota}
    if state is None:
        return fresh, True
    changed = False
    if today.year >= MIN_VALID_YEAR:
        stored = datetime.date.fromisoformat(state["date"])
        if today > stored:
            if state.get("skipped_date") != today.isoformat():
                return fresh, True
            # The clock was wrong for a while and is now back: same day.
            state = dict(state, date=today.isoformat())
            del state["skipped_date"]
            changed = True
        elif (stored - today).days > 2:
            # The stored date was bogus (clock was far ahead). Adopt the real
            # date without refilling, so the quota does not stay locked.
            skipped = max(stored.isoformat(), str(state.get("skipped_date", "")))
            state = dict(state, date=today.isoformat(), skipped_date=skipped)
            changed = True
    if state.get("quota_seconds") != quota:
        state = dict(state, remaining_seconds=float(quota), quota_seconds=quota)
        changed = True
    return state, changed


def process_info(pid):
    """Return (name, parent_pid) of a live process, or None."""
    try:
        with open(f"/proc/{pid}/stat") as handle:
            line = handle.read()
        # Format: "pid (comm) state ppid ..."; comm may contain spaces.
        comm = line[line.index("(") + 1:line.rindex(")")]
        fields = line[line.rindex(")") + 2:].split()
        if fields[0] in ("Z", "X"):
            return None
    except (OSError, ValueError):
        return None
    try:
        exe = os.readlink(f"/proc/{pid}/exe")
        name = os.path.basename(exe.removesuffix(" (deleted)"))
    except OSError:
        name = comm
    if name.startswith("perl"):  # report the script, not the interpreter
        script = next((a for a in command_line(pid)[1:] if not a.startswith("-")), "")
        name = os.path.basename(script) or name
    return name, int(fields[1])


def command_line(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            return handle.read().decode(errors="replace").split("\0")[:-1]
    except OSError:
        return []


def plays_youtube(pid):
    return any(host in argument for argument in command_line(pid)[1:]
               for host in YOUTUBE_HOSTS)


def find_browsers(names):
    """Return {pid: parent_pid} for every process that uses up the time."""
    found = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            info = process_info(int(entry))
            if info and (info[0] in names
                         or info[0] in PLAYERS and plays_youtube(int(entry))):
                found[int(entry)] = info[1]
    return found


def send_signal(pids, sig):
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


def format_time(seconds):
    seconds = int(seconds + 0.999)
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class Limiter:
    def __init__(self, store, log=print):
        self.store = store
        self.log = log
        self.current = None
        self.signature = None
        self.dirty = False
        self.last_tick = None
        self.last_save = 0.0
        self.term_sent_at = None
        self.reported = False
        self.running = False  # True while a browser is open
        self.closing = ""
        self.save_failed = False

    def save(self):
        self.last_save = time.monotonic()
        try:
            write_json(self.store.state_path, self.current)
        except OSError as error:  # keep counting in memory and retry later
            if not self.save_failed:
                self.log(f"Cannot save state: {error}")
                self.save_failed = True
            return
        self.save_failed = False
        self.signature = self.store.signature()
        self.dirty = False

    def tick(self):
        now = time.monotonic()
        delta = 0.0 if self.last_tick is None else min(now - self.last_tick, MAX_TICK_SECONDS)
        self.last_tick = now
        config = self.store.config()
        procs = find_browsers(set(config["browsers"]))

        with self.store.locked():
            signature = self.store.signature()
            if self.current is None or signature != self.signature:
                self.current = self.store.state()
                self.signature = signature
                self.dirty = False

            self.current, day_changed = apply_day(
                self.current, datetime.date.today(), config["quota_seconds"])
            self.dirty = self.dirty or day_changed

            remaining = self.current["remaining_seconds"]
            just_ran_out = False
            if procs and remaining > 0:
                self.current["remaining_seconds"] = max(0.0, remaining - delta)
                just_ran_out = self.current["remaining_seconds"] == 0
                self.dirty = True

            just_closed = self.running and not procs
            self.running = bool(procs)
            due = now - self.last_save >= config["save_interval_seconds"]
            if self.dirty and (day_changed or just_ran_out or just_closed or due):
                self.save()

        self.enforce(procs, config, now)

    def enforce(self, procs, config, now):
        if self.term_sent_at is not None and not procs:
            self.log(f"KILLED: {self.closing} was closed, time is up")
            self.term_sent_at = None
        if not procs or self.current["remaining_seconds"] > 0:
            self.term_sent_at = None
            self.reported = False
            return
        names = ", ".join(sorted({(process_info(p) or ("browser",))[0] for p in procs}))
        if config["dry_run"]:
            if not self.reported:
                self.log(f"DRY-RUN: time is up, {names} would be killed (left open)")
                self.reported = True
            return
        if self.term_sent_at is None:
            self.closing = names
            # Ask only the main processes, so the session is saved cleanly.
            send_signal([p for p, parent in procs.items() if parent not in procs], signal.SIGTERM)
            self.term_sent_at = now
        elif now - self.term_sent_at >= config["grace_seconds"]:
            send_signal(procs, signal.SIGKILL)

    def run(self, stop):
        while not stop.is_set():
            try:
                self.tick()
            except Exception as error:  # keep the service alive
                self.log(f"Error: {error!r}")
            stop.wait(1)
        if self.dirty:
            with self.store.locked():
                if self.store.signature() == self.signature:
                    self.save()


def daemon_running():
    try:
        with open(DAEMON_LOCK) as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False


def secure_state_dir():
    """Only root may change the time, also after an upgrade from older files."""
    os.chmod(LIVE_STATE_DIR, 0o755)
    for name in ("settings.json", "state.json", "state.lock"):
        path = os.path.join(LIVE_STATE_DIR, name)
        with contextlib.suppress(FileNotFoundError):
            os.chown(path, 0, 0, follow_symlinks=False)
            if not os.path.islink(path):
                os.chmod(path, 0o644)


def require_sudo():
    """Restart the dashboard through sudo. -k asks for the password every time."""
    if os.geteuid() == 0:
        return
    if not os.path.isdir(LIVE_STATE_DIR):
        sys.exit("Not installed yet. Run: sudo sh install.sh (or try: browser-time-limit test)")
    try:
        os.execvp("sudo", ["sudo", "-k", "--", sys.executable, "-S",
                           os.path.realpath(__file__)])
    except FileNotFoundError:
        sys.exit("sudo is not installed. Run this command as root.")


def run_daemon():
    if os.geteuid() != 0:
        sys.exit("The daemon must run as root. Use 'test' for a sandbox.")
    log = lambda message: print(message, flush=True)
    while True:  # some init systems start services before disks are writable
        try:
            os.makedirs(LIVE_STATE_DIR, exist_ok=True)
            secure_state_dir()
            instance = open(DAEMON_LOCK, "w")
            break
        except OSError as error:
            log(f"Waiting for the filesystem: {error}")
            time.sleep(5)
    os.fchmod(instance.fileno(), 0o644)  # the dashboard checks this lock
    # If another daemon already runs, wait here as a standby. Exiting would
    # make runit restart this process every second.
    fcntl.flock(instance, fcntl.LOCK_EX)

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log("browser-time-limit started")
    Limiter(Store(LIVE_CONFIG_DIR, LIVE_STATE_DIR), log).run(stop)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "dashboard"
    if len(sys.argv) > 2 or command not in ("dashboard", "test", "daemon"):
        sys.exit(__doc__.strip())
    if command == "daemon":
        run_daemon()
    else:
        if command == "dashboard":
            require_sudo()
        import tui  # only needed for the interactive screen
        tui.run(live=command == "dashboard")


if __name__ == "__main__":
    main()
