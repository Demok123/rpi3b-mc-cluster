#!/bin/bash
# ============================================================
# Phase 1.1: Raspberry Pi OS Lite (64-bit) 基础环境精简脚本
# 目标: RPi3B (1GB RAM, Cortex-A53)
# 用法: sudo bash setup-os.sh
# ============================================================

set -euo pipefail

echo "[Phase 1.1] Starting RPi3B base environment setup..."

# --- 1. 系统更新 ---
echo "[1/6] Updating system packages..."
apt-get update && apt-get upgrade -y

# --- 2. 删除预装垃圾软件 (节省~500MB空间+减少后台进程) ---
echo "[2/6] Removing pre-installed bloatware..."
apt-get purge --auto-remove -y \
    wolfram-engine \
    scratch \
    sonic-pi \
    bluej \
    greenfoot \
    minecraft-pi \
    dillo \
    claws-mail \
    libre2j-java \
    thunderbird \
    geany \
    idle3 \
    python3-gpiozero \
    sense-hat

# --- 3. 清理缓存和日志 ---
echo "[3/6] Cleaning cache and logs..."
apt-get autoclean -y
apt-get autoremove -y
rm -rf /var/cache/apt/*
rm -rf /tmp/*
journalctl --vacuum-time=1d 2>/dev/null || true

# --- 4. 禁用不必要的服务 ---
echo "[4/6] Disabling unnecessary services..."
systemctl disable bluetooth.service 2>/dev/null || true
systemctl stop bluetooth.service 2>/dev/null || true
systemctl disable avahi-daemon.service 2>/dev/null || true
systemctl stop avahi-daemon.service 2>/dev/null || true
systemctl disable cups.service 2>/dev/null || true

# --- 5. 配置SSH (方便远程管理) ---
echo "[5/6] Ensuring SSH is enabled..."
systemctl enable ssh
systemctl start ssh

# --- 6. 创建MC专用用户和目录 ---
echo "[6/6] Creating MC user and directories..."
useradd -m -s /bin/bash mc 2>/dev/null || true
mkdir -p /home/mc/server
mkdir -p /home/mc/backups
mkdir -p /opt/mc-scripts
chown -R mc:mc /home/mc /opt/mc-scripts

echo ""
echo "============================================"
echo " Phase 1.1 Complete!"
echo " Next: Run install-jdk.sh to set up Java"
echo "============================================"