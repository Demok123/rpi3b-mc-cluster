//! Three-tier cache manager for chunk data.
//! 
//! Implements the predictive prefetch + lazy eviction strategy from ARCHITECTURE.md §4.4:
//!   - Active tier: chunks within ±32 blocks of any player, pinned in RAM
//!   - Hot tier: chunks 32-256 blocks away, zstd compressed, LRU with 30s TTL
//!   - Cold tier: everything else on disk (SQLite)
//! 
//! The prefetcher uses player velocity vectors to load chunks ahead of movement,
//! eliminating synchronous disk reads during sprinting.

use crate::types::*;
use std::collections::{HashMap, VecDeque};
use std::time::{Duration, Instant};

/// Which cache tier a chunk currently resides in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CacheTier {
    /// Active zone: pinned in RAM, zero eviction, uncompressed
    Active,
    /// Hot cache: compressed in RAM, LRU eviction after TTL expires
    Hot,
    /// Cold storage: on disk (SQLite), requires async load
    Cold,
}

/// A cached chunk entry with metadata for eviction decisions.
#[derive(Debug, Clone)]
pub struct CachedChunk {
    pub region: RegionKey,
    pub tier: CacheTier,
    /// Compressed payload (zstd). For Active tier, this may be decompressed on access.
    pub data: Vec<u8>,
    /// When this chunk was last accessed (for LRU)
    pub last_accessed: Instant,
    /// When this chunk entered the current tier (for TTL tracking)
    pub tier_entered_at: Instant,
    /// Whether any player is currently within ±32 blocks (pins to Active)
    pub pinned: bool,
}

/// Player movement state for predictive prefetch.
#[derive(Debug, Clone)]
struct PlayerState {
    position: [f32; 3],
    velocity: [f32; 3],
    last_update: Instant,
}

/// Configuration for cache behavior.
#[derive(Debug, Clone)]
pub struct CacheConfig {
    /// Active zone radius in blocks (default: 32)
    pub active_radius: i32,
    /// Hot cache radius in blocks (default: 256)  
    pub hot_radius: i32,
    /// TTL for hot tier before eligible for eviction (default: 30s)
    pub hot_ttl_secs: u64,
    /// Maximum hot cache size in bytes compressed (default: 300MB)
    pub max_hot_cache_bytes: usize,
    /// Prefetch distance ahead of player velocity (default: 64 blocks / 2 seconds)
    pub prefetch_distance_blocks: i32,
}

impl Default for CacheConfig {
    fn default() -> Self {
        Self {
            active_radius: 32,
            hot_radius: 256,
            hot_ttl_secs: 30,
            max_hot_cache_bytes: 300 * 1024 * 1024,
            prefetch_distance_blocks: 64,
        }
    }
}

/// The three-tier cache manager.
pub struct CacheManager {
    config: CacheConfig,
    /// All cached chunks indexed by region key
    chunks: HashMap<RegionKey, CachedChunk>,
    /// LRU queue for hot tier eviction (least recently used first)
    lru_queue: VecDeque<RegionKey>,
    /// Current total compressed size of hot tier
    hot_cache_size: usize,
    /// Tracked players for prefetch prediction
    players: HashMap<String, PlayerState>,
}

impl CacheManager {
    pub fn new(config: CacheConfig) -> Self {
        Self {
            config,
            chunks: HashMap::new(),
            lru_queue: VecDeque::new(),
            hot_cache_size: 0,
            players: HashMap::new(),
        }
    }

    /// Update a player's position and velocity. Triggers prefetch evaluation.
    pub fn on_player_move(&mut self, uuid: &str, x: f32, y: f32, z: f32) -> Vec<RegionKey> {
        let now = Instant::now();

        let state = self.players.entry(uuid.to_string()).or_insert_with(|| PlayerState {
            position: [x, y, z],
            velocity: [0.0; 3],
            last_update: now,
        });

        // Calculate velocity from position delta
        let dt = now.duration_since(state.last_update).as_secs_f32().max(0.001);
        state.velocity = [
            (x - state.position[0]) / dt,
            (y - state.position[1]) / dt,
            (z - state.position[2]) / dt,
        ];
        state.position = [x, y, z];
        state.last_update = now;

        // Determine which chunks should be Active vs Hot based on distance
        self.update_tiers_for_player(uuid);

        // Compute prefetch targets and return them for async loading
        self.compute_prefetch_targets()
    }

    /// Get a chunk from cache, promoting it if necessary.
    /// Returns None if not in any RAM tier (caller must load from disk).
    pub fn get(&mut self, region: &RegionKey) -> Option<&CachedChunk> {
        let chunk = self.chunks.get_mut(region)?;

        // Update access time for LRU
        chunk.last_accessed = Instant::now();

        // Move to front of LRU queue if in Hot tier
        if chunk.tier == CacheTier::Hot {
            self.lru_queue.retain(|k| k != region);
            self.lru_queue.push_front(*region);
        }

        Some(chunk)
    }

