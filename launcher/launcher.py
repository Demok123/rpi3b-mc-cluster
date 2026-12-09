#!/usr/bin/env python3
"""
mc-launcher v0.1 — PC-side launcher for the RPi3B-hosted Forge 1.12.2 server.

Responsibilities (handoff tasks T5/T6):
  1. Start/stop the Forge server with the bundled portable JRE 8 (system Java 21
     cannot run Forge 1.12.2 — see handoff trap #15).
  2. Maintain ONE reverse SSH tunnel to the Pi carrying two forwards:
       -R 127.0.0.1:<mc_remote_port>:127.0.0.1:<mc_local_port>   (public MC -> PC server)
       -L 127.0.0.1:<panel_forward_port>:127.0.0.1:<panel_port>  (PC -> panel, which
          listens on the Pi's loopback ONLY, so the PC cannot reach it directly)
     Auto-reconnect with backoff 5 -> 10 -> 20 -> 40 s (capped).
  3. Push a heartbeat to the maintenance panel every 5 s through the -L forward:
       POST http://127.0.0.1:<panel_forward_port>/api/agent/heartbeat
       Header: X-Agent-Token: <token from config.json>
     Panel stores the payload and /api/status exposes it with age_s.
  4. Poll GET /api/agent/commands (same header). The panel DRAINS the queue on
     read (mcpanel.take_commands), so no separate "clear" call is needed.
     Supported: mc_start / mc_stop / mc_restart.
  5. World sync (T6): pull the world from the Pi before start, push it back after
     stop. Transfer: tar-over-ssh (the Pi has no scp/sftp — trap #2).

Constraints honored:
  * Python standard library only.
  * All child processes started with argv lists, never shell strings.
  * The agent token lives ONLY in config.json (next to this file), never in code.
  * Logs: logs/launcher-YYYYMMDD.log, logs/mc-console-YYYYMMDD.log,
    logs/tunnel-YYYYMMDD.err (raw ssh stderr).

Windows-only (ssh.exe, tasklist, NUL). Run: python launcher.py  (or launcher.bat).
Stop gracefully with Ctrl+C in the console (graceful = server 'stop' command +
world push + tunnel teardown).
"""

import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
from collections import deque
from datetime import datetime
from pathlib import Path

# --------------------------------------------------------------------------- #
# paths & config
# --------------------------------------------------------------------------- #

def base_dir() -> Path:
    """Directory holding launcher.py (or the frozen exe). config.json + logs live here."""
    if getattr(sys, "frozen", False):  # PyInstaller onefile
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE = base_dir()

DEFAULTS = {
    # required (config.json must set these)
    "java": "",                # absolute path to jre8 ...\bin\java.exe
    "server_dir": "",          # absolute path to the Forge server directory
    "server_jar": "",          # forge jar filename inside server_dir
    "ssh_key": "",             # absolute path to the SSH private key
    "agent_token": "",         # panel agent token (X-Agent-Token)
    # optional (defaults shown)
    "ssh_exe": r"C:\Windows\System32\OpenSSH\ssh.exe",
    "jvm_args": ["-Xms512M", "-Xmx2048M"],
    "pi_host": "192.168.10.2",
    "mc_local_port": 25566,
    "mc_remote_port": 25565,
    "panel_forward_port": 18080,
    "panel_port": 8080,
    "world_sync": True,
    "pi_world_dir": "/srv/mc/world",
    "auto_start": True,
    "heartbeat_interval": 5,
    "command_interval": 5,
    "server_version": "1.12.2",
}

REQUIRED = ("java", "server_dir", "server_jar", "ssh_key", "agent_token")

log = logging.getLogger("launcher")


def _resolve(value):
    """Relative config values resolve against the launcher directory."""
    if isinstance(value, str) and value and not os.path.isabs(value):
        return str((BASE / value).resolve())
    return value


