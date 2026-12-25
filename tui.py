"""Single-screen interactive dashboard (standard library only).

Every action is one key press or one mouse click; the screen refreshes live.
"""
import collections
import datetime
import os
import re
import select
import shutil
import signal
import sys
import termios
import textwrap
import threading
import time
import tty

# When run as a script the core module is "__main__"; reuse it.
core = sys.modules["__main__"]
if not hasattr(core, "Limiter"):
    import browser_time_limit as core

SANDBOX_DIR = os.path.expanduser("~/.local/share/browser-time-limit-test")

RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
RED, GREEN, YELLOW, CYAN = "\033[91m", "\033[92m", "\033[93m", "\033[96m"
BUTTON = "\033[48;5;237m\033[97m"
ANSI = re.compile(r"\033\[[0-9;]*m")
MOUSE = re.compile(r"\033\[<(\d+);(\d+);(\d+)([Mm])")
ESCAPE = re.compile(r"\033(\[[0-9;<?]*[A-Za-z~]|O.)")

DIGITS = {
    "0": ("███", "█ █", "█ █", "█ █", "███"), "1": (" █ ", "██ ", " █ ", " █ ", "███"),
    "2": ("███", "  █", "███", "█  ", "███"), "3": ("███", "  █", "███", "  █", "███"),
    "4": ("█ █", "█ █", "███", "  █", "  █"), "5": ("███", "█  ", "███", "  █", "███"),
    "6": ("███", "█  ", "███", "█ █", "███"), "7": ("███", "  █", "  █", "  █", "  █"),
    "8": ("███", "█ █", "███", "█ █", "███"), "9": ("███", "█ █", "███", "  █", "███"),
    ":": (" ", "█", " ", "█", " "),
}

GUIDE = [
    "Open your browser. The timer should start going down.",
    "Close the browser completely. The timer should stop.",
    "Press [t] for 10 seconds left, open the browser and wait.",
    "Close the browser if still open, then open it again.",
    "Press [r] to power off, then [r] again to power on.",
    "Press [n] to jump to the next day. Time refills.",
]


def parse_duration(text):
    """Accept '90' (minutes), '1h30m', '45s', '2m'. Return seconds or None."""
    text = text.strip().lower().replace(" ", "")
    if text.isdigit():
        return int(text) * 60
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", text)
    if not text or not match:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


