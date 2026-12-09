#!/bin/bash
# ============================================================
# playit.gg Agent Installer for RPi3B (ARM64/aarch64)
# Installs and configures playit.gg tunnel for MC server
# 
# Usage: sudo bash install-playit.sh
# After install: systemctl start playit
# Check public address: journalctl -u playit | grep "playit.gg"
# ============================================================

set -euo pipefail

echo "[playit] Detecting architecture..."
ARCH=$(uname -m)

case "$ARCH" in
    aarch64)
        PLAYIT_ARCH="aarch64"
        ;;
    armv7l|armhf)
        PLAYIT_ARCH="armhf"
        ;;
    x86_64)
        PLAYIT_ARCH="amd64"
        ;;
    *)
        echo "[ERROR] Unsupported architecture: $ARCH"
        exit 1
        ;;
esac

echo "[playit] Installing playit.gg agent ($PLAYIT_ARCH)..."

# Download latest playit.gg release for ARM64
PLAYIT_URL="https://github.com/playit-cloud/playit-agent/releases/latest/download/playit-linux-${PLAYIT_ARCH}"

wget -q -O /usr/local/bin/playit "$PLAYIT_URL"
chmod +x /usr/local/bin/playit

# Create config directory
mkdir -p /etc/playit

# Copy our pre-configured tunnel config if available
if [ -f "/home/mc/server/playit.toml" ]; then
    cp /home/mc/server/playit.toml /etc/playit/config.toml
    echo "[playit] Config copied from server directory"
else
    # Create default config
    cat > /etc/playit/config.toml << 'TOML_EOF'
[[tunnels]]
name = "minecraft-rpi3b"
type = "tcp"
local_host = "127.0.0.1"
local_port = 25565
TOML_EOF
    echo "[playit] Default config created"
fi

# Create systemd service (or rc.local fallback for BusyBox)
if command -v systemctl &>/dev/null; then
    cat > /etc/systemd/system/playit.service << 'SERVICE_EOF'
[Unit]
Description=playit.gg Tunnel Agent
After=network.target

[Service]
Type=simple
ExecStart=/usr/local/bin/playit --config /etc/playit/config.toml
Restart=on-failure
RestartSec=5
Nice=15

[Install]
WantedBy=multi-user.target
SERVICE_EOF
    
    systemctl daemon-reload
    systemctl enable playit.service
    echo "[playit] systemd service installed and enabled"
    echo ""
    echo "Start with: sudo systemctl start playit"
    echo "Check address: journalctl -u playit -f | grep playit.gg"
else
    # BusyBox init fallback
    if ! grep -q "playit" /etc/rc.local 2>/dev/null; then
        sed -i '/^exit 0/i /usr/local/bin/playit --config /etc/playit/config.toml &' /etc/rc.local 2>/dev/null || \
        echo "/usr/local/bin/playit --config /etc/playit/config.toml &" >> /etc/rc.local
    fi
    echo "[playit] Added to rc.local (BusyBox init)"
fi

# Verify installation
INSTALLED_VERSION=$(/usr/local/bin/playit --version 2>&1 || echo "unknown")
echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║     playit.gg Installation Complete!         ║"
echo "╠══════════════════════════════════════════════╣"
echo "║  Binary: /usr/local/bin/playit               ║"
echo "║  Config: /etc/playit/config.toml             ║"
echo "║  Version: $INSTALLED_VERSION"
echo "║                                              ║"
echo "║  Start: sudo systemctl start playit          ║"
echo "║  Logs:  journalctl -u playit -f              ║"
echo "║                                              ║"
echo "║  Your public MC address will appear in logs  ║"
echo "║  as something like:                          ║"
echo "║    tcp://abc123.playit.gg:54321              ║"
echo "╚══════════════════════════════════════════════╝"