def load_config() -> dict:
    path = BASE / "config.json"
    if not path.exists():
        print(f"FATAL: config.json not found next to launcher ({path})", file=sys.stderr)
        sys.exit(2)
    try:
        # utf-8-sig: tolerate a BOM (PowerShell's `Set-Content -Encoding UTF8`
        # writes one, and plain utf-8 then fails with "Unexpected UTF-8 BOM").
        with open(path, "r", encoding="utf-8-sig") as fh:
            user_cfg = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"FATAL: cannot read config.json: {exc}", file=sys.stderr)
        sys.exit(2)
    cfg = dict(DEFAULTS)
    cfg.update(user_cfg)
    missing = [k for k in REQUIRED if not str(cfg.get(k, "")).strip()]
    if missing:
        print(f"FATAL: config.json missing required keys: {missing}", file=sys.stderr)
        sys.exit(2)
    for key in ("java", "server_dir", "ssh_key", "ssh_exe"):
        cfg[key] = _resolve(cfg[key])
    return cfg


def setup_logging() -> None:
    log_dir = BASE / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )
    log.setLevel(logging.INFO)
    log.propagate = False
    fh = logging.FileHandler(log_dir / f"launcher-{stamp}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)


def _nul() -> str:
    return "NUL" if os.name == "nt" else "/dev/null"


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


# --------------------------------------------------------------------------- #
# SSH tunnel (MC reverse forward + panel local forward, self-healing)
# --------------------------------------------------------------------------- #

class Tunnel(threading.Thread):
    name = "tunnel"

    def __init__(self, cfg: dict, stop_event: threading.Event):
        super().__init__(daemon=True)
        self.cfg = cfg
        self._stop = stop_event
        self._proc = None
        self._err_fh = None

    def _ssh_base(self) -> list:
        return [
            self.cfg["ssh_exe"],
            "-i", self.cfg["ssh_key"],
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", f"UserKnownHostsFile={_nul()}",
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4",
        ]

    def run(self) -> None:
        log_dir = BASE / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d")
        self._err_fh = open(log_dir / f"tunnel-{stamp}.err", "ab")
        backoff = 5
        remote = f"127.0.0.1:{self.cfg['mc_remote_port']}:127.0.0.1:{self.cfg['mc_local_port']}"
        local = f"127.0.0.1:{self.cfg['panel_forward_port']}:127.0.0.1:{self.cfg['panel_port']}"
        target = f"root@{self.cfg['pi_host']}"
        while not self._stop.is_set():
            argv = self._ssh_base() + [
                "-N",
                "-o", "ExitOnForwardFailure=yes",
                "-R", remote,
                "-L", local,
                target,
            ]
            log.info("tunnel: starting ssh -R %s -L %s", remote, local)
            start = time.time()
            try:
                self._proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=self._err_fh,
                    stderr=self._err_fh,
                )
            except OSError as exc:
                log.error("tunnel: cannot spawn ssh: %s", exc)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 40)
                continue
            log.info("tunnel: ssh pid=%s started", self._proc.pid)
            rc = self._proc.wait()
            duration = time.time() - start
            self._proc = None
            if self._stop.is_set():
                break
            log.warning("tunnel: ssh exited rc=%s after %.0fs", rc, duration)
            if duration > 120:
                backoff = 5  # stable session -> fresh start
            log.info("tunnel: reconnecting in %ss", backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 40)
        try:
            if self._err_fh:
                self._err_fh.close()
        except OSError:
            pass
        log.info("tunnel: thread exited")

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# Forge server lifecycle + world sync
# --------------------------------------------------------------------------- #

