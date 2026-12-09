#!/bin/bash
# ============================================================
# RPi3B MC Server - First Boot Auto-Provisioning Script v2
# ============================================================
# Deploys Cuberite ARM64 + playit.gg tunnel + optimization configs.
# Triggered by Raspberry Pi OS first-boot mechanism via /boot/firstrun.sh
# 
# Placement: Copy to TF card boot partition root as "firstrun.sh"
# Also create empty file named "ssh" in boot partition to enable SSH.
# ============================================================

set -euo pipefail

LOG_FILE="/var/log/mc-firstrun.log"
exec > >(tee -a "$LOG_FILE") 2>&1

echo "============================================"
echo " RPi3B MC Server Auto-Provisioning v2"
echo " Started: $(date)"
echo " Stack: Cuberite ARM64 + playit.gg"
echo "============================================"

# === Prevent re-execution ===
MARKER="/etc/.mc-firstrun-v2-done"
if [ -f "$MARKER" ]; then
    echo "[SKIP] Already provisioned. Delete $MARKER to re-run."
    exit 0
fi

# ============================================================
# STEP 1: Network + SSH Configuration
# ============================================================
echo ""
echo "[STEP 1/5] Configuring network and SSH..."

touch /boot/ssh

cat > /etc/dhcpcd.conf << 'DHCPD_EOF'
interface eth0
static ip_address=192.168.10.2/24
static routers=192.168.10.1
static domain_name_servers=8.8.8.8 1.1.1.1
DHCPD_EOF

echo "rpi3b-mc" > /etc/hostname
sed -i 's/raspberrypi/rpi3b-mc/g' /etc/hosts 2>/dev/null || true
systemctl enable ssh --now

echo "  [OK] Static IP: 192.168.10.2"
echo "  [OK] Hostname: rpi3b-mc"
echo "  [OK] SSH enabled"

# ============================================================
# STEP 2: System Optimization
# ============================================================
echo ""
echo "[STEP 2/5] Optimizing system..."

apt-get purge --auto-remove -y \
    wolfram-engine scratch sonic-pi bluej greenfoot minecraft-pi \
    dillo claws-mail libre2j-java thunderbird geany idle3 2>/dev/null || true
apt-get autoclean -y && apt-get autoremove -y

apt-get install -y zram-tools 2>/dev/null || true
cat > /etc/default/zramswap << 'ZRAM_EOF'
ALGO=lz4
PERCENT=50
PRIORITY=100
ZRAM_EOF
systemctl restart zramswap 2>/dev/null || true

cat > /etc/sysctl.d/99-mc-optimize.conf << 'SYSCTL_EOF'
vm.swappiness = 10
vm.vfs_cache_pressure = 50
vm.dirty_ratio = 20
vm.dirty_background_ratio = 5
vm.overcommit_memory = 1
net.core.rmem_max = 4194304
net.core.wmem_max = 4194304
SYSCTL_EOF
sysctl -p /etc/sysctl.d/99-mc-optimize.conf 2>/dev/null || true

for DEV in mmcblk0 mmcblk1; do
    if [ -f "/sys/block/$DEV/queue/scheduler" ]; then
        echo "mq-deadline" > "/sys/block/$DEV/queue/scheduler" 2>/dev/null || true
        echo "128" > "/sys/block/$DEV/queue/read_ahead_kb" 2>/dev/null || true
    fi
done

echo "  [OK] Bloatware removed, ZRAM configured, I/O tuned"

# ============================================================
# STEP 3: Deploy Cuberite from boot partition
# ============================================================
echo ""
echo "[STEP 3/5] Deploying Cuberite server..."

MC_USER="mc"
MC_DIR="/home/$MC_USER/server"
BOOT_SRC="/boot/mc-server"

id -u "$MC_USER" &>/dev/null || useradd -m -s /bin/bash "$MC_USER"
mkdir -p "$MC_DIR"/{plugins,worlds,backups,logs}

# Copy Cuberite files from boot partition to home directory
if [ -d "$BOOT_SRC" ]; then
    echo "  Copying from $BOOT_SRC..."
    cp -a "$BOOT_SRC/." "$MC_DIR/"
    chmod +x "$MC_DIR/Cuberite"
    chmod +x "$MC_DIR/start.sh" 2>/dev/null || true
    echo "  [OK] Cuberite deployed ($(du -sh "$MC_DIR" | cut -f1))"
else
    echo "  [ERROR] $BOOT_SRC not found! Did you copy mc-server/ to boot partition?"
fi

chown -R "$MC_USER:$MC_USER" "/home/$MC_USER"

# ============================================================
# STEP 4: Install playit.gg Tunnel
# ============================================================
echo ""
echo "[STEP 4/5] Installing playit.gg..."

if [ -f "/boot/install-playit.sh" ]; then
    bash /boot/install-playit.sh
    echo "  [OK] playit.gg installed"
else
    echo "  [WARN] install-playit.sh not found, skipping tunnel setup"
fi

# Copy playit config to server directory
if [ -f "$MC_DIR/playit.toml" ]; then
    mkdir -p /etc/playit
    cp "$MC_DIR/playit.toml" /etc/playit/config.toml
fi

# ============================================================
# STEP 5: Create systemd Services
# ============================================================
echo ""
echo "[STEP 5/5] Creating services..."

# Cuberite service
cat > /etc/systemd/system/cuberite.service << 'SERVICE_EOF'
[Unit]
Description=Cuberite MC Server (RPi3B Optimized)
After=network.target

[Service]
Type=simple
User=mc
WorkingDirectory=/home/mc/server
ExecStart=/home/mc/server/start.sh
Restart=on-failure
RestartSec=10
MemoryMax=500M
Nice=10

[Install]
WantedBy=multi-user.target
SERVICE_EOF

systemctl daemon-reload
systemctl enable cuberite.service

# playit service (if installed)
if command -v /usr/local/bin/playit &>/dev/null; then
    systemctl enable playit.service 2>/dev/null || true
fi

echo "  [OK] cuberite.service created and enabled"

# ============================================================
# SELF-CLEANUP
# ============================================================
touch "$MARKER"
sed -i '/firstrun/d' /etc/rc.local 2>/dev/null || true

echo ""
echo "============================================"
echo " PROVISIONING COMPLETE!"
echo "============================================"
echo ""
echo " Server will start automatically on next boot."
echo " Or start now: sudo systemctl start cuberite"
echo ""
echo " Connect via: ssh mc@192.168.10.2"
echo " MC Client:   connect to 192.168.10.2:25565 (MC 1.12.2)"
echo ""
echo " Public access (playit.gg):"
echo "   journalctl -u playit | grep playit.gg"
echo ""
echo " Log file: $LOG_FILE"
echo "============================================"

(sleep 2 && rm -f "$0") &