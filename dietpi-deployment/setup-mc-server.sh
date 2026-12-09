#!/bin/bash
# ============================================================
# DietPi First-Boot Setup Script for RPi3B MC Server
# This script runs automatically on first boot via dietpi.txt
# ============================================================

set -euo pipefail

LOG_FILE="/var/log/mc-server-setup.log"
exec > >(tee -a "$LOG_FILE") 2>&1

echo "========================================"
echo "  RPi3B MC Server Setup"
echo "  $(date)"
echo "========================================"
echo ""

# === Step 1: Update System ===
echo "[1/8] Updating system packages..."
apt-get update -qq
apt-get upgrade -y -qq

# === Step 2: Install Dependencies ===
echo "[2/8] Installing dependencies..."
apt-get install -y -qq \
    curl wget git \
    sqlite3 \
    zstd \
    htop \
    tmux \
    nano \
    ca-certificates

# === Step 3: Create MC User ===
echo "[3/8] Creating mc user..."
if ! id -u mc >/dev/null 2>&1; then
    useradd -m -s /bin/bash -G sudo mc
    echo "mc:raspberry" | chpasswd
    echo "✓ User 'mc' created with password 'raspberry'"
else
    echo "✓ User 'mc' already exists"
fi

# === Step 4: Download Cuberite ARM64 Binary ===
echo "[4/8] Downloading Cuberite..."
mkdir -p /opt/cuberite
cd /opt/cuberite

if [ ! -f Cuberite ]; then
    wget -q https://download.cuberite.org/linux-aarch64/Cuberite.tar.gz -O cuberite.tar.gz
    tar xzf cuberite.tar.gz
    rm cuberite.tar.gz
    chmod +x Cuberite
    echo "✓ Cuberite downloaded and extracted"
else
    echo "✓ Cuberite already exists"
fi

# === Step 5: Copy Configuration Files ===
echo "[5/8] Copying configuration files..."
if [ -d /boot/mc-server ]; then
    cp -r /boot/mc-server/config/* /opt/cuberite/ 2>/dev/null || true
    cp -r /boot/mc-server/plugins/* /opt/cuberite/Plugins/ 2>/dev/null || true
    echo "✓ Configuration files copied from /boot/mc-server/"
else
    echo "⚠ /boot/mc-server/ not found, using default config"
fi

# Set proper ownership
chown -R mc:mc /opt/cuberite

# === Step 6: Create systemd Service ===
echo "[6/8] Creating systemd service..."
cat > /etc/systemd/system/cuberite.service << 'EOF'
[Unit]
Description=Cuberite Minecraft Server
After=network.target

[Service]
Type=simple
User=mc
Group=mc
WorkingDirectory=/opt/cuberite
ExecStart=/opt/cuberite/Cuberite
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal

# Resource limits
MemoryMax=500M
CPUQuota=80%

# Security
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/opt/cuberite /home/mc

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable cuberite.service
echo "✓ Cuberite systemd service created and enabled"

# === Step 7: Install playit.gg Tunnel ===
echo "[7/8] Installing playit.gg tunnel agent..."
cd /usr/local/bin

if [ ! -f playit ]; then
    wget -q https://github.com/playit-cloud/playit-agent/releases/latest/download/playit-linux-aarch64 -O playit
    chmod +x playit
    echo "✓ playit.gg agent installed"
else
    echo "✓ playit.gg already installed"
fi

# Create playit config directory
mkdir -p /etc/playit
cat > /etc/playit/config.toml << 'EOF'
# playit.gg configuration
# Tunnel will be configured after first run via web interface
tunnel_type = "tcp"
local_ip = "127.0.0.1"
local_port = 25565
bind_address = "0.0.0.0"
EOF

echo "✓ playit.gg config created"

# === Step 8: Optimize System for MC Server ===
echo "[8/8] Optimizing system settings..."

# Sysctl tuning
cat > /etc/sysctl.d/99-mc-server.conf << 'EOF'
# Memory management
vm.swappiness = 10
vm.vfs_cache_pressure = 50
vm.dirty_ratio = 20
vm.dirty_background_ratio = 5
vm.overcommit_memory = 1

# Network optimization
net.core.rmem_max = 4194304
net.core.wmem_max = 4194304
net.ipv4.tcp_rmem = 4096 65536 4194304
net.ipv4.tcp_wmem = 4096 65536 4194304
net.core.netdev_max_backlog = 5000
EOF

sysctl -p /etc/sysctl.d/99-mc-server.conf >/dev/null 2>&1 || true

# I/O scheduler optimization
for DEV in /sys/block/mmcblk*/queue/scheduler; do
    if [ -f "$DEV" ]; then
        echo "mq-deadline" > "$DEV" 2>/dev/null || true
        DIR=$(dirname "$DEV")
        echo "128" > "${DIR}/read_ahead_kb" 2>/dev/null || true
    fi
done

echo "✓ System optimized for MC server"

# === Final Steps ===
echo ""
echo "========================================"
echo "  Setup Complete!"
echo "========================================"
echo ""
echo "Next steps:"
echo "1. Reboot: sudo reboot"
echo "2. After reboot, Cuberite will start automatically"
echo "3. Connect via MC client to: 192.168.10.2:25565"
echo "4. For external access, configure playit.gg:"
echo "   sudo /usr/local/bin/playit"
echo ""
echo "Useful commands:"
echo "  - Check status: systemctl status cuberite"
echo "  - View logs:    journalctl -u cuberite -f"
echo "  - Restart:      sudo systemctl restart cuberite"
echo "  - Change password: passwd mc"
echo ""
echo "Setup log saved to: $LOG_FILE"
echo ""

# Mark setup as complete
touch /var/lib/mc-server-setup-complete

echo "✓ Setup marked as complete"
echo "========================================"