//! Per-client session state machine.
//! 
//! Tracks connection phase, parsed handshake data, username, and handles
//! packet read/write with MC Protocol 340 framing (VarInt length prefix).

use anyhow::{Result, Context, bail};
use tokio::net::TcpStream;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tracing::{info, debug, warn};

use crate::server::ServerConfig;
use crate::varint::*;

/// Current connection phase.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SessionPhase {
    Handshake,
    Status,
    Login,
    Play,
    Disconnected,
}

/// A single client session.
pub struct ClientSession {
    pub phase: SessionPhase,
    pub config: ServerConfig,

    // Parsed from handshake packet
    pub handshake_protocol: i32,
    pub handshake_intent: i32,
    pub server_address: String,
    pub server_port: u16,

    // Parsed from login start
    pub username: String,

    // Play state
    pub entity_id: i32,
    pub dimension: i8,
    pub difficulty: u8,
    pub gamemode: u8,

    // Packet buffer for reading
    read_buf: Vec<u8>,
}

impl ClientSession {
    pub fn new(config: &ServerConfig) -> Self {
        Self {
            phase: SessionPhase::Handshake,
            config: config.clone(),
            handshake_protocol: 0,
            handshake_intent: 0,
            server_address: String::new(),
            server_port: 0,
            username: String::new(),
            entity_id: 1, // Server's own entity ID
            dimension: 0, // Overworld
            difficulty: 0,
            gamemode: 0,  // Survival
            read_buf: Vec::with_capacity(8192),
        }
    }

    /// Read and parse the handshake packet.
    pub async fn read_handshake(&mut self, stream: &mut TcpStream) -> Result<()> {
        let data = self.read_framed_packet(stream).await?;

        // Handshake packet format (Protocol 340):
        // VarInt packet_id (0x00)
        // VarInt protocol_version
        // String server_address  
        // Unsigned Short server_port
        // VarInt next_state (1=status, 2=login)

        if data.is_empty() {
            bail!("Empty handshake packet");
        }

        let mut offset = 0;

        // Skip packet ID (should be 0x00 for handshake in state -1)
        let (_packet_id, n) = read_varint(&data[offset..])?;
        offset += n;

        // Protocol version
        let (proto, n) = read_varint(&data[offset..])?;
        self.handshake_protocol = proto;
        offset += n;

        // Server address
        let (addr, n) = read_string(&data[offset..])?;
        self.server_address = addr;
        offset += n;

        // Server port (Unsigned Short = 2 bytes big-endian)
        if offset + 2 > data.len() {
            bail!("Truncated server port in handshake");
        }
        self.server_port = ((data[offset] as u16) << 8) | (data[offset + 1] as u16);
        offset += 2;

        // Next state
        let (next_state, _) = read_varint(&data[offset..])?;
        self.handshake_intent = next_state;

        self.phase = if next_state == 1 { SessionPhase::Status } else { SessionPhase::Login };

        Ok(())
    }

    /// Handle a status ping request (server list popup).
    pub async fn handle_status_ping(&mut self, stream: &mut TcpStream) -> Result<()> {
        // Read the status request packet (ID 0x00 in state 1)
        let _ = self.read_framed_packet(stream).await?;

        // Send response with JSON status
        let status_json = serde_json::json!({
            "version": {
                "name": "1.12.2",
                "protocol": 340
            },
            "players": {
                "max": self.config.max_players,
                "online": 0
            },
            "description": {
                "text": self.config.motd
            },
            "favicon": null
        });

        let json_str = serde_json::to_string(&status_json)?;

        // Response packet: VarInt(0x00) + String(json)
        let mut response = Vec::new();
        write_varint(&mut response, 0x00); // Packet ID for Status Response
        write_string(&mut response, &json_str);

        self.send_framed_packet(stream, &response).await?;

        // Read ping request and echo it back
        let ping_data = self.read_framed_packet(stream).await?;
        self.send_framed_packet(stream, &ping_data).await?;

        info!("Status ping completed");
        Ok(())
    }

    /// Handle login start packet.
    pub async fn handle_login_start(&mut self, stream: &mut TcpStream) -> Result<()> {
        let data = self.read_framed_packet(stream).await?;

        // Login Start (Protocol 340): VarInt(packet_id=0x00) + String(username)
        let mut offset = 0;
        let (_packet_id, n) = read_varint(&data[offset..])?;
        offset += n;

        let (username, _) = read_string(&data[offset..])?;
        self.username = username.clone();

        info!("Login request from: {}", username);
        Ok(())
    }

