"""Reference worker: simulates whatever regions the coordinator hands it.

    python worker.py --name A
    python worker.py --name B --cheat freeze     # for detection tests
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time

import toy_sim as sim


def run(name: str, port: int, cheat: str | None) -> int:
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.sendall((json.dumps({"t": "hello", "name": name}) + "\n").encode())
    buf = b""
    simulated = 0
    started = time.time()

    while True:
        try:
            chunk = sock.recv(65536)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("t") != "assign":
                continue

            region = tuple(msg["region"])
            entities = [sim.Entity.from_wire(d) for d in msg.get("entities") or []]
            players = [tuple(p) for p in msg.get("players") or []]
            tick = int(msg.get("tick", 0))

            if cheat == "freeze":
                pass                                   # never move
            elif cheat == "teleport":
                for e in entities:
                    e.x += 8.0
            else:
                sim.step(entities, players, tick, int(msg.get("seed", tick)))

            sock.sendall((json.dumps({
                "t": "result", "tick": tick, "region": list(region),
                "entities": [e.to_wire() for e in entities],
                "hash": sim.canonical(entities),
            }) + "\n").encode())
            simulated += 1

    print(f"[{name}] closed after {simulated} region-ticks in {time.time()-started:.1f}s")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="worker")
    ap.add_argument("--port", type=int, default=40100)
    ap.add_argument("--cheat", choices=["freeze", "teleport"], default=None)
    a = ap.parse_args()
    try:
        sys.exit(run(a.name, a.port, a.cheat))
    except KeyboardInterrupt:
        sys.exit(0)