class Server:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._lock = threading.RLock()
        self._proc = None
        self._pump = None
        self._console_fh = None
        self._state = "stopped"          # stopped | starting | running | stopping
        self._done = threading.Event()
        self._players = 0
        self._players_lock = threading.Lock()
        self._push_lock = threading.Lock()   # one world push at a time
        self._recent = deque(maxlen=80)   # console ring buffer for remote commands
        self._push_pending = False

    # -- state accessors (used by heartbeat thread) -------------------------

    def state(self) -> str:
        with self._lock:
            return self._state

    def players(self) -> int:
        with self._players_lock:
            return self._players

    def pid(self):
        with self._lock:
            return self._proc.pid if self._proc is not None else None

    # -- ssh helpers ---------------------------------------------------------

    def _ssh_base(self) -> list:
        return [
            self.cfg["ssh_exe"],
            "-i", self.cfg["ssh_key"],
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", f"UserKnownHostsFile={_nul()}",
            "-o", "ConnectTimeout=10",
        ]

    def _tar(self):
        tar = shutil.which("tar")
        if not tar:
            log.error("world sync: tar.exe not found on PATH; sync skipped")
        return tar

    def _pi_has_world(self) -> bool:
        argv = self._ssh_base() + [f"root@{self.cfg['pi_host']}",
                                   f"test -f {self.cfg['pi_world_dir']}/level.dat"]
        try:
            rc = subprocess.run(argv, capture_output=True, timeout=30).returncode
            return rc == 0
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("world sync: cannot reach Pi to check world: %s", exc)
            return False

    def _pull_mods(self) -> bool:
        """Mirror /srv/mc/mods from the Pi into server/mods.

        The Pi is the canonical store; whatever the panel holds wins. This is
        what makes "upload a .jar in the panel" actually take effect on the
        machine that runs the server.
        """
        tar = self._tar()
        if not tar:
            return False
        server_dir = Path(self.cfg["server_dir"])
        staging = server_dir / f"mods.stage-{_stamp()}"
        staging.mkdir(parents=True, exist_ok=True)
        log.info("mods sync: pulling mods from Pi ...")
        rc1 = rc2 = -1
        try:
            p1 = subprocess.Popen(
                self._ssh_base() + [f"root@{self.cfg['pi_host']}",
                                    "mkdir -p /srv/mc/mods && tar -czf - -C /srv/mc mods"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            p2 = subprocess.Popen([tar, "-xzf", "-", "-C", str(staging)],
                                  stdin=p1.stdout)
            p1.stdout.close()
            try:
                rc2 = p2.wait(timeout=300)
            except subprocess.TimeoutExpired:
                p2.kill()
                log.error("mods sync: local tar timed out (300s)")
            rc1 = p1.wait(timeout=60)
        except (subprocess.SubprocessError, OSError) as exc:
            log.error("mods sync: failed to start: %s", exc)
            shutil.rmtree(staging, ignore_errors=True)
            return False

        new_mods = staging / "mods"
        if rc1 == 0 and rc2 == 0 and new_mods.is_dir():
            mods = server_dir / "mods"
            if mods.exists():
                shutil.rmtree(mods, ignore_errors=True)
            new_mods.rename(mods)
            shutil.rmtree(staging, ignore_errors=True)
            jars = len(list(mods.glob("*.jar")))
            log.info("mods sync: %d enabled jar(s) in %s", jars, mods)
            return True
        shutil.rmtree(staging, ignore_errors=True)
        log.warning("mods sync: skipped (rc ssh=%s tar=%s)", rc1, rc2)
        return False

    # -- T6: world pull (before start) / push (after stop) -------------------

    def _level_mtime(self, remote: bool) -> float:
        """level.dat mtime, locally or on the Pi (0.0 when unknown)."""
        if remote:
            argv = self._ssh_base() + [
                f"root@{self.cfg['pi_host']}",
                f"stat -c %Y {self.cfg['pi_world_dir']}/level.dat 2>/dev/null || echo 0",
            ]
            try:
                out = subprocess.run(argv, capture_output=True, text=True, timeout=20)
                return float((out.stdout or "0").strip() or 0)
            except (subprocess.SubprocessError, OSError, ValueError):
                return 0.0
        try:
            return (Path(self.cfg["server_dir"]) / "world" / "level.dat").stat().st_mtime
        except OSError:
            return 0.0

    def _pull_world(self) -> bool:
        if not self._pi_has_world():
            log.info("world sync: no world on Pi yet (or Pi unreachable); skip pull")
            return True
        tar = self._tar()
        if not tar:
            return False
        server_dir = Path(self.cfg["server_dir"])
        ts = _stamp()
        staging = server_dir / f"world.stage-{ts}"
        staging.mkdir(parents=True, exist_ok=True)
        log.info("world sync: pulling world from Pi ...")
        t0 = time.time()
        rc1 = rc2 = -1
        p1 = p2 = None
        try:
            p1 = subprocess.Popen(
                self._ssh_base() + [f"root@{self.cfg['pi_host']}",
                                    "tar -czf - -C /srv/mc world"],
                stdout=subprocess.PIPE)
            p2 = subprocess.Popen([tar, "-xzf", "-", "-C", str(staging)],
                                  stdin=p1.stdout)
            p1.stdout.close()
            try:
                rc2 = p2.wait(timeout=600)
            except subprocess.TimeoutExpired:
                p2.kill()
                log.error("world sync: local tar timed out (600s)")
            rc1 = p1.wait(timeout=60)
        except (subprocess.SubprocessError, OSError) as exc:
            log.error("world sync: pull failed to start: %s", exc)
        dt = time.time() - t0
        new_world = staging / "world"
        if rc1 == 0 and rc2 == 0 and new_world.is_dir():
            world = server_dir / "world"
            bak = None
            if world.exists():
                bak = server_dir / f"world.bak-{ts}"
                world.rename(bak)
            new_world.rename(world)
            try:
                staging.rmdir()
            except OSError:
                pass
            log.info("world sync: pulled in %.1fs (previous local -> %s)",
                     dt, bak.name if bak else "none")
            self._rotate_baks(server_dir, keep=3)
            return True
        failed = server_dir / f"world.stage-FAILED-{ts}"
        try:
            staging.rename(failed)
        except OSError:
            pass
        log.error("world sync: pull FAILED rc(ssh)=%s rc(tar)=%s after %.1fs; "
                  "keeping current local world (staging kept at %s)",
                  rc1, rc2, dt, failed)
        return False

    def _push_world_safe(self) -> bool:
        """Serialise pushes: the stop path and the player-left path can overlap."""
        if not self._push_lock.acquire(blocking=False):
            log.info("world sync: a push is already running; skipping this one")
            return False
        try:
            return self._push_world()
        finally:
            self._push_lock.release()

    def _push_after_leave(self) -> None:
        time.sleep(3)  # let the server finish writing playerdata / region files
        if self._state not in ("running", "stopping"):
            return
        log.info("world sync: last player left -> pushing world")
        self._push_world_safe()

    def _push_world(self) -> bool:
        tar = self._tar()
        if not tar:
            self._push_pending = True
            return False
        server_dir = Path(self.cfg["server_dir"])
        world = server_dir / "world"
        if not world.is_dir():
            log.info("world sync: no local world directory; skip push")
            return True
        log.info("world sync: pushing world to Pi ...")
        t0 = time.time()
        rc1 = rc2 = -1
        try:
            p1 = subprocess.Popen([tar, "-czf", "-", "world"],
                                  cwd=str(server_dir), stdout=subprocess.PIPE)
            p2 = subprocess.Popen(
                self._ssh_base() + [f"root@{self.cfg['pi_host']}",
                                    "mkdir -p /srv/mc && tar -xzf - -C /srv/mc"],
                stdin=p1.stdout)
            p1.stdout.close()
            try:
                rc2 = p2.wait(timeout=600)
            except subprocess.TimeoutExpired:
                p2.kill()
                log.error("world sync: remote tar timed out (600s)")
            rc1 = p1.wait(timeout=60)
        except (subprocess.SubprocessError, OSError) as exc:
            log.error("world sync: push failed to start: %s", exc)
        dt = time.time() - t0
        if rc1 == 0 and rc2 == 0:
            self._push_pending = False
            log.info("world sync: pushed in %.1fs", dt)
            return True
        self._push_pending = True
        log.error("world sync: push FAILED rc(tar)=%s rc(ssh)=%s after %.1fs; "
                  "WORLD NOT BACKED UP TO PI - retry with another mc_stop",
                  rc1, rc2, dt)
        return False

    @staticmethod
    def _rotate_baks(server_dir: Path, keep: int) -> None:
        """Runtime housekeeping: keep the newest `keep` world.bak-* copies.

        These are launcher-generated runtime copies (not project files); older
        ones are removed so the local disk cannot grow without bound. Every
        removal is logged.
        """
        baks = sorted(server_dir.glob("world.bak-*"))
        for old in baks[:-keep] if len(baks) > keep else []:
            try:
                shutil.rmtree(old)
                log.info("world sync: removed old backup %s (keep=%d)", old.name, keep)
            except OSError as exc:
                log.warning("world sync: could not remove old backup %s: %s", old.name, exc)

    # -- start / stop / restart ----------------------------------------------

    def start(self) -> bool:
        with self._lock:
            if self._state in ("starting", "running"):
                log.info("mc_start ignored (state=%s)", self._state)
                return True
            if not _port_free(self.cfg["mc_local_port"]):
                log.error("mc_start aborted: local port %s already in use",
                          self.cfg["mc_local_port"])
                return False
            if self.cfg.get("world_sync", True):
                # The Pi is meant to be authoritative, but a killed server never
                # gets to push, so the Pi's copy can be older than the local one.
                # Pulling in that case silently rolls the world (and player
                # positions) back — so compare level.dat mtimes and let the newer
                # side win.
                local_m = self._level_mtime(remote=False)
                remote_m = self._level_mtime(remote=True)
                if local_m and local_m > remote_m + 2:
                    log.warning("world sync: local world is NEWER than the Pi "
                                "(%.0f > %.0f) -> pushing instead of pulling",
                                local_m, remote_m)
                    self._push_world_safe()
                else:
                    self._pull_world()  # best effort; failure logged, server still starts
            self._pull_mods()      # best effort; Pi's mod set wins
            java = self.cfg["java"]
            jar = Path(self.cfg["server_dir"]) / self.cfg["server_jar"]
            if not Path(java).exists():
                log.error("mc_start aborted: java not found: %s", java)
                return False
            if not jar.exists():
                log.error("mc_start aborted: server jar not found: %s", jar)
                return False
            argv = [java] + list(self.cfg["jvm_args"]) + ["-jar", str(jar), "nogui"]
            log_dir = BASE / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d")
            self._console_fh = open(log_dir / f"mc-console-{stamp}.log", "ab")
            with self._players_lock:
                self._players = 0
            self._done.clear()
            self._state = "starting"
            log.info("mc_start: %s", " ".join(argv))
            try:
                self._proc = subprocess.Popen(
                    argv,
                    cwd=self.cfg["server_dir"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
            except OSError as exc:
                log.error("mc_start: cannot spawn java: %s", exc)
                self._state = "stopped"
                self._close_console()
                return False
            self._pump = threading.Thread(target=self._pump_console,
                                          name="console-pump", daemon=True)
            self._pump.start()
            deadline = time.time() + 300
            while time.time() < deadline:
                if self._done.is_set() or self._proc.poll() is not None:
                    break
                time.sleep(0.5)
            exited = self._proc.poll() is not None
            if self._done.is_set() and not exited:
                self._state = "running"
                log.info("mc_start: server is RUNNING (Done seen)")
                return True
            if exited:
                rc = self._proc.poll()
                self._proc = None
                self._state = "stopped"
                self._close_console()
                log.error("mc_start: server exited during startup rc=%s "
                          "(see logs/mc-console-*.log)", rc)
                return False
            self._state = "running"
            log.warning("mc_start: 'Done' not seen within 300s but process is alive; "
                        "assuming running - verify in logs/mc-console-*.log")
            return True

    def _pump_console(self) -> None:
        proc = self._proc
        fh = self._console_fh
        try:
            for raw in iter(proc.stdout.readline, b""):
                try:
                    fh.write(raw)
                    fh.flush()
                except (OSError, ValueError):
                    pass
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                self._recent.append(line)
                if "Done (" in line:
                    log.info("SERVER_DONE: %s", line.strip()[:220])
                    self._done.set()
                elif "joined the game" in line:
                    with self._players_lock:
                        self._players += 1
                    log.info("player joined (total tracked=%d)", self.players())
                elif "left the game" in line:
                    with self._players_lock:
                        self._players = max(0, self._players - 1)
                        remaining = self._players
                    log.info("player left (total tracked=%d)", remaining)
                    # Natural save point: a clean disconnect already flushed this
                    # player's data and unloaded their chunks. Pushing here means a
                    # later crash only loses "what happened with nobody online".
                    if remaining == 0 and self.cfg.get("world_sync", True):
                        threading.Thread(target=self._push_after_leave,
                                         daemon=True).start()
                elif ("Failed to bind" in line or "A fatal error" in line
                      or "OutOfMemory" in line):
                    log.error("mc console: %s", line.strip()[:220])
        except Exception as exc:  # noqa: BLE001 - pump must never raise into nowhere
            log.error("console pump error: %s", exc)
        finally:
            self._done.set()  # EOF: unblock start() wait loop
            rc = proc.poll()
            if rc is not None:
                with self._lock:
                    if self._state not in ("stopping", "stopped"):
                        self._state = "stopped"
                # A native JVM crash (e.g. stack overflow in worldgen) closes
                # stdout without any Minecraft log line, so this is the only
                # signal the launcher gets.
                log.warning("console pump: server process exited rc=%s", rc)

    def recent_lines(self, limit: int = 40) -> list[str]:
        with self._players_lock:
            return list(self._recent)[-limit:]

    def send_console(self, line: str, wait: float = 1.6) -> list[str]:
        """Write a command to the server console and return the lines it printed.

        The panel queues {action: "console", line: "..."} so an operator can run
        /op, /gamemode, /say, /save-all … without restarting anything.
        """
        line = line.strip().lstrip("/")
        if not line:
            return ["(empty command)"]
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return ["(server is not running)"]
        with self._players_lock:
            before = len(self._recent)
            mark = list(self._recent)[-1:]  # last line before the command
        try:
            proc.stdin.write((line + "\n").encode("utf-8"))
            proc.stdin.flush()
        except (OSError, ValueError) as exc:
            return [f"(cannot write to console: {exc})"]
        time.sleep(wait)
        return list(self._recent)[-12:]

    def _close_console(self) -> None:
        if self._pump is not None:
            self._pump.join(timeout=10)
            self._pump = None
        if self._console_fh is not None:
            try:
                self._console_fh.close()
            except OSError:
                pass
            self._console_fh = None

    def stop(self) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                self._proc = None
                self._state = "stopped"
                self._close_console()
                if self._push_pending and self.cfg.get("world_sync", True):
                    log.info("mc_stop: retrying pending world push ...")
                    self._push_world_safe()
                return True
            self._state = "stopping"
            log.info("mc_stop: sending 'stop' to server console ...")
            try:
                proc.stdin.write(b"stop\n")
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                log.error("mc_stop: could not write 'stop': %s", exc)
            deadline = time.time() + 120
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.5)
            if proc.poll() is None:
                log.warning("mc_stop: graceful stop timed out (120s); terminating")
                try:
                    proc.terminate()
                    proc.wait(timeout=15)
                except (subprocess.TimeoutExpired, OSError):
                    try:
                        proc.kill()
                        proc.wait(timeout=10)
                    except (subprocess.TimeoutExpired, OSError):
                        pass
            log.info("mc_stop: server exited rc=%s", proc.poll())
            self._proc = None
            self._state = "stopped"
            self._close_console()
            if self.cfg.get("world_sync", True):
                self._push_world_safe()
            return True

    def restart(self) -> bool:
        log.info("mc_restart: stop then start")
        self.stop()
        return self.start()

    def mem_mb(self):
        pid = self.pid()
        if pid is None:
            return None
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, timeout=10).stdout.decode("utf-8", "replace")
            match = re.search(r'"([\d,]+)\s*K"', out)
            if match:
                return int(match.group(1).replace(",", "")) // 1024
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
        return None


# --------------------------------------------------------------------------- #
# panel integration: heartbeat + command loop
# --------------------------------------------------------------------------- #

def _throttled_warning(fails: int, message: str, *args) -> None:
    """Log the first failure, then roughly once a minute (every 12th @5s).

    message must contain exactly two placeholders: (%d failures) and (%s);
    args are appended after `fails`.
    """
    if fails == 1 or fails % 12 == 0:
        log.warning(message, fails, *args)


class Heartbeat(threading.Thread):
    name = "heartbeat"

    def __init__(self, cfg: dict, server: Server, stop_event: threading.Event):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.server = server
        self._stop = stop_event

    def run(self) -> None:
        url = f"http://127.0.0.1:{self.cfg['panel_forward_port']}/api/agent/heartbeat"
        headers = {
            "Content-Type": "application/json",
            "X-Agent-Token": self.cfg["agent_token"],
        }
        interval = float(self.cfg["heartbeat_interval"])
        fails = 0
        while not self._stop.is_set():
            state = self.server.state()
            payload = {
                "server": "forge",
                "version": self.cfg["server_version"],
                "status": state,
                "online": state == "running",
                "players": self.server.players(),
                # Forge 1.12.2 (vanilla) exposes no TPS metric; panel shows "—".
                "tps": None,
                "mem_mb": self.server.mem_mb(),
                "launcher": "mc-launcher-v0.1",
                # live console tail so the panel can show a real-time log
                "log_tail": self.server.recent_lines(40),
            }
            try:
                request = urllib.request.Request(
                    url, data=json.dumps(payload).encode("utf-8"),
                    headers=headers, method="POST")
                with urllib.request.urlopen(request, timeout=4) as response:
                    code = response.getcode()
                if code == 200:
                    if fails:
                        log.info("heartbeat: recovered after %d failure(s)", fails)
                    fails = 0
                else:
                    fails += 1
                    _throttled_warning(fails, "heartbeat: failed (%d failures): %s",
                                       f"HTTP {code}")
            except (urllib.error.URLError, OSError, ValueError) as exc:
                fails += 1
                _throttled_warning(fails, "heartbeat: failed (%d failures): %s", exc)
            self._stop.wait(interval)
        log.info("heartbeat: thread exited")


class CommandLoop(threading.Thread):
    name = "commands"

    def __init__(self, cfg: dict, server: Server, stop_event: threading.Event):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.server = server
        self._stop = stop_event

    def _post_console_result(self, cid: str, line: str, output: list[str]) -> None:
        url = f"http://127.0.0.1:{self.cfg['panel_forward_port']}/api/agent/console-result"
        payload = json.dumps({"id": cid, "line": line, "output": output}).encode("utf-8")
        request = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"X-Agent-Token": self.cfg["agent_token"],
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5):
                pass
        except (urllib.error.URLError, OSError) as exc:
            log.warning("console result post failed: %s", exc)

    def run(self) -> None:
        url = f"http://127.0.0.1:{self.cfg['panel_forward_port']}/api/agent/commands"
        headers = {"X-Agent-Token": self.cfg["agent_token"]}
        interval = float(self.cfg["command_interval"])
        fails = 0
        while not self._stop.is_set():
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=4) as response:
                    data = json.loads(response.read().decode("utf-8", "replace"))
                fails = 0
                # The panel drains its queue on read (mcpanel.take_commands),
                # so executing here is the "clear" step.
                for command in data.get("commands", []):
                    action = str(command.get("action", ""))
                    cid = command.get("id", "?")
                    log.info("command: id=%s action=%s", cid, action)
                    if action == "mc_start":
                        self.server.start()
                    elif action == "mc_stop":
                        self.server.stop()
                    elif action == "mc_restart":
                        self.server.restart()
                    elif action == "console":
                        output = self.server.send_console(str(command.get("line", "")))
                        self._post_console_result(str(cid), str(command.get("line", "")), output)
                    else:
                        log.warning("command: unknown action %r (id=%s)", action, cid)
                    log.info("command: finished id=%s", cid)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                fails += 1
                _throttled_warning(fails, "command poll: failed (%d failures): %s", exc)
            self._stop.wait(interval)
        log.info("commands: thread exited")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def preflight(cfg: dict) -> None:
    problems = []
    if not Path(cfg["java"]).exists():
        problems.append(f"java not found: {cfg['java']}")
    if not Path(cfg["ssh_key"]).exists():
        problems.append(f"ssh key not found: {cfg['ssh_key']}")
    if not Path(cfg["ssh_exe"]).exists():
        problems.append(f"ssh.exe not found: {cfg['ssh_exe']}")
    jar = Path(cfg["server_dir"]) / cfg["server_jar"]
    if not jar.exists():
        problems.append(f"server jar not found: {jar}")
    if cfg.get("world_sync", True) and not shutil.which("tar"):
        problems.append("tar.exe not on PATH (needed for world sync)")
    if not _port_free(cfg["panel_forward_port"]):
        problems.append(
            f"port {cfg['panel_forward_port']} already in use - "
            "is another launcher instance running?")
    if problems:
        for problem in problems:
            log.error("preflight: %s", problem)
        log.error("preflight FAILED; exiting")
        sys.exit(2)
    log.info("preflight OK")


