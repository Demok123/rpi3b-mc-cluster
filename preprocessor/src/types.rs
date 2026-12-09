//! Core data types for the preprocessing engine.
//! Designed for forward compatibility with MC 1.20+ via versioned schemas.

use serde::{Deserialize, Serialize};

/// Schema version for forward compatibility.
/// v1 = MC 1.12.2 (numeric block IDs, fixed metadata)
/// v2 = MC 1.20+ (string IDs, data components, registry-aware)
pub const SCHEMA_VERSION: u8 = 1;

/// MC protocol version this instance targets.
pub const MC_PROTOCOL_1_12_2: u16 = 340;
pub const MC_PROTOCOL_1_20_4: u16 = 765; // Future target

/// World dimension enum (matches MC internal naming).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum Dimension {
    Overworld,
    Nether,
    End,
}

impl Default for Dimension {
    fn default() -> Self { Self::Overworld }
}

/// Absolute block position in world coordinates.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct BlockPos {
    pub x: i32,
    pub y: i32,
    pub z: i32,
}

impl BlockPos {
    pub fn new(x: i32, y: i32, z: i32) -> Self {
        Self { x, y, z }
    }

    /// Convert to chunk coordinates (each chunk is 16×16).
    pub fn chunk_coords(&self) -> (i32, i32) {
        (self.x.div_euclid(16), self.z.div_euclid(16))
    }

    /// Position within the chunk (0-15 for x/z, 0-255 for y).
    pub fn local_coords(&self) -> (u8, u8, u8) {
        (
            (self.x.rem_euclid(16)) as u8,
            (self.y.rem_euclid(256)) as u8,
            (self.z.rem_euclid(16)) as u8,
        )
    }
}

/// Raw block change submitted by client (pre-dedup).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RawBlockChange {
    pub pos: BlockPos,
    pub old_block_id: u16,
    pub new_block_id: u16,
    pub metadata: u8,
    pub player_uuid: String,
    pub timestamp_ms: u64,
}

/// Deduplicated block change (one per coordinate per tick).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BlockChange {
    pub pos: BlockPos,
    pub old_block_id: u16,
    pub new_block_id: u16,
    pub metadata: u8,
}

/// Entity state update from client simulation.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EntityUpdate {
    pub entity_id: u64,
    pub entity_type: String,       // "Zombie", "Cow", etc. (v1) / "minecraft:zombie" (v2)
    pub x: f32,
    pub y: f32,
    pub z: f32,
    pub yaw: f16_wrapper,
    pub pitch: f16_wrapper,
    pub metadata_hash: [u8; 4],    // CRC32 of full entity state for quick comparison
}

/// Wrapper for angle storage (MC uses f32 but we keep it compact in serialization).
#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct f16_wrapper(pub u16);

impl f16_wrapper {
    /// Create from f32 by truncating to 16-bit representation.
    /// Note: This loses precision but MC angles don't need full f32 range.
    pub fn from_f32(v: f32) -> Self {
        // Clamp to u16 range after scaling (angles are typically -180..180 or 0..360)
        let scaled = (v * 100.0).round() as i32;
        let clamped = scaled.clamp(0, u16::MAX as i32) as u16;
        Self(clamped)
    }

    /// Recover approximate f32 value.
    pub fn to_f32(self) -> f32 {
        self.0 as f32 / 100.0
    }
}

/// Aggregated region of changes (8×8×8 sub-chunk grouping).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AggregatedRegion {
    pub origin: BlockPos,          // Corner of the 8×8×8 region
    pub size: u8,                  // Always 8 for now
    pub changes: Vec<BlockChange>,
    pub region_hash: [u8; 32],     // SHA-256 of serialized changes
}

/// Complete chunk delta ready for storage.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChunkDelta {
    /// Schema version (1 = MC 1.12.2, 2 = MC 1.20+)
    pub version: u8,
    /// MC protocol version
    pub mc_protocol: u16,
    /// Unix timestamp when this delta was created
    pub timestamp: u64,
    /// Which chunk/region this applies to
    pub region: RegionKey,
    /// Block changes (deduplicated, filtered, aggregated)
    pub blocks: Vec<AggregatedRegion>,
    /// Entity updates
    pub entities: Vec<EntityUpdate>,
    /// Merkle root hash of all content
    pub merkle_root: [u8; 32],
    /// HMAC-SHA256 signature over compressed payload
    pub hmac_signature: [u8; 32],
}

/// Identifies a specific chunk in a specific dimension.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct RegionKey {
    pub chunk_x: i32,
    pub chunk_z: i32,
    pub dimension: Dimension,
}

impl RegionKey {
    pub fn from_block_pos(pos: &BlockPos, dim: Dimension) -> Self {
        let (cx, cz) = pos.chunk_coords();
        Self { chunk_x: cx, chunk_z: cz, dimension: dim }
    }
}

/// Rate limiting configuration per player.
#[derive(Debug, Clone)]
pub struct RateLimitConfig {
    /// Maximum block changes per player per tick
    pub max_blocks_per_tick: u32,
    /// Maximum entity updates per player per tick
    pub max_entities_per_tick: u32,
    /// Maximum delta size in bytes before compression (bounds memory)
    pub max_delta_size_bytes: usize,
}

impl Default for RateLimitConfig {
    fn default() -> Self {
        Self {
            max_blocks_per_tick: 200,
            max_entities_per_tick: 50,
            max_delta_size_bytes: 64 * 1024, // 64KB
        }
    }
}

/// Filter configuration for validating incoming changes.
#[derive(Debug, Clone)]
pub struct FilterConfig {
    /// World border (absolute coordinate bounds)
    pub world_border: i32,
    /// Maximum Y level
    pub max_y: i32,
    /// Minimum Y level
    pub min_y: i32,
    /// Valid block ID range (inclusive)
    pub valid_block_id_min: u16,
    pub valid_block_id_max: u16,
}

impl Default for FilterConfig {
    fn default() -> Self {
        Self {
            world_border: 30_000_000, // MC default world border
            max_y: 256,
            min_y: 0,
            valid_block_id_min: 0,
            valid_block_id_max: 255,  // 1.12.2 has IDs 0-255
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_block_pos_chunk_coords() {
        let pos = BlockPos::new(20, 64, -5);
        assert_eq!(pos.chunk_coords(), (1, -1)); // 20/16=1, -5/16=-1 (floor)
        
        let local = pos.local_coords();
        assert_eq!(local, (4, 64, 11)); // 20%16=4, -5%16=11
    }

    #[test]
    fn test_region_key_from_pos() {
        let pos = BlockPos::new(100, 64, 200);
        let key = RegionKey::from_block_pos(&pos, Dimension::Overworld);
        assert_eq!(key.chunk_x, 6);  // 100/16 = 6.25 → 6
        assert_eq!(key.chunk_z, 12); // 200/16 = 12.5 → 12
    }

    #[test]
    fn test_f16_wrapper_roundtrip() {
        let original = 90.0f32;
        let wrapped = f16_wrapper::from_f32(original);
        let recovered = wrapped.to_f32();
        // With 0.01 precision scaling, should be within 0.02
        assert!((recovered - original).abs() < 0.02);
    }
}