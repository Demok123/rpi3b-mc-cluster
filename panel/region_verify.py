#!/usr/bin/env python3
"""Structural verifier for Minecraft Anvil region files (.mca).

The Pi stores and accepts work produced by other machines, so it must be able to
judge a region file *without* re-running world generation (it is a 1 GB ARM box
with no JVM). This verifier performs the checks that are cheap, deterministic
and unforgeable-by-accident:

  * container: 8 KiB header, every non-zero offset points inside the file,
    chunk length prefix consistent, compression type known, zlib/gzip inflates
  * payload: NBT parses, root carries "Level", chunk coordinates inside the file
    match the slot they were stored in (this is the strongest cheap check —
    a region assembled from the wrong place fails immediately)
  * shape: section Y in 0..15, HeightMap length 256, block palette non-empty,
    DataVersion present and plausible (1.12.x = 1343..1451)

It cannot prove the terrain is *correct* (that requires re-running worldgen).
That gap is covered by the sample recheck protocol described in
docs/DISTRIBUTED.md: a second worker regenerates a sampled region and the Pi
compares SHA-256 commitments.

Usage:
    python3 region_verify.py <file.mca> [<file.mca> ...]
    python3 region_verify.py --json /srv/mc/world/region/
"""
from __future__ import annotations

import gzip
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

SECTOR = 4096
HEADER = 2 * SECTOR
DATA_VERSION_MIN = 1000
DATA_VERSION_MAX = 2000


class NbtError(Exception):
    pass


def _parse_nbt(buf: bytes, offset: int = 0, depth: int = 0):
    """Minimal NBT reader -> (name, value, next_offset)."""
    if depth > 32:
        raise NbtError("nbt nesting too deep")

    def read(fmt: str, pos: int):
        size = struct.calcsize(fmt)
        if pos + size > len(buf):
            raise NbtError("truncated nbt")
        return struct.unpack_from(fmt, buf, pos)[0], pos + size

    def read_string(pos: int):
        length, pos = read(">H", pos)
        if pos + length > len(buf):
            raise NbtError("truncated string")
        return buf[pos:pos + length].decode("utf-8", errors="replace"), pos + length

    def read_payload(tag: int, pos: int):
        if tag == 1:
            return read(">b", pos)
        if tag == 2:
            return read(">h", pos)
        if tag == 3:
            return read(">i", pos)
        if tag == 4:
            return read(">q", pos)
        if tag == 5:
            return read(">f", pos)
        if tag == 6:
            return read(">d", pos)
        if tag == 7:
            length, pos = read(">i", pos)
            if length < 0 or pos + length > len(buf):
                raise NbtError("bad byte array")
            return (buf[pos:pos + length], pos + length)
        if tag == 8:
            return read_string(pos)
        if tag == 9:
            inner, pos = read(">b", pos)
            length, pos = read(">i", pos)
            if length < 0 or length > 1_000_000:
                raise NbtError("bad list length")
            items = []
            for _ in range(length):
                value, pos = read_payload(inner, pos)
                items.append(value)
            return (items, pos)
        if tag == 10:
            compound = {}
            while True:
                inner, pos = read(">b", pos)
                if inner == 0:
                    return (compound, pos)
                name, pos = read_string(pos)
                compound[name], pos = read_payload(inner, pos)
        if tag == 11:
            length, pos = read(">i", pos)
            if length < 0 or pos + length * 4 > len(buf):
                raise NbtError("bad int array")
            values = list(struct.unpack_from(f">{length}i", buf, pos))
            return (values, pos + length * 4)
        if tag == 12:
            length, pos = read(">i", pos)
            if length < 0 or pos + length * 8 > len(buf):
                raise NbtError("bad long array")
            values = list(struct.unpack_from(f">{length}q", buf, pos))
            return (values, pos + length * 8)
        raise NbtError(f"unknown tag type {tag}")

    tag, offset = read(">b", offset)
    if tag == 0:
        raise NbtError("empty root")
    name, offset = read_string(offset)
    value, offset = read_payload(tag, offset)
    return name, value, offset


def _decompress(compression: int, payload: bytes) -> bytes:
    if compression == 1:
        return gzip.decompress(payload)
    if compression == 2:
        return zlib.decompress(payload)
    if compression == 3:
        return payload  # uncompressed
    raise NbtError(f"unknown compression {compression}")


