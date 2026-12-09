//! Recovery actions: restart services, clean memory/disk, throttle, shutdown.
//! Each function is idempotent and safe to call repeatedly.

use crate::config::{Config, ServiceConfig};
use anyhow::Result;
use tracing::{info, warn, error};

/// Restart a monitored service using its configured method.
pub async fn restart_service(svc: &ServiceConfig, cfg: &Config) -> Result<()> {
    info!("[{}] Attempting restart...", svc.name);

    if !svc.restart_command.is_empty() {
        // Custom restart command (e.g., for non-systemd processes)
        let status = tokio::process::Command::new("sh")
            .args(["-c", &svc.restart_command])
            .status()
            .await?;

        if status.success() {
            info!("[{}] Restart command succeeded", svc.name);
        } else {
            error!("[{}] Restart command failed with {:?}", svc.name, status.code());
        }
    } else {
        // Default: systemctl restart
        let status = tokio::process::Command::new("systemctl")
            .args(["restart", &svc.target])
            .status()
            .await?;

        if status.success() {
            info!("[{}] systemctl restart succeeded", svc.name);
        } else {
            error!("[{}] systemctl restart failed", svc.name);
        }
    }

    Ok(())
}

/// Emergency recovery when max restart attempts exceeded.
/// Tries progressively more aggressive measures.
pub async fn emergency_recovery(svc: &ServiceConfig, cfg: &Config) -> Result<()> {
    error!("[{}] EMERGENCY RECOVERY initiated", svc.name);

    // Step 1: Force kill any zombie processes
    info!("[{}] Killing zombie processes...", svc.name);
    let _ = tokio::process::Command::new("pkill")
        .args(["-9", "-f", &svc.target])
        .status()
        .await;

    tokio::time::sleep(std::time::Duration::from_secs(2)).await;

    // Step 2: Try restart again
    restart_service(svc, cfg).await?;

    tokio::time::sleep(std::time::Duration::from_secs(5)).await;

    // Step 3: Verify it came back up
    let output = tokio::process::Command::new("systemctl")
        .args(["is-active", "--quiet", &svc.target])
        .output()
        .await?;

    if output.status.code() == Some(0) {
        info!("[{}] Emergency recovery SUCCESSFUL", svc.name);
    } else {
        error!("[{}] Emergency recovery FAILED — service still down", svc.name);
        
        // Step 4: If critical and still down, try full system reboot as last resort
        if svc.critical {
            warn!("[{}] Attempting full system reboot as last resort...", svc.name);
            safe_reboot().await?;
        }
    }

    Ok(())
}

/// Emergency memory cleanup: drop caches and force GC.
pub async fn emergency_memory_cleanup(cfg: &Config) -> Result<()> {
    warn!("Executing emergency memory cleanup...");

    // Drop page cache, dentries, and inodes
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "echo 3 > /proc/sys/vm/drop_caches"])
        .status()
        .await;

    // Sync to ensure dirty pages are written
    let _ = tokio::process::Command::new("sync").status().await;

    // If preprocessor is running, send SIGUSR1 to trigger its internal GC
    let _ = tokio::process::Command::new("pkill")
        .args(["-USR1", "preprocessor"])
        .status()
        .await;

    info!("Memory cleanup complete");
    Ok(())
}

/// Aggressive disk cleanup: remove old logs, temp files, backup rotation.
pub async fn aggressive_disk_cleanup(cfg: &Config) -> Result<()> {
    error!("Executing aggressive disk cleanup...");

    // Remove maintenance agent's own old logs (keep last 3)
    let _ = tokio::process::Command::new("sh")
        .args(["-c", &format!(
            "ls -t {}/*.log 2>/dev/null | tail -n +4 | xargs rm -f",
            cfg.log_dir
        )])
        .status()
        .await;

    // Clean /tmp
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "rm -rf /tmp/* 2>/dev/null"])
        .status()
        .await;

    // Rotate MC server logs (keep last 7 days)
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "find /home/mc/server/logs -name '*.log' -mtime +7 -delete 2>/dev/null"])
        .status()
        .await;

    // Trim SQLite WAL if too large
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "[ -f /home/mc/server/worlds.db-wal ] && sqlite3 /home/mc/server/worlds.db 'PRAGMA wal_checkpoint(TRUNCATE);'"])
        .status()
        .await;

    info!("Aggressive disk cleanup complete");
    Ok(())
}

