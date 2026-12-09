# ============================================================
# Cuberite ARM64 Cross-Compilation Environment for RPi3B
# Target: aarch64-linux-gnu (Cortex-A53, 1GB RAM)
# Build on: any x86_64 Linux/Docker host
# ============================================================

FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV CROSS_COMPILE=aarch64-linux-gnu-

# Step 1: Add arm64 architecture FIRST, then configure sources
RUN dpkg --add-architecture arm64 && \
    sed -i 's/^deb /deb [arch=amd64] /' /etc/apt/sources.list && \
    echo "deb [arch=arm64] http://ports.ubuntu.com/ubuntu-ports/ jammy main restricted universe multiverse" >> /etc/apt/sources.list && \
    echo "deb [arch=arm64] http://ports.ubuntu.com/ubuntu-ports/ jammy-updates main restricted universe multiverse" >> /etc/apt/sources.list && \
    echo "deb [arch=arm64] http://ports.ubuntu.com/ubuntu-ports/ jammy-security main restricted universe multiverse" >> /etc/apt/sources.list

# Step 2: Update and install ALL packages (cross-compiler + arm64 libs + python3 for mbedtls)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc-aarch64-linux-gnu \
    g++-aarch64-linux-gnu \
    cmake \
    make \
    git \
    wget \
    ca-certificates \
    python3 \
    libssl-dev:arm64 \
    zlib1g-dev:arm64 \
    libsqlite3-dev:arm64 \
    lua5.3:arm64 \
    liblua5.3-dev:arm64 \
    pkg-config:arm64 \
    && rm -rf /var/lib/apt/lists/*

# Step 3: Set cross-compiler defaults
RUN update-alternatives --set aarch64-linux-gnu-gcc /usr/bin/aarch64-linux-gnu-gcc 2>/dev/null || true && \
    update-alternatives --set aarch64-linux-gnu-g++ /usr/bin/aarch64-linux-gnu-g++ 2>/dev/null || true

WORKDIR /build

# Copy build script (context is project root, so path includes docker/)
COPY scripts/cross-compile.sh /build/cross-compile.sh
RUN chmod +x /build/cross-compile.sh

CMD ["/build/cross-compile.sh"]