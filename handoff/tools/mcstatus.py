#!/usr/bin/env python3
"""Speak the Minecraft 1.12.2 (protocol 340) server-list protocol.

Proves the whole chain end to end without a GUI client:
    client -> Pi tailnet IP -> socat -> reverse SSH -> PC Forge

Prints the server's version, MOTD and player counts, or exits non-zero.
"""
import json
import socket
import struct
import sys


def write_varint(value: int) -> bytes:
    out = b""
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out += bytes([byte | 0x80])
        else:
            out += bytes([byte])
            return out


def read_varint(sock) -> int:
    num = 0
    shift = 0
    while True:
        chunk = sock.recv(1)
        if not chunk:
            raise EOFError("connection closed while reading varint")
        byte = chunk[0]
        num |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return num
        shift += 7
        if shift > 35:
            raise ValueError("varint too long")


def read_exact(sock, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("connection closed")
        buf += chunk
    return buf


def handshake(host: str, port: int, protocol: int = 340) -> bytes:
    payload = write_varint(0x00)
    payload += write_varint(protocol)
    payload += write_varint(len(host.encode())) + host.encode()
    payload += struct.pack(">H", port)
    payload += write_varint(1)  # next state: status
    return write_varint(len(payload)) + payload


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 25565

    sock = socket.create_connection((host, port), timeout=10)
    sock.settimeout(10)
    sock.sendall(handshake(host, port))
    sock.sendall(write_varint(1) + write_varint(0x00))  # status request

    length = read_varint(sock)
    body = read_exact(sock, length)
    packet_id = body[0]
    if packet_id != 0x00:
        print(f"unexpected packet id: {packet_id:#x}")
        return 2

    # string: varint length + utf-8 json
    str_len = 0
    shift = 0
    offset = 1
    while True:
        byte = body[offset]
        offset += 1
        str_len |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7

    payload = json.loads(body[offset:offset + str_len].decode("utf-8"))
    version = payload.get("version", {})
    players = payload.get("players", {})
    description = payload.get("description", "")
    if isinstance(description, dict):
        description = description.get("text", "")

    print("MC_STATUS_OK")
    print(f"  version : {version.get('name')} (protocol {version.get('protocol')})")
    print(f"  motd    : {description}")
    print(f"  players : {players.get('online')}/{players.get('max')}")
    sock.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"MC_STATUS_FAIL: {type(exc).__name__}: {exc}")
        sys.exit(1)