class Dashboard:
    def __init__(self, store, live):
        self.store, self.live = store, live
        self.events = collections.deque(maxlen=50)
        self.hits = 0  # how many times a browser was (or would be) killed
        self.last_hit = ""
        self.thread = self.stop_event = None
        self.prompt = None  # (label, typed text, callback)
        self.note = ""
        self.buttons = []  # (row, first column, last column, key)
        self.running = True
        self.step = 0
        self.step_memory = {}
        self.anchor = None  # (saved value, browser open, time it was first seen)

    # ----- limiter control -----
    def add_event(self, message):
        if message.startswith(("KILLED", "DRY-RUN")):
            self.hits += 1
            verb = "was killed" if message.startswith("KILLED") else "would be killed (dry-run)"
            self.last_hit = f"browser {verb} at {time.strftime('%H:%M:%S')}"
        self.events.append((time.strftime("%H:%M:%S"), message))

    @property
    def powered(self):
        return self.live or self.thread is not None

    def power_on(self):
        self.stop_event = threading.Event()
        limiter = core.Limiter(self.store, self.add_event)
        self.thread = threading.Thread(target=limiter.run, args=(self.stop_event,), daemon=True)
        self.thread.start()

    def power_off(self):
        if self.thread:
            self.stop_event.set()
            self.thread.join()
            self.thread = None

    # ----- data -----
    def read(self):
        config = self.store.config()
        state = self.store.state()
        quota = config["quota_seconds"]
        left = state["remaining_seconds"] if state else quota
        date = state["date"] if state else datetime.date.today().isoformat()
        browsers = core.find_browsers(set(config["browsers"]))
        names = sorted({(core.process_info(p) or ("browser",))[0] for p in browsers})
        if self.live and core.daemon_running():
            left = self.smooth(left, bool(names), config["save_interval_seconds"])
        return config, left, date, ", ".join(names)

    def smooth(self, saved, is_open, interval):
        """The service saves every few seconds; count down in between."""
        now = time.monotonic()
        if not self.anchor or self.anchor[:2] != (saved, is_open):
            self.anchor = (saved, is_open, now)
        if not is_open:
            return saved
        return max(0.0, saved - min(now - self.anchor[2], interval))

    def set_left(self, seconds):
        with self.store.locked():
            quota = self.store.config()["quota_seconds"]
            state, _ = core.apply_day(self.store.state(), datetime.date.today(), quota)
            seconds = float(min(max(0, seconds), core.MAX_SECONDS))
            core.write_json(self.store.state_path,
                            dict(state, remaining_seconds=seconds))

    def set_config(self, **changes):
        self.store.set_user(**changes)

    # ----- actions -----
    def ask(self, label, callback):
        self.prompt = (label, "", callback)

    def submit_time(self, text):
        value = parse_duration(text)
        if value is None or not core.is_seconds(value):
            self.note = "Invalid time. Examples: 30s, 5m, 1h30m"
        else:
            self.set_left(value)
            self.note = f"Time left set to {core.format_time(value)}"

    def submit_quota(self, text):
        value = parse_duration(text)
        if not value or not core.is_seconds(value):
            self.note = "Invalid quota. Examples: 2h, 90m"
            return
        self.set_config(quota_seconds=value)
        self.set_left(value)
        self.note = f"Quota and time left are now {core.format_time(value)}"

    def submit_real_mode(self, text):
        if text.strip().lower() in ("y", "yes"):
            self.set_config(dry_run=False)
            self.note = "REAL mode: browsers WILL be closed"
        else:
            self.note = "Cancelled, still in dry-run"

    def press(self, key):
        self.note = ""
        if key == "x":
            self.running = False
        elif key == "r" and not self.live:
            if self.powered:
                self.step_memory["before_off"] = self.read()[1]
                self.power_off()
                self.note = "Laptop is OFF. Wait, then press [r]."
            else:
                self.power_on()
                self.step_memory["rebooted"] = True
                self.note = f"Powered on. Time left: {core.format_time(self.read()[1])}"
        elif not self.powered:
            self.note = "Laptop is OFF. Press [r] to power on."
        elif key in ("+", "="):
            self.set_left(self.read()[1] + 60)
        elif key == "-":
            self.set_left(self.read()[1] - 60)
        elif key == "t":
            self.set_left(10)
            self.note = "10 seconds left"
        elif key == "e":
            self.ask("Time left (30s, 5m, 1h30m)", self.submit_time)
        elif key == "u":
            self.ask("Daily quota (2h, 90m)", self.submit_quota)
        elif key == "f":
            self.set_left(self.store.config()["quota_seconds"])
            self.note = "Refilled"
        elif key == "d":
            if self.store.config()["dry_run"]:
                self.ask("Really close browsers? Save your work. (y/n)", self.submit_real_mode)
            else:
                self.set_config(dry_run=True)
                self.note = "Dry-run: nothing will be closed"
        elif key == "n":
            with self.store.locked():
                state = self.store.state()
                if state:
                    yesterday = datetime.date.today() - datetime.timedelta(days=1)
                    core.write_json(self.store.state_path, dict(state, date=yesterday.isoformat()))
            self.step_memory["new_day"] = True
            self.note = "Next day: quota refills"
        elif key == "g" and not self.live:
            self.step, self.step_memory = 0, {}

    def advance_guide(self, left, quota, browser):
        """Tick off the current step when its expected result is observed."""
        if self.live or self.step >= len(GUIDE) or not self.powered:
            return
        memory, now = self.step_memory, time.monotonic()
        memory.setdefault("left", left)
        memory.setdefault("hits", self.hits)
        done = False
        if self.step == 0:
            done = bool(browser) and left < memory["left"]
        elif self.step == 1:
            if browser or memory.get("held") != left:
                memory["held"], memory["since"] = left, now
            done = not browser and now - memory["since"] >= 3
        elif self.step in (2, 3):
            done = self.hits > memory["hits"]
        elif self.step == 4:
            done = memory.get("rebooted", False) and abs(left - memory["before_off"]) < 3
        elif self.step == 5:
            done = memory.get("new_day", False) and left >= quota - 3
        if done:
            self.step += 1
            self.step_memory = {}

    # ----- drawing -----
    def frame(self):
        size = shutil.get_terminal_size()
        width = max(40, min(size.columns - 1, 68))
        tall = size.lines >= 31
        config, left, date, browser = self.read()
        quota = config["quota_seconds"]
        self.advance_guide(left, quota, browser)

        if not self.powered:
            color, status = DIM, "LAPTOP OFF"
        elif self.live and not core.daemon_running():
            color, status = RED, "SERVICE NOT RUNNING - reboot or reinstall"
        elif left <= 0 and self.live and browser and config["dry_run"]:
            color, status = RED, f"TIME IS UP - {browser} would be killed (dry-run)"
        elif left <= 0:
            color, status = RED, f"TIME IS UP - {self.last_hit or 'browser blocked until 00:00'}"
        elif browser:
            color, status = GREEN, f"COUNTING - {browser} is open"
        else:
            color, status = YELLOW, "PAUSED - no browser open"

        if left > 0:
            self.last_hit = ""
        lines = []
        mode = "DRY-RUN" if config["dry_run"] else "REAL"
        title = f" BROWSER TIME LIMIT  {'LIVE' if self.live else 'TEST'}"
        badge = f" {mode} "
        badge_color = "\033[30;103m" if config["dry_run"] else "\033[97;41m"
        lines.append(f"{BOLD}{CYAN}{title}{RESET}"
                     f"{' ' * max(1, width - len(title) - len(badge))}{badge_color}{badge}{RESET}")
        lines.append(f"{DIM}{'─' * width}{RESET}")
        clock = core.format_time(left)
        if tall:
            for row in range(5):
                art = " ".join(DIGITS[char][row] for char in clock)
                lines.append(f"  {color}{art}{RESET}")
            lines.append("")  # keep the digits apart from the bar
        else:
            lines.append(f"  {BOLD}{color}{clock}{RESET} left")
        bar = width - 4
        filled = round(bar * min(1, left / quota)) if quota else 0
        lines.append(f"  {color}{'█' * filled}{RESET}{DIM}{'░' * (bar - filled)}{RESET}")
        lines.append(f"  {BOLD}{color}{status}{RESET}")
        lines.append(f"  {DIM}quota {core.format_time(quota)}   day {date}{RESET}")

        if not self.live:
            lines.append("")
            if self.step < len(GUIDE):
                done = "✓" * self.step + "·" * (len(GUIDE) - self.step)
                lines.append(f" {BOLD}TEST {self.step + 1}/{len(GUIDE)}{RESET}  {GREEN}{done}{RESET}")
                for index, part in enumerate(textwrap.wrap(GUIDE[self.step], width - 4)):
                    lines.append(f"  {CYAN}{'→' if index == 0 else ' '} {part}{RESET}")
            else:
                lines.append(f" {BOLD}{GREEN}✓ ALL {len(GUIDE)} TESTS PASSED{RESET}  ([g] to repeat)")

        lines.append("")
        if self.live:  # the service writes its own log
            lines.append(f"  {DIM}Changes here apply to this laptop right away{RESET}")
        else:
            count = 5 if tall else 2
            recent = list(self.events)[-count:]
            lines.append(f" {BOLD}ACTIVITY{RESET}")
            for stamp, message in recent:
                tint = RED if message.startswith("KILLED") else YELLOW
                lines.append(f"  {DIM}{stamp}{RESET} {tint}{message}{RESET}")
            lines += [f"  {DIM}-{RESET}"] * (count - len(recent))
        if self.prompt:
            lines.append(f" {BOLD}{self.prompt[0]}:{RESET} {self.prompt[1]}█  {DIM}Enter/Esc{RESET}")
        else:
            lines.append(f" {YELLOW}{self.note}{RESET}")

        buttons = [("+", "+1m"), ("-", "-1m"), ("t", "10s left"), ("e", "set time"),
                   ("u", "quota"), ("f", "refill"), ("d", "dry-run"), ("n", "next day")]
        if not self.live:
            buttons += [("r", "power"), ("g", "restart test")]
        buttons.append(("x", "exit"))
        self.buttons, row, column = [], "", 1
        for key, label in buttons:
            text = f" {key} {label} "
            if column + len(text) > width:
                lines.append(row)
                row, column = "", 1
            self.buttons.append((len(lines) + 1, column + 1, column + len(text), key))
            row += f" {BUTTON}{text}{RESET}"
            column += len(text) + 1
        lines.append(row)
        return [clip(line, size.columns - 1) for line in lines[:size.lines]]

    def draw(self):
        screen = "\033[K\r\n".join(self.frame())
        sys.stdout.write(f"\033[H{screen}\033[K\033[J")
        sys.stdout.flush()

    # ----- input -----
    def handle(self, data):
        while data and self.running:
            mouse = MOUSE.match(data)
            if mouse:
                button, column, row, action = mouse.groups()
                if button == "0" and action == "M" and not self.prompt:
                    for line, first, last, key in self.buttons:
                        if int(row) == line and first <= int(column) <= last:
                            self.press(key)
                data = data[mouse.end():]
                continue
            escape = ESCAPE.match(data)
            if escape:  # arrow keys and similar are ignored
                data = data[escape.end():]
                continue
            char, data = data[0], data[1:]
            if not self.prompt:
                self.press(char.lower())
                continue
            label, text, callback = self.prompt
            if char in "\r\n":
                self.prompt = None
                callback(text)
            elif char == "\033":
                self.prompt = None
            elif char in "\x7f\b":
                self.prompt = (label, text[:-1], callback)
            elif char.isprintable() and len(text) < 20:
                self.prompt = (label, text + char, callback)

    def loop(self):
        descriptor = sys.stdin.fileno()
        saved = termios.tcgetattr(descriptor)
        # Alternate screen, hidden cursor, mouse clicks on.
        sys.stdout.write("\033[?1049h\033[?25l\033[?1000h\033[?1006h\033[2J")
        try:
            tty.setcbreak(descriptor)
            while self.running:
                self.draw()
                if select.select([descriptor], [], [], 0.5)[0]:
                    data = os.read(descriptor, 256)
                    if not data:  # the terminal was closed
                        break
                    self.handle(data.decode(errors="ignore"))
        except KeyboardInterrupt:
            pass
        finally:
            termios.tcsetattr(descriptor, termios.TCSADRAIN, saved)
            sys.stdout.write("\033[?1006l\033[?1000l\033[?25h\033[?1049l")
            sys.stdout.flush()