def main() -> int:
    cfg = load_config()
    setup_logging()
    log.info("=== mc-launcher v0.1 starting (base=%s) ===", BASE)
    log.info("config: pi=%s mc %s->%s panel_forward=%s world_sync=%s token=***",
             cfg["pi_host"], cfg["mc_local_port"], cfg["mc_remote_port"],
             cfg["panel_forward_port"], cfg.get("world_sync", True))
    preflight(cfg)

    stop_event = threading.Event()

    def _request_shutdown(*_args):
        if not stop_event.is_set():
            log.info("shutdown requested")
            stop_event.set()

    for sig_name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _request_shutdown)
            except (OSError, ValueError):
                pass

    server = Server(cfg)
    tunnel = Tunnel(cfg, stop_event)
    heartbeat = Heartbeat(cfg, server, stop_event)
    commands = CommandLoop(cfg, server, stop_event)
    tunnel.start()
    heartbeat.start()
    commands.start()

    if cfg.get("auto_start", True):
        log.info("auto_start: starting server now (panel can still stop/restart it)")
        server.start()
    else:
        log.info("auto_start disabled; send mc_start from the panel to start the server")

    try:
        while not stop_event.is_set():
            stop_event.wait(1.0)
    finally:
        log.info("launcher shutting down: stopping server + tunnel ...")
        server.stop()          # graceful 'stop' + world push
        tunnel.stop()
        stop_event.set()
        for thread in (heartbeat, commands, tunnel):
            thread.join(timeout=10)
        log.info("=== mc-launcher stopped ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
