//! Configuration for the maintenance agent.
//! Loaded from /etc/rpi3b-maintenance.toml with sensible defaults for RPi3B.

use serde::{Deserialize, Serialize};
use std::path::Path;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    /// How often to run health checks (seconds)
    pub health_check_interval_secs: u64,

    /// Maximum consecutive restart attempts before giving up and alerting
    pub max_restart_attempts: u32,

    /// Base delay between restarts (doubles each attempt, exponential backoff)
    pub restart_base_delay_secs: u64,

    /// Services to monitor and auto-restart
    pub monitored_services: Vec<ServiceConfig>,

    /// Memory threshold (MB used) that triggers emergency cleanup
    pub memory_warning_mb: u32,
    pub memory_critical_mb: u32,

    /// Disk usage percentage that triggers log rotation / warning
    pub disk_usage_warning_pct: u8,
    pub disk_usage_critical_pct: u8,

    /// CPU temperature threshold (Celsius) that triggers throttle
    pub temp_throttle_celsius: f32,
    pub temp_shutdown_celsius: f32,

    /// Hardware watchdog device path (e.g., /dev/watchdog0)
    pub watchdog_device: String,

    /// Watchdog timeout in seconds (must be > health_check_interval * 2)
    pub watchdog_timeout_secs: u64,

    /// Log directory for maintenance agent logs
    pub log_dir: String,

    /// Maximum log file size before rotation (MB)
    pub max_log_size_mb: u32,

    /// Enable OTA update checking (requires network)
    pub enable_ota_updates: bool,

    /// URL to check for updates (returns JSON with version + download URL)
    pub ota_update_url: String,

    /// Tailscale status check enabled
    pub tailscale_check_enabled: bool,

    /// playit.gg tunnel health check enabled  
    pub playit_check_enabled: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ServiceConfig {
    /// Service name (matches systemd unit or process name)
    pub name: String,

    /// How to check if it's alive: "systemd", "process", "port"
    pub check_method: CheckMethod,

    /// For systemd: unit name. For process: binary name. For port: port number.
    pub target: String,

    /// Command to restart the service (empty = use systemctl restart)
    #[serde(default)]
    pub restart_command: String,

    /// Whether this service is critical (agent exits if it can't be recovered)
    pub critical: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CheckMethod {
    Systemd,
    Process,
    Port,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            health_check_interval_secs: 10,
            max_restart_attempts: 5,
            restart_base_delay_secs: 5,
            monitored_services: vec![
                ServiceConfig {
                    name: "mc-server".into(),
                    check_method: CheckMethod::Systemd,
                    target: "cuberite.service".into(),
                    restart_command: String::new(),
                    critical: true,
                },
                ServiceConfig {
                    name: "preprocessor".into(),
                    check_method: CheckMethod::Process,
                    target: "preprocessor".into(),
                    restart_command: "/home/mc/server/preprocessor &".into(),
                    critical: false,
                },
                ServiceConfig {
                    name: "playit".into(),
                    check_method: CheckMethod::Systemd,
                    target: "playit.service".into(),
                    restart_command: String::new(),
                    critical: false,
                },
            ],
            memory_warning_mb: 700,
            memory_critical_mb: 850,
            disk_usage_warning_pct: 80,
            disk_usage_critical_pct: 95,
            temp_throttle_celsius: 70.0,
            temp_shutdown_celsius: 85.0,
            watchdog_device: "/dev/watchdog0".into(),
            watchdog_timeout_secs: 30,
            log_dir: "/var/log/rpi3b-maintenance".into(),
            max_log_size_mb: 10,
            enable_ota_updates: false,
            ota_update_url: String::new(),
            tailscale_check_enabled: true,
            playit_check_enabled: true,
        }
    }
}

impl Config {
    /// Load config from file, falling back to defaults for missing fields.
    pub fn load() -> anyhow::Result<Self> {
        let paths = [
            "/etc/rpi3b-maintenance.toml",
            "./rpi3b-maintenance.toml",
        ];

        for path in &paths {
            if Path::new(path).exists() {
                let content = std::fs::read_to_string(path)?;
                let cfg: Config = toml::from_str(&content)?;
                tracing::info!("Loaded config from {}", path);
                return Ok(cfg);
            }
        }

        tracing::warn!("No config file found, using defaults");
        Ok(Self::default())
    }
}