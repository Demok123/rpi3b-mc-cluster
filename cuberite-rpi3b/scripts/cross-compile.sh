#!/bin/bash
# ============================================================
# Cuberite ARM64 Cross-Compilation Script for RPi3B
# Runs inside Docker container (ubuntu:22.04 + aarch64 toolchain)
# Output: /build/output/cuberite-rpi3b.tar.gz
# ============================================================

set -euo pipefail

CUBERITE_VERSION="MASTER"
OUTPUT_DIR="/build/output"
SRC_DIR="/build/src"
BUILD_DIR="/build/build"

echo "╔══════════════════════════════════════════════╗"
echo "║  Cuberite ARM64 Cross-Compiler for RPi3B    ║"
echo "║  Target: Cortex-A53 / aarch64-linux-gnu     ║"
echo "╚══════════════════════════════════════════════╝"

# === Step 1: Clone Cuberite source ===
echo "[1/5] Cloning Cuberite source..."
mkdir -p "$SRC_DIR" "$BUILD_DIR" "$OUTPUT_DIR"

if [ ! -d "$SRC_DIR/cuberite" ]; then
    git clone --depth 1 --recursive https://github.com/cuberite/cuberite.git "$SRC_DIR/cuberite"
else
    echo "  [SKIP] Source already exists, pulling latest..."
    cd "$SRC_DIR/cuberite" && git pull --ff-only || true
fi

cd "$SRC_DIR/cuberite"

# === Step 2: Configure CMake for ARM64 cross-compilation ===
echo "[2/5] Configuring CMake for aarch64 cross-compilation..."

# RPi3B-specific optimization flags (from Gentoo Pi wiki + Cuberite forum)
# NOTE: Do NOT use -fno-exceptions — jsoncpp and other deps need exception support
CROSS_CFLAGS="-march=armv8-a+crc -mtune=cortex-a53 -O2 -pipe -ftree-vectorize"
CROSS_CXXFLAGS="$CROSS_CFLAGS"

cmake . \
    -DCMAKE_BUILD_TYPE=RELEASE \
    -DCMAKE_SYSTEM_NAME=Linux \
    -DCMAKE_SYSTEM_PROCESSOR=aarch64 \
    -DCMAKE_C_COMPILER=aarch64-linux-gnu-gcc \
    -DCMAKE_CXX_COMPILER=aarch64-linux-gnu-g++ \
    -DCMAKE_C_FLAGS="$CROSS_CFLAGS" \
    -DCMAKE_CXX_FLAGS="$CROSS_CXXFLAGS" \
    -DCMAKE_INSTALL_PREFIX=/usr \
    -DSELF_TEST=OFF \
    -DSTATIC=OFF \
    -DBUILD_TOOLS=OFF \
    2>&1 | tee "$BUILD_DIR/cmake.log"

echo "  [OK] CMake configured"

# === Step 3: Compile ===
echo "[3/5] Compiling Cuberite (this takes 10-30 minutes)..."
make -j$(nproc) 2>&1 | tee "$BUILD_DIR/build.log"

# Verify binary architecture
FILE_INFO=$(file src/Cuberite)
echo "  Binary info: $FILE_INFO"

if echo "$FILE_INFO" | grep -q "ARM aarch64"; then
    echo "  [OK] Binary is ARM64!"
else
    echo "  [ERROR] Binary is NOT ARM64! Check cross-compiler setup."
    exit 1
fi

# === Step 4: Package ===
echo "[4/5] Packaging for deployment..."

PACK_DIR="$BUILD_DIR/package"
rm -rf "$PACK_DIR"
mkdir -p "$PACK_DIR"/{bin,webadmin,plugins,worlds,config}

# Copy binary
cp src/Cuberite "$PACK_DIR/bin/"
strip "$PACK_DIR/bin/Cuberite"  # Strip debug symbols to save space

# Copy webadmin if exists
if [ -d "WebAdmin" ]; then
    cp -r WebAdmin/* "$PACK_DIR/webadmin/" 2>/dev/null || true
fi

# Copy default config templates
cp -r MCServer "$PACK_DIR/config/" 2>/dev/null || true

# Create tarball
cd "$BUILD_DIR"
tar -czf "$OUTPUT_DIR/cuberite-rpi3b.tar.gz" package/

SIZE=$(du -sh "$OUTPUT_DIR/cuberite-rpi3b.tar.gz" | cut -f1)
echo "  [OK] Package created: cuberite-rpi3b.tar.gz ($SIZE)"

# === Step 5: Generate checksums ===
echo "[5/5] Generating checksums..."
cd "$OUTPUT_DIR"
sha256sum cuberite-rpi3b.tar.gz > cuberite-rpi3b.tar.gz.sha256
md5sum cuberite-rpi3b.tar.gz > cuberite-rpi3b.tar.gz.md5

echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║           CROSS-COMPILATION COMPLETE! 🎉     ║"
echo "╠══════════════════════════════════════════════╣"
echo "║  Output: $OUTPUT_DIR/cuberite-rpi3b.tar.gz"
echo "║  Size:   $SIZE"
echo "║  SHA256: $(cat cuberite-rpi3b.tar.gz.sha256 | cut -c1-32)..."
echo "╚══════════════════════════════════════════════╝"