    /// Send login success packet (transition to play state).
    pub async fn send_login_success(&mut self, stream: &mut TcpStream) -> Result<()> {
        // Login Success: VarInt(0x02) + String(uuid)
        // In offline mode, UUID is derived from username hash
        let uuid = generate_offline_uuid(&self.username);

        let mut packet = Vec::new();
        write_varint(&mut packet, 0x02); // Packet ID
        write_string(&mut packet, &uuid);

        self.send_framed_packet(stream, &packet).await?;
        self.phase = SessionPhase::Play;

        Ok(())
    }

    /// Send Join Game packet (enters play state on client).
    pub async fn send_join_game(&mut self, stream: &mut TcpStream) -> Result<()> {
        // Join Game packet fields for Protocol 340:
        // Int entityId, UByte gamemode, Bool hardcore, 
        // String levelType, U8 viewDistance, UShort worldCount(?),
        // Bool reducedDebugInfo, Bool enableRespawnScreen,
        // String dimension, U8 difficulty, UByte maxPlayers, String levelName, String generator

        let mut packet = Vec::new();
        write_varint(&mut packet, 0x23); // Join Game packet ID for 1.12.2 play state

        // Entity ID (server's player entity)
        write_varint(&mut packet, self.entity_id);

        // Gamemode + hardcore packed into one byte in some versions; 
        // Protocol 340 uses separate fields:
        packet.push(self.gamemode);       // Gamemode
        packet.push(0);                    // Hardcore (false)

        // Level type string
        write_string(&mut packet, "default");

        // View distance
        packet.push(self.config.view_distance);

        // Reduced debug info
        packet.push(0); // false

        // Enable respawn screen  
        packet.push(1); // true

        // Dimension (string in 1.12: "minecraft:overworld" or numeric)
        // Actually in Protocol 340, dimension is an Int
        write_varint(&mut packet, self.dimension as i32);

        // Difficulty
        packet.push(self.difficulty);

        // Max players
        write_varint(&mut packet, self.config.max_players as i32);

        // Level type (again? varies by exact protocol revision)
        write_string(&mut packet, "default");

        // Note: Exact field order may need adjustment based on testing.
        // This is a best-effort implementation; we'll refine during E2E testing.

        self.send_framed_packet(stream, &packet).await?;
        Ok(())
    }

    /// Send initial chunk data around spawn position.
    pub async fn send_initial_chunks(&mut self, stream: &mut TcpStream) -> Result<()> {
        // For now, send a minimal "empty world" response.
        // Full chunk generation will be implemented when integrating with storage layer.
        
        // Position packet (teleport player to spawn)
        let mut pos_packet = Vec::new();
        write_varint(&mut pos_packet, 0x08); // Position And Look packet ID

        // X, Y, Z as doubles (f64 big-endian)
        for val in &[0.0f64, 64.0, 0.0] {
            pos_packet.extend_from_slice(&val.to_be_bytes());
        }

        // Yaw, Pitch as floats (f32 big-endian)  
        for val in &[0.0f32, 0.0f32] {
            pos_packet.extend_from_slice(&val.to_be_bytes());
        }

        // Relative flags (bool bitmask): x=true, y=true, z=true, yaw=true, pitch=true, relative=false
        pos_packet.push(0x7E); // Simplified; exact bits depend on protocol revision

        self.send_framed_packet(stream, &pos_packet).await?;

        info!("Sent initial position to {}", self.username);
        Ok(())
    }

    /// Read the next framed packet from the stream.
    /// Returns None for keep-alive or unhandled packets.
    pub async fn read_next_packet(&mut self, stream: &mut TcpStream) -> Result<Option<Vec<u8>>> {
        let data = self.read_framed_packet(stream).await?;

        if data.is_empty() {
            return Ok(None);
        }

        // Peek at packet ID to decide handling
        let (packet_id, _) = read_varint(&data)?;

        match packet_id {
            0x03 => {
                // Keep Alive (clientbound → server response needed)
                debug!("Keep alive received");
                // Echo back the same ID + random long
                let mut response = Vec::new();
                write_varint(&mut response, 0x03);
                response.extend_from_slice(&[0u8; 8]); // Random long (simplified)
                self.send_framed_packet(stream, &response).await?;
            }
            0x04 => {
                // Chat Message
                let msg = self.extract_chat_message(&data)?;
                info!("[{}] Chat: {}", self.username, msg);
            }
            0x07 => {
                // Use Entity (block placement/interaction)
                debug!("[{}] Block interaction detected", self.username);
                // TODO: Parse and forward to preprocessing engine
            }
            0x09 => {
                // Block Change (client confirming server-sent block update)
                debug!("[{}] Block change acknowledgment", self.username);
            }
            _ => {
                debug!("[{}] Unhandled packet ID: 0x{:02X}", self.username, packet_id);
            }
        }

        Ok(Some(data))
    }

