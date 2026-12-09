"""Reference coordinator for the distributed-tick PoC.

Responsibilities (this is the "server" in the design):

  * decide who owns which region, from player positions
  * dispatch one tick of work per owned region
  * validate every delta (hard constraints) before applying it
  * sample-verify a fraction of deltas by re-simulating them itself
  * hand a region to another worker when its owner disconnects
  * blacklist a worker that keeps failing verification

Run it through demo.py; it is a library plus a TCP endpoint, not a daemon.
"""
from __future__ import annotations

import json
import queue
import socket
import threading
import time

import toy_sim as sim

SAMPLE_EVERY = 4          # verify 1 tick out of 4 per region
SUSPICIOUS_LIMIT = 3      # mismatches before the worker is banned


class Worker:
    def __init__(self, cid: str, conn: socket.socket):
        self.cid = cid
        self.conn = conn
        self.out = queue.Queue()
        self.alive = True
        self.suspicious = 0
        self.banned = False
        self.regions: set[tuple[int, int]] = set()
        threading.Thread(target=self._writer, daemon=True).start()

    def send(self, msg: dict) -> None:
        self.out.put(json.dumps(msg) + "\n")

    def _writer(self) -> None:
        while self.alive:
            try:
                line = self.out.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.conn.sendall(line.encode())
            except OSError:
                self.alive = False


