# RPi3B MC Server - Deployment Status

**Last Updated:** 2026-12-08  
**TF Card (E:\):** Ready with Cuberite fallback deployment  

## Current TF Card Contents

### Boot Partition (FAT32)
| File | Purpose | Status |
|------|---------|--------|
| `firstrun.sh` | First-boot auto-config (v2 Cuberite) | ✅ Deployed |
| `ssh` | Enables SSH on first boot | ✅ Created |
| `install-playit.sh` | playit.gg tunnel installer | ✅ Deployed |
| `mc-server/` | Cuberite ARM64 + configs + plugins (13MB) | ✅ Deployed |

### Prerequisite
- TF card must have **Raspberry Pi OS Lite (64-bit)** rootfs partition
- If card is empty, flash with Raspberry Pi Imager first, then copy boot files

## Buildroot Custom OS Status

### Completed
- ✅ Buildroot 2024.05.3 defconfig applies successfully in Docker
- ✅ ARM64 cross-compilation toolchain verified (gcc-aarch64-linux-gnu)
- ✅ Config.in / external.mk fixed for v2 (no JDK/Paper dependency)
- ✅ Kernel config fragment written (deep trim: no IPv6/BT/audio/DRM/debug)
- ✅ BusyBox config written (minimal applets only)
- ✅ squashfs + tmpfs overlay post-build script written
- ✅ Preprocessor engine: 29/29 unit tests passing (x86_64 native)
- ✅ Maintenance agent: compiles clean (x86_64 native)

### In Progress
- 🔄 Full Buildroot sdcard.img build running in Docker (~20-60 min)
- ⏳ ARM64 Rust binary cross-compilation blocked by musl/glibc static linking issues
  - **Workaround:** Use Cuberite pre-built binary as MC frontend for now
  - **Future:** Compile Rust binaries natively on RPi3B via firstrun.sh, or resolve cross-compile toolchain

### Blocked Items
| Item | Blocker | Workaround |
|------|---------|------------|
| ARM64 musl static binary | `aarch64-linux-musl-gcc` not in Ubuntu repos | Use glibc target or native compile on RPi3B |
| rusqlite bundled C compilation | cc-rs needs target-specific C compiler | Use system SQLite via pkg-config |
| protocol-frontend crate | ghast-protocol API mismatch (28 errors) | Use Cuberite as protocol frontend |

## Deployment Options Comparison

| Option | OS Size | Boot Time | MC Frontend | Rust Components | Status |
|--------|---------|-----------|-------------|-----------------|--------|
| **A: Buildroot + Cuberite** | ~40MB | <5s | Cuberite ARM64 ✅ | Not included | 🔄 Building |
| **B: Pi OS Lite + firstrun** | ~1.5GB | ~30s | Cuberite ARM64 ✅ | Not included | ✅ Ready on TF card |
| **C: Buildroot + Rust native compile** | ~40MB | <5s | Custom Rust frontend | Compiled on first boot | ⏳ Future |

## Recommended Path

1. **Now:** Use Option B (Pi OS Lite + firstrun.sh) — already deployed to TF card
2. **When Buildroot finishes:** Flash sdcard.img, verify boot, then add Cuberite via firstrun
3. **Future iteration:** Resolve ARM64 cross-compile → include Rust preprocessor in Buildroot image

## Testing Checklist

- [x] Cuberite ARM64 binary runs in Docker (port 25565 reachable)
- [x] firstrun-v2.sh passes bash -n syntax check
- [x] settings.ini GeneratorType fixed (EndIsland → Default)
- [x] playit.gg aarch64 download URL verified (HTTP 200)
- [x] TF card file checksums generated
- [ ] Buildroot sdcard.img builds successfully ← IN PROGRESS
- [ ] Buildroot image boots on real RPi3B ← NEEDS HARDWARE
- [ ] MC 1.12.2 client connects to deployed server ← NEEDS USER