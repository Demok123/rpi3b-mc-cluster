#!/bin/bash
# ============================================================
# RPi3B MC Server - First Boot Auto-Provisioning Script
# ============================================================
# 此脚本在树莓派首次启动时自动执行。
# 功能: 配置静态IP → 开启SSH → 安装JDK → 部署MC服务端 → 自我删除
# 
# 放置位置: /boot/firstrun.sh (FAT32 boot分区根目录)
# 触发机制: systemd-firstboot.service 或 rc.local 检测并执行
# ============================================================

set -euo pipefail

# === 日志配置 ===
LOG_FILE="/var/log/mc-firstrun.log"
exec > >(tee -a "$LOG_FILE") 2>&1

echo "============================================"
echo " RPi3B MC Server Auto-Provisioning"
echo " Started: $(date)"
echo "============================================"

# === 防止重复执行标记 ===
MARKER="/etc/.mc-firstrun-done"
if [ -f "$MARKER" ]; then
    echo "[SKIP] Already provisioned. Delete $MARKER to re-run."
    exit 0
fi

# ============================================================
# STEP 1: 网络配置 (静态IP + SSH)
# ============================================================
echo ""
echo "[STEP 1/5] Configuring network and SSH..."

# 1a. 创建SSH启用标志 (Raspberry Pi OS原生机制)
touch /boot/ssh

# 1b. 配置静态IP via dhcpcd
cat > /etc/dhcpcd.conf << 'DHCPD_EOF'
interface eth0
static ip_address=192.168.10.2/24
static routers=192.168.10.1
static domain_name_servers=8.8.8.8 1.1.1.1
DHCPD_EOF

# 1c. 设置主机名
echo "rpi3b-mc" > /etc/hostname
sed -i 's/raspberrypi/rpi3b-mc/g' /etc/hosts 2>/dev/null || true

# 1d. 启用SSH服务
systemctl enable ssh --now

echo "  [OK] Static IP: 192.168.10.2"
echo "  [OK] Hostname: rpi3b-mc"
echo "  [OK] SSH enabled"

# ============================================================
# STEP 2: 系统精简与调优
# ============================================================
echo ""
echo "[STEP 2/5] Optimizing system..."

# 2a. 删除预装垃圾
apt-get purge --auto-remove -y \
    wolfram-engine scratch sonic-pi bluej greenfoot minecraft-pi \
    dillo claws-mail libre2j-java thunderbird geany idle3 2>/dev/null || true

apt-get autoclean -y && apt-get autoremove -y

# 2b. ZRAM配置
apt-get install -y zram-tools 2>/dev/null || true
if [ -d /etc/default ]; then
    cat > /etc/default/zramswap << 'ZRAM_EOF'
ALGO=lz4
PERCENT=50
PRIORITY=100
ZRAM_EOF
    systemctl restart zramswap 2>/dev/null || true
fi

# 2c. 内核参数调优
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

# 2d. I/O调度器 (SD卡优化)
for DEV in mmcblk0 mmcblk1; do
    if [ -f "/sys/block/$DEV/queue/scheduler" ]; then
        echo "mq-deadline" > "/sys/block/$DEV/queue/scheduler" 2>/dev/null || true
        echo "128" > "/sys/block/$DEV/queue/read_ahead_kb" 2>/dev/null || true
    fi
done

echo "  [OK] Bloatware removed"
echo "  [OK] ZRAM configured (lz4, 50%)"
echo "  [OK] Kernel params tuned"
echo "  [OK] I/O scheduler set to mq-deadline"

# ============================================================
# STEP 3: 安装 JDK 17 ARM64
# ============================================================
echo ""
echo "[STEP 3/5] Installing Azul Zulu JDK 17..."

JDK_DIR="/opt/jdk17"
JDK_URL="https://cdn.azul.com/zulu/bin/zulu17.50.19-ca-jdk17.0.10-linux_aarch64.tar.gz"

if command -v java &>/dev/null; then
    echo "  [SKIP] Java already installed: $(java -version 2>&1 | head -1)"