/// Rotate log files when disk usage is high.
pub async fn rotate_logs(cfg: &Config) -> Result<()> {
    info!("Rotating logs...");

    let max_size = cfg.max_log_size_mb * 1024 * 1024;

    // Use logrotate if available, otherwise manual rotation
    let has_logrotate = tokio::process::Command::new("which")
        .arg("logrotate")
        .output()
        .await
        .map(|o| o.status.code() == Some(0))
        .unwrap_or(false);

    if has_logrotate {
        let _ = tokio::process::Command::new("logrotate")
            .args(["-f", "/etc/logrotate.d/rpi3b-mc"])
            .status()
            .await;
    } else {
        // Manual: rename current log with timestamp, create new empty one
        let _ = tokio::process::Command::new("sh")
            .args(["-c", &format!(
                "for f in {}/*.log; do \
                    [ -f \"$f\" ] && [ $(stat -c%s \"$f\") -gt {} ] && \
                    mv \"$f\" \"${{f%.log}}_$(date +%%Y%%m%%d_%%H%%M%%S).log\" && \
                    touch \"$f\"; \
                done",
                cfg.log_dir, max_size
            )])
            .status()
            .await;
    }

    Ok(())
}

/// Throttle MC server when CPU is overheating.
/// Reduces view-distance and entity spawn rates via Cuberite console command.
pub async fn throttle_server(cfg: &Config) -> Result<()> {
    warn!("Throttling MC server due to high temperature...");

    // Send console commands to reduce load
    // Cuberite supports sending commands via stdin or RCON
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "echo 'view-distance 3' | nc -q1 localhost 25566 || true"])
        .status()
        .await;

    let _ = tokio::process::Command::new("sh")
        .args(["-c", "echo 'mob-spawn-range 2' | nc -q1 localhost 25566 || true"])
        .status()
        .await;

    info!("Server throttled (view=3, spawn=2)");
    Ok(())
}

/// Safe shutdown: notify players, save world, power off.
pub async fn safe_shutdown(cfg: &Config) -> Result<()> {
    error!("Initiating SAFE SHUTDOWN due to critical temperature!");

    // 1. Broadcast warning to all players
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "echo 'say Server overheating! Shutting down in 30s...' | nc -q1 localhost 25566 || true"])
        .status()
        .await;

    // 2. Wait for players to disconnect or timeout
    tokio::time::sleep(std::time::Duration::from_secs(30)).await;

    // 3. Save all worlds
    let _ = tokio::process::Command::new("sh")
        .args(["-c", "echo 'save-on' | nc -q1 localhost 25566; echo 'save-all' | nc -q1 localhost 25566 || true"])
        .status()
        .await;

    tokio::time::sleep(std::time::Duration::from_secs(5)).await;

    // 4. Stop services cleanly
    for svc in &cfg.monitored_services {
        let _ = tokio::process::Command::new("systemctl")
            .args(["stop", &svc.target])
            .status()
            .await;
    }

    // 5. Sync filesystem and power off
    let _ = tokio::process::Command::new("sync").status().await;
    let _ = tokio::process::Command::new("shutdown")
        .args(["-h", "now"])
        .status()
        .await;

    Ok(())
}

/// Full system reboot (last resort).
async fn safe_reboot() -> Result<()> {
    warn!("Executing emergency system reboot...");

    // Sync first to minimize data loss
    let _ = tokio::process::Command::new("sync").status().await;

    tokio::process::Command::new("reboot")
        .status()
        .await?;

    Ok(())
}