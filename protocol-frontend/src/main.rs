//! Protocol Frontend binary entry point.
//! 
//! Starts the MC 1.12.2 TCP server and accepts client connections.
//! In standalone mode, runs without preprocessing engine integration
//! (for protocol testing). When integrated, forwards deltas via channel.

use anyhow::Result;
use tracing::{info, error};
use tracing_subscriber::EnvFilter;

use rpi3b_protocol_frontend::{ProtocolServer, ServerConfig};

#[tokio::main]
async fn main() -> Result<()> {
    // Initialize logging
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| EnvFilter::new("info,rpi3b_protocol=debug"))
        )
        .init();

    info!("=== RPi3B Protocol Frontend v0.1 ===");
    info!("MC Version: 1.12.2 (Protocol 340)");
    info!("Mode: Standalone (no preprocessing integration yet)");

    let config = ServerConfig {
        bind_address: "0.0.0.0".to_string(),
        port: 25565,
        motd: "\\u00a7aRPi3B\\u00a77-\\u00a7cMC\\u00a77-Frontend".to_string(),
        max_players: 8,
        view_distance: 4,
        compression_threshold: 256,
    };

    let server = ProtocolServer::new(config);

    // Run until Ctrl+C or error
    tokio::select! {
        result = server.run() => {
            if let Err(e) = result {
                error!("Server error: {:?}", e);
                return Err(e);
            }
        }
        _ = tokio::signal::ctrl_c() => {
            info!("Received SIGINT, shutting down...");
        }
    }

    info!("Frontend stopped.");
    Ok(())
}