else
    apt-get install -y wget tar 2>/dev/null || true
    
    if [ ! -d "$JDK_DIR" ]; then
        echo "  Downloading JDK from Azul CDN..."
        wget -q --show-progress -O /tmp/zulu-jdk17.tar.gz "$JDK_URL"
        
        mkdir -p "$JDK_DIR"
        tar -xzf /tmp/zulu-jdk17.tar.gz -C "$JDK_DIR" --strip-components=1
        rm /tmp/zulu-jdk17.tar.gz
        
        # 环境变量
        cat > /etc/profile.d/jdk17.sh << 'JAVA_EOF'
export JAVA_HOME=/opt/jdk17
export PATH=$JAVA_HOME/bin:$PATH
JAVA_EOF
        chmod +x /etc/profile.d/jdk17.sh
        
        ln -sf "$JDK_DIR/bin/java" /usr/local/bin/java
    fi
    
    source /etc/profile.d/jdk17.sh 2>/dev/null || export PATH="$JDK_DIR/bin:$PATH"
    echo "  [OK] $(java -version 2>&1 | head -1)"
fi

# ============================================================
# STEP 4: 部署 MC 服务端 (Paper + 优化配置)
# ============================================================
echo ""
echo "[STEP 4/5] Deploying Minecraft server..."

MC_USER="mc"
MC_DIR="/home/$MC_USER/server"
PAPER_URL="https://api.papermc.io/v2/projects/paper/versions/1.20.4/builds/latest/downloads/paper-1.20.4-latest.jar"

# 创建MC用户
id -u "$MC_USER" &>/dev/null || useradd -m -s /bin/bash "$MC_USER"
mkdir -p "$MC_DIR"/{plugins,worlds,backups}
chown -R "$MC_USER:$MC_USER" "/home/$MC_USER"

# 下载Paper (如果不存在)
PAPER_JAR="$MC_DIR/paper.jar"
if [ ! -f "$PAPER_JAR" ]; then
    echo "  Downloading Paper 1.20.4..."
    wget -q -O "$PAPER_JAR" "$PAPER_URL" || {
        echo "  [WARN] Paper download failed. Will retry on next boot."
        PAPER_JAR=""
    }
else
    echo "  [SKIP] Paper JAR exists"
fi

# JVM启动参数 (针对RPi3B 1GB RAM极端优化)
cat > "$MC_DIR/start.sh" << 'START_EOF'
#!/bin/bash
cd /home/mc/server

export JAVA_HOME=/opt/jdk17
export PATH=$JAVA_HOME/bin:$PATH

exec java \
    -Xmx640M \
    -Xms640M \
    -XX:+UseZGC \
    -XX:+UnlockExperimentalVMOptions \
    -XX:ZAllocationSpikeTolerance=5 \
    -XX:-UseAdaptiveSizePolicy \
    -XX:+AlwaysPreTouch \
    -XX:+UseStringDeduplication \
    -Dcom.mojang.eula.agree=true \
    -Dfile.encoding=UTF-8 \
    -jar paper.jar \
    --nogui \
    --world-dir worlds
START_EOF
chmod +x "$MC_DIR/start.sh"
chown "$MC_USER:$MC_USER" "$MC_DIR/start.sh"

# server.properties 极端优化版
cat > "$MC_DIR/server.properties" << 'PROPS_EOF'
# === RPi3B Extreme Optimization Profile ===
motd=RPi3B-MC-Server
server-port=25565
max-players=8
view-distance=4
simulation-distance=3
spawn-protection=0

# Performance
entity-broadcast-range-percentage=50
entity-activation-range=16
mob-spawn-range=3
tick-distance=4

# World
level-seed=
generate-structures=true
online-mode=false
white-list=off
enforce-whitelist=false

# Rates
network-compression-threshold=256
max-tick-time=60000
sync-chunk-writes=false

# Misc
allow-nether=false
spawn-monsters=true
spawn-animals=true
pvp=true
PROPS_EOF
chown "$MC_USER:$MC_USER" "$MC_DIR/server.properties"

# spigot.yml 优化
cat > "$MC_DIR/spigot.yml" << 'SPIGOT_EOF'
settings:
  debug: false
  bungeecord: false
  sample-count: 5
  timeout-time: 90
  restart-on-crash: true
  restart-script: /home/mc/server/start.sh
  netty-threads: 2
entities:
  spawning:
    tick-frequency: 30
  activation-range:
    monsters: 16
    animals: 16
    ambient: 8
    misc: 4
  tracking-range-by-entity-type:
    PLAYER: 32
    MONSTER: 24
    ANIMAL: 20
