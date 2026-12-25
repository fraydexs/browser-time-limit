#!/bin/sh
# Install browser-time-limit. systemd, runit, sysVinit and dinit get a native service.
# Other init systems (s6-rc, s6-66) are covered by a cron job.
# Use --dry-run to install without ever closing a browser.
set -eu

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required." >&2; exit 1; }

dry_run=false
case "${1:-}" in
    "") ;;
    --dry-run) dry_run=true ;;
    *) echo "Unknown option: $1 (only --dry-run)" >&2; exit 1 ;;
esac

src=$(cd "$(dirname "$0")" && pwd)
install -d -m 755 /usr/local/lib/browser-time-limit /usr/local/bin /etc/browser-time-limit
install -d -m 755 /var/lib/browser-time-limit  # only root may change the time
install -m 755 "$src/browser_time_limit.py" /usr/local/lib/browser-time-limit/browser_time_limit.py
install -m 644 "$src/tui.py" /usr/local/lib/browser-time-limit/tui.py
ln -sf /usr/local/lib/browser-time-limit/browser_time_limit.py /usr/local/bin/browser-time-limit

# Keep existing settings on reinstall.
settings=/var/lib/browser-time-limit/settings.json
if [ ! -f "$settings" ]; then
    printf '{\n  "quota_seconds": 7200,\n  "dry_run": %s\n}\n' "$dry_run" > "$settings"
    chmod 644 "$settings"
elif [ "$dry_run" = true ]; then
    echo "Existing settings kept: press [d] in 'browser-time-limit' to switch to dry-run." >&2
fi

# Lock down files left by an older version that every user could edit.
for file in settings.json state.json state.lock; do
    path="/var/lib/browser-time-limit/$file"
    if [ -f "$path" ] && [ ! -L "$path" ]; then
        chown root:root "$path"
        chmod 644 "$path"
    fi
done

if [ -d /run/systemd/system ]; then
    cat > /etc/systemd/system/browser-time-limit.service <<'UNIT'
[Unit]
Description=Daily browser time limit

[Service]
ExecStart=/usr/local/bin/browser-time-limit daemon
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
    systemctl enable browser-time-limit
    systemctl restart browser-time-limit
    echo "Installed (systemd)."
    exit 0
fi

installed=""
if [ -d /etc/sv ]; then
    install -d /etc/sv/browser-time-limit/log /var/log/browser-time-limit
    printf '#!/bin/sh\nexec /usr/local/bin/browser-time-limit daemon 2>&1\n' > /etc/sv/browser-time-limit/run
    printf '#!/bin/sh\nexec svlogd -tt /var/log/browser-time-limit\n' > /etc/sv/browser-time-limit/log/run
    chmod 755 /etc/sv/browser-time-limit/run /etc/sv/browser-time-limit/log/run
    for dir in /etc/service /etc/runit/runsvdir/default; do
        if [ -d "$dir" ]; then
            ln -sfn /etc/sv/browser-time-limit "$dir/browser-time-limit"
            case "$installed" in *runit*) ;; *) installed="$installed runit" ;; esac
        fi
    done
fi

if [ -d /etc/init.d ] && command -v update-rc.d >/dev/null; then
    cat > /etc/init.d/browser-time-limit <<'INIT'
#!/bin/sh
### BEGIN INIT INFO
# Provides:          browser-time-limit
# Required-Start:    $local_fs
# Required-Stop:     $local_fs
# Default-Start:     2 3 4 5
# Default-Stop:      0 1 6
# Short-Description: Daily browser time limit
### END INIT INFO
PIDFILE=/run/browser-time-limit.pid
case "$1" in
    start)
        start-stop-daemon --start --background --make-pidfile --pidfile $PIDFILE \
            --startas /usr/local/bin/browser-time-limit -- daemon ;;
    stop)
        start-stop-daemon --stop --retry 5 --oknodo --pidfile $PIDFILE && rm -f $PIDFILE ;;
    restart) "$0" stop; "$0" start ;;
    *) echo "Usage: $0 {start|stop|restart}"; exit 1 ;;
esac
INIT
    chmod 755 /etc/init.d/browser-time-limit
    update-rc.d browser-time-limit defaults
    installed="$installed sysvinit"
fi

if [ -d /etc/dinit.d ]; then
    install -d /var/log/browser-time-limit /etc/dinit.d/boot.d
    cat > /etc/dinit.d/browser-time-limit <<'DINIT'
type = process
command = /usr/local/bin/browser-time-limit daemon
logfile = /var/log/browser-time-limit/dinit.log
restart = true
smooth-recovery = true
DINIT
    ln -sfn ../browser-time-limit /etc/dinit.d/boot.d/browser-time-limit
    installed="$installed dinit"
fi

# Fallback for any init system that runs cron. It starts the daemon only when
# the lock is free, so it never runs next to a native service.
if [ -d /etc/cron.d ]; then
    install -d /var/log/browser-time-limit
    cat > /etc/cron.d/browser-time-limit <<'CRON'
* * * * * root flock -n /run/browser-time-limit.lock true && /usr/local/bin/browser-time-limit daemon >> /var/log/browser-time-limit/cron.log 2>&1
CRON
    chmod 644 /etc/cron.d/browser-time-limit
    installed="$installed cron-fallback"
fi

[ -n "$installed" ] || { echo "No supported init system or cron found." >&2; exit 1; }
echo "Installed for:$installed. Reboot to start the service."