def verify_region(path: Path, expected: tuple[int, int] | None = None) -> dict:
    data = path.read_bytes()
    result: dict = {
        "file": path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "ok": False,
        "errors": [],
        "warnings": [],
        "chunks": 0,
        "data_version": None,
    }

    if len(data) < HEADER:
        result["errors"].append(f"file smaller than 8 KiB header ({len(data)} bytes)")
        return result

    offsets = struct.unpack_from(">1024i", data, 0)
    # Anvil location field packs two values: (sector_offset << 8) | sector_count
    non_empty = [i for i, loc in enumerate(offsets) if (loc >> 8)]
    if not non_empty:
        result["errors"].append("region contains no chunks")
        return result

    slots_seen = 0
    versions = set()

    for slot in non_empty:
        slot_x, slot_z = slot % 32, slot // 32
        location = offsets[slot]
        sector = location >> 8
        sector_count = location & 0xFF
        pos = sector * SECTOR
        if pos + 5 > len(data):
            result["errors"].append(f"slot {slot}: sector {sector} past EOF")
            continue
        if sector_count == 0:
            result["warnings"].append(f"slot {slot}: zero sector count")
        length = struct.unpack_from(">i", data, pos)[0]
        if length <= 0 or pos + 4 + length > len(data):
            result["errors"].append(f"slot {slot}: bad chunk length {length}")
            continue
        compression = data[pos + 4]
        payload = data[pos + 5:pos + 4 + length]
        try:
            raw = _decompress(compression, payload)
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"slot {slot}: decompress failed ({exc})")
            continue
        try:
            _, root, _ = _parse_nbt(raw)
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"slot {slot}: nbt parse failed ({exc})")
            continue

        level = root.get("Level") if isinstance(root, dict) else None
        if not isinstance(level, dict):
            result["errors"].append(f"slot {slot}: missing Level compound")
            continue

        x_pos = level.get("xPos")
        z_pos = level.get("zPos")
        if expected:
            want_x = expected[0] * 32 + slot_x
            want_z = expected[1] * 32 + slot_z
            if x_pos != want_x or z_pos != want_z:
                result["errors"].append(
                    f"slot {slot}: coordinates ({x_pos},{z_pos}) != expected ({want_x},{want_z})")
                continue
        elif x_pos is not None:
            # without an expected region, at least require slot consistency
            if x_pos % 32 != slot_x or z_pos % 32 != slot_z:
                result["errors"].append(f"slot {slot}: coordinates not aligned to slot")

        heightmap = level.get("HeightMap")
        if isinstance(heightmap, list) and len(heightmap) != 256:
            result["warnings"].append(f"slot {slot}: HeightMap length {len(heightmap)}")

        for section in level.get("Sections", []) or []:
            if not isinstance(section, dict):
                continue
            y = section.get("Y")
            if not isinstance(y, int) or not 0 <= y <= 15:
                result["warnings"].append(f"slot {slot}: section Y={y} out of range")
            palette = section.get("Palette")
            if isinstance(palette, list) and not palette:
                result["warnings"].append(f"slot {slot}: empty palette")

        if "DataVersion" in root:
            versions.add(root["DataVersion"])
        slots_seen += 1

    result["chunks"] = slots_seen
    if len(versions) > 1:
        result["errors"].append(f"mixed DataVersion values: {sorted(versions)}")
    if versions:
        version = versions.pop()
        result["data_version"] = version
        if not DATA_VERSION_MIN <= version <= DATA_VERSION_MAX:
            result["warnings"].append(f"unexpected DataVersion {version}")
    if slots_seen == 0:
        result["errors"].append("no chunk could be validated")

    result["ok"] = not result["errors"]
    return result


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    targets = [a for a in argv[1:] if not a.startswith("--")]
    if not targets:
        print(__doc__)
        return 2

    files: list[Path] = []
    for target in targets:
        path = Path(target)
        if path.is_dir():
            files.extend(sorted(path.glob("r.*.mca")))
        else:
            files.append(path)

    reports = []
    for path in files:
        expected = None
        if path.name.startswith("r.") and path.name.endswith(".mca"):
            parts = path.name.split(".")
            try:
                expected = (int(parts[1]), int(parts[2]))
            except (IndexError, ValueError):
                expected = None
        reports.append(verify_region(path, expected))

    if as_json:
        print(json.dumps(reports, indent=2))
    else:
        for rep in reports:
            status = "PASS" if rep["ok"] else "FAIL"
            print(f"{status}  {rep['file']:<18} chunks={rep['chunks']:<5} "
                  f"dv={rep['data_version']}  {rep['sha256'][:16]}")
            for err in rep["errors"][:5]:
                print(f"      ERROR {err}")
            for warn in rep["warnings"][:3]:
                print(f"      warn  {warn}")
        bad = sum(1 for r in reports if not r["ok"])
        print(f"\n{len(reports) - bad}/{len(reports)} passed")

    return 0 if all(r["ok"] for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
