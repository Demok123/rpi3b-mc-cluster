"""End-to-end demo of the distributed-tick backbone.

    python demo.py

Starts a coordinator, two workers (A honest, B cheating), drives 30 ticks, then
removes the owner to exercise region handoff. Prints the coordinator's counters
so the acceptance criteria in README.md can be checked mechanically.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import coordinator
import toy_sim as sim

PORT = 40100
HERE = os.path.dirname(os.path.abspath(__file__))


def spawn(name: str, cheat: str | None = None) -> subprocess.Popen:
    cmd = [sys.executable, os.path.join(HERE, "worker.py"),
           "--name", name, "--port", str(PORT)]
    if cheat:
        cmd += ["--cheat", cheat]
    return subprocess.Popen(cmd, cwd=HERE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def main() -> int:
    coord = coordinator.Coordinator(PORT)
    a = spawn("A")                 # honest, owns the origin
    c = spawn("C")                 # honest, takes over after A leaves
    b = spawn("B", cheat="freeze")  # dishonest, parked far away
    ok = coord.wait_workers(3, timeout=10)
    print(f"[demo] workers connected: {ok}")

    coord.set_player("A", 0.0, 0.0)
    coord.set_player("C", 16.0, 16.0)   # close enough to inherit A's regions
    coord.set_player("B", 8.0, 40.0)   # owns region (0,1) which has entities

    t0 = time.time()
    ticks = 30
    for i in range(ticks):
        coord.tick_once()
        time.sleep(0.02)
    dt = time.time() - t0

    print(f"[demo] ran {ticks} ticks in {dt:.2f}s ({ticks/dt:.0f} tick/s)")
    print(f"[demo] stats after honest+cheating run: {coord.stats}")

    # --- handoff: the owner of the origin region disappears ----------------
    owner_before = dict(coord.owner)
    coord.set_player("A", 0.0, None)     # A leaves
    moved = [r for r, o in owner_before.items() if coord.owner.get(r) != o]
    print(f"[demo] regions reassigned after A left: {len(moved)}")
    for _ in range(8):
        coord.tick_once()
        time.sleep(0.02)
    print(f"[demo] stats after handoff: {coord.stats}")

    alive = [w for w in coord.workers.values() if w.alive]
    banned = [w.cid for w in alive if w.banned]
    print(f"[demo] workers alive={len(alive)} banned={banned}")

    for p in (a, b, c):
        p.terminate()
    for p in (a, b, c):
        try:
            p.wait(3)
        except subprocess.TimeoutExpired:
            p.kill()

    # --- verdict -----------------------------------------------------------
    checks = [
        ("honest worker applied most ticks", coord.stats["applied"] > ticks),
        ("cheating worker detected", coord.stats["mismatch"] > 0),
        ("cheating worker blacklisted", coord.stats["banned"] >= 1),
        ("regions handed over", len(moved) > 0 or coord.stats["handoffs"] > 0),
    ]
    print("\n=== acceptance ===")
    fail = 0
    for name, passed in checks:
        print(f"  {'PASS' if passed else 'FAIL'}  {name}")
        fail += 0 if passed else 1
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