def clip(line, limit):
    """Cut a line to `limit` visible characters, keeping color codes intact."""
    if len(ANSI.sub("", line)) <= limit:
        return line
    result, visible, index = "", 0, 0
    while index < len(line) and visible < limit:
        code = ANSI.match(line, index)
        if code:
            result += code.group()
            index = code.end()
        else:
            result += line[index]
            visible += 1
            index += 1
    return result + RESET


def run(live):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("Run this in an interactive terminal.")
    if live:
        if not os.path.isdir(core.LIVE_STATE_DIR):
            sys.exit("Not installed yet. Run: sudo sh install.sh (or try: browser-time-limit test)")
        store = core.Store(core.LIVE_CONFIG_DIR, core.LIVE_STATE_DIR)
    else:
        os.makedirs(SANDBOX_DIR, exist_ok=True)
        store = core.Store(SANDBOX_DIR, SANDBOX_DIR)
        # Every test session starts clean: time left equals the quota.
        core.write_json(store.config_path, {"save_interval_seconds": 1})
        core.write_json(store.settings_path,
                        {"quota_seconds": core.DEFAULT_CONFIG["quota_seconds"], "dry_run": True})
        core.write_json(store.state_path, core.apply_day(
            None, datetime.date.today(), core.DEFAULT_CONFIG["quota_seconds"])[0])
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    dashboard = Dashboard(store, live)
    if not live:
        dashboard.power_on()
    try:
        dashboard.loop()
    finally:
        dashboard.power_off()