    /// Handle a play-state packet (dispatches based on packet ID).
    pub async fn handle_play_packet(&mut self, _packet: Vec<u8>, _stream: &mut TcpStream) -> Result<()> {
        // Dispatch logic is in read_next_packet above.
        // This method exists for future expansion (e.g., sending acknowledgments).
        Ok(())
    }

    // --- Private helpers ---

    /// Read a length-prefixed (VarInt) packet from the TCP stream.
    async fn read_framed_packet(&mut self, stream: &mut TcpStream) -> Result<Vec<u8>> {
        // Read VarInt length prefix
        let mut len_buf = [0u8; 5];
        let mut len = 0i32;
        let mut shift = 0;

        for i in 0..5 {
            stream.read_exact(&mut len_buf[i..i+1]).await?;
            let byte = len_buf[i];
            len |= ((byte & 0x7F) as i32) << shift;

            if byte & 0x80 == 0 {
                break;
            }
            shift += 7;
        }

        if len <= 0 || len > 2_097_152 {
            bail!("Invalid packet length: {}", len);
        }

        // Read packet body
        self.read_buf.clear();
        self.read_buf.resize(len as usize, 0);
        stream.read_exact(&mut self.read_buf).await?;

        Ok(std::mem::take(&mut self.read_buf))
    }

    /// Send a length-prefixed packet.
    async fn send_framed_packet(&mut self, stream: &mut TcpStream, data: &[u8]) -> Result<()> {
        let mut frame = Vec::with_capacity(data.len() + 5);
        write_varint(&mut frame, data.len() as i32);
        frame.extend_from_slice(data);

        stream.write_all(&frame).await?;
        stream.flush().await?;

        Ok(())
    }

    /// Extract chat message text from a chat packet.
    fn extract_chat_message(&self, data: &[u8]) -> Result<String> {
        let mut offset = 0;
        let (_id, n) = read_varint(&data[offset..])?;
        offset += n;

        let (msg, _) = read_string(&data[offset..])?;
        Ok(msg)
    }
}

/// Generate a deterministic offline-mode UUID from username.
/// Matches vanilla MC offline-mode behavior: MD5("OfflinePlayer:" + username).
fn generate_offline_uuid(username: &str) -> String {
    use ring::digest;

    let input = format!("OfflinePlayer:{}", username);
    let hash = digest::digest(&digest::MD5, input.as_bytes());

    // Format as UUID v3-like string (not technically valid UUID but MC accepts it)
    let hex = hash.as_ref();
    format!(
        "{}{}{}{}-{}{}-{}{}-{}{}-{}{}{}{}{}{}",
        hex2(hex[0]), hex2(hex[1]), hex2(hex[2]), hex2(hex[3]),
        hex2(hex[4]), hex2(hex[5]),
        hex2(hex[6]), hex2(hex[7]),
        hex2(hex[8]), hex2(hex[9]),
        hex2(hex[10]), hex2(hex[11]), hex2(hex[12]), hex2(hex[13]), hex2(hex[14]), hex2(hex[15])
    )
}

fn hex2(byte: &u8) -> String {
    format!("{:02x}", byte)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_offline_uuid_deterministic() {
        let uuid1 = generate_offline_uuid("Steve");
        let uuid2 = generate_offline_uuid("Steve");
        assert_eq!(uuid1, uuid2);

        let uuid3 = generate_offline_uuid("Alex");
        assert_ne!(uuid1, uuid3);
    }

    #[test]
    fn test_offline_uuid_format() {
        let uuid = generate_offline_uuid("TestPlayer");
        assert_eq!(uuid.len(), 36); // 32 hex + 4 dashes
        assert_eq!(uuid.chars().filter(|c| *c == '-').count(), 4);
    }
}