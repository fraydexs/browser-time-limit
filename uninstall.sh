#!/bin/sh
# Remove browser-time-limit completely, including config and saved time.
set -u

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }

# Remove the cron job first, otherwise it starts the daemon again.
rm -f /etc/cron.d/browser-time-limit

if [ -d /run/systemd/system ]; then
    systemctl disable --now browser-time-limit 2>/dev/null
    rm -f /etc/systemd/system/browser-time-limit.service
    systemctl daemon-reload
fi

if [ -d /etc/sv/browser-time-limit ]; then
    command -v sv >/dev/null && sv stop /etc/sv/browser-time-limit 2>/dev/null
    rm -f /etc/service/browser-time-limit /etc/runit/runsvdir/default/browser-time-limit
    rm -rf /etc/sv/browser-time-limit
fi

if [ -f /etc/init.d/browser-time-limit ]; then
    /etc/init.d/browser-time-limit stop >/dev/null 2>&1
    rm -f /etc/init.d/browser-time-limit
    command -v update-rc.d >/dev/null && update-rc.d browser-time-limit remove
fi

if [ -f /etc/dinit.d/browser-time-limit ]; then
    command -v dinitctl >/dev/null && dinitctl stop browser-time-limit >/dev/null 2>&1
    rm -f /etc/dinit.d/boot.d/browser-time-limit /etc/dinit.d/browser-time-limit
fi

# Stop a daemon started by cron.
command -v pkill >/dev/null && pkill -f "/usr/local/bin/browser-time-limit daemon"

rm -f /usr/local/bin/browser-time-limit /run/browser-time-limit.lock
rm -rf /usr/local/lib/browser-time-limit /etc/browser-time-limit /var/lib/browser-time-limit /var/log/browser-time-limit
echo "browser-time-limit removed."
