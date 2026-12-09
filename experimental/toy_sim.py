"""Toy authoritative simulation used to prove the distributed-tick plumbing.

This is NOT Minecraft. It is a 2D stand-in with the same shape of problem:
entities with per-tick AI, a tick counter, and a canonical state hash. The
coordinator and the worker both import it, so "the server re-simulates to verify"
and "the client simulates to offload" run exactly the same code.

Replace this module with a Forge bridge to get real zombies. Everything else in
experimental/ is meant to stay unchanged.
"""
from __future__ import annotations

import hashlib
import json
import math
import random

REGION = 16            # blocks per region edge
VIEW_RADIUS = 2        # regions a player keeps loaded (5x5)
MAX_SPEED = 0.6        # blocks per tick; anything faster is rejected
TICK_RATE = 20


def region_of(x: float, z: float) -> tuple[int, int]:
    return (int(math.floor(x / REGION)), int(math.floor(z / REGION)))


def region_center(region: tuple[int, int]) -> tuple[float, float]:
    return (region[0] * REGION + REGION / 2.0, region[1] * REGION + REGION / 2.0)


class Entity:
    __slots__ = ("eid", "kind", "x", "z", "vx", "vz", "hp", "wander")

    def __init__(self, eid: int, kind: str, x: float, z: float, hp: float = 20.0):
        self.eid = eid
        self.kind = kind
        self.x = x
        self.z = z
        self.vx = 0.0
        self.vz = 0.0
        self.hp = hp
        self.wander = 0

    def to_wire(self) -> dict:
        # NOTE: every field that influences the next tick must be serialised,
        # otherwise the verifier and the client diverge for honest workers too.
        return {"id": self.eid, "kind": self.kind, "x": round(self.x, 3),
                "z": round(self.z, 3), "hp": round(self.hp, 2),
                "wander": self.wander,
                "vx": round(self.vx, 4), "vz": round(self.vz, 4)}

    @classmethod
    def from_wire(cls, d: dict) -> "Entity":
        e = cls(int(d["id"]), str(d.get("kind", "mob")), float(d["x"]), float(d["z"]),
                float(d.get("hp", 20.0)))
        e.wander = int(d.get("wander", 0))
        e.vx = float(d.get("vx", 0.0))
        e.vz = float(d.get("vz", 0.0))
        return e


def quantize(entities) -> None:
    """Store exactly what the wire carries.

    The verifier and the client must start each tick from identical numbers.
    The coordinator keeps full-precision floats otherwise, and rounding drift
    alone makes honest workers look like cheaters after a few ticks.
    """
    for e in entities:
        e.x = round(e.x, 3)
        e.z = round(e.z, 3)
        e.hp = round(e.hp, 2)


def canonical(entities: list[Entity]) -> str:
    """Order-independent hash of the state a client claims it produced."""
    rows = sorted((e.eid, round(e.x, 2), round(e.z, 2), round(e.hp, 2)) for e in entities)
    blob = json.dumps(rows, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def step(entities: list[Entity], players: list[tuple[float, float]],
         tick: int, rng_seed: int) -> list[Entity]:
    """One tick of the stand-in AI: chase the nearest player, otherwise wander."""
    rng = random.Random(rng_seed ^ (tick * 2654435761))
    for e in entities:
        target = None
        best = 1e9
        for (px, pz) in players:
            d = (px - e.x) ** 2 + (pz - e.z) ** 2
            if d < best:
                best, target = d, (px, pz)

        if target is not None and best < 18.0 ** 2:
            dx, dz = target[0] - e.x, target[1] - e.z
            dist = math.hypot(dx, dz) or 1.0
            e.vx, e.vz = dx / dist, dz / dist
        else:
            if e.wander <= 0:
                e.wander = rng.randint(20, 60)
                ang = rng.random() * math.tau
                e.vx, e.vz = math.cos(ang), math.sin(ang)
            e.wander -= 1

        speed = min(MAX_SPEED, math.hypot(e.vx, e.vz) * MAX_SPEED)
        e.x += e.vx * speed
        e.z += e.vz * speed

        # keep entities inside one region's neighbourhood so a single owner can
        # be responsible for them (the real mod would use chunk ownership)
        rx, rz = region_of(e.x, e.z)
        cx, cz = region_center((rx, rz))
        if abs(e.x - cx) > REGION / 2 or abs(e.z - cz) > REGION / 2:
            e.vx, e.vz = -e.vx, -e.vz
            e.x = min(max(e.x, cx - REGION / 2), cx + REGION / 2)
            e.z = min(max(e.z, cz - REGION / 2), cz + REGION / 2)
    return entities


def spawn_world(n_per_region: int = 6, regions=((-1, -1), (0, 0), (1, 1), (0, 1), (-1, 0))) -> dict:
    """Initial world: a fixed population, so server and client start identical."""
    entities: dict[int, Entity] = {}
    eid = 1
    rng = random.Random(1234)
    for (rx, rz) in regions:
        for _ in range(n_per_region):
            x = rx * REGION + rng.uniform(2, REGION - 2)
            z = rz * REGION + rng.uniform(2, REGION - 2)
            entities[eid] = Entity(eid, "zombie", x, z)
            eid += 1
    return entities


def validate_move(prev: Entity, now: Entity) -> str | None:
    """Hard constraints the coordinator enforces on every client delta."""
    dist = math.hypot(now.x - prev.x, now.z - prev.z)
    if dist > MAX_SPEED * 3:            # allow 3 ticks of catch-up
        return f"entity {now.eid} moved {dist:.2f} (max {MAX_SPEED * 3:.2f})"
    if not (0.0 <= now.hp <= 20.0):
        return f"entity {now.eid} hp out of range: {now.hp}"
    if abs(now.x) > 1e5 or abs(now.z) > 1e5:
        return f"entity {now.eid} out of world bounds"
    return None
