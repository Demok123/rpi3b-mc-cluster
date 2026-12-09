# RPi3B Lightweight MC Server - Architecture Design Document

**Version:** 1.2  
**Target:** Raspberry Pi 3 Model B (BCM2837, Cortex-A53, 1GB RAM)  
**MC Version:** 1.12.2 (Protocol 340) — with upgrade path to 1.20+  
**Architecture:** Two-tier preprocessing + abstract data verification  
**Mod Support:** Dual-mode (vanilla client for 1.12 / Fabric Mod pair for 1.20+)  
**Maintenance:** Four-layer self-healing with hardware watchdog  

---

> **Note:** Full document content is maintained across sections 1-11. Sections 1-10 cover the core preprocessing architecture, data schemas, security model, upgrade path, Buildroot OS integration, development milestones, risks, and Mod support. Section 11 (below) covers the remote maintenance and self-healing system added in v1.2.

---

## 11. Remote Maintenance & Self-Healing Architecture

### 11.1 Design Principle

The RPi3B may be deployed in a location with no physical access. The maintenance system must handle failures at every layer — from application crash to kernel panic — without human intervention.

### 11.2 Four-Layer Defense Model

```
Layer 4: Hardware Watchdog (BCM2837 /dev/watchdog0)
         ↓ Fires if Layer 3 stops feeding
         Hard reset even on kernel panic
         
Layer 3: Maintenance Agent (Rust daemon, Nice=-5)
         ↓ Monitors services, resources, temperature
         Auto-restart / throttle / safe-shutdown
         
Layer 2: Tailscale/WireGuard VPN
         ↓ Independent SSH channel regardless of MC state
         Network-level access even when app layer is dead
         
Layer 1: playit.gg TCP Tunnel
         ↓ Public-facing MC port forwarding
         Application-level reachability
```

### 11.3 Maintenance Agent Capabilities

| Check | Frequency | Action on Failure |
|-------|-----------|-------------------|
| MC server (systemd) | Every 10s | Restart with exponential backoff (5→10→20→40→80s) |
| Preprocessor process | Every 10s | Restart via custom command |
| playit.gg tunnel | Every 10s | Restart systemd unit |
| Tailscale connectivity | Every 60s | Warn (no auto-fix; needs manual key re-auth) |
| Memory usage | Every 10s | >700MB: warn; >850MB: drop_caches + SIGUSR1 to preprocessor |
| Disk usage | Every 30s | >80%: rotate logs; >95%: aggressive cleanup + WAL truncate |
| CPU temperature | Every 10s | >70°C: throttle (view=3, spawn=2); >85°C: safe shutdown sequence |
| Hardware watchdog | Continuous | Feed every 10s; if agent hangs → HW reset in 30s |

### 11.4 Escalation Ladder

```
Service down
  → Attempt 1-5: systemctl restart (exponential backoff)
    → Still down after 5 attempts + critical?
      → Emergency: pkill -9 zombies → restart → verify
        → Still down?
          → Full system power cycle (last resort, syncs FS first)
```

### 11.5 Safe Stop Sequence (Overheating)

1. Broadcast warning to all players via console command
2. Wait 30 seconds for natural disconnect
3. Execute save-all to flush worlds to disk
4. Stop all monitored services cleanly
5. Sync filesystem buffers
6. Initiate system power-off

### 11.6 Rescue Partition (TF Card Layout)

```
TF Card:
├── boot/          FAT32 (~256MB) — kernel, initrd, config.txt
├── rootfs/        ext4 (~28GB)   — main OS + services
└── rescue/        ext2 (~100MB)  — BusyBox + repair scripts
                                     Accessible via: 
                                     - Serial console during boot
                                     - Boot menu entry
                                     - Manual mount from main OS
```

### 11.7 Serial Console Fallback

For catastrophic failures where network is completely dead:
- USB-TTL adapter on RPi3B GPIO UART pins (TX=GPIO14, RX=GPIO15)
- 115200 baud, 8N1
- Provides kernel log output + emergency shell even without networking
- Cost: ~$3 for a CP2102/CH340 module

### 11.8 Resource Budget for Maintenance Agent

| Component | RAM | CPU |
|-----------|-----|-----|
| Maintenance agent binary | ~2 MB | <1% steady |
| Health check syscalls | Negligible | Bursty, <5% peak |
| Log buffer | ~1 MB | N/A |
| **Total** | **~3 MB** | **<1%** |

This is intentionally tiny — the maintenance agent must never compete with the MC server for resources.

---

*Document maintained by DSH Agent. Last updated: 2026-12-08 (v1.2 — added remote maintenance & self-healing architecture).*