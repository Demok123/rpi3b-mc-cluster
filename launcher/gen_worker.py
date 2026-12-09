#!/usr/bin/env python3
"""Distributed pregeneration worker.

One job = one region file (32x32 chunks). The worker:

  1. leases a job from the Pi (panel /api/gen/lease)
  2. points the Forge server's spawn at that region (level.dat patch)
  3. starts the server, lets it generate the spawn chunk area, stops it cleanly
  4. uploads the resulting r.<x>.<z>.mca to the Pi
  5. marks the job complete (the Pi merges it into the master world)

No mods, no protocol hacks: this is the same worldgen the live server runs,
just executed on spare CPU elsewhere. Measured cost on this PC: ~15 s/region.

Usage:
    python gen_worker.py --once
    python gen_worker.py --loop --name pc1
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
SERVER = BASE / "server"
GENWORK = BASE / "genwork"
CONFIG = BASE / "config.json"
GEN_PORT = 25567


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def load_config() -> dict:
    with CONFIG.open() as fh:
        return json.load(fh)


def http(url: str, token: str, data: bytes | None = None, headers: dict | None = None,
         method: str | None = None, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-Agent-Token", token)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc


def patch_spawn(level_dat: Path, chunk_x: int, chunk_z: int) -> None:
    """Rewrite SpawnX/SpawnZ in place (same byte layout, no NBT rewrite needed)."""
    raw = gzip.decompress(level_dat.read_bytes())

    def patch(data: bytes, name: str, value: int) -> bytes:
        key = bytes([0x03]) + struct.pack(">H", len(name)) + name.encode()
        idx = data.find(key)
        if idx < 0:
            raise RuntimeError(f"{name} not found in level.dat")
        offset = idx + len(key)
        return data[:offset] + struct.pack(">i", value) + data[offset + 4:]

    raw = patch(raw, "SpawnX", chunk_x * 16 + 8)
    raw = patch(raw, "SpawnZ", chunk_z * 16 + 8)
    level_dat.write_bytes(gzip.compress(raw))


def prepare_workdir() -> Path:
    """A throwaway server dir that shares libraries with the live install."""
    GENWORK.mkdir(exist_ok=True)
    for jar in ("forge-1.12.2-14.23.5.2859.jar", "minecraft_server.1.12.2.jar"):
        src = SERVER / jar
        dst = GENWORK / jar
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)

    libs = GENWORK / "libraries"
    if not libs.exists():
        src = SERVER / "libraries"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(libs), str(src)],
                           capture_output=True, text=True)
        else:
            subprocess.run(["ln", "-s", str(src), str(libs)], check=False)

    props = GENWORK / "server.properties"
    props.write_text(
        f"server-port={GEN_PORT}\n"
        "server-ip=127.0.0.1\n"
        "online-mode=false\n"
        "level-name=world\n"
        "spawn-protection=0\n"
        "max-players=1\n"
        "view-distance=4\n"
        "motd=pregen worker\n"
    )
    (GENWORK / "eula.txt").write_text("eula=true\n")
    return GENWORK


def seed_world(workdir: Path, master_level: Path) -> None:
    """Copy the master level.dat so the worker generates with the same seed."""
    world = workdir / "world"
    world.mkdir(exist_ok=True)
    target = world / "level.dat"
    if not target.exists():
        shutil.copy2(master_level, target)


def run_generation(workdir: Path, java: str, region: tuple[int, int]) -> Path:
    chunk_x = region[0] * 32 + 16
    chunk_z = region[1] * 32 + 16
    patch_spawn(workdir / "world" / "level.dat", chunk_x, chunk_z)

    proc = subprocess.Popen(
        [java, "-Xms512M", "-Xmx1024M",
         "-jar", "forge-1.12.2-14.23.5.2859.jar", "nogui"],
        cwd=str(workdir), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, bufsize=1,
    )

    started = time.time()
    deadline = started + 180
    done = False
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            continue
        if "Done (" in line:
            done = True
            log(f"server ready in {time.time() - started:.1f}s")
            break
    if not done:
        proc.kill()
        raise RuntimeError("server never reached Done")

    time.sleep(8)  # let the spawn chunk area finish generating
    proc.stdin.write("stop\n")
    proc.stdin.flush()
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError("server did not stop in time")

    target = workdir / "world" / "region" / f"r.{region[0]}.{region[1]}.mca"
    if not target.exists() or target.stat().st_size <= 8192:
        raise RuntimeError(f"region not generated: {target}")
    return target


def handle_job(cfg: dict, job: dict, base: str, token: str) -> None:
    region = (int(job["rx"]), int(job["rz"]))
    job_id = job["id"]
    log(f"job {job_id} -> region {region}")

    workdir = prepare_workdir()

    # the master level.dat was pulled by the launcher into server/
    seed_world(workdir, SERVER / "world" / "level.dat")

    target = run_generation(workdir, cfg["java"], region)
    size_mb = target.stat().st_size / 1e6
    log(f"generated {target.name} ({size_mb:.1f} MB), uploading ...")

    data = target.read_bytes()
    http(f"{base}/api/gen/upload?job={job_id}", token, data=data,
         headers={"X-File-Name": target.name, "Content-Type": "application/octet-stream"},
         timeout=120)
    result = http(f"{base}/api/gen/complete", token,
                  data=json.dumps({"job": job_id, "ok": True}).encode(),
                  headers={"Content-Type": "application/json"})
    log(f"complete: {result}")


def start_panel_tunnel(cfg: dict) -> tuple[subprocess.Popen, str]:
    """The panel only listens on the Pi's loopback, so open our own -L tunnel."""
    port = int(cfg.get("gen_panel_port", 18081))
    args = [
        cfg["ssh_exe"], "-i", cfg["ssh_key"], "-N",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=NUL",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=20",
        "-L", f"127.0.0.1:{port}:127.0.0.1:8080",
        f"root@{cfg['pi_host']}",
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.5)
    if proc.poll() is not None:
        raise RuntimeError("panel tunnel failed to start")
    return proc, f"http://127.0.0.1:{port}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--name", default=os.environ.get("COMPUTERNAME", "worker"))
    parser.add_argument("--idle-sleep", type=int, default=30)
    args = parser.parse_args()

    cfg = load_config()
    token = cfg["agent_token"]

    tunnel, base = start_panel_tunnel(cfg)
    log(f"panel tunnel up on {base}")
    try:
        return _run(cfg, token, base, args)
    finally:
        tunnel.terminate()


def _run(cfg: dict, token: str, base: str, args) -> int:
    while True:
        try:
            payload = http(f"{base}/api/gen/lease", token,
                           data=json.dumps({"worker": args.name}).encode(),
                           headers={"Content-Type": "application/json"})
        except Exception as exc:  # noqa: BLE001
            log(f"lease failed: {exc}")
            return 1

        job = payload.get("job")
        if not job:
            log("no pending job")
            if args.once:
                return 0
            time.sleep(args.idle_sleep)
            continue

        try:
            handle_job(cfg, job, base, token)
        except Exception as exc:  # noqa: BLE001
            log(f"job {job['id']} failed: {exc}")
            try:
                http(f"{base}/api/gen/complete", token,
                     data=json.dumps({"job": job["id"], "ok": False, "error": str(exc)}).encode(),
                     headers={"Content-Type": "application/json"})
            except Exception:
                pass
            if args.once:
                return 1

        if args.once:
            return 0


if __name__ == "__main__":
    sys.exit(main())
