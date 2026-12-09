//! Health monitoring loop: checks services, resources, and triggers recovery.

use crate::config::{Config, ServiceConfig, CheckMethod};
use crate::recovery;
use anyhow::Result;
use std::collections::HashMap;
use std::time::{Duration, Instant};
use tracing::{info, warn, error};

/// Tracks restart state per service for exponential backoff.
#[derive(Debug)]
struct ServiceState {
    consecutive_failures: u32,
    last_restart: Option<Instant>,
    total_restarts: u64,
}

impl Default for ServiceState {
    fn default() -> Self {
        Self {
            consecutive_failures: 0,
            last_restart: None,
            total_restarts: 0,
        }
    }
}

/// Main health monitoring loop. Runs forever until fatal error or clean shutdown.
pub async fn monitor_loop(cfg: &Config) -> Result<()> {
    let mut service_states: HashMap<String, ServiceState> = HashMap::new();
    let interval = Duration::from_secs(cfg.health_check_interval_secs);

    // Initialize log directory
    std::fs::create_dir_all(&cfg.log_dir)?;

    loop {
        tokio::time::sleep(interval).await;

        // --- Check each monitored service ---
        for svc in &cfg.monitored_services {
            let state = service_states.entry(svc.name.clone()).or_default();

            match check_service(svc).await {
                Ok(true) => {
                    if state.consecutive_failures > 0 {
                        info!("[{}] Recovered after {} failures", svc.name, state.consecutive_failures);
                    }
                    state.consecutive_failures = 0;
                }
                Ok(false) => {
                    state.consecutive_failures += 1;
                    warn!("[{}] Health check FAILED (consecutive: {})", 
                        svc.name, state.consecutive_failures);

                    // Apply exponential backoff before restarting
                    let delay = cfg.restart_base_delay_secs * 2u64.saturating_pow(state.consecutive_failures - 1);
                    
                    if state.consecutive_failures >= cfg.max_restart_attempts {
                        error!("[{}] Exceeded max restart attempts ({})", 
                            svc.name, cfg.max_restart_attempts);
                        
                        if svc.critical {
                            error!("[{}] is CRITICAL — attempting emergency recovery", svc.name);
                            recovery::emergency_recovery(svc, cfg).await?;
                        }
                        
                        state.consecutive_failures = 0; // Reset after emergency attempt
                        continue;
                    }

                    info!("[{}] Waiting {}s before restart attempt #{}", 
                        svc.name, delay, state.consecutive_failures);
                    tokio::time::sleep(Duration::from_secs(delay)).await;

                    recovery::restart_service(svc, cfg).await?;
                    state.total_restarts += 1;
                    state.last_restart = Some(Instant::now());
                }
                Err(e) => {
                    error!("[{}] Health check error: {:?}", svc.name, e);
                    // Don't count check errors as service failures
                }
            }
        }

        // --- Resource checks ---
        check_memory(cfg).await?;
        check_disk(cfg).await?;
        check_temperature(cfg).await?;

        // --- Network tunnel checks ---
        if cfg.tailscale_check_enabled {
            check_tailscale().await;
        }
        if cfg.playit_check_enabled {
            check_playit().await;
        }
    }
}

/// Check if a service is alive. Returns Ok(true) if healthy, Ok(false) if down.
async fn check_service(svc: &ServiceConfig) -> Result<bool> {
    match svc.check_method {
        CheckMethod::Systemd => {
            let output = tokio::process::Command::new("systemctl")
                .args(["is-active", "--quiet", &svc.target])
                .output()
                .await?;
            // Exit code 0 = active, non-zero = inactive/failed
            Ok(output.status.code() == Some(0))
        }
        CheckMethod::Process => {
            let output = tokio::process::Command::new("pidof")
                .arg(&svc.target)
                .output()
                .await?;
            Ok(output.status.code() == Some(0))
        }
        CheckMethod::Port => {
            // Try to connect to the port
            let port = svc.target.parse::<u16>()?;
            match tokio::net::TcpStream::connect(("127.0.0.1", port)).await {
                Ok(_) => Ok(true),
                Err(_) => Ok(false),
            }
        }
    }
}

