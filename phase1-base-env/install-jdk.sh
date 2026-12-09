#!/bin/bash
# ============================================================
# Phase 1.2: 安装 Azul Zulu JDK 17 ARM64 (针对RPi3B优化)
# 用法: sudo bash install-jdk.sh
# ============================================================

set -euo pipefail

echo "[Phase 1.2] Installing Azul Zulu JDK 17 for ARM64..."

# --- 1. 检测架构 ---
ARCH=$(uname -m)
if [ "$ARCH" != "aarch64" ]; then
    echo "WARNING: Expected aarch64 but got $ARCH"
    echo "This script is designed for 64-bit Raspberry Pi OS."
    read -p "Continue anyway? (y/N): " CONFIRM
    if [ "$CONFIRM" != "y" ]; then exit 1; fi
fi

# --- 2. 下载Azul Zulu JDK 17 ARM64 ---
JDK_VERSION="17.50.19"
JDK_URL="https://cdn.azul.com/zulu/bin/zulu${JDK_VERSION}-ca-jdk17.0.10-linux_aarch64.tar.gz"
INSTALL_DIR="/opt/jdk17"

echo "Downloading Azul Zulu JDK 17 (${JDK_VERSION})..."
wget -q --show-progress -O /tmp/zulu-jdk17.tar.gz "$JDK_URL"

# --- 3. 解压安装 ---
echo "Installing to ${INSTALL_DIR}..."
mkdir -p "$INSTALL_DIR"
tar -xzf /tmp/zulu-jdk17.tar.gz -C "$INSTALL_DIR" --strip-components=1
rm /tmp/zulu-jdk17.tar.gz

# --- 4. 配置环境变量 ---
echo "Configuring environment variables..."
cat > /etc/profile.d/jdk17.sh << 'EOF'
export JAVA_HOME=/opt/jdk17
export PATH=$JAVA_HOME/bin:$PATH
EOF
chmod +x /etc/profile.d/jdk17.sh

# 创建软链接方便使用
ln -sf "$INSTALL_DIR/bin/java" /usr/local/bin/java
ln -sf "$INSTALL_DIR/bin/javac" /usr/local/bin/javac

# --- 5. 验证安装 ---
echo "Verifying installation..."
source /etc/profile.d/jdk17.sh
java -version

# --- 6. 创建MC用户JDK别名 ---
su - mc -c 'echo "export JAVA_HOME=/opt/jdk17" >> ~/.bashrc'
su - mc -c 'echo "export PATH=\$JAVA_HOME/bin:\$PATH" >> ~/.bashrc'

echo ""
echo "============================================"
echo " Phase 1.2 Complete!"
echo " Java: $(java -version 2>&1 | head -1)"
echo " Next: Run tune-memory.sh for memory config"
echo "============================================"