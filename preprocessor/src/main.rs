//! Preprocessing Engine main entry point.
//! 
//! Runs the full pipeline: receive deltas from protocol frontend channel →
//! process through pipeline stages → batch write to SQLite → serve cache reads.
//! 
//! Resource budget on RPi3B:
//!   - RAM: ~30MB working set (pipeline buffers + SQLite cache)
//!   - CPU: <10% of one core (dedup/filter/aggregate are O(n) with small n)
//!   - Disk: batched writes every 5s or 100 deltas, zstd compressed

use anyhow::Result;
use std::time::Duration;
use tracing::{info, warn};
use tracing_subscriber::EnvFilter;

use preprocessor::{
    PreprocessingPipeline, SqliteStore, CacheManager, BatchWriter,
    types::*, crypto::HmacKey,
    storage::cache_manager::CacheConfig,
    storage::batch_writer::BatchWriterConfig,
};

/// Configuration loaded from environment or config file.
#[derive(Debug, Clone)]
struct AppConfig {
    db_path: String,
    hmac_key_hex: String,
    mc_protocol: u16,
    batch_max_size: usize,
    batch_max_age_secs: u64,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            db_path: "/home/mc/server/worlds.db".to_string(),
            hmac_key_hex: "deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef".to_string(),
            mc_protocol: MC_PROTOCOL_1_12_2,
            batch_max_size: 100,
            batch_max_age_secs: 5,
        }
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    // Initialize logging
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| EnvFilter::new("info,rpi3b_preprocessor=debug"))
        )
        .init();

    info!("=== RPi3B Preprocessing Engine v0.1 ===");
    info!("MC Protocol: {}", MC_PROTOCOL_1_12_2);

    let config = AppConfig::default();

    // Initialize components
    let hmac_key = HmacKey::from_hex(&config.hmac_key_hex)
        .map_err(|e| anyhow::anyhow!("Invalid HMAC key: {}", e))?;
    let _pipeline = PreprocessingPipeline::new(hmac_key, config.mc_protocol);
    info!("Pipeline initialized");

    let db_path = std::path::Path::new(&config.db_path);
    let store = SqliteStore::open(db_path)?;
    info!("SQLite store opened at {:?}", db_path);

    // RPi3B-specific cache config (ARCHITECTURE.md §4.4)
    let cache_config = CacheConfig {
        active_radius: 32,
        hot_radius: 256,
        hot_ttl_secs: 30,
        max_hot_cache_bytes: 300 * 1024 * 1024, // 300MB compressed in ZRAM
        prefetch_distance_blocks: 64,
    };
    let mut cache_manager = CacheManager::new(cache_config);
    info!("Cache manager initialized (active=±32 blocks, hot=256 blocks/300MB)");

    let batch_config = BatchWriterConfig {
        max_batch_size: config.batch_max_size,
        max_batch_age: Duration::from_secs(config.batch_max_age_secs),
        channel_capacity: 500,
    };
    let batch_writer = BatchWriter::new(store, batch_config);
    info!("Batch writer configured (max {} deltas or {}s)", 
        config.batch_max_size, config.batch_max_age_secs);

    info!("All components initialized. Ready to receive deltas.");
    info!("Press Ctrl+C to shutdown gracefully.");

    // Main loop: periodic maintenance + stats logging.
    // In production, a crossbeam channel receiver would feed deltas here.
    // For now, this validates that all components initialize and run correctly.
    
    let mut tick_count = 0u64;

    loop {
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(10)) => {
                tick_count += 1;

                // Run cache maintenance (TTL expiry, LRU eviction)
                let evicted = cache_manager.maintenance();

                // Log stats every 6 ticks (~1 minute)
                if tick_count % 6 == 0 {
                    let stats = cache_manager.stats();
                    let buffered = batch_writer.buffered_count();

                    info!(
                        "Stats: active={} hot={} hot_mem={}KB players={} buffered={} evicted={}",
                        stats.active_chunks,
                        stats.hot_chunks,
                        stats.hot_cache_bytes / 1024,
                        stats.total_tracked_players,
                        buffered,
                        evicted,
                    );
                }
            }
            _ = tokio::signal::ctrl_c() => {
                info!("Received SIGINT, initiating graceful shutdown...");
                break;
            }
        }
    }

    // Cleanup
    info!("Flushing remaining batches...");
    batch_writer.flush()?;
    info!("Shutdown complete.");

    Ok(())
}