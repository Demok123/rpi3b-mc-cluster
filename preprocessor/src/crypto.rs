//! Cryptographic operations: HMAC signing, Merkle tree hashing.
//! Uses `ring` for constant-time HMAC verification and SHA-256.

use ring::hmac;
use sha2::{Sha256, Digest};

/// Server-side HMAC key for signing chunk deltas.
pub struct HmacKey {
    key: hmac::Key,
}

impl HmacKey {
    /// Create a new HMAC-SHA256 key from raw bytes.
    pub fn from_bytes(bytes: &[u8]) -> Self {
        let key = hmac::Key::new(hmac::HMAC_SHA256, bytes);
        Self { key }
    }

    /// Generate from a hex string (for config file loading).
    pub fn from_hex(hex_str: &str) -> Result<Self, String> {
        let bytes = hex_decode(hex_str)?;
        Ok(Self::from_bytes(&bytes))
    }

    /// Sign arbitrary data, returning 32-byte HMAC-SHA256 tag.
    pub fn sign(&self, data: &[u8]) -> [u8; 32] {
        let tag = hmac::sign(&self.key, data);
        let mut result = [0u8; 32];
        result.copy_from_slice(tag.as_ref());
        result
    }

    /// Verify a signature against data. Returns true if valid.
    pub fn verify(&self, data: &[u8], signature: &[u8; 32]) -> bool {
        // ring's verify is constant-time and returns Result
        hmac::verify(&self.key, data, signature).is_ok()
    }
}

/// Compute SHA-256 hash of arbitrary data.
pub fn sha256(data: &[u8]) -> [u8; 32] {
    let mut hasher = Sha256::new();
    hasher.update(data);
    let result = hasher.finalize();
    let mut output = [0u8; 32];
    output.copy_from_slice(&result);
    output
}

/// Compute Merkle root from a list of leaf hashes.
/// Uses simple binary pairing (odd nodes are duplicated).
pub fn merkle_root(leaves: &[[u8; 32]]) -> [u8; 32] {
    if leaves.is_empty() {
        return [0u8; 32];
    }

    let mut level: Vec<[u8; 32]> = leaves.to_vec();

    while level.len() > 1 {
        let mut next_level = Vec::with_capacity((level.len() + 1) / 2);

        let mut i = 0;
        while i < level.len() {
            let left = &level[i];
            let right = if i + 1 < level.len() { &level[i + 1] } else { left }; // Duplicate odd node

            let mut combined = [0u8; 64];
            combined[..32].copy_from_slice(left);
            combined[32..].copy_from_slice(right);

            next_level.push(sha256(&combined));
            i += 2;
        }

        level = next_level;
    }

    level[0]
}

/// Compute a region hash from block changes (for aggregation).
pub fn compute_region_hash(changes: &[crate::types::BlockChange]) -> [u8; 32] {
    // Serialize changes deterministically for hashing
    let serialized = serde_json::to_string(changes)
        .expect("BlockChange should always be serializable");
    sha256(serialized.as_bytes())
}

/// Simple hex decoder (for loading keys from config).
fn hex_decode(hex: &str) -> Result<Vec<u8>, String> {
    if hex.len() % 2 != 0 {
        return Err("Hex string must have even length".to_string());
    }

    (0..hex.len())
        .step_by(2)
        .map(|i| {
            u8::from_str_radix(&hex[i..i + 2], 16)
                .map_err(|e| format!("Invalid hex at position {}: {}", i, e))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_hmac_sign_verify() {
        let key = HmacKey::from_bytes(b"test-secret-key-for-hmac");
        let data = b"chunk delta payload data";

        let signature = key.sign(data);
        assert!(key.verify(data, &signature));

        // Tampered data should fail
        let tampered = b"tampered payload data!";
        assert!(!key.verify(tampered, &signature));
    }

    #[test]
    fn test_hmac_from_hex() {
        let hex = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef";
        let key = HmacKey::from_hex(hex).unwrap();
        let data = b"test";
        let sig = key.sign(data);
        assert!(key.verify(data, &sig));
    }

    #[test]
    fn test_sha256_deterministic() {
        let data = b"hello world";
        let hash1 = sha256(data);
        let hash2 = sha256(data);
        assert_eq!(hash1, hash2);

        // Different input = different hash
        let hash3 = sha256(b"hello worlD");
        assert_ne!(hash1, hash3);
    }

    #[test]
    fn test_merkle_root_single_leaf() {
        let leaf = sha256(b"single");
        let root = merkle_root(&[leaf]);
        assert_eq!(root, leaf); // Single leaf = root
    }

    #[test]
    fn test_merkle_root_two_leaves() {
        let leaf1 = sha256(b"leaf1");
        let leaf2 = sha256(b"leaf2");
        let root = merkle_root(&[leaf1, leaf2]);

        // Verify manually
        let mut combined = [0u8; 64];
        combined[..32].copy_from_slice(&leaf1);
        combined[32..].copy_from_slice(&leaf2);
        let expected = sha256(&combined);

        assert_eq!(root, expected);
    }

    #[test]
    fn test_merkle_root_odd_leaves() {
        let leaves: Vec<[u8; 32]> = (0..5)
            .map(|i| sha256(format!("leaf{}", i).as_bytes()))
            .collect();

        let root = merkle_root(&leaves);
        // Should not panic, should produce deterministic result
        let root2 = merkle_root(&leaves);
        assert_eq!(root, root2);
    }

    #[test]
    fn test_merkle_root_empty() {
        let root = merkle_root(&[]);
        assert_eq!(root, [0u8; 32]);
    }
}