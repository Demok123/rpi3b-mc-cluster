#!/bin/bash
# Push a local file to the Pi, byte-exact, and PROVE it landed.
#
#   wsl -d Ubuntu-24.04 bash /mnt/c/.../handoff/tools/push.sh "C:/local/file" /remote/path
#   (forward slashes recommended: PowerShell strips backslashes when handing
#    args to wsl.exe, which used to make this script silently target a bad path)
#
# Exits non-zero unless the remote sha256 matches the local one.
set -u

KEY_SRC=/mnt/c/Users/Aa140/.ssh/mcpanel_ed25519
KEY=/root/.ssh/handoff_pi_key
mkdir -p /root/.ssh
if [ ! -f "$KEY" ] || ! cmp -s "$KEY_SRC" "$KEY"; then
  cp "$KEY_SRC" "$KEY"
  chmod 600 "$KEY"
fi

SRC="${1:?usage: push.sh <local-path> <remote-path>}"
DST="${2:?usage: push.sh <local-path> <remote-path>}"

# Accept C:\a\b, C:/a/b, and bare /mnt/c/... forms.
if [[ "$SRC" =~ ^([A-Za-z]):[\\/](.*)$ ]]; then
  DRIVE="${BASH_REMATCH[1],,}"
  REST="${BASH_REMATCH[2]//\\//}"
  SRC="/mnt/$DRIVE/$REST"
fi

if [ ! -f "$SRC" ]; then
  echo "PUSH FAILED: source not found: $SRC" >&2
  exit 1
fi

LOCAL_SUM=$(sha256sum "$SRC" | cut -d' ' -f1)

ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o ConnectTimeout=10 -o ServerAliveInterval=20 \
    root@192.168.10.2 "cat > '$DST'" < "$SRC"
RC=$?
if [ $RC -ne 0 ]; then
  echo "PUSH FAILED: ssh/cat returned $RC" >&2
  exit $RC
fi

REMOTE_SUM=$(ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o ConnectTimeout=10 root@192.168.10.2 "sha256sum '$DST' | cut -d' ' -f1" 2>/dev/null)

if [ "$LOCAL_SUM" != "$REMOTE_SUM" ]; then
  echo "PUSH FAILED: checksum mismatch" >&2
  echo "  local : $LOCAL_SUM" >&2
  echo "  remote: ${REMOTE_SUM:-<none>}" >&2
  exit 3
fi

echo "PUSH OK  $(wc -c < "$SRC") bytes  sha256=$LOCAL_SUM  ->  root@192.168.10.2:$DST"
