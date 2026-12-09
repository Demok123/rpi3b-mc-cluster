# RPi3B MC Server - Project Handoff Document

> ⚠️ **本文档已过期（2026-12-08 之前的状态）。当前有效的交接在 [`handoff/00_START_HERE.md`](handoff/00_START_HERE.md)。**
> 现状简述：Buildroot 已放弃；放弃后的「Pi OS + Cuberite」方案也已被取代。
> 现在走的是**路线 A**：Pi 只做存储 + 隧道 + 维护面板，真正的 Forge 1.12.2 服务端跑在 PC 上，由反向 SSH 隧道接入。
> Pi 上已经部署好 WiFi 外网、playit 代理、维护面板（见 `handoff/01_STATE.md`）。

**Date:** 2026-12-08  
**Status:** ⚠️ Buildroot approach abandoned, recommending Raspberry Pi OS Lite + Cuberite  
**Target Hardware:** Raspberry Pi 3 Model B (BCM2837, Cortex-A53 @ 1.4GHz, 1GB RAM)

---

## 📋 Executive Summary

This project attempted to build an ultra-lightweight Minecraft server for RPi3B using a custom Buildroot-based OS with distributed computing architecture. After multiple failed attempts at building and booting the custom OS, **the recommendation is to use Raspberry Pi OS Lite (32-bit or 64-bit) + Cuberite**, which provides sufficient performance while being stable and maintainable.

### Key Decisions Made
- ✅ **MC Version:** 1.12.2 (Protocol 340) - best supported by Cuberite
- ✅ **Server Software:** Cuberite (C++ lightweight MC server)
- ❌ **Custom OS:** Buildroot approach failed due to DTB/HDMI/kernel issues
- ✅ **Recommended Alternative:** Raspberry Pi OS Lite + cloud-init automation

---

## 📁 Project Structure

```
rpi3b-mc-server/
├── cuberite-rpi3b/           # Cuberite configuration & plugins
│   ├── config/               # settings.ini, world.ini
│   ├── plugins/              # RPi3BOptimizer.lua
│   └── docker/               # Docker build files (ARM64 cross-compile)
├── auto-provision/           # First-boot provisioning scripts
│   ├── scripts/firstrun-v2.sh    # Main deployment script
│   └── config/                   # Network configs
├── docs/                     # Architecture & resource documentation
│   ├── ARCHITECTURE.md       # Two-tier preprocessing design (v1.2)
│   ├── RESOURCE_BUDGET.md    # RPi3B resource audit
│   └── DEPLOYMENT_STATUS.md  # Current deployment status
├── preprocessor/             # Rust preprocessing engine (29 tests passing)
│   └── src/                  # Pipeline, storage, cache management
├── maintenance-agent/        # Rust self-healing daemon
│   └── src/                  # Health checks, watchdog, recovery
├── protocol-frontend/        # Rust MC protocol frontend (BLOCKED - API mismatch)
├── buildroot-os/             # Buildroot custom OS (ABANDONED)
│   ├── configs/rpi3b_mc_defconfig
│   ├── board/post-build/     # Post-build scripts
│   └── scripts/              # Docker build scripts
└── output/                   # Build artifacts (sdcard.img files)
```

---

## ✅ What Works

### 1. Cuberite Configuration
- **Location:** `cuberite-rpi3b/config/`
- **Files:**
  - `settings.ini` - Server settings (GeneratorType=Default, MaxPlayers=8)
- **Status:** ✅ Tested in Docker, port 25565 reachable

### 2. World Configuration  
- **Location:** `cuberite-rpi3b/config/world.ini`
- **Optimizations:**
  - MaxMobs=30 (reduced from default 100+)
  - Spawn rates reduced to 0.3x
  - Fire spread disabled
  - Fluid flow rate=2 (slower for performance)
- **Status:** ✅ Configured for RPi3B constraints

