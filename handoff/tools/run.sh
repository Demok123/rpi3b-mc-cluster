#!/bin/bash
# Run a local shell script on the Pi. Usage:
#   wsl -d Ubuntu-24.04 bash /mnt/c/.../handoff/tools/run.sh /mnt/c/.../script.sh
#
# Tries the Tailscale address first, then the direct ethernet cable. Whichever
# answers is used, so the same command keeps working before and after the
# ethernet cable is unplugged.
set -u

KEY_SRC=/mnt/c/Users/Aa140/.ssh/mcpanel_ed25519
KEY=/root/.ssh/handoff_pi_key
mkdir -p /root/.ssh
if [ ! -f "$KEY" ] || ! cmp -s "$KEY_SRC" "$KEY"; then
  cp "$KEY_SRC" "$KEY"
  chmod 600 "$KEY"
fi

SCRIPT="${1:?usage: run.sh <local-script>}"
HOSTS="${PI_HOSTS:-100.68.210.10 192.168.10.2 100.70.138.90}"

STAGE=/tmp/handoff-pi-script.sh
cp "$SCRIPT" "$STAGE"

for host in $HOSTS; do
  if ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o ConnectTimeout=5 -o BatchMode=yes "root@$host" true 2>/dev/null; then
    echo "# host: $host" >&2
    ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o ConnectTimeout=10 -o ServerAliveInterval=20 "root@$host" 'bash -s' < "$STAGE"
    exit $?
  fi
done

echo "ERROR: Pi unreachable on all of: $HOSTS" >&2
exit 1
