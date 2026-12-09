//! Packet handler utilities for extracting game state from MC Protocol 340 packets.
//! 
//! This module bridges raw packet bytes into the structured types used by
//! the preprocessing engine (BlockChange, EntityUpdate, etc.).

use crate::varint::*;
use anyhow::{Result, bail};
use rpi3b_preprocessor::types::*;

/// Extract a block change from a Use Entity / Block Placement packet.
/// 
/// Protocol 340 Block Place Dig packet (ID varies by exact sub-state):
///   VarInt x, VarInt y, VarInt z, Byte face, [Hand for use_entity]
pub fn parse_block_place_dig(data: &[u8]) -> Result<Vec<BlockChange>> {
    let mut offset = 0;

    // Skip packet ID
    let (_id, n) = read_varint(&data[offset..])?;
    offset += n;

    // Coordinates (VarInt in Protocol 340)
    let (x, n) = read_varint(&data[offset..])?; offset += n;
    let (y, n) = read_varint(&data[offset..])?; offset += n;
    let (z, n) = read_varint(&data[offset..])?; offset += n;

    // Face (byte)
    if offset >= data.len() {
        bail!("Truncated block place/dig packet");
    }
    let _face = data[offset];
    offset += 1;

    // For now, return a single block change with placeholder old/new IDs.
    // Full implementation needs to query current world state for old_block_id.
    Ok(vec![BlockChange {
        pos: BlockPos::new(x, y, z),
        old_block_id: 0, // TODO: lookup from cache
        new_block_id: 1, // TODO: parse from action type
        metadata: 0,
    }])
}

/// Extract player position from a Position And Look (clientbound) or 
/// Flying/Position packet (clientbound → server acknowledgment).
pub fn parse_position_packet(data: &[u8]) -> Result<(f64, f64, f64, f32, f32)> {
    let mut offset = 0;

    // Skip packet ID
    let (_id, n) = read_varint(&data[offset..])?;
    offset += n;

    if data.len() < offset + 28 {
        bail!("Truncated position packet");
    }

    // X, Y, Z as f64 big-endian
    let x = f64::from_be_bytes(data[offset..offset+8].try_into()?); offset += 8;
    let y = f64::from_be_bytes(data[offset..offset+8].try_into()?); offset += 8;
    let z = f64::from_be_bytes(data[offset..offset+8].try_into()?); offset += 8;

    // Yaw, Pitch as f32 big-endian
    let yaw = f32::from_be_bytes(data[offset..offset+4].try_into()?); offset += 4;
    let pitch = f32::from_be_bytes(data[offset..offset+4].try_into()?);

    Ok((x, y, z, yaw, pitch))
}

/// Convert parsed position to a RegionKey for cache lookup.
pub fn position_to_region(x: f64, z: f64) -> RegionKey {
    let chunk_x = (x.floor() as i32).div_euclid(16);
    let chunk_z = (z.floor() as i32).div_euclid(16);

    RegionKey {
        chunk_x,
        chunk_z,
        dimension: Dimension::Overworld,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_position_packet() {
        // Build a minimal position packet: ID=0x08 + f64 x,y,z + f32 yaw,pitch + flags
        let mut data = Vec::new();
        write_varint(&mut data, 0x08);
        data.extend_from_slice(&100.5f64.to_be_bytes());
        data.extend_from_slice(&64.0f64.to_be_bytes());
        data.extend_from_slice(&(-200.3f64.to_be_bytes()));
        data.extend_from_slice(&90.0f32.to_be_bytes());
        data.extend_from_slice(&0.0f32.to_be_bytes());
        data.push(0x7E);

        let (x, y, z, yaw, pitch) = parse_position_packet(&data).unwrap();
        assert!((x - 100.5).abs() < 0.01);
        assert!((y - 64.0).abs() < 0.01);
        assert!((z - (-200.3)).abs() < 0.01);
        assert!((yaw - 90.0).abs() < 0.01);
    }

    #[test]
    fn test_position_to_region() {
        let region = position_to_region(100.5, -200.3);
        assert_eq!(region.chunk_x, 6);   // 100/16 = 6
        assert_eq!(region.chunk_z, -13); // -201/16 = -13 (floor division)
    }

    #[test]
    fn test_parse_block_place_dig_minimal() {
        let mut data = Vec::new();
        write_varint(&mut data, 0x07); // Packet ID
        write_varint(&mut data, 100);  // x
        write_varint(&mut data, 64);   // y  
        write_varint(&mut data, -50);  // z
        data.push(1);                  // face

        let changes = parse_block_place_dig(&data).unwrap();
        assert_eq!(changes.len(), 1);
        assert_eq!(changes[0].pos, BlockPos::new(100, 64, -50));
    }
}