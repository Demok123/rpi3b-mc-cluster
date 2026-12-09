//! Filtering and rate limiting stage of the preprocessing pipeline.
//! Validates incoming block changes against bounds, whitelist, and per-player limits.

use crate::types::*;
use std::collections::HashMap;

/// Per-player tick counter for rate limiting.
#[derive(Debug, Default)]
struct PlayerTickState {
    blocks_this_tick: u32,
    entities_this_tick: u32,
}

/// Filter engine that validates and rate-limits incoming changes.
pub struct FilterEngine {
    config: FilterConfig,
    rate_config: RateLimitConfig,
    /// Per-player counters, reset each tick.
    player_states: HashMap<String, PlayerTickState>,
}

impl FilterEngine {
    pub fn new(config: FilterConfig, rate_config: RateLimitConfig) -> Self {
        Self {
            config,
            rate_config,
            player_states: HashMap::new(),
        }
    }

    /// Reset all per-player counters. Call at the start of each tick.
    pub fn reset_tick(&mut self) {
        self.player_states.clear();
    }

    /// Filter a batch of raw block changes.
    /// Returns only valid, within-rate-limit changes.
    pub fn filter_blocks(&mut self, changes: Vec<RawBlockChange>) -> Vec<BlockChange> {
        let mut result = Vec::with_capacity(changes.len());

        for change in changes {
            // 1. Coordinate bounds check
            if !self.is_in_bounds(&change.pos) {
                tracing::warn!("Filtered out-of-bounds block change at ({},{},{})", 
                    change.pos.x, change.pos.y, change.pos.z);
                continue;
            }

            // 2. Block ID whitelist check
            if change.new_block_id < self.config.valid_block_id_min
                || change.new_block_id > self.config.valid_block_id_max
            {
                tracing::warn!("Filtered invalid block ID {} from player {}", 
                    change.new_block_id, change.player_uuid);
                continue;
            }

            // 3. Per-player rate limit check
            let state = self.player_states
                .entry(change.player_uuid.clone())
                .or_default();

            if state.blocks_this_tick >= self.rate_config.max_blocks_per_tick {
                tracing::debug!("Rate limited player {} (blocks/tick)", change.player_uuid);
                continue;
            }

            state.blocks_this_tick += 1;

            result.push(BlockChange {
                pos: change.pos,
                old_block_id: change.old_block_id,
                new_block_id: change.new_block_id,
                metadata: change.metadata,
            });
        }

        result
    }

    /// Filter entity updates with rate limiting.
    pub fn filter_entities(&mut self, updates: Vec<EntityUpdate>, player_uuid: &str) -> Vec<EntityUpdate> {
        let state = self.player_states
            .entry(player_uuid.to_string())
            .or_default();

        if state.entities_this_tick >= self.rate_config.max_entities_per_tick {
            tracing::debug!("Rate limited player {} (entities/tick)", player_uuid);
            return Vec::new();
        }

        let count = updates.len().min(
            (self.rate_config.max_entities_per_tick - state.entities_this_tick) as usize
        );

        state.entities_this_tick += count as u32;
        updates.into_iter().take(count).collect()
    }

    /// Check if a position is within world bounds.
    fn is_in_bounds(&self, pos: &BlockPos) -> bool {
        pos.x.abs() <= self.config.world_border
            && pos.z.abs() <= self.config.world_border
            && pos.y >= self.config.min_y
            && pos.y <= self.config.max_y
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_raw_change(x: i32, y: i32, z: i32, block_id: u16, uuid: &str) -> RawBlockChange {
        RawBlockChange {
            pos: BlockPos::new(x, y, z),
            old_block_id: 0,
            new_block_id: block_id,
            metadata: 0,
            player_uuid: uuid.to_string(),
            timestamp_ms: 0,
        }
    }

    #[test]
    fn test_bounds_filtering() {
        let mut engine = FilterEngine::new(
            FilterConfig { world_border: 100, ..Default::default() },
            RateLimitConfig::default(),
        );

        let changes = vec![
            make_raw_change(50, 64, 50, 1, "player1"),   // Valid
            make_raw_change(200, 64, 50, 1, "player1"),  // Out of bounds X
            make_raw_change(50, 300, 50, 1, "player1"),  // Out of bounds Y
            make_raw_change(50, 64, -50, 1, "player1"),  // Valid (negative Z)
        ];

        let result = engine.filter_blocks(changes);
        assert_eq!(result.len(), 2); // Only the two valid ones pass
    }

    #[test]
    fn test_block_id_whitelist() {
        let mut engine = FilterEngine::new(
            FilterConfig { valid_block_id_max: 10, ..Default::default() },
            RateLimitConfig::default(),
        );

        let changes = vec![
            make_raw_change(0, 64, 0, 5, "p"),   // Valid (≤10)
            make_raw_change(1, 64, 0, 15, "p"),  // Invalid (>10)
            make_raw_change(2, 64, 0, 0, "p"),   // Valid (air)
        ];

        let result = engine.filter_blocks(changes);
        assert_eq!(result.len(), 2);
    }

    #[test]
    fn test_rate_limiting() {
        let mut engine = FilterEngine::new(
            FilterConfig::default(),
            RateLimitConfig { max_blocks_per_tick: 3, ..Default::default() },
        );

        // Send 5 changes from same player
        let changes: Vec<_> = (0..5)
            .map(|i| make_raw_change(i, 64, 0, 1, "spammer"))
            .collect();

        let result = engine.filter_blocks(changes);
        assert_eq!(result.len(), 3); // Only first 3 pass

        // Reset and send more - should work again
        engine.reset_tick();
        let changes2: Vec<_> = (0..5)
            .map(|i| make_raw_change(i + 10, 64, 0, 1, "spammer"))
            .collect();
        let result2 = engine.filter_blocks(changes2);
        assert_eq!(result2.len(), 3); // Rate limit reset works
    }

    #[test]
    fn test_entity_rate_limiting() {
        let mut engine = FilterEngine::new(
            FilterConfig::default(),
            RateLimitConfig { max_entities_per_tick: 2, ..Default::default() },
        );

        let updates = vec![
            EntityUpdate { entity_id: 1, entity_type: "Zombie".into(), x: 0.0, y: 64.0, z: 0.0, yaw: f16_wrapper(0), pitch: f16_wrapper(0), metadata_hash: [0; 4] },
            EntityUpdate { entity_id: 2, entity_type: "Cow".into(), x: 1.0, y: 64.0, z: 0.0, yaw: f16_wrapper(0), pitch: f16_wrapper(0), metadata_hash: [0; 4] },
            EntityUpdate { entity_id: 3, entity_type: "Sheep".into(), x: 2.0, y: 64.0, z: 0.0, yaw: f16_wrapper(0), pitch: f16_wrapper(0), metadata_hash: [0; 4] },
        ];

        let result = engine.filter_entities(updates, "player1");
        assert_eq!(result.len(), 2); // Only first 2 pass
    }
}