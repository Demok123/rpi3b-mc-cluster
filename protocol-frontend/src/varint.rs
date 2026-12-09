//! VarInt / VarLong encoding/decoding for MC Protocol 340.
//! 
//! While ghast-protocol provides these, we wrap them here for convenience
//! and to ensure consistent error handling across the frontend.

use anyhow::{Result, bail};

/// Maximum bytes for a VarInt (5 bytes = 32 bits)
const MAX_VARINT_BYTES: usize = 5;
/// Maximum bytes for a VarLong (10 bytes = 64 bits)  
const MAX_VARLONG_BYTES: usize = 10;

/// Read a VarInt from a byte slice. Returns (value, bytes_consumed).
pub fn read_varint(buf: &[u8]) -> Result<(i32, usize)> {
    let mut value: i32 = 0;
    let mut shift: u32 = 0;

    for i in 0..MAX_VARINT_BYTES {
        if i >= buf.len() {
            bail!("Unexpected end of buffer reading VarInt");
        }

        let byte = buf[i];
        value |= ((byte & 0x7F) as i32) << shift;

        if byte & 0x80 == 0 {
            return Ok((value, i + 1));
        }

        shift += 7;
    }

    bail!("VarInt exceeds {} bytes", MAX_VARINT_BYTES);
}

/// Write a VarInt to a byte vector. Returns number of bytes written.
pub fn write_varint(buf: &mut Vec<u8>, mut value: i32) -> usize {
    let start_len = buf.len();

    loop {
        let mut byte = (value & 0x7F) as u8;
        value >>= 7;

        if value != 0 {
            byte |= 0x80;
        }

        buf.push(byte);

        if value == 0 {
            break;
        }
    }

    buf.len() - start_len
}

/// Read a VarLong from a byte slice. Returns (value, bytes_consumed).
pub fn read_varlong(buf: &[u8]) -> Result<(i64, usize)> {
    let mut value: i64 = 0;
    let mut shift: u32 = 0;

    for i in 0..MAX_VARLONG_BYTES {
        if i >= buf.len() {
            bail!("Unexpected end of buffer reading VarLong");
        }

        let byte = buf[i];
        value |= ((byte & 0x7F) as i64) << shift;

        if byte & 0x80 == 0 {
            return Ok((value, i + 1));
        }

        shift += 7;
    }

    bail!("VarLong exceeds {} bytes", MAX_VARLONG_BYTES);
}

/// Write a VarLong to a byte vector.
pub fn write_varlong(buf: &mut Vec<u8>, mut value: i64) -> usize {
    let start_len = buf.len();

    loop {
        let mut byte = (value & 0x7F) as u8;
        value >>= 7;

        if value != 0 {
            byte |= 0x80;
        }

        buf.push(byte);

        if value == 0 {
            break;
        }
    }

    buf.len() - start_len
}

/// Read a length-prefixed string (VarInt length + UTF-8 bytes).
pub fn read_string(buf: &[u8]) -> Result<(String, usize)> {
    let (len, varint_size) = read_varint(buf)?;

    if len < 0 || len > 32767 {
        bail!("String length out of bounds: {}", len);
    }

    let str_start = varint_size;
    let str_end = str_start + len as usize;

    if str_end > buf.len() {
        bail!("String data exceeds buffer");
    }

    let s = std::str::from_utf8(&buf[str_start..str_end])
        .map_err(|e| anyhow::anyhow!("Invalid UTF-8 in string: {}", e))?
        .to_string();

    Ok((s, str_end))
}

/// Write a length-prefixed string.
pub fn write_string(buf: &mut Vec<u8>, s: &str) {
    write_varint(buf, s.len() as i32);
    buf.extend_from_slice(s.as_bytes());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_varint_roundtrip() {
        let test_values = vec![0, 1, 127, 128, 25565, -1, i32::MAX, i32::MIN];

        for val in test_values {
            let mut buf = Vec::new();
            write_varint(&mut buf, val);

            let (decoded, consumed) = read_varint(&buf).unwrap();
            assert_eq!(decoded, val, "VarInt roundtrip failed for {}", val);
            assert_eq!(consumed, buf.len());
        }
    }

    #[test]
    fn test_varint_known_encoding() {
        // Protocol 340 example: VarInt 0 = [0x00]
        let mut buf = Vec::new();
        write_varint(&mut buf, 0);
        assert_eq!(buf, vec![0x00]);

        // VarInt 1 = [0x01]
        buf.clear();
        write_varint(&mut buf, 1);
        assert_eq!(buf, vec![0x01]);

        // VarInt 25565 (MC default port) = [0xDD, 0xC3, 0x01]
        buf.clear();
        write_varint(&mut buf, 25565);
        assert_eq!(buf, vec![0xDD, 0xC3, 0x01]);
    }

    #[test]
    fn test_varlong_roundtrip() {
        let test_values: Vec<i64> = vec![0, 1, 127, 128, i64::MAX / 2, -1];

        for val in test_values {
            let mut buf = Vec::new();
            write_varlong(&mut buf, val);

            let (decoded, _) = read_varlong(&buf).unwrap();
            assert_eq!(decoded, val);
        }
    }

    #[test]
    fn test_string_roundtrip() {
        let mut buf = Vec::new();
        write_string(&mut buf, "Hello MC!");

        let (decoded, consumed) = read_string(&buf).unwrap();
        assert_eq!(decoded, "Hello MC!");
        assert_eq!(consumed, buf.len());
    }

    #[test]
    fn test_read_varint_truncated() {
        // Only 1 byte with continuation bit set → should error
        let buf = vec![0x80];
        assert!(read_varint(&buf).is_err());
    }
}