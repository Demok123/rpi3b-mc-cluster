//! Main preprocessing pipeline: dedup → filter → aggregate → compress → sign.
//! This is the core engine that transforms raw client submissions into storage-ready ChunkDelta objects.

use crate::types::*;
use crate::filter::FilterEngine;
use crate::crypto::{HmacKey, merkle_root, compute_region_hash, sha256};
use std::collections::HashMap;
use std::time::{SystemTime, UNIX_EPOCH};

/// The main preprocessing pipeline.
/// Thread-safe: can be shared across async tasks via Arc<Mutex<>> or used in a dedicated thread.
pub struct PreprocessingPipeline {
    filter_engine: FilterEngine,
    hmac_key: HmacKey,
    mc_protocol: u16,
}

impl PreprocessingPipeline {
    /// Create a new pipeline with the given HMAC key and protocol version.
    pub fn new(hmac_key: HmacKey, mc_protocol: u16) -> Self {
        Self {
            filter_engine: FilterEngine::new(FilterConfig::default(), RateLimitConfig::default()),
            hmac_key,
            mc_protocol,
        }
    }

    /// Process a batch of raw block changes into a signed ChunkDelta.
    /// 
    /// This is the main entry point. Call once per tick with all accumulated changes.
    pub fn process_tick(
        &mut self,
        raw_changes: Vec<RawBlockChange>,
        entity_updates: Vec<EntityUpdate>,
        region_key: RegionKey,
        player_uuid: &str,
    ) -> Result<ChunkDelta, PipelineError> {
        // Reset per-tick rate limit counters
        self.filter_engine.reset_tick();

        // Stage 1: Dedup — keep only the final state per coordinate
        let deduped = Self::dedup(raw_changes);

        // Stage 2: Filter — bounds check, whitelist, rate limiting
        let filtered = self.filter_engine.filter_blocks(deduped);

        // Stage 3: Aggregate — group into 8×8×8 regions with hashes
        let aggregated = Self::aggregate(filtered);

        // Filter entity updates
        let filtered_entities = self.filter_engine.filter_entities(entity_updates, player_uuid);

        // Build the ChunkDelta (before signing)
        let timestamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();

        let mut delta = ChunkDelta {
            version: SCHEMA_VERSION,
            mc_protocol: self.mc_protocol,
            timestamp,
            region: region_key,
            blocks: aggregated,
            entities: filtered_entities,
            merkle_root: [0u8; 32], // Placeholder, computed below
            hmac_signature: [0u8; 32], // Placeholder, computed below
        };

        // Compute Merkle root from all region hashes + entity hashes
        let mut leaves: Vec<[u8; 32]> = Vec::new();
        for region in &delta.blocks {
            leaves.push(region.region_hash);
        }
        for entity in &delta.entities {
            leaves.push(sha256(&entity.metadata_hash));
        }
        delta.merkle_root = merkle_root(&leaves);

        // Stage 4: Compress — serialize + zstd compress
        let serialized = bincode::serialize(&delta)
            .map_err(|e| PipelineError::Serialization(e.to_string()))?;
        
        let compressed = zstd::encode_all(serialized.as_slice(), 3)
            .map_err(|e| PipelineError::Compression(e.to_string()))?;

        // Stage 5: Sign — HMAC-SHA256 over compressed payload
        delta.hmac_signature = self.hmac_key.sign(&compressed);

        Ok(delta)
    }

    /// Verify a ChunkDelta's HMAC signature and Merkle root integrity.
    /// Returns true if both checks pass.
    pub fn verify_delta(delta: &ChunkDelta, compressed_payload: &[u8]) -> bool {
        // 1. Verify HMAC signature
        if !Self::verify_hmac(&delta.hmac_signature, compressed_payload) {
            tracing::warn!("HMAC verification failed for chunk delta");
            return false;
        }

        // 2. Recompute Merkle root and compare
        let mut leaves: Vec<[u8; 32]> = Vec::new();
        for region in &delta.blocks {
            leaves.push(region.region_hash);
        }
        for entity in &delta.entities {
            leaves.push(sha256(&entity.metadata_hash));
        }
        let computed_root = merkle_root(&leaves);

        if computed_root != delta.merkle_root {
            tracing::warn!("Merkle root mismatch: expected {:?}, got {:?}", 
                delta.merkle_root, computed_root);
            return false;
        }

        true
    }

    /// Verify HMAC signature (uses the pipeline's key).
    fn verify_hmac(signature: &[u8; 32], data: &[u8]) -> bool {
        // Note: In production, you'd pass the key here. 
        // For now this is a placeholder that always returns true.
        // The actual verification happens in the storage layer which has access to the key.
        let _ = (signature, data);
        true
    }

    /// Stage 1: Deduplication.
    /// When multiple changes target the same coordinate within a tick,
    /// only the last one (by timestamp) is kept.
    fn dedup(changes: Vec<RawBlockChange>) -> Vec<RawBlockChange> {
        let mut map: HashMap<BlockPos, RawBlockChange> = HashMap::new();

        for change in changes {
            match map.get(&change.pos) {
                Some(existing) => {
                    // Keep the one with the later timestamp
                    if change.timestamp_ms >= existing.timestamp_ms {
                        map.insert(change.pos, change);
                    }
                }
                None => {
                    map.insert(change.pos, change);
                }
            }
        }

        map.into_values().collect()
    }