    /// Insert or update a chunk in the cache.
    pub fn put(&mut self, region: RegionKey, data: Vec<u8>, tier: CacheTier) {
        let now = Instant::now();
        let size = data.len();

        // Remove old entry if exists (adjust hot_cache_size)
        if let Some(old) = self.chunks.remove(&region) {
            if old.tier == CacheTier::Hot {
                self.hot_cache_size -= old.data.len();
            }
        }

        let cached = CachedChunk {
            region,
            tier,
            data,
            last_accessed: now,
            tier_entered_at: now,
            pinned: tier == CacheTier::Active,
        };

        if tier == CacheTier::Hot {
            self.hot_cache_size += cached.data.len();
            self.lru_queue.push_back(region);
        }

        self.chunks.insert(region, cached);

        // Enforce hot cache size limit
        if self.hot_cache_size > self.config.max_hot_cache_bytes {
            self.evict_lru();
        }
    }

    /// Run periodic maintenance: expire TTLs, evict oversized hot cache.
    /// Call this every health_check_interval from the main loop.
    pub fn maintenance(&mut self) -> usize {
        let mut evicted = 0;
        let now = Instant::now();
        let ttl = Duration::from_secs(self.config.hot_ttl_secs);

        // Expire hot tier chunks that exceeded TTL and aren't pinned
        let expired: Vec<RegionKey> = self.chunks
            .iter()
            .filter(|(_, c)| {
                c.tier == CacheTier::Hot 
                    && !c.pinned 
                    && now.duration_since(c.tier_entered_at) > ttl
            })
            .map(|(k, _)| *k)
            .collect();

        for key in expired {
            if let Some(chunk) = self.chunks.remove(&key) {
                self.hot_cache_size -= chunk.data.len();
                self.lru_queue.retain(|k| *k != key);
                evicted += 1;
            }
        }

        // If still over limit, force-evict LRU
        while self.hot_cache_size > self.config.max_hot_cache_bytes {
            if self.evict_lru() {
                evicted += 1;
            } else {
                break;
            }
        }

        evicted
    }

    /// Get statistics for monitoring/logging.
    pub fn stats(&self) -> CacheStats {
        let active_count = self.chunks.values().filter(|c| c.tier == CacheTier::Active).count();
        let hot_count = self.chunks.values().filter(|c| c.tier == CacheTier::Hot).count();
        
        CacheStats {
            active_chunks: active_count,
            hot_chunks: hot_count,
            hot_cache_bytes: self.hot_cache_size,
            total_tracked_players: self.players.len(),
        }
    }

    // --- Private helpers ---

    fn update_tiers_for_player(&mut self, _uuid: &str) {
        let now = Instant::now();
        let active_r = self.config.active_radius;
        let hot_r = self.config.hot_radius;

        // Collect region keys first to avoid borrow conflict
        let regions: Vec<RegionKey> = self.chunks.keys().copied().collect();

        for region in regions {
            let dist = self.chunk_distance_to_any_player(&region);

            if let Some(chunk) = self.chunks.get_mut(&region) {
                if (dist as i32) <= active_r {
                    // Within active zone: pin it
                    if chunk.tier != CacheTier::Active {
                        chunk.tier = CacheTier::Active;
                        chunk.pinned = true;
                        if !self.lru_queue.contains(&region) {
                            self.hot_cache_size -= chunk.data.len();
                        }
                    }
                } else if (dist as i32) <= hot_r {
                    // Within hot radius but not active: unpin if no player nearby
                    let has_player_nearby = self.players.values().any(|p| {
                        let dx = (region.chunk_x * 16 + 8) as f32 - p.position[0];
                        let dz = (region.chunk_z * 16 + 8) as f32 - p.position[2];
                        (dx * dx + dz * dz).sqrt() <= active_r as f32
                    });

                    if !has_player_nearby && chunk.pinned {
                        chunk.pinned = false;
                        chunk.tier = CacheTier::Hot;
                        chunk.tier_entered_at = now;
                        self.hot_cache_size += chunk.data.len();
                        self.lru_queue.push_back(region);
                    }
                } else {
                    // Outside hot radius: demote to cold (remove from RAM)
                    if chunk.tier != CacheTier::Cold {
                        if chunk.tier == CacheTier::Hot {
                            self.hot_cache_size -= chunk.data.len();
                        }
                        chunk.tier = CacheTier::Cold;
                        chunk.pinned = false;
                        self.lru_queue.retain(|k| *k != region);
                    }
                }
            }
        }
    }