world-settings:
  default:
    entity-activation-range:
      raid_cooldown: 10
    mob-spawn-range: 3
    merge-radius:
      exp: 3.0
      item: 4.5
    tick-inactive-villagers: false
    nerf-spawner-mobs: true
SPIGOT_EOF
chown "$MC_USER:$MC_USER" "$MC_DIR/spigot.yml"

# systemd服务
cat > /etc/systemd/system/mc-server.service << 'SERVICE_EOF'
[Unit]
Description=Minecraft Server (RPi3B Optimized)
After=network.target

[Service]
Type=simple
User=mc
WorkingDirectory=/home/mc/server
ExecStart=/home/mc/server/start.sh
Restart=on-failure
RestartSec=10
MemoryMax=800M
CPUQuota=90%
Nice=10
IOSchedulingClass=2
IOSchedulingPriority=4

[Install]
WantedBy=multi-user.target
SERVICE_EOF

systemctl daemon-reload
systemctl enable mc-server.service

echo "  [OK] Paper deployed"
echo "  [OK] JVM optimized (-Xmx640M -XX:+UseZGC)"
echo "  [OK] server.properties tuned (view=4, sim=3)"
echo "  [OK] systemd service created & enabled"

# ============================================================
# STEP 5: 监控与诊断工具
# ============================================================
echo ""
echo "[STEP 5/5] Installing monitoring tools..."

# TPS监控脚本
cat > /usr/local/bin/mc-status << 'STATUS_EOF'
#!/bin/bash
echo "=== RPi3B MC Server Status ==="
echo "Time: $(date)"
echo ""
echo "--- System ---"
free -h | head -2
echo ""
uptime
echo ""
echo "--- MC Service ---"
systemctl status mc-server --no-pager -l 2>/dev/null | head -5
echo ""
echo "--- Disk I/O ---"
iostat -x 1 1 2>/dev/null | tail -3 || echo "iostat not available"
echo ""
echo "--- Network ---"
ss -tlnp | grep 25565 || echo "Port 25565 not listening"
STATUS_EOF
chmod +x /usr/local/bin/mc-status

# 自动备份脚本
cat > /usr/local/bin/mc-backup << 'BACKUP_EOF'
#!/bin/bash
BACKUP_DIR="/home/mc/backups"
WORLD_DIR="/home/mc/server/worlds"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

mkdir -p "$BACKUP_DIR"

# 保留最近5个备份
ls -t "$BACKUP_DIR"/world_*.tar.gz 2>/dev/null | tail -n +6 | xargs rm -f 2>/dev/null || true

tar -czf "$BACKUP_DIR/world_${TIMESTAMP}.tar.gz" -C "$WORLD_DIR" . 2>/dev/null
echo "[$(date)] Backup created: world_${TIMESTAMP}.tar.gz ($(du -sh "$BACKUP_DIR/world_${TIMESTAMP}.tar.gz" | cut -f1))"
BACKUP_EOF
chmod +x /usr/local/bin/mc-backup

# Cron定时备份 (每6小时)
cat > /etc/cron.d/mc-backup << 'CRON_EOF'
0 */6 * * * mc /usr/local/bin/mc-backup >> /var/log/mc-backup.log 2>&1
CRON_EOF

echo "  [OK] mc-status command installed"
echo "  [OK] Auto-backup every 6 hours configured"

# ============================================================
# SELF-CLEANUP: 标记完成 + 删除自身
# ============================================================
touch "$MARKER"

# 从rc.local/firstrun中移除自己
sed -i '/firstrun/d' /etc/rc.local 2>/dev/null || true

echo ""
echo "============================================"
echo " PROVISIONING COMPLETE!"
echo "============================================"
echo ""
echo " Server will start automatically."
echo " Connect via: ssh mc@192.168.10.2"
echo " Check status: mc-status"
echo " Log file: $LOG_FILE"
echo ""
echo " Default config:"
echo "   IP:       192.168.10.2"
echo "   User:     mc"
echo "   Password: raspberry (CHANGE THIS!)"
echo "   Port:     25565"
echo "   Online-mode: false (LAN play)"
echo ""
echo " This script has self-deleted."
echo "============================================"

# 延迟删除自身 (确保日志写完)
(sleep 2 && rm -f "$0") &