//! # RPi3B Protocol Frontend
//!
//! MC 1.12.2 (Protocol 340) server frontend that:
//! 1. Accepts vanilla client connections via TCP
//! 2. Handles handshake → login → play state transition
//! 3. Extracts block changes and entity updates from incoming packets
//! 4. Forwards structured deltas to the preprocessing engine
//! 5. Sends stored chunk data back to clients on join/movement
//!
//! Built on `ghast-protocol` for packet definitions and `ghast-world` for chunk storage.

pub mod server;
pub mod session;
pub mod packet_handler;
pub mod varint;

pub use server::ProtocolServer;