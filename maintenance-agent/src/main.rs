//! # RPi3B Maintenance Agent
//!
//! Self-healing daemon that monitors and auto-repairs the MC server stack.
//! Runs as a systemd service with higher priority than the MC server itself.
//!
//! ## Responsibilities
//! - Health check loop (MC process, preprocessor, disk, memory, temperature)
//! - Auto-restart failed services with exponential backoff
//! - Hardware watchdog feeding (prevents kernel panic reboot loop)
//! - Log rotation and disk space management
//! - OTA update checking (optional, config-gated)
//! - Panic-safe: if THIS process crashes, systemd restarts it immediately

mod health;
mod recovery;
mod watchdog;
mod config;

use anyhow::Result;
use tracing::{info, error};

#[tokio::main]
async fn main() -> Result<()> {
    // Initialize logging to both file and stdout
    tracing_subscriber::fmt()
        .with_env_filter(
            std::env::var("RUST_LOG")
                .unwrap_or_else(|_| "info,rpi3b_maintenance=debug".to_string())
        )
        .init();

    info!("=== RPi3B Maintenance Agent starting ===");

    // Load configuration
    let cfg = config::Config::load()?;
    info!("Config loaded: check_interval={}s, max_restarts={}", 
        cfg.health_check_interval_secs, cfg.max_restart_attempts);

    // Start hardware watchdog feeder (critical: prevents silent hangs)
    let wdt_handle = tokio::spawn(watchdog::run(cfg.watchdog_device.clone()));

    // Main health check loop
    let result = health::monitor_loop(&cfg).await;

    // Cleanup on exit
    wdt_handle.abort();
    
    match &result {
        Ok(()) => info!("Maintenance agent exiting cleanly"),
        Err(e) => error!("Maintenance agent crashed: {:?}", e),
    }

    result
}