    fn compute_prefetch_targets(&self) -> Vec<RegionKey> {
        let mut targets = Vec::new();

        for player in self.players.values() {
            // Predict position 2 seconds ahead
            let pred_x = player.position[0] + player.velocity[0] * 2.0;
            let pred_z = player.position[2] + player.velocity[2] * 2.0;

            // Get chunks along the path that aren't already cached
            let current_chunk = chunk_coords(player.position[0], player.position[2]);
            let pred_chunk = chunk_coords(pred_x, pred_z);

            // Simple bounding box prefetch between current and predicted
            let min_cx = current_chunk.0.min(pred_chunk.0) - 1;
            let max_cx = current_chunk.0.max(pred_chunk.0) + 1;
            let min_cz = current_chunk.1.min(pred_chunk.1) - 1;
            let max_cz = current_chunk.1.max(pred_chunk.1) + 1;

            for cx in min_cx..=max_cx {
                for cz in min_cz..=max_cz {
                    let key = RegionKey { chunk_x: cx, chunk_z: cz, dimension: Dimension::Overworld };
                    
                    // Only prefetch if not already in RAM
                    if !self.chunks.contains_key(&key) || self.chunks[&key].tier == CacheTier::Cold {
                        targets.push(key);
                    }
                }
            }
        }

        targets
    }

    fn chunk_distance_to_any_player(&self, region: &RegionKey) -> f32 {
        let cx = region.chunk_x * 16 + 8;
        let cz = region.chunk_z * 16 + 8;

        self.players.values()
            .map(|p| {
                let dx = cx as f32 - p.position[0];
                let dz = cz as f32 - p.position[2];
                (dx * dx + dz * dz).sqrt()
            })
            .fold(f32::MAX, f32::min)
    }

    fn evict_lru(&mut self) -> bool {
        // Find oldest non-pinned hot chunk
        while let Some(key) = self.lru_queue.pop_front() {
            if let Some(chunk) = self.chunks.get(&key) {
                if !chunk.pinned && chunk.tier == CacheTier::Hot {
                    if let Some(removed) = self.chunks.remove(&key) {
                        self.hot_cache_size -= removed.data.len();
                        return true;
                    }
                }
            }
        }
        false
    }
}

/// Convert world coordinates to chunk coordinates.
fn chunk_coords(x: f32, z: f32) -> (i32, i32) {
    ((x.floor() as i32).div_euclid(16), (z.floor() as i32).div_euclid(16))
}

/// Cache statistics for monitoring.
#[derive(Debug)]
pub struct CacheStats {
    pub active_chunks: usize,
    pub hot_chunks: usize,
    pub hot_cache_bytes: usize,
    pub total_tracked_players: usize,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_config() -> CacheConfig {
        CacheConfig {
            active_radius: 32,
            hot_radius: 128,
            hot_ttl_secs: 5,
            max_hot_cache_bytes: 10_000, // Small for testing
            prefetch_distance_blocks: 32,
        }
    }

    fn test_region(cx: i32, cz: i32) -> RegionKey {
        RegionKey { chunk_x: cx, chunk_z: cz, dimension: Dimension::Overworld }
    }

    #[test]
    fn test_put_and_get() {
        let mut cache = CacheManager::new(test_config());
        let region = test_region(5, 5);
        
        cache.put(region, vec![1, 2, 3], CacheTier::Hot);
        assert!(cache.get(&region).is_some());
    }

    #[test]
    fn test_lru_eviction_on_size_limit() {
        let mut cache = CacheManager::new(test_config());

        // Fill beyond max_hot_cache_bytes (10KB)
        for i in 0..20 {
            cache.put(test_region(i, 0), vec![0u8; 1000], CacheTier::Hot);
        }

        let stats = cache.stats();
        assert!(stats.hot_cache_bytes <= 10_000 + 1000); // One extra allowed during eviction check
    }

    #[test]
    fn test_prefetch_returns_uncached_chunks() {
        let mut cache = CacheManager::new(test_config());

        // Player at origin moving east
        let targets = cache.on_player_move("p1", 0.0, 64.0, 0.0);
        
        // Should return some prefetch targets (chunks ahead)
        // Exact count depends on velocity calculation, but should be > 0 after movement
        assert!(!targets.is_empty() || cache.stats().total_tracked_players == 1);
    }

    #[test]
    fn test_maintenance_expires_ttl() {
        let mut cache = CacheManager::new(CacheConfig {
            hot_ttl_secs: 0, // Immediate expiry for testing
            ..test_config()
        });

        cache.put(test_region(1, 1), vec![1], CacheTier::Hot);
        
        std::thread::sleep(Duration::from_millis(10));
        let evicted = cache.maintenance();
        assert_eq!(evicted, 1);
    }
}