/// Check memory usage against thresholds.
async fn check_memory(cfg: &Config) -> Result<()> {
    let output = tokio::process::Command::new("free")
        .args(["-m"])
        .output()
        .await?;

    let stdout = String::from_utf8_lossy(&output.stdout);
    
    // Parse "Mem:" line: total used free shared buff/cache available
    for line in stdout.lines() {
        if line.starts_with("Mem:") {
            let fields: Vec<&str> = line.split_whitespace().collect();
            if fields.len() >= 3 {
                let used_mb: u32 = fields[2].parse().unwrap_or(0);

                if used_mb > cfg.memory_critical_mb {
                    warn!("MEMORY CRITICAL: {}MB / threshold {}MB — triggering cleanup", 
                        used_mb, cfg.memory_critical_mb);
                    recovery::emergency_memory_cleanup(cfg).await?;
                } else if used_mb > cfg.memory_warning_mb {
                    warn!("Memory warning: {}MB / threshold {}MB", 
                        used_mb, cfg.memory_warning_mb);
                }
            }
            break;
        }
    }

    Ok(())
}

/// Check disk usage and rotate logs if needed.
async fn check_disk(cfg: &Config) -> Result<()> {
    let output = tokio::process::Command::new("df")
        .args(["--output=pcent", "/"])
        .output()
        .await?;

    let stdout = String::from_utf8_lossy(&output.stdout);
    // Parse percentage like " 74%"
    if let Some(pct_str) = stdout.lines().nth(1).map(|s| s.trim().strip_suffix('%')).flatten() {
        let pct: u8 = pct_str.trim().parse().unwrap_or(0);

        if pct > cfg.disk_usage_critical_pct {
            error!("DISK CRITICAL: {}% used — aggressive cleanup", pct);
            recovery::aggressive_disk_cleanup(cfg).await?;
        } else if pct > cfg.disk_usage_warning_pct {
            warn!("Disk warning: {}% used — rotating logs", pct);
            recovery::rotate_logs(cfg).await?;
        }
    }

    Ok(())
}

/// Check CPU temperature and throttle/shutdown if overheating.
async fn check_temperature(cfg: &Config) -> Result<()> {
    // Read from vcgencmd (Raspberry Pi specific) or thermal zone
    let output = tokio::process::Command::new("vcgencmd")
        .args(["measure_temp"])
        .output()
        .await;

    let temp = match output {
        Ok(o) => {
            let s = String::from_utf8_lossy(&o.stdout);
            // Format: "temp=52.8'C"
            s.trim_start_matches("temp=")
                .trim_end_matches("'C")
                .parse::<f32>()
                .ok()
        }
        Err(_) => {
            // Fallback: read thermal zone directly
            std::fs::read_to_string("/sys/class/thermal/thermal_zone0/temp")
                .ok()
                .and_then(|s| s.trim().parse::<f32>().ok())
                .map(|v| v / 1000.0)
        }
    };

    if let Some(temp) = temp {
        if temp > cfg.temp_shutdown_celsius {
            error!("TEMP SHUTDOWN: {:.1}°C — initiating safe shutdown", temp);
            recovery::safe_shutdown(cfg).await?;
        } else if temp > cfg.temp_throttle_celsius {
            warn!("TEMP THROTTLE: {:.1}°C — reducing MC server load", temp);
            recovery::throttle_server(cfg).await?;
        }
    }

    Ok(())
}

/// Quick check if Tailscale is connected.
async fn check_tailscale() {
    let output = tokio::process::Command::new("tailscale")
        .args(["status", "--peers=false"])
        .output()
        .await;

    match output {
        Ok(o) => {
            let s = String::from_utf8_lossy(&o.stdout);
            if !s.contains("100.") && !s.contains("active") {
                warn!("Tailscale appears disconnected");
            }
        }
        Err(_) => {
            // Tailscale not installed — skip silently
        }
    }
}

/// Quick check if playit.gg tunnel is alive by checking its port.
async fn check_playit() {
    match tokio::net::TcpStream::connect(("127.0.0.1", 25565)).await {
        Ok(_) => {} // MC port reachable through tunnel
        Err(_) => {
            warn!("playit.gg tunnel may be down (port 25565 unreachable locally)");
        }
    }
}