### 3. Lua Plugin
- **Location:** `cuberite-rpi3b/plugins/RPi3BOptimizer.lua`
- **Features:**
  - TPS monitoring
  - Memory watchdog
  - Auto-backup every 6 hours
  - Player block validation
- **Status:** ✅ Syntax validated

### 4. First-Boot Provisioning Script
- **Location:** `auto-provision/scripts/firstrun-v2.sh`
- **Functions:**
  - Static IP configuration (192.168.10.2/24)
  - SSH enablement
  - ZRAM setup (lz4 compression, 50% RAM)
  - Sysctl tuning (vm.swappiness=10, etc.)
  - I/O scheduler optimization (mq-deadline)
  - Cuberite installation from /boot/mc-server/
  - playit.gg tunnel installation
- **Status:** ✅ Bash syntax validated, shellcheck clean

### 5. Preprocessor Engine (Rust)
- **Location:** `preprocessor/src/`
- **Components:**
  - Pipeline deduplication → filtering → aggregation
  - ZSTD compression (level 3)
  - HMAC-SHA256 signing
  - SQLite WAL mode storage
  - Three-tier cache (Active/Hot/Cold)
  - BatchWriter async background thread
- **Tests:** ✅ 29/29 unit tests passing on x86_64 native
- **ARM64 Status:** ❌ Cross-compilation blocked (musl/glibc issues)

### 6. Maintenance Agent (Rust)
- **Location:** `maintenance-agent/src/`
- **Features:**
  - Service monitoring with exponential backoff restart
  - Hardware watchdog feeding (/dev/watchdog0)
  - Memory/disk/temperature checks
  - Safe shutdown sequence on overheating
- **Status:** ✅ Compiles clean on x86_64 native
- **ARM64 Status:** ❌ Cross-compilation blocked

---

## ❌ What Doesn't Work / Was Abandoned

### 1. Buildroot Custom OS (ABANDONED)
**Reason for abandonment:**
- DTB file mismatch causing "no signal" on HDMI
- Kernel not booting to user space
- Multiple rebuild attempts failed
- Debugging cost exceeded benefits

**What was built:**
- ✅ Buildroot 2024.05.3 defconfig applies successfully
- ✅ ARM64 cross-compilation toolchain verified
- ✅ Kernel config fragment written (deep trim)
- ✅ BusyBox minimal config
- ❌ **Final sdcard.img never booted on real hardware**

**Lessons learned:**
- Buildroot is NOT suitable for beginners or small projects
- DTB matching requires exact hardware model identification
- HDMI initialization needs specific kernel drivers
- Docker container limitations prevent proper testing

### 2. ARM64 Rust Cross-Compilation (BLOCKED)
**Issues:**
- `aarch64-linux-musl-gcc` not available in Ubuntu repos
- Zig linker doesn't work with cc-rs
- glibc static linking fails
- rusqlite bundled C compilation needs target-specific compiler

**Workaround:** Use Cuberite pre-built binary instead of custom Rust frontend

### 3. Protocol Frontend Crate (BLOCKED)
**Issue:** ghast-protocol API mismatch (28 compile errors)  
**Workaround:** Use Cuberite as protocol frontend

---

## 📊 Performance Estimates

### Raspberry Pi OS Lite + Cuberite (RECOMMENDED)
| Metric | Value | Notes |
|--------|-------|-------|
| **Idle RAM** | ~450-500 MB | After boot |
| **Cuberite Available** | ~350 MB | Sufficient for 2-4 players |
| **TPS Stability** | 18-20 TPS | Smooth gameplay |
| **Boot Time** | 15-25 seconds | Acceptable |
| **SD Card Wear** | Moderate | Standard ext4 journaling |

### Buildroot Custom OS (THEORETICAL - NEVER TESTED)
| Metric | Value | Notes |
|--------|-------|-------|
| **Idle RAM** | ~700-750 MB | +250MB vs Pi OS Lite |
| **Cuberite Available** | ~600 MB | Could support 5-8 players |
| **TPS Stability** | 19-20 TPS | Better due to more RAM |
| **Boot Time** | 5-8 seconds | Much faster |
| **SD Card Wear** | Low | tmpfs overlay reduces writes by ~80% |

