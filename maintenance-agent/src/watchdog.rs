//! Hardware watchdog feeder for BCM2837 (Raspberry Pi 3B).
//! 
//! The RPi3B has a built-in hardware watchdog (/dev/watchdog0) that triggers
//! a hard reset if not fed within the timeout period. This module runs a
//! dedicated async task that feeds the watchdog every few seconds.
//! 
//! If THIS task stops feeding (because the maintenance agent crashed or hung),
//! the hardware watchdog will reboot the entire system automatically.

use anyhow::Result;
use std::os::unix::io::AsRawFd;
use tracing::{info, error, warn};

/// Run the watchdog feeder loop. This should be spawned as a separate tokio task.
pub async fn run(watchdog_device: String) {
    info!("Starting hardware watchdog feeder: {}", watchdog_device);

    // Open the watchdog device
    let file = match std::fs::OpenOptions::new()
        .write(true)
        .open(&watchdog_device)
    {
        Ok(f) => f,
        Err(e) => {
            error!("Cannot open {}: {:?}. Watchdog disabled.", watchdog_device, e);
            error!("System will NOT auto-reboot on hang. Check /dev/watchdog* exists.");
            return;
        }
    };

    let fd = file.as_raw_fd();

    // Set watchdog timeout via ioctl
    // WDIOC_SETTIMEOUT = _IOWR('W', 102, int)
    const WDIOC_SETTIMEOUT: libc::c_ulong = 0x40045706;
    let timeout: libc::c_int = 30; // 30 seconds
    
    unsafe {
        let result = libc::ioctl(fd, WDIOC_SETTIMEOUT, &timeout as *const libc::c_int);
        if result != 0 {
            warn!("Failed to set watchdog timeout. Continuing with default.");
        } else {
            info!("Watchdog timeout set to {}s", timeout);
        }

        // Start the watchdog by writing the magic character 'V'
        let start_char: u8 = b'V';
        let bytes_written = libc::write(fd, &start_char as *const u8 as *const libc::c_void, 1);
        if bytes_written != 1 {
            warn!("Could not send watchdog start magic (may already be running)");
        } else {
            info!("Watchdog STARTED with nowayout mode");
            info!("If this agent crashes/hangs, system will hard-reboot in {}s", timeout);
        }
    }

    // Feed loop: write a space character every 10 seconds
    let feed_interval = std::time::Duration::from_secs(10);
    
    loop {
        tokio::time::sleep(feed_interval).await;

        unsafe {
            let space: u8 = b' '; // Any write resets the watchdog timer
            let result = libc::write(fd, &space as *const u8 as *const libc::c_void, 1);
            
            if result != 1 {
                error!("Watchdog feed FAILED! System may reboot soon.");
                // Don't return — keep trying. If we can't feed, we WANT the reboot.
            }
        }
    }
}