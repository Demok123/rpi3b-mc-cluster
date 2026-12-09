#!/bin/bash
# One-shot health report for the Pi. Runs ON the Pi (feed it to tools/run.sh).
#
#   wsl -d Ubuntu-24.04 bash /mnt/c/.../handoff/tools/run.sh /mnt/c/.../handoff/tools/health.sh
set -u
export LC_ALL=C

echo "===== HOST ====="
hostname; date -Is; uptime
echo "arch: $(uname -m)  kernel: $(uname -r)"

echo
echo "===== SERVICES ====="
for u in pi-wifi playit mcpanel systemd-timesyncd dropbear; do
  printf '%-22s %s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null || echo unknown)"
done

echo
echo "===== RESOURCES ====="
free -m | awk 'NR<=2'
vcgencmd measure_temp 2>/dev/null
vcgencmd get_throttled 2>/dev/null
df -h / | tail -1
echo "load: $(cut -d' ' -f1-3 /proc/loadavg)"

echo
echo "===== NETWORK ====="
ip -4 -br addr show eth0 2>/dev/null
ip -4 -br addr show wlan0 2>/dev/null
ip route | grep -E '^default' || echo "no default route"
iw dev wlan0 link 2>/dev/null | grep -E 'SSID|signal' || true
printf 'internet: '
if ping -c1 -W2 1.1.1.1 >/dev/null 2>&1; then echo "ICMP OK"; else echo "ICMP FAIL"; fi
printf 'https:    '
curl -sS -o /dev/null -m 8 -w '%{http_code}\n' https://deb.debian.org/debian/ 2>/dev/null || echo FAIL

echo
echo "===== PANEL ====="
ss -tlnp 2>/dev/null | grep 8080 || echo "NOT LISTENING"
CODE=$(curl -sS -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:8080/login 2>/dev/null || echo 000)
echo "GET /login -> $CODE"
echo "restarts: $(systemctl show -p NRestarts --value mcpanel.service 2>/dev/null)"

echo
echo "===== TUNNELS (playit) ====="
ss -tlnp 2>/dev/null | grep 25565 || echo "no local listener on 25565 (expected until the reverse tunnel is up)"
tail -n 4 /var/log/playit/playit.log 2>/dev/null | cut -c1-200

echo
echo "===== STORAGE ====="
ls -lh /srv/mc/world 2>/dev/null | head -5 || echo "no world dir"
ls -lh /srv/mc-backups 2>/dev/null | tail -5 || echo "no backups yet"

echo
echo "===== RECENT PANEL LOG ====="
journalctl -u mcpanel -n 5 --no-pager 2>/dev/null | tail -5