**Reality check:** The theoretical Buildroot advantages were never realized because the OS wouldn't boot.

---

## 🎯 Recommended Path Forward

### Option A: Raspberry Pi OS Lite + Cuberite (RECOMMENDED) ✅

**Why:**
1. Officially supported by Raspberry Pi Foundation
2. Stable and well-documented
3. Easy to troubleshoot
4. Already have deployment scripts ready
5. Sufficient performance for 2-4 players

**Steps:**
1. Download [Raspberry Pi OS Lite](https://www.raspberrypi.com/software/operating-systems/)
2. Flash with Raspberry Pi Imager (enable SSH, set credentials)
3. Copy `auto-provision/scripts/firstrun-v2.sh` to boot partition
4. Copy `cuberite-rpi3b/` contents to `/boot/mc-server/`
5. Insert TF card, power on RPi3B
6. Wait 2-3 minutes for first-boot configuration
7. Connect via SSH: `ssh mc@192.168.10.2`

**Expected outcome:** Working MC 1.12.2 server with playit.gg tunnel

### Option B: Docker RPi3 Emulation (FOR TESTING) 🧪

**Use case:** Test configurations before deploying to physical hardware

**Setup:**
```bash
docker run -it --rm --name rpi3-test --privileged -p 25565:25565 dokmic/docker-rpi:latest
```

**Benefits:**
- No physical hardware needed
- Fast iteration cycle
- Easy debugging (can exec into container)
- Can snapshot/restore state

### Option C: Buildroot Custom OS (NOT RECOMMENDED) ❌

**Only if you have:**
- Extensive embedded Linux experience
- Physical RPi3B with serial console access
- Time to debug DTB/HDMI issues
- Need for extreme optimization (<5s boot, <150MB RAM)

**Current status:** Multiple failed attempts, no working image produced

---

## 🔧 Files Ready for Deployment

### For Option A (Pi OS Lite):
1. **`auto-provision/scripts/firstrun-v2.sh`** - First-boot automation
2. **`cuberite-rpi3b/config/settings.ini`** - Server configuration
3. **`cuberite-rpi3b/config/world.ini`** - World optimization
4. **`cuberite-rpi3b/plugins/RPi3BOptimizer.lua`** - Monitoring plugin
5. **Cuberite ARM64 binary** - Download from [cuberite.org](https://download.cuberite.org/linux-aarch64/Cuberite.tar.gz)

### For Testing:
1. **Dockerfile** in `cuberite-rpi3b/docker/` - ARM64 build environment
2. **Test scripts** in various phase directories

---

## 📝 Known Issues & Limitations

### 1. Cuberite Protocol Limitation
- **Issue:** Only supports MC 1.8-1.12.2 (Protocol 335-340)
- **Impact:** Cannot connect with newer Minecraft clients
- **Workaround:** Players must use MC 1.12.2 client

### 2. RPi3B Hardware Limitations
- **RAM:** 1GB total, ~960MB usable after GPU reservation
- **CPU:** 4× Cortex-A53 @ 1.4GHz (slow by modern standards)
- **Storage:** SD card I/O is slow (~5MB/s sequential)
- **Network:** 100Mbps Ethernet (shared with USB)

### 3. playit.gg Dependency
- **Requirement:** Free account needed for tunnel
- **Limitation:** Free tier has bandwidth limits
- **Alternative:** Tailscale/WireGuard for private networks

### 4. No Distributed Computing Implementation
- **Original vision:** Players' clients do main computation
- **Reality:** Cuberite runs everything server-side
- **Future work:** Would need custom protocol frontend + client mod

---

## 🚀 Quick Start Guide (Option A)

### Prerequisites
- Raspberry Pi 3 Model B
- TF card (16GB+ recommended)
- Ethernet cable
- PC with SD card reader

### Steps

1. **Download Raspberry Pi OS Lite**
   ```bash
   # From https://www.raspberrypi.com/software/operating-systems/
   wget https://downloads.raspberrypi.com/raspios_lite_armhf_latest
   ```

2. **Flash to TF Card**
   - Use [Raspberry Pi Imager](https://www.raspberrypi.com/software/)
   - Select "Raspberry Pi OS Lite (32-bit)"
   - Configure: hostname=`rpi3b-mc`, enable SSH, set username/password

3. **Copy Deployment Files**
   ```bash
   # Mount TF card boot partition
   mount /dev/sdX1 /mnt
   
   # Copy files
   cp auto-provision/scripts/firstrun-v2.sh /mnt/
   cp -r cuberite-rpi3b /mnt/mc-server/
   
   # Create ssh file to enable SSH
   touch /mnt/ssh
   
   umount /mnt
   ```

4. **Insert TF Card & Power On**
   - Insert TF card into RPi3B
   - Connect ethernet cable (PC should be 192.168.10.1/24)
   - Power on RPi3B
   - Wait 2-3 minutes for first-boot configuration

5. **Connect via SSH**
   ```bash
   ssh mc@192.168.10.2
   ```

6. **Verify MC Server**
   ```bash
   # Check Cuberite status
   systemctl status cuberite
   
   # View logs
   journalctl -u cuberite -f
   
   # Test connection from MC client
   # Server address: 192.168.10.2:25565 (local) or playit.gg tunnel address
   ```

---

## 📚 Documentation References

- **Architecture Design:** `docs/ARCHITECTURE.md` (v1.2)
- **Resource Budget:** `docs/RESOURCE_BUDGET.md`
- **Deployment Status:** `docs/DEPLOYMENT_STATUS.md`
- **Cuberite Docs:** https://cuberite.org/Documentation
- **playit.gg Docs:** https://playit.gg/help/

---

## ⚠️ Critical Warnings

1. **DO NOT attempt Buildroot without embedded Linux experience** - Too many pitfalls
2. **ALWAYS test in Docker first** before writing to TF card
3. **KEEP BACKUP of working configuration** before making changes
4. **MONITOR TEMPERATURE** - RPi3B can overheat under sustained load
5. **USE QUALIFIED POWER SUPPLY** - Undervoltage causes random crashes

---

## 🤝 Handoff Checklist

Before handing off this project:

- [x] All source code committed to workspace
- [x] Documentation updated (ARCHITECTURE.md, RESOURCE_BUDGET.md)
- [x] Deployment scripts validated (bash -n, shellcheck)
- [x] Configuration files tested in Docker
- [ ] **Physical hardware testing NOT DONE** ← USER MUST DO THIS
- [ ] **MC client connection test NOT DONE** ← USER MUST DO THIS

### User Action Required:
1. Choose deployment option (A, B, or C)
2. Follow Quick Start Guide above
3. Test with actual MC 1.12.2 client
4. Report any issues encountered

---

## 📞 Support Resources

- **Raspberry Pi Forums:** https://forums.raspberrypi.com/
- **Cuberite Discord:** https://discord.gg/cuberite
- **playit.gg Support:** https://playit.gg/help/
- **This Project's Docs:** See `docs/` directory

---

**Final Note:** This project represents a learning experience in embedded Linux, Minecraft server optimization, and distributed computing architecture. While the original vision of ultra-lightweight Buildroot OS wasn't achieved, the groundwork (configuration, scripts, documentation) remains valuable for future iterations using more pragmatic approaches.

**Recommended next step:** Use Option A (Pi OS Lite + Cuberite) to get a working server running ASAP, then iterate on optimizations once baseline is established.

---

*Document generated by DSH Agent on 2026-12-08*  
*Project status: HANDED OFF - User action required for physical deployment*