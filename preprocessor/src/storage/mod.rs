//! Storage layer: SQLite WAL + three-tier cache manager + batch writer.
//! 
//! Architecture (ARCHITECTURE.md §4):
//!   Tier 1 (Active):     ZRAM, uncompressed, pinned while player present
//!   Tier 2 (Hot):        ZRAM, zstd compressed, LRU with 30s TTL  
//!   Tier 3 (Cold/Disk):  SD card SQLite, batched writes every 5s or 100 deltas

pub mod sqlite_store;
pub mod cache_manager;
pub mod batch_writer;

pub use sqlite_store::{SqliteStore, SignedChunkDelta};
pub use cache_manager::{CacheManager, CacheTier, CachedChunk, CacheConfig, CacheStats};
pub use batch_writer::{BatchWriter, BatchWriterConfig};