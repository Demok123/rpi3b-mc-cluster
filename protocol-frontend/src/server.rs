//! TCP server that accepts MC 1.12.2 client connections.
//! 
//! Lifecycle per connection:
//!   Handshake → Login → Play (compress optional) → Disconnect
//! 
//! In Play state, intercepts block change packets and forwards them
//! to the preprocessing engine via a channel.

use anyhow::Result;
use std::sync::{Arc, Mutex};
use tokio::net::{TcpListener, TcpStream};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tracing::{info, warn, error};

use crate::session::ClientSession;
use crate::varint::*;

/// Configuration for the protocol server.
#[derive(Debug, Clone)]
pub struct ServerConfig {
    pub bind_address: String,
    pub port: u16,
    pub motd: String,
    pub max_players: u32,
    pub view_distance: u8,
    /// Whether to enable compression (saves bandwidth but costs CPU)
    pub compression_threshold: i32,
}

impl Default for ServerConfig {
    fn default() -> Self {
        Self {
            bind_address: "0.0.0.0".to_string(),
            port: 25565,
            motd: "RPi3B MC Server".to_string(),
            max_players: 8,
            view_distance: 4,
            compression_threshold: 256,
        }
    }
}

/// The main protocol server.
pub struct ProtocolServer {
    config: ServerConfig,
    /// Shared state accessible by all sessions
    shared_state: Arc<Mutex<SharedState>>,
}

/// State shared across all connected clients.
pub struct SharedState {
    pub connected_players: Vec<PlayerInfo>,
    /// Channel sender for forwarding deltas to preprocessing engine
    // TODO: Add crossbeam/mpsc channel when integrating with preprocessor
}

#[derive(Debug, Clone)]
pub struct PlayerInfo {
    pub uuid: String,
    pub username: String,
    pub position: [f64; 3],
}

impl ProtocolServer {
    pub fn new(config: ServerConfig) -> Self {
        Self {
            config,
            shared_state: Arc::new(Mutex::new(SharedState {
                connected_players: Vec::new(),
            })),
        }
    }

    /// Start the server and accept connections indefinitely.
    pub async fn run(&self) -> Result<()> {
        let addr = format!("{}:{}", self.config.bind_address, self.config.port);
        let listener = TcpListener::bind(&addr).await?;
        
        info!("Protocol frontend listening on {}", addr);
        info!("MOTD: {}", self.config.motd);
        info!("Max players: {}, View distance: {}", self.config.max_players, self.config.view_distance);

        loop {
            match listener.accept().await {
                Ok((stream, peer_addr)) => {
                    info!("New connection from {}", peer_addr);

                    let config = self.config.clone();
                    let shared = self.shared_state.clone();

                    tokio::spawn(async move {
                        if let Err(e) = handle_connection(stream, peer_addr, config, shared).await {
                            error!("Connection error from {}: {:?}", peer_addr, e);
                        }
                    });
                }
                Err(e) => {
                    warn!("Accept error: {:?}", e);
                }
            }
        }
    }
}

/// Handle a single client connection through its full lifecycle.
async fn handle_connection(
    mut stream: TcpStream,
    peer_addr: std::net::SocketAddr,
    config: ServerConfig,
    _shared: Arc<Mutex<SharedState>>,
) -> Result<()> {
    let mut session = ClientSession::new(&config);

    // Phase 1: Handshake
    session.read_handshake(&mut stream).await?;
    info!("[{}] Handshake: protocol={} intent={}", 
        peer_addr, session.handshake_protocol, session.handshake_intent);

    // Validate protocol version
    if session.handshake_protocol != 340 {
        warn!("[{}] Unsupported protocol {} (expected 340)", peer_addr, session.handshake_protocol);
        session.send_disconnect(&mut stream, "Server requires MC 1.12.2").await?;
        return Ok(());
    }

    match session.handshake_intent {
        1 => {
            // Status ping (server list)
            session.handle_status_ping(&mut stream).await?;
            return Ok(());
        }
        2 => {
            // Login
            info!("[{}] Proceeding to login", peer_addr);
        }
        _ => {
            warn!("[{}] Unknown handshake intent {}", peer_addr, session.handshake_intent);
            return Ok(());
        }
    }

    // Phase 2: Login (offline mode for LAN)
    session.handle_login_start(&mut stream).await?;
    
    // Send login success
    session.send_login_success(&mut stream).await?;
    info!("[{}] Login complete: {}", peer_addr, session.username);

    // Phase 3: Play state
    // Send initial join game packet
    session.send_join_game(&mut stream).await?;
    
    // Send initial chunk data around spawn
    session.send_initial_chunks(&mut stream).await?;

    info!("[{}] Entered play state", peer_addr);

    // Main packet loop
    loop {
        match session.read_next_packet(&mut stream).await {
            Ok(Some(packet)) => {
                session.handle_play_packet(packet, &mut stream).await?;
            }
            Ok(None) => {
                // Keep-alive or ignored packet
            }
            Err(e) => {
                info!("[{}] Disconnected: {:?}", peer_addr, e);
                break;
            }
        }
    }

    Ok(())
}