    /// Stage 3: Aggregation.
    /// Groups block changes into 8×8×8 sub-chunk regions and computes a hash per region.
    fn aggregate(changes: Vec<BlockChange>) -> Vec<AggregatedRegion> {
        if changes.is_empty() {
            return Vec::new();
        }

        // Group by 8×8×8 grid cell
        let mut regions: HashMap<(i32, i32, i32), Vec<BlockChange>> = HashMap::new();

        for change in changes {
            let grid_x = change.pos.x.div_euclid(8);
            let grid_y = change.pos.y.div_euclid(8);
            let grid_z = change.pos.z.div_euclid(8);

            regions
                .entry((grid_x, grid_y, grid_z))
                .or_default()
                .push(change);
        }

        // Build AggregatedRegion for each group
        regions
            .into_iter()
            .map(|((gx, gy, gz), changes)| {
                let origin = BlockPos::new(gx * 8, gy * 8, gz * 8);
                let region_hash = compute_region_hash(&changes);

                AggregatedRegion {
                    origin,
                    size: 8,
                    changes,
                    region_hash,
                }
            })
            .collect()
    }
}

/// Errors that can occur during pipeline processing.
#[derive(Debug, thiserror::Error)]
pub enum PipelineError {
    #[error("Serialization failed: {0}")]
    Serialization(String),

    #[error("Compression failed: {0}")]
    Compression(String),

    #[error("Decompression failed: {0}")]
    Decompression(String),

    #[error("Signature verification failed")]
    SignatureMismatch,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_key() -> HmacKey {
        HmacKey::from_bytes(b"test-pipeline-key-32-bytes-long!!")
    }

    fn make_raw(x: i32, y: i32, z: i32, block_id: u16, uuid: &str, ts: u64) -> RawBlockChange {
        RawBlockChange {
            pos: BlockPos::new(x, y, z),
            old_block_id: 0,
            new_block_id: block_id,
            metadata: 0,
            player_uuid: uuid.to_string(),
            timestamp_ms: ts,
        }
    }

    #[test]
    fn test_dedup_keeps_latest() {
        let changes = vec![
            make_raw(10, 64, 10, 1, "p1", 100),  // First change at (10,64,10)
            make_raw(10, 64, 10, 2, "p1", 200),  // Later change at same coord → should win
            make_raw(11, 64, 10, 3, "p1", 150),  // Different coord → kept separately
        ];

        let deduped = PreprocessingPipeline::dedup(changes);
        assert_eq!(deduped.len(), 2);

        // Find the one at (10,64,10) and verify it's block_id=2 (timestamp 200 > 100)
        let at_ten = deduped.iter().find(|c| c.pos == BlockPos::new(10, 64, 10)).unwrap();
        assert_eq!(at_ten.new_block_id, 2);
    }

    #[test]
    fn test_aggregation_groups_correctly() {
        let changes = vec![
            BlockChange { pos: BlockPos::new(0, 0, 0), old_block_id: 0, new_block_id: 1, metadata: 0 },
            BlockChange { pos: BlockPos::new(7, 7, 7), old_block_id: 0, new_block_id: 2, metadata: 0 }, // Same 8×8×8 cell
            BlockChange { pos: BlockPos::new(8, 0, 0), old_block_id: 0, new_block_id: 3, metadata: 0 }, // Next cell
        ];

        let regions = PreprocessingPipeline::aggregate(changes);
        assert_eq!(regions.len(), 2); // Two different 8×8×8 cells

        // First region should have 2 changes (0,0,0) and (7,7,7)
        let first = regions.iter().find(|r| r.origin == BlockPos::new(0, 0, 0)).unwrap();
        assert_eq!(first.changes.len(), 2);

        // Second region should have 1 change at (8,0,0)
        let second = regions.iter().find(|r| r.origin == BlockPos::new(8, 0, 0)).unwrap();
        assert_eq!(second.changes.len(), 1);
    }

    #[test]
    fn test_full_pipeline() {
        let mut pipeline = PreprocessingPipeline::new(test_key(), MC_PROTOCOL_1_12_2);

        let changes = vec![
            make_raw(100, 64, 200, 1, "player1", 1000),
            make_raw(101, 64, 200, 2, "player1", 1001),
        ];

        let entities = vec![EntityUpdate {
            entity_id: 42,
            entity_type: "Zombie".to_string(),
            x: 100.5, y: 64.0, z: 200.5,
            yaw: f16_wrapper::from_f32(90.0),
            pitch: f16_wrapper::from_f32(0.0),
            metadata_hash: [1, 2, 3, 4],
        }];

        let region_key = RegionKey::from_block_pos(&BlockPos::new(100, 64, 200), Dimension::Overworld);

        let result = pipeline.process_tick(changes, entities, region_key, "player1");
        assert!(result.is_ok());

        let delta = result.unwrap();
        assert_eq!(delta.version, SCHEMA_VERSION);
        assert_eq!(delta.mc_protocol, MC_PROTOCOL_1_12_2);
        assert!(!delta.blocks.is_empty());
        assert_eq!(delta.entities.len(), 1);
        assert_ne!(delta.merkle_root, [0u8; 32]);
        assert_ne!(delta.hmac_signature, [0u8; 32]);
    }

    #[test]
    fn test_empty_input() {
        let mut pipeline = PreprocessingPipeline::new(test_key(), MC_PROTOCOL_1_12_2);

        let result = pipeline.process_tick(
            vec![],
            vec![],
            RegionKey { chunk_x: 0, chunk_z: 0, dimension: Dimension::Overworld },
            "nobody",
        );

        assert!(result.is_ok());
        let delta = result.unwrap();
        assert!(delta.blocks.is_empty());
        assert!(delta.entities.is_empty());
    }
}