class Coordinator:
    def __init__(self, port: int = 40100):
        self.entities: dict[int, sim.Entity] = sim.spawn_world()
        sim.quantize(list(self.entities.values()))   # match wire precision from tick 0
        self.players: dict[str, tuple[float, float]] = {}
        self.workers: dict[str, Worker] = {}
        self.owner: dict[tuple[int, int], str] = {}
        self.tick = 0
        self.inbox: queue.Queue = queue.Queue()
        self.port = port
        self.stats = {"applied": 0, "rejected": 0, "sampled": 0, "mismatch": 0,
                      "handoffs": 0, "reclaimed": 0, "banned": 0}
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(8)
        threading.Thread(target=self._accept, daemon=True).start()

    # -- connections ------------------------------------------------------- #
    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buf = b""
        cid = None
        while True:
            try:
                chunk = conn.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("t") == "hello":
                    cid = str(msg.get("name", f"w{len(self.workers)}"))[:24]
                    self.workers[cid] = Worker(cid, conn)
                    self.workers[cid].send({"t": "welcome", "id": cid})
                else:
                    self.inbox.put((cid, msg))
        if cid and cid in self.workers:
            self._on_disconnect(cid)

    def _on_disconnect(self, cid: str) -> None:
        w = self.workers.pop(cid, None)
        if not w:
            return
        w.alive = False
        lost = [r for r, o in self.owner.items() if o == cid]
        for r in lost:
            del self.owner[r]
        for r in lost:
            self._maybe_assign(r, exclude=cid)
        if lost:
            print(f"[coord] worker {cid} left; {len(lost)} region(s) reassigned")

    # -- ownership --------------------------------------------------------- #
    def alive_players(self) -> dict[str, tuple[float, float]]:
        return {k: v for k, v in self.players.items() if v is not None}

    def _owner_for(self, region: tuple[int, int]) -> str | None:
        """Nearest player within view radius owns the region; tie -> first added."""
        players = self.alive_players()
        if not players:
            return None
        best_name, best_d = None, 1e18
        cx, cz = sim.region_center(region)
        for name, (px, pz) in players.items():
            d = (px - cx) ** 2 + (pz - cz) ** 2
            if d < best_d:
                best_name, best_d = name, d
        if best_d > (sim.VIEW_RADIUS * sim.REGION) ** 2:
            return None
        return best_name

    def _maybe_assign(self, region: tuple[int, int], exclude: str | None = None) -> None:
        want = self._owner_for(region)
        if want is None or want == exclude or want not in self.workers:
            return
        if self.workers[want].banned:
            return
        cur = self.owner.get(region)
        if cur == want:
            return
        self.owner[region] = want
        self.workers[want].regions.add(region)
        if cur and cur in self.workers:
            self.workers[cur].regions.discard(region)
        px, pz = self.players[want]
        self.workers[want].send({
            "t": "assign", "tick": self.tick, "region": list(region),
            "entities": self._region_entities(region), "players": [[px, pz]],
            "seed": self.tick, "handoff": cur is not None,
        })
        if cur is not None:
            self.stats["handoffs"] += 1

    def _region_entities(self, region: tuple[int, int]) -> list[dict]:
        out = []
        for e in self.entities.values():
            if sim.region_of(e.x, e.z) == region:
                out.append(e.to_wire())
        return out

    # -- tick -------------------------------------------------------------- #
    def tick_once(self) -> None:
        self.tick += 1

        # 1. plan ownership (no messages here)
        wanted: set[tuple[int, int]] = set()
        for name, (px, pz) in self.alive_players().items():
            rx, rz = sim.region_of(px, pz)
            for dx in range(-sim.VIEW_RADIUS, sim.VIEW_RADIUS + 1):
                for dz in range(-sim.VIEW_RADIUS, sim.VIEW_RADIUS + 1):
                    reg = (rx + dx, rz + dz)
                    if self._owner_for(reg) == name:
                        wanted.add(reg)

        handed: set[tuple[int, int]] = set()
        for reg in sorted(wanted):
            want = self._owner_for(reg)
            if want is None or want not in self.workers or self.workers[want].banned:
                continue
            old = self.owner.get(reg)
            if old != want:
                self.owner[reg] = want
                self.workers[want].regions.add(reg)
                if old and old in self.workers:
                    self.workers[old].regions.discard(reg)
                if old is not None:
                    handed.add(reg)
                    self.stats["handoffs"] += 1

        # 2. dispatch exactly ONCE per owned region per tick
        players_now = list(self.alive_players().values())
        self._players_for_tick = players_now
        for reg, owner in list(self.owner.items()):
            w = self.workers.get(owner)
            if not w or not w.alive or w.banned:
                continue
            px, pz = self.players.get(owner, (0.0, 0.0))
            w.send({
                "t": "assign", "tick": self.tick, "region": list(reg),
                "entities": self._region_entities(reg),
                "players": [list(p) for p in players_now],
                "seed": self.tick, "handoff": reg in handed,
            })

        deadline = time.time() + 0.12
        seen: set[tuple[int, int]] = set()
        while time.time() < deadline:
            try:
                cid, msg = self.inbox.get(timeout=0.02)
            except queue.Empty:
                continue
            if msg.get("t") != "result":
                continue
            # ignore stale results from a previous tick's dispatch
            if int(msg.get("tick", -1)) != self.tick:
                continue
            reg = tuple(msg.get("region") or ())
            if reg in seen:
                continue
            seen.add(reg)
            self._handle_result(cid, reg, msg)

        for reg, owner in list(self.owner.items()):
            if reg not in seen:
                # nobody produced this tick in time: take the region back
                self.stats["reclaimed"] += 1
                self._owner_self_simulate(reg)
                self.owner.pop(reg, None)

    def _owner_self_simulate(self, region: tuple[int, int]) -> None:
        ents = [e for e in self.entities.values() if sim.region_of(e.x, e.z) == region]
        if not ents:
            return
        sim.step(ents, getattr(self, '_players_for_tick', []), self.tick, self.tick)
        sim.quantize(ents)

    def _handle_result(self, cid: str, region: tuple[int, int], msg: dict) -> None:
        w = self.workers.get(cid)
        if not w or w.banned:
            return
        claimed = [sim.Entity.from_wire(d) for d in (msg.get("entities") or [])]
        prev = {e.eid: e for e in self.entities.values()}
        for e in claimed:
            old = prev.get(e.eid)
            if old is None:
                w.suspicious += 1
                self.stats["rejected"] += 1
                return
            err = sim.validate_move(old, e)
            if err:
                print(f"[coord] reject {cid} {region}: {err}")
                w.suspicious += 1
                self.stats["rejected"] += 1
                return

        sampled = (self.tick % SAMPLE_EVERY) == 0
        if sampled:
            truth = [sim.Entity.from_wire(e.to_wire()) for e in
                     (prev[x.eid] for x in claimed)]
            sim.step(truth, getattr(self, '_players_for_tick', []), self.tick, self.tick)
            sim.quantize(truth)   # compare at wire precision, not full float precision
            self.stats["sampled"] += 1
            if sim.canonical(truth) != sim.canonical(claimed):
                w.suspicious += 1
                self.stats["mismatch"] += 1
                print(f"[coord] SAMPLE MISMATCH from {cid} in {region} "
                      f"(suspicious={w.suspicious})")
                for a, b in zip(sorted(truth, key=lambda e: e.eid), sorted(claimed, key=lambda e: e.eid)):
                    if (round(a.x,2), round(a.z,2)) != (round(b.x,2), round(b.z,2)):
                        print(f"    eid={a.eid} d=({a.x-b.x:+.6f},{a.z-b.z:+.6f}) truth=({a.x:.6f},{a.z:.6f}) claimed=({b.x:.6f},{b.z:.6f})")
                if w.suspicious >= SUSPICIOUS_LIMIT and not w.banned:
                    w.banned = True
                    self.stats["banned"] += 1
                    print(f"[coord] worker {cid} BLACKLISTED")
                    for r in list(self.owner):
                        if self.owner[r] == cid:
                            del self.owner[r]
                return

        for e in claimed:
            self.entities[e.eid] = e
        self.stats["applied"] += 1

    # -- control used by the demo ------------------------------------------ #
    def set_player(self, name: str, x: float, z: float | None) -> None:
        if z is None:
            self.players.pop(name, None)
            for reg, owner in list(self.owner.items()):
                if owner == name:
                    del self.owner[reg]
                    self._maybe_assign(reg)
        else:
            self.players[name] = (x, z)

    def wait_workers(self, n: int, timeout: float = 10.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if len(self.workers) >= n:
                return True
            time.sleep(0.05)
        return False
