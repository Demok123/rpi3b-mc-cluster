#!/usr/bin/env python3
"""mcpanel — maintenance panel for the RPi3B game server.

Single-file, stdlib only. Binds to 127.0.0.1 and is meant to be reached through
a playit.gg tunnel, never directly from the LAN or the internet.

Design notes
  * auth: single admin password (PBKDF2-HMAC-SHA256), server-side sessions
  * agent: the PC-side launcher pushes heartbeats and polls a command queue
  * no shell interpolation anywhere; every subprocess call uses an argv list
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, "/usr/local/sbin")
try:
    from region_verify import verify_region
except Exception:  # noqa: BLE001 - verifier is optional at runtime
    verify_region = None

VERSION = "1.0.0"

CONFIG_PATH = Path("/etc/mcpanel/config.json")
STATE_DIR = Path("/run/mcpanel")
WORLD_DIR = Path("/srv/mc/world")
BACKUP_DIR = Path("/srv/mc-backups")
LOG_DIR = Path("/var/log/mcpanel")

ALLOWED_UNITS = ("playit", "pi-wifi", "mcpanel", "systemd-timesyncd")
SESSION_TTL = 12 * 3600
LOGIN_WINDOW = 60
LOGIN_MAX_FAILS = 5
BACKUP_KEEP = 7


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #

def hash_password(password: str, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 210_000)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": 210_000}


def verify_password(password: str, record: dict) -> bool:
    salt = bytes.fromhex(record["salt"])
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, record["iterations"])
    return hmac.compare_digest(digest.hex(), record["hash"])


def load_config() -> dict:
    with CONFIG_PATH.open() as fh:
        return json.load(fh)


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)


def init_config(password: str | None = None) -> None:
    if CONFIG_PATH.exists():
        print(f"config already exists: {CONFIG_PATH}")
        return
    password = password or secrets.token_urlsafe(12)
    cfg = {
        "bind": "127.0.0.1",
        "port": 8080,
        "hostname": os.uname().nodename,
        "password": hash_password(password),
        "session_secret": secrets.token_hex(32),
        "agent_token": secrets.token_hex(24),
        "world_dir": str(WORLD_DIR),
        "backup_dir": str(BACKUP_DIR),
        # Poweroff stays disabled until something else can switch the Pi back on
        # (smart plug, or someone physically present). Reboot is always allowed.
        "allow_shutdown": False,
    }
    save_config(cfg)
    print("panel initialised")
    print(f"  config : {CONFIG_PATH}")
    print(f"  admin  : {password}")
    print(f"  agent  : {cfg['agent_token']}")


def set_password(password: str) -> None:
    cfg = load_config()
    cfg["password"] = hash_password(password)
    save_config(cfg)
    with SESSIONS.lock:
        SESSIONS.tokens.clear()
    print("password updated; all sessions revoked")


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #

class SessionStore:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tokens: dict[str, float] = {}

    def issue(self) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = time.time()
            self.tokens = {k: v for k, v in self.tokens.items() if v > now}
            self.tokens[token] = now + SESSION_TTL
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self.lock:
            expiry = self.tokens.get(token)
            if not expiry or expiry < time.time():
                self.tokens.pop(token, None)
                return False
            return True

    def revoke(self, token: str | None) -> None:
        if token:
            with self.lock:
                self.tokens.pop(token, None)


SESSIONS = SessionStore()
LOGIN_FAILS: dict[str, list[float]] = {}
LOGIN_LOCK = threading.Lock()


def login_allowed(ip: str) -> bool:
    now = time.time()
    with LOGIN_LOCK:
        hits = [t for t in LOGIN_FAILS.get(ip, []) if now - t < LOGIN_WINDOW]
        LOGIN_FAILS[ip] = hits
        return len(hits) < LOGIN_MAX_FAILS


def note_login_failure(ip: str) -> None:
    with LOGIN_LOCK:
        LOGIN_FAILS.setdefault(ip, []).append(time.time())


# --------------------------------------------------------------------------- #
# metrics
# --------------------------------------------------------------------------- #

def read_text(path: str) -> str:
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


def run(argv: list[str], timeout: float = 5.0) -> str:
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def cpu_temp() -> float | None:
    # sysfs first: reading a file is ~50x cheaper than forking vcgencmd
    zone = read_text("/sys/class/thermal/thermal_zone0/temp").strip()
    if zone.isdigit():
        return int(zone) / 1000.0
    raw = run(["vcgencmd", "measure_temp"])
    match = re.search(r"temp=([\d.]+)", raw)
    return float(match.group(1)) if match else None


def meminfo() -> dict:
    fields = {}
    for line in read_text("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        fields[key] = int(value.split()[0]) // 1024 if value.split() else 0
    total = fields.get("MemTotal", 0)
    available = fields.get("MemAvailable", 0)
    return {
        "total_mb": total,
        "used_mb": total - available,
        "available_mb": available,
        "swap_total_mb": fields.get("SwapTotal", 0),
        "swap_free_mb": fields.get("SwapFree", 0),
    }


def wifi_state() -> dict:
    ssid = ""
    signal = ""
    for line in run(["iw", "dev", "wlan0", "link"]).splitlines():
        if "SSID:" in line:
            ssid = line.split("SSID:", 1)[1].strip()
        elif "signal:" in line:
            signal = line.split("signal:", 1)[1].strip()
    addr = ""
    for line in run(["ip", "-4", "-br", "addr", "show", "wlan0"]).splitlines():
        parts = line.split()
        if len(parts) >= 3:
            addr = parts[2]
    return {"ssid": ssid or "-", "signal": signal or "-", "addr": addr or "-"}


def eth_state() -> dict:
    addr = ""
    for line in run(["ip", "-4", "-br", "addr", "show", "eth0"]).splitlines():
        parts = line.split()
        if len(parts) >= 3:
            addr = parts[2]
    return {"addr": addr or "-"}


def service_states() -> dict:
    states = {}
    for unit in ALLOWED_UNITS:
        states[unit] = run(["systemctl", "is-active", unit]) or "unknown"
    return states


def disk_state() -> dict:
    usage = shutil.disk_usage("/")
    return {
        "total_gb": round(usage.total / 1e9, 1),
        "used_gb": round(usage.used / 1e9, 1),
        "free_gb": round(usage.free / 1e9, 1),
        "percent": round(usage.used / usage.total * 100, 1),
    }


def uptime_seconds() -> float:
    raw = read_text("/proc/uptime").split()
    return float(raw[0]) if raw else 0.0


def loadavg() -> list[float]:
    raw = read_text("/proc/loadavg").split()
    return [float(x) for x in raw[:3]] if len(raw) >= 3 else [0.0, 0.0, 0.0]


def heartbeat() -> dict | None:
    path = STATE_DIR / "heartbeat.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    data["age_s"] = round(time.time() - data.get("ts", 0), 1)
    return data


def list_backups() -> list[dict]:
    cfg = load_config()
    directory = Path(cfg["backup_dir"])
    if not directory.is_dir():
        return []
    items = []
    for entry in sorted(directory.glob("world-*.tar.gz"), reverse=True):
        stat = entry.stat()
        items.append({
            "name": entry.name,
            "mb": round(stat.st_size / 1e6, 1),
            "ts": int(stat.st_mtime),
        })
    return items[:20]


POWER_UNIT = "mcpanel-power"


def schedule_power(action: str, seconds: int) -> dict:
    """Schedule a reboot/poweroff via a transient systemd timer.

    Deliberately NOT using /usr/sbin/shutdown: on this image its argument
    handling is not trustworthy (a `+30` minutes request powered the board off
    immediately, see INCIDENT-2026-12-09). systemd-run gives us an explicit
    timer unit that can be inspected and cancelled.
    """
    verb = "reboot" if action == "reboot" else "poweroff"
    argv = [
        "/usr/bin/systemd-run",
        f"--on-active={int(seconds)}s",
        "--unit", POWER_UNIT,
        "--timer-property=AccuracySec=1s",
        "/usr/bin/systemctl", verb,
    ]
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"systemd-run failed: {exc}"}
    if result.returncode != 0:
        return {"ok": False, "error": (result.stderr or result.stdout or "systemd-run refused").strip()[:300]}

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "power.json").write_text(json.dumps({
        "action": action, "at": int(time.time()) + int(seconds), "seconds": int(seconds),
    }))
    return {"ok": True, "unit": POWER_UNIT + ".timer", "seconds": int(seconds),
            "minutes": round(seconds / 60, 1)}


def cancel_power() -> dict:
    for unit in (POWER_UNIT + ".timer", POWER_UNIT + ".service"):
        try:
            subprocess.run(["/usr/bin/systemctl", "stop", unit],
                           capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        subprocess.run(["/usr/bin/systemctl", "reset-failed", POWER_UNIT + ".timer"],
                       capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        (STATE_DIR / "power.json").unlink()
    except OSError:
        pass
    return {"ok": True, "shutdown": pending_power()}


def pending_power() -> dict | None:
    """Read our own schedule marker, cross-checked against the timer unit."""
    path = STATE_DIR / "power.json"
    if not path.exists():
        return None
    try:
        info = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    active = run(["/usr/bin/systemctl", "is-active", POWER_UNIT + ".timer"]).strip()
    if active != "active":
        try:
            path.unlink()
        except OSError:
            pass
        return None
    at = int(info.get("at", 0))
    return {
        "action": info.get("action", "reboot"),
        "at": at,
        "seconds_left": max(0, at - int(time.time())),
    }


_PUBLIC_IP: dict = {"ts": 0.0, "ip": None}


def public_ip() -> str | None:
    """Egress IP as seen from the internet (behind CGNAT this is the carrier NAT)."""
    now = time.time()
    if now - _PUBLIC_IP["ts"] < 300:
        return _PUBLIC_IP["ip"]
    ip = None
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mcpanel"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                candidate = resp.read(64).decode("utf-8", "replace").strip()
            if re.fullmatch(r"[0-9a-fA-F:.]{3,45}", candidate):
                ip = candidate
                break
        except Exception:  # noqa: BLE001 - network is best-effort
            continue
    _PUBLIC_IP.update(ts=now, ip=ip)
    return ip


# --------------------------------------------------------------------------- #
# status snapshot: one sample serves every open panel
#
# The Pi is a 1 GB ARM board that must not spend CPU on its own dashboard, so a
# request only triggers work when the cached snapshot is older than SNAPSHOT_TTL.
# Ten browsers polling at once cost exactly one sample per TTL.
# --------------------------------------------------------------------------- #

SNAPSHOT_TTL = 3.0
SNAPSHOT: dict = {"ts": 0.0, "data": None}
HISTORY: list[dict] = []
HISTORY_MAX = 60          # 60 samples x 3 s = 3 minutes of trend
_SNAP_LOCK = threading.Lock()
_CPU_PREV: dict = {"total": 0, "idle": 0}


def cpu_percent() -> float | None:
    """Busy share since the previous call (cheap: one /proc/stat read)."""
    raw = read_text("/proc/stat").splitlines()
    if not raw:
        return None
    fields = raw[0].split()
    if len(fields) < 5:
        return None
    values = [int(x) for x in fields[1:9]]
    total = sum(values)
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    prev_total, prev_idle = _CPU_PREV["total"], _CPU_PREV["idle"]
    _CPU_PREV["total"], _CPU_PREV["idle"] = total, idle
    if prev_total <= 0 or total <= prev_total:
        return None
    dt = total - prev_total
    di = idle - prev_idle
    return round((dt - di) / dt * 100, 1)


def memory_state() -> dict:
    mem = meminfo()
    total = mem["total_mb"] or 1
    mem["percent"] = round(mem["used_mb"] / total * 100, 1)
    return mem


_THROTTLE_CACHE: dict = {"ts": 0.0, "value": "-"}


def throttled_state(ttl: float = 30.0) -> str:
    now = time.time()
    if now - _THROTTLE_CACHE["ts"] < ttl:
        return _THROTTLE_CACHE["value"]
    value = run(["vcgencmd", "get_throttled"]).split("=")[-1] or "-"
    _THROTTLE_CACHE.update(ts=now, value=value)
    return value


_SERVICE_CACHE: dict = {"ts": 0.0, "data": {}}
_WIFI_CACHE: dict = {"ts": 0.0, "data": {}}


def service_states_cached(ttl: float = 10.0) -> dict:
    now = time.time()
    if now - _SERVICE_CACHE["ts"] < ttl and _SERVICE_CACHE["data"]:
        return _SERVICE_CACHE["data"]
    data = service_states()
    _SERVICE_CACHE.update(ts=now, data=data)
    return data


def wifi_state_cached(ttl: float = 15.0) -> dict:
    now = time.time()
    if now - _WIFI_CACHE["ts"] < ttl and _WIFI_CACHE["data"]:
        return _WIFI_CACHE["data"]
    data = wifi_state()
    _WIFI_CACHE.update(ts=now, data=data)
    return data


def collect_status(force: bool = False) -> dict:
    now = time.time()
    with _SNAP_LOCK:
        cached = SNAPSHOT["data"]
        if cached is not None and not force and now - SNAPSHOT["ts"] < SNAPSHOT_TTL:
            out = dict(cached)
            # cheap volatile bits are still refreshed on every request
            beat = heartbeat()
            if beat is not None:
                out["mc"] = beat
            out["now"] = int(now)
            return out

        cpu = cpu_percent()
        mem = memory_state()
        disk = disk_state()
        temp = cpu_temp()
        data = {
            "version": VERSION,
            "hostname": os.uname().nodename,
            "now": int(now),
            "uptime_s": round(uptime_seconds()),
            "load": loadavg(),
            "cpu_pct": cpu,
            "temp_c": temp,
            "throttled": throttled_state(),
            "mem": mem,
            "disk": disk,
            "wifi": wifi_state_cached(),
            "eth": eth_state(),
            "services": service_states_cached(),
            "mc": heartbeat(),
            "backups": list_backups(),
            "shutdown": pending_power(),
            "allow_shutdown": bool(load_config().get("allow_shutdown", False)),
            "public_ip": public_ip(),
            "mc_address": load_config().get("mc_address", ""),
            "panel_url": load_config().get("panel_url", ""),
        }

        HISTORY.append({
            "t": int(now),
            "cpu": cpu if cpu is not None else 0.0,
            "temp": temp if temp is not None else 0.0,
            "mem": mem["percent"],
        })
        del HISTORY[:-HISTORY_MAX]
        data["history"] = list(HISTORY)

        SNAPSHOT.update(ts=now, data=data)
        return dict(data)


# --------------------------------------------------------------------------- #
# commands (queued for the PC-side launcher)
# --------------------------------------------------------------------------- #

CMD_LOCK = threading.Lock()


def queue_command(action: str, line: str = "") -> str:
    cmd_id = secrets.token_hex(4)
    path = STATE_DIR / "commands.json"
    with CMD_LOCK:
        try:
            queue = json.loads(path.read_text())
        except (OSError, ValueError):
            queue = []
        entry = {"id": cmd_id, "action": action, "ts": int(time.time())}
        if line:
            entry["line"] = line
        queue.append(entry)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(queue))
    return cmd_id


CONSOLE_RESULTS = STATE_DIR / "console.json"


def add_console_result(entry: dict) -> None:
    try:
        items = json.loads(CONSOLE_RESULTS.read_text())
    except (OSError, ValueError):
        items = []
    entry["ts"] = int(time.time())
    items.append(entry)
    items = items[-30:]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CONSOLE_RESULTS.write_text(json.dumps(items))


def console_results(limit: int = 8) -> list[dict]:
    try:
        return json.loads(CONSOLE_RESULTS.read_text())[-limit:]
    except (OSError, ValueError):
        return []


def take_commands() -> list[dict]:
    path = STATE_DIR / "commands.json"
    with CMD_LOCK:
        try:
            queue = json.loads(path.read_text())
        except (OSError, ValueError):
            return []
        path.write_text("[]")
    return queue


# --------------------------------------------------------------------------- #
# backups
# --------------------------------------------------------------------------- #

def create_backup() -> dict:
    cfg = load_config()
    world = Path(cfg["world_dir"])
    if not world.is_dir():
        return {"ok": False, "error": f"world directory missing: {world}"}
    if not any(world.iterdir()):
        return {"ok": False, "error": "world directory is empty"}

    target_dir = Path(cfg["backup_dir"])
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = target_dir / f"world-{stamp}.tar.gz"

    # tar in a subprocess so a slow SD card cannot stall the server thread pool
    result = subprocess.run(
        ["tar", "-czf", str(target), "-C", str(world.parent), world.name],
        capture_output=True, text=True, timeout=600,
    )
    if result.returncode != 0:
        return {"ok": False, "error": result.stderr.strip()[:400] or "tar failed"}

    backups = sorted(target_dir.glob("world-*.tar.gz"), reverse=True)
    for stale in backups[BACKUP_KEEP:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return {"ok": True, "name": target.name, "mb": round(target.stat().st_size / 1e6, 1)}


# --------------------------------------------------------------------------- #
# world + mods management (the Pi is the canonical store; the launcher syncs)
# --------------------------------------------------------------------------- #

MODS_DIR = Path("/srv/mc/mods")


def _launcher_connected() -> bool:
    """The launcher's reverse SSH forward only exists while the PC is connected."""
    return "127.0.0.1:25565" in run(["ss", "-tln"])


def _server_running() -> bool:
    """Fail closed: if the PC is connected but we have no fresh heartbeat, we must
    assume the server may be running. A panel restart wipes /run/mcpanel, and
    treating 'no heartbeat' as 'server stopped' would let a world restore run
    underneath a live server (that happened once — see INCIDENT log)."""
    beat = heartbeat()
    if beat is None:
        return _launcher_connected()
    return bool(beat.get("age_s", 999) < 180 and beat.get("status") == "running")


def world_list() -> dict:
    cfg = load_config()
    world = Path(cfg["world_dir"])
    backups = []
    bdir = Path(cfg["backup_dir"])
    if bdir.is_dir():
        for item in sorted(bdir.glob("world-*.tar.gz"), reverse=True):
            backups.append({"name": item.name, "mb": round(item.stat().st_size / 1e6, 1),
                            "ts": int(item.stat().st_mtime)})
    regions = 0
    size = 0
    rdir = world / "region"
    if rdir.is_dir():
        for item in rdir.glob("r.*.mca"):
            regions += 1
            size += item.stat().st_size
    return {
        "running": _server_running(),
        "path": str(world),
        "regions": regions,
        "size_mb": round(size / 1e6, 1),
        "backups": backups,
    }


def world_restore(backup_name: str) -> dict:
    if _server_running():
        return {"ok": False, "error": "服务器可能在运行：请先点「停止」，等状态变为已停止再试"}
    if not re.fullmatch(r"world-[\d-]+\.tar\.gz", backup_name):
        return {"ok": False, "error": "bad backup name"}
    cfg = load_config()
    archive = Path(cfg["backup_dir"]) / backup_name
    if not archive.is_file():
        return {"ok": False, "error": "backup not found"}

    world = Path(cfg["world_dir"])
    staging = world.parent / "world.restore"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(["tar", "-xzf", str(archive), "-C", str(staging)],
                            capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "error": (result.stderr or "extract failed")[:300]}

    # the archive contains a single world/ directory
    extracted = staging / "world"
    if not extracted.is_dir():
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "error": "archive has no world/ directory"}

    previous = world.parent / f"world.replaced-{int(time.time())}"
    if world.exists():
        world.rename(previous)
    extracted.rename(world)
    shutil.rmtree(staging, ignore_errors=True)
    return {"ok": True, "restored": backup_name, "previous": previous.name}


def world_upload(name: str, data: bytes) -> dict:
    if _server_running():
        return {"ok": False, "error": "服务器可能在运行：请先点「停止」再试"}
    if not re.fullmatch(r"[\w.-]{1,64}\.tar\.gz", name):
        return {"ok": False, "error": "expected <name>.tar.gz"}
    cfg = load_config()
    target = Path(cfg["backup_dir"]) / f"uploaded-{name}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    # validate by listing
    result = subprocess.run(["tar", "-tzf", str(target)], capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        target.unlink(missing_ok=True)
        return {"ok": False, "error": "not a valid tar.gz"}
    return {"ok": True, "name": target.name}


def world_reset(confirm: str) -> dict:
    if _server_running():
        return {"ok": False, "error": "服务器可能在运行：请先点「停止」再试"}
    if confirm != os.uname().nodename:
        return {"ok": False, "error": "confirmation mismatch"}
    cfg = load_config()
    world = Path(cfg["world_dir"])
    if world.exists():
        archived = world.parent / f"world.wiped-{int(time.time())}.tar.gz"
        subprocess.run(["tar", "-czf", str(archived), "-C", str(world.parent), world.name],
                       capture_output=True, text=True, timeout=600)
        shutil.rmtree(world, ignore_errors=True)
    world.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "note": "world cleared; the next server start generates a fresh one"}


def mods_list() -> dict:
    MODS_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for entry in sorted(MODS_DIR.iterdir()):
        if not entry.is_file():
            continue
        items.append({
            "name": entry.name,
            "mb": round(entry.stat().st_size / 1e6, 2),
            "enabled": not entry.name.endswith(".disabled"),
        })
    return {"dir": str(MODS_DIR), "mods": items}


def mods_upload(name: str, data: bytes) -> dict:
    if not re.fullmatch(r"[\w.+-]{1,120}\.jar", name):
        return {"ok": False, "error": "expected a .jar file name"}
    MODS_DIR.mkdir(parents=True, exist_ok=True)
    (MODS_DIR / name).write_bytes(data)
    return {"ok": True, "name": name, "bytes": len(data)}


def mods_delete(name: str) -> dict:
    if not re.fullmatch(r"[\w.+-]{1,120}\.jar(\.disabled)?", name):
        return {"ok": False, "error": "bad name"}
    target = MODS_DIR / name
    if not target.is_file():
        return {"ok": False, "error": "not found"}
    target.unlink()
    return {"ok": True, "deleted": name}


def mods_toggle(name: str, enabled: bool) -> dict:
    if not re.fullmatch(r"[\w.+-]{1,120}\.jar(\.disabled)?", name):
        return {"ok": False, "error": "bad name"}
    src = MODS_DIR / name
    if not src.is_file():
        return {"ok": False, "error": "not found"}
    if enabled and name.endswith(".disabled"):
        dst = MODS_DIR / name[:-len(".disabled")]
    elif not enabled and not name.endswith(".disabled"):
        dst = MODS_DIR / (name + ".disabled")
    else:
        return {"ok": True, "name": name, "enabled": enabled}
    src.rename(dst)
    return {"ok": True, "name": dst.name, "enabled": enabled}



#
# Unit of work = one region file (32x32 chunks). Measured on this hardware:
# one Forge 1.12.2 start + graceful stop is ~15 s and produces exactly one
# populated region, so a worker pool scales this linearly.
# --------------------------------------------------------------------------- #

GEN_DIR = Path("/srv/mc/gen")
GEN_JOBS = GEN_DIR / "jobs.json"
GEN_LOCK = threading.Lock()
LEASE_SECONDS = 900


def _gen_load() -> list[dict]:
    try:
        return json.loads(GEN_JOBS.read_text())
    except (OSError, ValueError):
        return []


def _gen_save(jobs: list[dict]) -> None:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    tmp = GEN_JOBS.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs))
    tmp.replace(GEN_JOBS)


def gen_create_jobs(r0: tuple[int, int], r1: tuple[int, int]) -> int:
    with GEN_LOCK:
        jobs = _gen_load()
        have = {(j["rx"], j["rz"]) for j in jobs}
        added = 0
        for rx in range(r0[0], r1[0] + 1):
            for rz in range(r0[1], r1[1] + 1):
                if (rx, rz) in have:
                    continue
                jobs.append({
                    "id": f"{rx}_{rz}",
                    "rx": rx,
                    "rz": rz,
                    "status": "pending",
                    "created": int(time.time()),
                })
                added += 1
        _gen_save(jobs)
        return added


def gen_lease(worker: str) -> dict | None:
    if not load_config().get("gen_enabled", True):
        return None
    now = int(time.time())
    with GEN_LOCK:
        jobs = _gen_load()
        for job in jobs:
            expired = job["status"] == "leased" and now > int(job.get("leased_until", 0))
            if job["status"] == "pending" or expired:
                job["status"] = "leased"
                job["worker"] = worker
                job["leased_until"] = now + LEASE_SECONDS
                _gen_save(jobs)
                return job
    return None


def gen_upload(job_id: str, name: str, data: bytes) -> dict:
    if not re.fullmatch(r"r\.-?\d+\.-?\d+\.mca", name):
        return {"ok": False, "error": "bad filename"}
    if not re.fullmatch(r"-?\d+_-?\d+", job_id):
        return {"ok": False, "error": "bad job id"}
    dest = GEN_DIR / "out" / job_id
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / name
    target.write_bytes(data)

    result: dict = {"ok": True, "bytes": len(data)}
    if load_config().get("gen_verify", True):
        if verify_region is None:
            result["verify"] = {"ok": False, "errors": ["verifier unavailable on the panel"]}
        else:
            try:
                expected = (int(job_id.split("_")[0]), int(job_id.split("_")[1]))
            except (IndexError, ValueError):
                expected = None
            report = verify_region(target, expected)
            (dest / (name + ".verify.json")).write_text(json.dumps(report))
            result["verify"] = {
                "ok": report["ok"],
                "chunks": report["chunks"],
                "sha256": report["sha256"],
                "errors": report["errors"][:5],
            }
    return result


def gen_complete(job_id: str) -> dict:
    beat = heartbeat()
    if beat and beat.get("age_s", 999) < 60 and beat.get("status") == "running":
        return {"ok": False, "error": "server is running; stop it before merging regions"}

    src = GEN_DIR / "out" / job_id
    files = sorted(src.glob("r.*.mca")) if src.is_dir() else []
    if not files:
        return {"ok": False, "error": "no uploaded region files"}

    target = Path(load_config()["world_dir"]) / "region"
    target.mkdir(parents=True, exist_ok=True)
    merged = []
    skipped = []
    rejected = []
    require_verify = load_config().get("gen_verify", True)
    for item in files:
        if require_verify:
            side = item.with_name(item.name + ".verify.json")
            try:
                report = json.loads(side.read_text())
            except (OSError, ValueError):
                report = None
            if not report or not report.get("ok"):
                rejected.append(item.name)
                continue
        dest = target / item.name
        if dest.exists():
            # never overwrite a region the live world already has: it may hold
            # player builds, and the worker only knows how to regenerate terrain
            skipped.append(item.name)
            continue
        shutil.copy2(item, dest)
        merged.append(item.name)

    if rejected and not merged and not skipped:
        return {"ok": False, "error": "all uploads failed verification", "rejected": rejected}

    with GEN_LOCK:
        jobs = _gen_load()
        for job in jobs:
            if job["id"] == job_id:
                job["status"] = "done"
                job["done"] = int(time.time())
                job["merged"] = merged
                job["skipped"] = skipped
                job["rejected"] = rejected
                job.pop("leased_until", None)
        _gen_save(jobs)

    return {"ok": True, "merged": merged, "skipped": skipped, "rejected": rejected,
            "world_region_dir": str(target)}


def gen_fail(job_id: str, reason: str) -> dict:
    with GEN_LOCK:
        jobs = _gen_load()
        for job in jobs:
            if job["id"] == job_id:
                job["status"] = "failed"
                job["error"] = reason[:300]
                job.pop("leased_until", None)
        _gen_save(jobs)
    return {"ok": True}


def gen_status() -> dict:
    jobs = _gen_load()
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job["status"]] = counts.get(job["status"], 0) + 1
    active = [j for j in jobs if j["status"] in ("leased", "pending")][:10]
    cfg = load_config()
    return {
        "total": len(jobs),
        "counts": counts,
        "queue": active,
        "recent": jobs[-8:],
        "gen_enabled": bool(cfg.get("gen_enabled", True)),
        "gen_verify": bool(cfg.get("gen_verify", True)),
        "verifier": verify_region is not None,
    }


# --------------------------------------------------------------------------- #
# html
# --------------------------------------------------------------------------- #

APP_HTML = r"""<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__HOST__ · 维护面板</title>
<style>
  :root{
    --board:#e9eee7; --paper:#f7f9f5; --ink:#15211b; --muted:#5f7267;
    --trace:#c3cfc6; --copper:#9c5a2b; --ok:#2f7d32; --warn:#a86400; --bad:#ab2418;
    --mono:ui-monospace,SFMono-Regular,"Cascadia Mono",Menlo,Consolas,monospace;
    --sans:system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif;
  }
  *{box-sizing:border-box}
  html,body{margin:0;background:var(--board);color:var(--ink)}
  body{font:15px/1.5 var(--sans);-webkit-font-smoothing:antialiased}
  .wrap{max-width:820px;margin:0 auto;padding:28px 20px 72px}
  header{display:flex;flex-wrap:wrap;align-items:flex-end;gap:18px;justify-content:space-between}
  .ident b{display:block;font:600 13px/1 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--muted)}
  .ident h1{margin:6px 0 0;font:700 26px/1.1 var(--sans);letter-spacing:-.01em}
  .uptime{font:600 40px/1 var(--mono);font-variant-numeric:tabular-nums;letter-spacing:-.02em}
  .uptime small{display:block;font:400 11px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin-top:8px}
  .thermal{margin:22px 0 0;padding:12px 14px 10px;background:var(--paper);border:1px solid var(--trace);border-radius:3px}
  .thermal .row{display:flex;justify-content:space-between;font:600 12px/1 var(--mono);color:var(--muted)}
  .bar{position:relative;height:10px;margin:12px 0 6px;border-radius:2px;
    background:linear-gradient(90deg,#2f7d32 0%,#7d8a1f 38%,#a86400 66%,#ab2418 100%)}
  .bar i{position:absolute;top:-5px;width:2px;height:20px;background:var(--ink);border-radius:1px}
  .bar i::after{content:"";position:absolute;top:-3px;left:-3px;width:8px;height:8px;background:var(--ink);transform:rotate(45deg)}
  .gauges{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:18px}
  .gauge{background:var(--paper);border:1px solid var(--trace);border-radius:3px;padding:10px 6px;text-align:center}
  .gauge svg{width:50px;height:50px;transform:rotate(-90deg)}
  .gauge circle{fill:none;stroke-width:4}
  .gauge .track{stroke:var(--trace)}
  .gauge .val{stroke:var(--ink);stroke-dasharray:113.1;stroke-dashoffset:113.1;transition:stroke-dashoffset .35s ease}
  .gauge .val.hot{stroke:var(--copper)}
  .gauge b{display:block;font:600 12px/1.2 var(--mono);margin-top:6px;font-variant-numeric:tabular-nums}
  .gauge small{display:block;font:400 9px/1 var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--muted);margin-top:4px}
  .spark{margin-top:10px;padding:12px 14px 10px;background:var(--paper);border:1px solid var(--trace);border-radius:3px}
  .spark-head{display:flex;justify-content:space-between;gap:10px;font:600 10px/1 var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
  #trend{width:100%;height:90px;display:block;margin-top:8px}
  .spark-legend{display:flex;align-items:center;gap:6px;font:400 10px/1 var(--mono);color:var(--muted);margin-top:6px}
  .spark-legend i{width:10px;height:3px;border-radius:2px;display:inline-block;margin-left:10px}
  .spark-legend i:first-child{margin-left:0}
  .k-cpu{background:var(--ink)} .k-temp{background:var(--copper)} .k-mem{background:var(--trace)}
  @media (prefers-reduced-motion:reduce){ .gauge .val{transition:none} }
  .grid{display:grid;grid-template-columns:repeat(2,1fr);gap:1px;background:var(--trace);border:1px solid var(--trace);border-radius:3px;margin-top:16px}
  .tile{background:var(--paper);padding:14px 16px}
  .tile b{display:block;font:600 11px/1 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--muted)}
  .tile .v{font:600 24px/1.2 var(--mono);margin-top:8px;font-variant-numeric:tabular-nums}
  .tile .n{font:400 12px/1.3 var(--mono);color:var(--muted);margin-top:4px}
  section{margin-top:26px}
  h2{font:600 12px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin:0 0 10px}
  .panel{background:var(--paper);border:1px solid var(--trace);border-radius:3px;padding:16px}
  .mc{display:flex;flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between}
  .chip{display:inline-flex;align-items:center;gap:8px;font:600 12px/1 var(--mono);text-transform:uppercase;letter-spacing:.1em}
  .led{width:9px;height:9px;border-radius:50%;background:var(--muted)}
  .led.on{background:var(--ok);box-shadow:0 0 0 3px rgba(47,125,50,.18)}
  .led.off{background:var(--bad);box-shadow:0 0 0 3px rgba(171,36,24,.15)}
  .mc dl{display:flex;gap:22px;margin:0}
  .mc dt{font:400 11px/1 var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
  .mc dd{margin:6px 0 0;font:600 18px/1 var(--mono);font-variant-numeric:tabular-nums}
  table{width:100%;border-collapse:collapse;font:400 13px/1.4 var(--mono)}
  th{text-align:left;font-weight:600;color:var(--muted);font-size:11px;letter-spacing:.1em;text-transform:uppercase;padding-bottom:8px}
  td{padding:7px 0;border-top:1px solid var(--trace)}
  td.n{text-align:right;font-variant-numeric:tabular-nums}
  .actions{display:flex;flex-wrap:wrap;gap:10px}
  .switches{display:flex;flex-wrap:wrap;gap:18px}
  .switch{display:inline-flex;align-items:center;gap:9px;font:400 13px/1.3 var(--sans);cursor:pointer;min-height:32px}
  .switch input{width:16px;height:16px;accent-color:var(--ink);cursor:pointer}
  .num{width:74px;font:400 13px/1 var(--mono);padding:10px;border:1px solid var(--trace);border-radius:3px;background:var(--paper);color:var(--ink);min-height:40px}
  button{font:600 14px/1 var(--sans);padding:12px 18px;border-radius:3px;border:1px solid var(--trace);background:var(--paper);color:var(--ink);cursor:pointer;min-height:44px}
  button:hover{border-color:var(--muted)}
  button:focus-visible{outline:2px solid var(--copper);outline-offset:2px}
  button.primary{background:var(--ink);border-color:var(--ink);color:var(--paper)}
  button.primary:hover{background:#26362c}
  button.danger{color:var(--bad);border-color:rgba(171,36,24,.35)}
  button[disabled]{opacity:.5;cursor:default}
  pre{margin:0;max-height:320px;overflow:auto;font:400 12px/1.55 var(--mono);white-space:pre-wrap;word-break:break-all}
  select{font:400 12px/1 var(--mono);padding:8px;border:1px solid var(--trace);border-radius:3px;background:var(--paper);min-height:36px}
  .note{font:400 12px/1.5 var(--mono);color:var(--muted);margin:10px 0 0}
  .toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:var(--ink);color:var(--paper);
    font:600 13px/1 var(--sans);padding:13px 18px;border-radius:3px;opacity:0;transition:opacity .18s;pointer-events:none}
  .toast.show{opacity:1}
  @media (min-width:680px){ .grid{grid-template-columns:repeat(4,1fr)} .uptime{font-size:48px} }
  @media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="ident">
      <b>维护面板</b>
      <h1 id="host">—</h1>
      <p class="note" id="net-info" style="margin:8px 0 0">—</p>
    </div>
    <div class="uptime"><span id="uptime">—</span><small>连续运行</small></div>
  </header>

  <div class="gauges">
    <div class="gauge">
      <svg viewBox="0 0 44 44" aria-hidden="true"><circle class="track" cx="22" cy="22" r="18"/><circle class="val" id="g-cpu" cx="22" cy="22" r="18"/></svg>
      <b id="cpu-txt">—</b><small>CPU</small>
    </div>
    <div class="gauge">
      <svg viewBox="0 0 44 44" aria-hidden="true"><circle class="track" cx="22" cy="22" r="18"/><circle class="val hot" id="g-temp" cx="22" cy="22" r="18"/></svg>
      <b id="temp-txt">—</b><small>温度</small>
    </div>
    <div class="gauge">
      <svg viewBox="0 0 44 44" aria-hidden="true"><circle class="track" cx="22" cy="22" r="18"/><circle class="val" id="g-mem" cx="22" cy="22" r="18"/></svg>
      <b id="mem-txt">—</b><small>内存</small>
    </div>
    <div class="gauge">
      <svg viewBox="0 0 44 44" aria-hidden="true"><circle class="track" cx="22" cy="22" r="18"/><circle class="val" id="g-disk" cx="22" cy="22" r="18"/></svg>
      <b id="disk-txt">—</b><small>磁盘</small>
    </div>
  </div>

  <div class="spark">
    <div class="spark-head"><span>负载趋势 · 3 分钟</span><span id="spark-note">—</span></div>
    <canvas id="trend" height="90"></canvas>
    <div class="spark-legend"><i class="k-cpu"></i>CPU %<i class="k-temp"></i>温度 °C<i class="k-mem"></i>内存 %</div>
  </div>

  <div class="grid">
    <div class="tile"><b>负载</b><div class="v" id="load">—</div><div class="n">1 / 5 / 15 分钟</div></div>
    <div class="tile"><b>WiFi</b><div class="v" id="wifi">—</div><div class="n" id="wifinote">—</div></div>
    <div class="tile"><b>玩家</b><div class="v" id="players">—</div><div class="n" id="playernote">—</div></div>
    <div class="tile"><b>供电</b><div class="v" id="power">—</div><div class="n" id="powernote">throttled 标志</div></div>
  </div>

  <section>
    <h2>游戏服</h2>
    <div class="panel mc">
      <div>
        <span class="chip"><span class="led" id="mcled"></span><span id="mcstate">未连接主机</span></span>
        <p class="note" id="mcnote">主机（PC）上线后这里会显示实时状态。</p>
      </div>
      <dl>
        <div><dt>玩家</dt><dd id="mcplayers">—</dd></div>
        <div><dt>TPS</dt><dd id="mctps">—</dd></div>
        <div><dt>内存</dt><dd id="mcmem">—</dd></div>
      </dl>
      <div class="actions" style="width:100%;margin-top:14px">
        <button class="primary" id="btn-mc-start">启动服务器</button>
        <button id="btn-mc-restart">重启</button>
        <button class="danger" id="btn-mc-stop">停止</button>
      </div>
    </div>
  </section>

  <section>
    <h2>远程指令</h2>
    <div class="panel">
      <div class="actions">
        <input id="cmd-line" type="text" autocomplete="off"
               placeholder="op Demok114  /  say 维护中  /  save-all  /  gamemode 1 Demok114"
               style="flex:1;min-width:220px;font:400 14px/1 var(--mono);padding:12px;border:1px solid var(--trace);border-radius:3px;background:var(--paper);color:var(--ink);min-height:44px">
        <button class="primary" id="btn-cmd">发送</button>
      </div>
      <p class="note">直接写进服务端控制台，**不需要重启**；输出约 1.6 秒后回显。加 OP 用 <code>op &lt;玩家名&gt;</code>。</p>
      <pre id="cmd-out">—</pre>
      <p class="note" style="margin-top:14px">服务器实时日志（每 5 秒随心跳拉取最近 40 行）</p>
      <pre id="mc-log" style="max-height:260px">—</pre>
    </div>
  </section>

  <section>
    <h2>世界</h2>
    <div class="panel">
      <p class="note" id="world-info" style="margin-top:0">—</p>
      <div class="actions" style="margin:12px 0">
        <input type="file" id="file-world" accept=".gz,.tgz" style="font:400 12px/1 var(--mono)">
        <button id="btn-world-upload">上传世界包</button>
        <button class="danger" id="btn-world-reset">清空世界</button>
      </div>
      <table><thead><tr><th>备份</th><th class="n">大小</th><th class="n">恢复</th></tr></thead>
        <tbody id="world-backups"><tr><td colspan="3" class="note">还没有备份。</td></tr></tbody></table>
      <p class="note">恢复/上传/清空都要求服务器处于停止状态；操作前会自动归档当前世界。</p>
    </div>
  </section>

  <section>
    <h2>模组 / 插件</h2>
    <div class="panel">
      <div class="actions" style="margin-bottom:12px">
        <input type="file" id="file-mod" accept=".jar" style="font:400 12px/1 var(--mono)">
        <button id="btn-mod-upload">上传 .jar</button>
      </div>
      <table><thead><tr><th>文件</th><th class="n">大小</th><th class="n">状态</th><th class="n">操作</th></tr></thead>
        <tbody id="mods"><tr><td colspan="4" class="note">还没有模组。</td></tr></tbody></table>
      <p class="note">存放于 Pi 的 /srv/mc/mods；launcher 每次启动会把它们同步到 PC 服务端的 mods/ 目录。</p>
    </div>
  </section>

  <section>
    <h2>备份</h2>
    <div class="panel">
      <div class="actions" style="margin-bottom:14px">
        <button class="primary" id="btn-backup">立即备份</button>
        <span class="note" style="align-self:center;margin:0">保留最近 7 份，存于 Pi 的 /srv/mc-backups</span>
      </div>
      <table><thead><tr><th>文件</th><th class="n">大小</th><th class="n">时间</th></tr></thead>
        <tbody id="backups"><tr><td colspan="3" class="note">还没有备份。</td></tr></tbody></table>
    </div>
  </section>

  <section>
    <h2>分布式预生成</h2>
    <div class="panel">
      <div class="switches">
        <label class="switch"><input type="checkbox" id="sw-gen-enabled"><span>允许 worker 领取任务</span></label>
        <label class="switch"><input type="checkbox" id="sw-gen-verify"><span>上传必须通过区块校验</span></label>
      </div>
      <div class="actions" style="margin:16px 0 12px">
        <input class="num" id="rx0" type="number" value="-2" aria-label="起始 rx">
        <input class="num" id="rz0" type="number" value="-2" aria-label="起始 rz">
        <span class="note" style="margin:0;align-self:center">→</span>
        <input class="num" id="rx1" type="number" value="2" aria-label="结束 rx">
        <input class="num" id="rz1" type="number" value="2" aria-label="结束 rz">
        <button class="primary" id="btn-gen">创建任务</button>
      </div>
      <p class="note" id="gen-progress">—</p>
      <table><thead><tr><th>区域</th><th>状态</th><th class="n">worker</th></tr></thead>
        <tbody id="gen-jobs"><tr><td colspan="3" class="note">还没有任务。</td></tr></tbody></table>
    </div>
  </section>

  <section>
    <h2>日志</h2>
    <div class="panel">
      <div class="actions" style="margin-bottom:12px">
        <select id="unit"></select>
        <button id="btn-logs">读取最近 100 行</button>
      </div>
      <pre id="logs">选择一个服务后读取。</pre>
    </div>
  </section>

  <section>
    <h2>Pi 电源</h2>
    <div class="panel">
      <div class="actions">
        <button class="danger" id="btn-reboot">重启 Pi</button>
        <button class="danger" id="btn-shutdown">关机</button>
        <button id="btn-cancel-power" hidden>取消计划</button>
      </div>
      <p class="note" id="pwrnote">指令会在 2 分钟后执行，期间可取消。关机后树莓派没有电源键，只能用智能插座或拔插电源才能重新上电。</p>    </div>
  </section>

  <p class="note" id="footer">—</p>
</div>
<div class="toast" id="toast" role="status" aria-live="polite"></div>

<script>
const $ = id => document.getElementById(id);
const state = {confirming: null};

function toast(msg){
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2600);
}

function humanUptime(s){
  const d = Math.floor(s/86400), h = Math.floor(s%86400/3600), m = Math.floor(s%3600/60);
  return d > 0 ? `${d}d ${h}h` : h > 0 ? `${h}h ${m}m` : `${m}m`;
}
function fmtTime(ts){
  return new Date(ts*1000).toLocaleString('zh-CN',{hour12:false});
}
function tempClass(t){
  return t == null ? '' : t >= 80 ? 'off' : t >= 70 ? 'on' : 'on';
}

async function api(path, opts){
  const res = await fetch(path, Object.assign({credentials:'same-origin'}, opts||{}));
  if (res.status === 401) { location.href = '/login'; throw new Error('unauthorised'); }
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

const RING_LEN = 113.1;
function ring(id, pct){
  const el = $(id); if (!el) return;
  const p = Math.max(0, Math.min(100, Number(pct) || 0));
  el.style.strokeDashoffset = (RING_LEN * (1 - p / 100)).toFixed(1);
}

function drawTrend(hist){
  const c = $('trend'); if (!c) return;
  const w = c.clientWidth || 300, h = 90, dpr = window.devicePixelRatio || 1;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)){
    c.width = Math.round(w * dpr); c.height = Math.round(h * dpr);
  }
  const g = c.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  if (!hist || hist.length < 2) return;

  const n = hist.length;
  const X = i => 1 + (i / (n - 1)) * (w - 2);
  const YP = v => h - 1 - (Math.max(0, Math.min(100, v)) / 100) * (h - 2);  /* percent */
  const YT = v => h - 1 - (Math.max(0, Math.min(90, v)) / 90) * (h - 2);    /* °C */

  g.beginPath(); g.moveTo(X(0), h - 1);
  hist.forEach((p, i) => g.lineTo(X(i), YP(p.cpu)));
  g.lineTo(X(n - 1), h - 1); g.closePath();
  g.fillStyle = 'rgba(21,33,27,.10)'; g.fill();

  g.beginPath();
  hist.forEach((p, i) => i ? g.lineTo(X(i), YP(p.mem)) : g.moveTo(X(i), YP(p.mem)));
  g.strokeStyle = 'rgba(21,33,27,.28)'; g.lineWidth = 1; g.stroke();

  g.beginPath();
  hist.forEach((p, i) => i ? g.lineTo(X(i), YP(p.cpu)) : g.moveTo(X(i), YP(p.cpu)));
  g.strokeStyle = '#15211b'; g.lineWidth = 1.6; g.stroke();

  g.beginPath();
  hist.forEach((p, i) => i ? g.lineTo(X(i), YT(p.temp)) : g.moveTo(X(i), YT(p.temp)));
  g.strokeStyle = '#9c5a2b'; g.lineWidth = 1.6; g.stroke();
}

function render(s){
  $('host').textContent = s.hostname;
  $('uptime').textContent = humanUptime(s.uptime_s);
  $('net-info').textContent = '公网 IP ' + (s.public_ip || '获取失败')
    + (s.mc_address ? '  ·  进服 ' + s.mc_address : '')
    + (s.panel_url ? '  ·  面板 ' + s.panel_url.replace(/^https?:\/\//, '') : '');

  const t = s.temp_c;
  const cpu = s.cpu_pct;
  const memPct = s.mem.percent;
  const diskPct = s.disk.percent;
  ring('g-cpu', cpu);
  ring('g-temp', t == null ? 0 : (t - 30) / (85 - 30) * 100);
  ring('g-mem', memPct);
  ring('g-disk', diskPct * 2);           /* 50% disk = half a ring, so wear shows */
  $('cpu-txt').textContent = cpu == null ? '—' : cpu.toFixed(0) + '%';
  $('temp-txt').textContent = t == null ? '—' : t.toFixed(1) + '°';
  $('mem-txt').textContent = memPct.toFixed(0) + '%';
  $('disk-txt').textContent = diskPct.toFixed(0) + '%';

  $('load').textContent = s.load.map(x => x.toFixed(2)).join('  ');
  $('wifi').textContent = s.wifi.signal;
  $('wifinote').textContent = s.wifi.ssid + ' · ' + s.wifi.addr;

  const hist = s.history || [];
  drawTrend(hist);
  $('spark-note').textContent = hist.length > 1
    ? `${hist.length} 个采样 · ${Math.round((hist[hist.length-1].t - hist[0].t) / 60 * 10) / 10} 分钟`
    : '收集中…';

  const mc = s.mc;
  const live = mc && mc.age_s < 30;
  $('mcled').className = 'led ' + (live ? 'on' : 'off');
  $('mcstate').textContent = live ? '在线' : (mc ? '主机心跳中断' : '未连接主机');
  $('mcplayers').textContent = live ? (mc.players ?? '—') : '—';
  $('mctps').textContent = live && mc.tps != null ? Number(mc.tps).toFixed(1) : '—';
  $('mcmem').textContent = live && mc.mem_mb != null ? mc.mem_mb + ' MB' : '—';
  $('mcnote').textContent = live
    ? `主机心跳 ${mc.age_s}s 前 · ${mc.server || 'forge'} ${mc.version || ''}`
    : '主机（PC）上线后这里会显示实时状态。';

  $('players').textContent = live ? (mc.players ?? '—') : '—';
  $('playernote').textContent = live ? '游戏服在线' : '主机未连接';
  const thr = String(s.throttled || '-');
  $('power').textContent = thr === '0x0' ? '正常' : thr;
  $('powernote').textContent = thr === '0x0' ? '无欠压 / 降频记录' : '出现过欠压或降频';

  const body = $('backups');
  if (!s.backups.length){
    body.innerHTML = '<tr><td colspan="3" class="note">还没有备份。</td></tr>';
  } else {
    body.innerHTML = s.backups.map(b =>
      `<tr><td>${b.name}</td><td class="n">${b.mb} MB</td><td class="n">${fmtTime(b.ts)}</td></tr>`
    ).join('');
  }
  $('footer').textContent = `mcpanel v${s.version} · ${s.hostname} · 刷新于 ${new Date().toLocaleTimeString('zh-CN',{hour12:false})}`;

  const tail = (s.mc && s.mc.log_tail) || [];
  const logEl = $('mc-log');
  const logText = tail.length ? tail.join('\n') : '（主机未连接或服务器未启动）';
  if (logEl.textContent !== logText) {
    logEl.textContent = logText;
    logEl.scrollTop = logEl.scrollHeight;
  }

  const sd = s.shutdown;
  const canShutdown = !!s.allow_shutdown;
  $('btn-shutdown').disabled = !canShutdown;
  $('btn-shutdown').title = canShutdown ? '' : '已禁用：没有远程上电手段';
  if (sd){
    $('pwrnote').textContent = `已计划${sd.action === 'reboot' ? '重启' : '关机'}：剩 ${sd.seconds_left} 秒（`
      + new Date(sd.at * 1000).toLocaleTimeString('zh-CN',{hour12:false}) + '）。点「取消计划」可撤销。';
    $('btn-cancel-power').hidden = false;
  } else {
    $('pwrnote').textContent = canShutdown
      ? '指令会在 2 分钟后执行，期间可取消。关机后树莓派没有电源键，只能用智能插座或拔插电源才能重新上电。'
      : '关机已禁用：树莓派没有电源键，也没有远程上电手段。重启仍然可用，会在 2 分钟后执行并可取消。';
    $('btn-cancel-power').hidden = true;
  }
}

const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

let refreshTimer = null;
async function refresh(){
  try {
    const s = await api('/api/status');
    render(s);
  } catch(e){ /* offline: keep last render */ }
  try { await genRefresh(); } catch(e){}
  try { await consoleRefresh(); } catch(e){}
}

async function genRefresh(){
  const g = await api('/api/gen/status');  $('sw-gen-enabled').checked = !!g.gen_enabled;
  $('sw-gen-verify').checked = !!g.gen_verify;
  const c = g.counts || {};
  $('gen-progress').textContent =
    `共 ${g.total} 个任务：完成 ${c.done||0}，进行中 ${c.leased||0}，待领 ${c.pending||0}，失败 ${c.failed||0}`
    + (g.verifier ? '' : ' · ⚠ 校验器未安装，验收不可用');
  const rows = (g.recent || []).slice().reverse().map(j =>
    `<tr><td>${j.rx},${j.rz}</td><td>${esc(j.status)}</td><td class="n">${esc(j.worker || '—')}</td></tr>`);
  $('gen-jobs').innerHTML = rows.length ? rows.join('')
    : '<tr><td colspan="3" class="note">还没有任务。</td></tr>';
}

async function setGenConfig(patch){
  await post('gen/config', patch);
  await genRefresh();
}
$('sw-gen-enabled').addEventListener('change', e => setGenConfig({gen_enabled: e.target.checked}));
$('sw-gen-verify').addEventListener('change', e => setGenConfig({gen_verify: e.target.checked}));

$('btn-gen').addEventListener('click', async e => {
  const btn = e.currentTarget;
  const payload = {
    r0: [Number($('rx0').value), Number($('rz0').value)],
    r1: [Number($('rx1').value), Number($('rz1').value)]
  };
  btn.disabled = true; btn.textContent = '创建中…';
  try {
    const r = await post('gen/jobs', payload);
    toast(`已创建 ${r.added} 个任务`);
    await genRefresh();
  } catch(err){
    toast('创建失败：' + (err.message || '未知错误'));
  } finally { btn.disabled = false; btn.textContent = '创建任务'; }
});

async function post(action, payload){
  return api('/api/' + action, {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify(payload || {})
  });
}

$('btn-backup').addEventListener('click', async e => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.textContent = '备份中…';
  try {
    const r = await post('backup');
    toast(r.ok ? `已生成 ${r.name}（${r.mb} MB）` : '备份失败：' + r.error);
    await refresh();
  } catch(err){ toast('备份请求失败'); }
  finally { btn.disabled = false; btn.textContent = '立即备份'; }
});

$('btn-logs').addEventListener('click', async () => {
  const unit = $('unit').value;
  $('logs').textContent = '读取中…';
  try {
    const r = await api('/api/logs?unit=' + encodeURIComponent(unit));
    $('logs').textContent = r.text || '(无输出)';
  } catch(e){ $('logs').textContent = '读取失败'; }
});

async function power(action){
  const host = $('host').textContent;
  const isReboot = action === 'reboot';
  const msg = isReboot
    ? `将在 2 分钟后重启 ${host}。\n输入主机名确认：`
    : `将在 2 分钟后关机 ${host}。\n\n注意：关机后无法远程开机（树莓派没有电源键），\n只能靠智能插座或拔插电源。\n\n输入主机名确认：`;
  const input = prompt(msg);
  if (input !== host) { toast('已取消'); return; }
  try {
    const r = await post('power', {action, confirm: input, delay: 120});
    toast(`${isReboot ? '重启' : '关机'}已排程，${r.minutes} 分钟后执行`);
    await refresh();
  } catch(e){ toast('指令失败'); }
}
$('btn-reboot').addEventListener('click', () => power('reboot'));
$('btn-shutdown').addEventListener('click', () => power('shutdown'));
$('btn-cancel-power').addEventListener('click', async () => {
  try {
    await post('power/cancel');
    toast('已取消计划');
    await refresh();
  } catch(e){ toast('取消失败'); }
});

// --- MC 服务器控制 ---
const mcCmd = action => async e => {
  const btn = e.currentTarget, old = btn.textContent;
  btn.disabled = true; btn.textContent = '下发中…';
  try { await post('command', {action}); toast('已下发 ' + action); await refresh(); }
  catch(err){ toast('失败：' + (err.message || '')); }
  finally { btn.disabled = false; btn.textContent = old; }
};
$('btn-mc-start').addEventListener('click', mcCmd('mc_start'));
$('btn-mc-restart').addEventListener('click', mcCmd('mc_restart'));
$('btn-mc-stop').addEventListener('click', mcCmd('mc_stop'));

// --- 世界 ---
async function worldRefresh(){
  const w = await api('/api/world');
  $('world-info').textContent = (w.running ? '服务器运行中' : '服务器已停止')
    + ` · ${w.regions} 个 region · ${w.size_mb} MB`
    + (w.running ? ' —— 换世界请先点「停止」' : '');
  const rows = (w.backups || []).map(b =>
    `<tr><td>${esc(b.name)}</td><td class="n">${b.mb} MB</td>
     <td class="n"><button data-restore="${esc(b.name)}">恢复</button></td></tr>`);
  $('world-backups').innerHTML = rows.length ? rows.join('')
    : '<tr><td colspan="3" class="note">还没有备份。</td></tr>';
  $('world-backups').querySelectorAll('button[data-restore]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const name = btn.getAttribute('data-restore');
      if (!confirm(`用 ${name} 覆盖当前世界？\n当前世界会先被归档。`)) return;
      btn.disabled = true;
      try {
        const r = await post('world/restore', {backup: name});
        toast(r.ok ? '已恢复 ' + r.restored : '失败：' + r.error);
        await worldRefresh();
      } catch(err){ toast('恢复失败'); } finally { btn.disabled = false; }
    });
  });
}

$('btn-world-upload').addEventListener('click', async () => {
  const f = $('file-world').files[0];
  if (!f) { toast('先选一个 .tar.gz'); return; }
  const res = await fetch('/api/world/upload', {method:'POST', credentials:'same-origin',
    headers:{'X-File-Name': f.name}, body: f});
  const r = await res.json().catch(() => ({ok:false, error:'bad response'}));
  toast(r.ok ? '已上传 ' + r.name : '失败：' + r.error);
  await worldRefresh();
});

$('btn-world-reset').addEventListener('click', async () => {
  const host = $('host').textContent;
  const v = prompt('清空世界（当前世界会先归档）。\n输入主机名确认：');
  if (v !== host) { toast('已取消'); return; }
  const r = await post('world/reset', {confirm: v});
  toast(r.ok ? '世界已清空，下次启动重新生成' : '失败：' + r.error);
  await worldRefresh();
});

// --- 模组 ---
async function modsRefresh(){
  const m = await api('/api/mods');
  const rows = (m.mods || []).map(x => `<tr>
    <td>${esc(x.name)}</td><td class="n">${x.mb} MB</td>
    <td class="n">${x.enabled ? '启用' : '停用'}</td>
    <td class="n">
      <button data-toggle="${esc(x.name)}" data-enabled="${x.enabled}">${x.enabled ? '停用' : '启用'}</button>
      <button data-del="${esc(x.name)}">删除</button>
    </td></tr>`);
  $('mods').innerHTML = rows.length ? rows.join('')
    : '<tr><td colspan="4" class="note">还没有模组。</td></tr>';
  $('mods').querySelectorAll('button[data-toggle]').forEach(b => b.addEventListener('click', async () => {
    await post('mods/toggle', {name: b.getAttribute('data-toggle'),
                               enabled: b.getAttribute('data-enabled') !== 'true'});
    await modsRefresh();
  }));
  $('mods').querySelectorAll('button[data-del]').forEach(b => b.addEventListener('click', async () => {
    if (!confirm('删除 ' + b.getAttribute('data-del') + ' ?')) return;
    await post('mods/delete', {name: b.getAttribute('data-del')});
    await modsRefresh();
  }));
}

$('btn-mod-upload').addEventListener('click', async () => {
  const f = $('file-mod').files[0];
  if (!f) { toast('先选一个 .jar'); return; }
  const res = await fetch('/api/mods/upload', {method:'POST', credentials:'same-origin',
    headers:{'X-File-Name': f.name}, body: f});
  const r = await res.json().catch(() => ({ok:false, error:'bad response'}));
  toast(r.ok ? '已上传 ' + r.name : '失败：' + r.error);
  await modsRefresh();
});

// --- 远程指令 ---
async function consoleRefresh(){
  const r = await api('/api/console');
  const items = (r.results || []).slice().reverse();
  if (!items.length){ $('cmd-out').textContent = '还没有指令记录。'; return; }
  $('cmd-out').textContent = items.map(e =>
    '> ' + e.line + '\n' + ((e.output || []).slice(-8).join('\n') || '(无输出)')
  ).join('\n\n');
}

$('btn-cmd').addEventListener('click', async () => {
  const line = $('cmd-line').value.trim();
  if (!line) { toast('先输入指令'); return; }
  $('btn-cmd').disabled = true;
  try {
    await post('command', {action: 'console', line});
    toast('已发送');
    $('cmd-line').value = '';
    setTimeout(consoleRefresh, 2600);
  } catch(err){ toast('发送失败：' + (err.message || '')); }
  finally { $('btn-cmd').disabled = false; }
});
$('cmd-line').addEventListener('keydown', e => { if (e.key === 'Enter') $('btn-cmd').click(); });

// Stop polling while the tab is hidden: a phone in a pocket should not cost
// the Pi anything.
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    if (refreshTimer) { clearInterval(refreshTimer); refreshTimer = null; }
  } else if (!refreshTimer) {
    refresh();
    refreshTimer = setInterval(refresh, 5000);
  }
});

(async function start(){
  try {
    const s = await api('/api/status');
    render(s);
    const units = ['playit','pi-wifi','mcpanel'];
    $('unit').innerHTML = units.map(u => `<option value="${u}">${u}</option>`).join('');
    refreshTimer = setInterval(refresh, 5000);
  } catch(e){}
})();
</script>
</body>
</html>
"""

LOGIN_HTML = r"""<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>维护面板 · 登录</title>
<style>
  :root{--board:#e9eee7;--paper:#f7f9f5;--ink:#15211b;--muted:#5f7267;--trace:#c3cfc6;--copper:#9c5a2b;--bad:#ab2418;
        --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;--sans:system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--board);color:var(--ink);font:15px/1.5 var(--sans)}
  form{width:min(360px,calc(100% - 40px));background:var(--paper);border:1px solid var(--trace);border-radius:3px;padding:26px}
  b{display:block;font:600 11px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
  h1{margin:10px 0 22px;font:700 22px/1.2 var(--sans)}
  label{display:block;font:600 11px/1 var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
  input{width:100%;padding:12px 14px;font:400 15px/1 var(--mono);border:1px solid var(--trace);border-radius:3px;background:#fff;color:var(--ink)}
  input:focus-visible{outline:2px solid var(--copper);outline-offset:1px}
  button{margin-top:18px;width:100%;min-height:46px;font:600 15px/1 var(--sans);background:var(--ink);color:var(--paper);border:0;border-radius:3px;cursor:pointer}
  p{margin:14px 0 0;font:400 12px/1.5 var(--mono);color:var(--bad);min-height:1.5em}
</style>
</head>
<body>
<form method="post" action="/api/login">
  <b>rpi3b-mc</b>
  <h1>维护面板</h1>
  <label for="pw">管理密码</label>
  <input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">进入</button>
  <p id="err"></p>
</form>
<script>
const err = new URLSearchParams(location.search).get('e');
if (err) document.getElementById('err').textContent = err === 'rate' ? '尝试次数过多，请稍后再试。' : '密码错误。';
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
# http handler
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    server_version = "mcpanel/" + VERSION
    protocol_version = "HTTP/1.1"

    # -- helpers ----------------------------------------------------------- #

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")

    def _cookie(self) -> SimpleCookie:
        raw = self.headers.get("Cookie", "")
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            pass
        return jar

    def _session(self) -> str | None:
        jar = self._cookie()
        morsel = jar.get("mcpanel_session")
        return morsel.value if morsel else None

    def _authed(self) -> bool:
        return SESSIONS.valid(self._session())

    def _client_ip(self) -> str:
        # Behind the playit tunnel every request arrives from loopback; using the
        # client-controlled X-Forwarded-For here would let an attacker dodge the
        # login rate limit, so the socket address is the only trustworthy source.
        return self.client_address[0]

    def _read_json(self, limit: int = 64_000):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > limit:
            return None
        try:
            return json.loads(self.rfile.read(length))
        except ValueError:
            return None

    def _read_raw(self, limit: int = 64 * 1024 * 1024) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return b""
        if length <= 0 or length > limit:
            return b""
        return self.rfile.read(length)

    def _read_form(self, limit: int = 8_000) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return {}
        if length <= 0 or length > limit:
            return {}
        body = self.rfile.read(length).decode(errors="replace")
        from urllib.parse import parse_qs
        return {k: v[0] for k, v in parse_qs(body).items()}

    def log_message(self, fmt: str, *args) -> None:
        sys.stdout.write("%s %s\n" % (datetime.now().isoformat(timespec="seconds"), fmt % args))

    # -- routing ----------------------------------------------------------- #

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/login":
            if self._authed():
                return self._redirect("/")
            return self._send(200, LOGIN_HTML.encode(), "text/html; charset=utf-8")
        if path == "/api/agent/commands":
            # Agent endpoint: X-Agent-Token auth only (no browser session),
            # mirroring POST /api/agent/heartbeat in do_POST. The PC-side
            # launcher polls this with the token alone.
            try:
                if self.headers.get("X-Agent-Token") != load_config()["agent_token"]:
                    return self._json(403, {"error": "forbidden"})
                return self._json(200, {"commands": take_commands()})
            except BrokenPipeError:
                pass
            except Exception as exc:  # noqa: BLE001 - report, never crash the thread
                return self._json(500, {"error": str(exc)[:300]})
        if not self._authed():
            return self._redirect("/login")
        try:
            if path == "/":
                host = load_config().get("hostname", os.uname().nodename)
                html = APP_HTML.replace("__HOST__", host)
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            if path == "/api/status":
                return self._json(200, collect_status())
            if path == "/api/gen/status":
                return self._json(200, gen_status())
            if path == "/api/console":
                return self._json(200, {"results": console_results()})
            if path == "/api/world":
                return self._json(200, world_list())
            if path == "/api/mods":
                return self._json(200, mods_list())
            if path == "/api/logs":
                query = urlparse(self.path).query
                unit = ""
                for part in query.split("&"):
                    if part.startswith("unit="):
                        unit = part[5:]
                if unit not in ALLOWED_UNITS:
                    return self._json(400, {"text": "", "error": "unit not allowed"})
                text = run(["journalctl", "-u", unit, "-n", "100", "--no-pager", "--output=short-iso"], timeout=10)
                return self._json(200, {"unit": unit, "text": text})
            return self._json(404, {"error": "not found"})
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 - report, never crash the thread
            return self._json(500, {"error": str(exc)[:300]})

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/api/login":
                return self._login()
            if path == "/api/agent/heartbeat":
                return self._heartbeat()
            if path == "/api/agent/console-result":
                cfg = load_config()
                if self.headers.get("X-Agent-Token") != cfg["agent_token"]:
                    return self._json(403, {"error": "forbidden"})
                payload = self._read_json() or {}
                add_console_result({
                    "id": str(payload.get("id", ""))[:16],
                    "line": str(payload.get("line", ""))[:200],
                    "output": [str(x)[:300] for x in (payload.get("output") or [])][:14],
                })
                return self._json(200, {"ok": True})
            if path == "/api/gen/lease":
                cfg = load_config()
                if self.headers.get("X-Agent-Token") != cfg["agent_token"]:
                    return self._json(403, {"error": "forbidden"})
                payload = self._read_json() or {}
                job = gen_lease(str(payload.get("worker", "unknown"))[:40])
                return self._json(200, {"job": job})
            if path == "/api/gen/upload":
                cfg = load_config()
                if self.headers.get("X-Agent-Token") != cfg["agent_token"]:
                    return self._json(403, {"error": "forbidden"})
                query = urlparse(self.path).query
                job_id = ""
                for part in query.split("&"):
                    if part.startswith("job="):
                        job_id = part[4:]
                name = self.headers.get("X-File-Name", "")
                data = self._read_raw()
                if not data:
                    return self._json(400, {"error": "empty body"})
                return self._json(200, gen_upload(job_id, name, data))
            if path == "/api/gen/complete":
                cfg = load_config()
                if self.headers.get("X-Agent-Token") != cfg["agent_token"]:
                    return self._json(403, {"error": "forbidden"})
                payload = self._read_json() or {}
                job_id = str(payload.get("job", ""))
                if not re.fullmatch(r"-?\d+_-?\d+", job_id):
                    return self._json(400, {"error": "bad job id"})
                if payload.get("ok") is False:
                    return self._json(200, gen_fail(job_id, str(payload.get("error", ""))))
                return self._json(200, gen_complete(job_id))
            if not self._authed():
                return self._json(401, {"error": "unauthorised"})
            if path == "/api/gen/jobs":
                payload = self._read_json() or {}
                r0 = payload.get("r0") or [0, 0]
                r1 = payload.get("r1") or [0, 0]
                if not load_config().get("gen_enabled", True):
                    return self._json(409, {"error": "distributed pregeneration is disabled"})
                try:
                    added = gen_create_jobs((int(r0[0]), int(r0[1])), (int(r1[0]), int(r1[1])))
                except (TypeError, ValueError, IndexError):
                    return self._json(400, {"error": "r0/r1 must be [rx, rz]"})
                return self._json(200, {"added": added, "status": gen_status()})
            if path == "/api/gen/config":
                payload = self._read_json() or {}
                cfg = load_config()
                changed = {}
                for key in ("gen_enabled", "gen_verify"):
                    if key in payload:
                        cfg[key] = bool(payload[key])
                        changed[key] = cfg[key]
                if changed:
                    save_config(cfg)
                return self._json(200, {"changed": changed, "status": gen_status()})
            if path == "/api/logout":
                SESSIONS.revoke(self._session())
                return self._send(204, b"", "text/plain",
                                  {"Set-Cookie": "mcpanel_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
            if path == "/api/backup":
                return self._json(200, create_backup())
            if path == "/api/power":
                return self._power()
            if path == "/api/power/cancel":
                return self._power_cancel()
            if path == "/api/command":
                payload = self._read_json() or {}
                action = str(payload.get("action", ""))
                if action == "console":
                    line = str(payload.get("line", ""))[:200].strip()
                    if not line:
                        return self._json(400, {"error": "empty command"})
                    return self._json(200, {"queued": queue_command("console", line)})
                if action not in ("mc_start", "mc_stop", "mc_restart"):
                    return self._json(400, {"error": "unsupported action"})
                return self._json(200, {"queued": queue_command(action)})
            if path == "/api/world/restore":
                payload = self._read_json() or {}
                return self._json(200, world_restore(str(payload.get("backup", ""))))
            if path == "/api/world/upload":
                name = self.headers.get("X-File-Name", "")
                data = self._read_raw()
                if not data:
                    return self._json(400, {"error": "empty body"})
                return self._json(200, world_upload(name, data))
            if path == "/api/world/reset":
                payload = self._read_json() or {}
                return self._json(200, world_reset(str(payload.get("confirm", ""))))
            if path == "/api/mods/upload":
                name = self.headers.get("X-File-Name", "")
                data = self._read_raw()
                if not data:
                    return self._json(400, {"error": "empty body"})
                return self._json(200, mods_upload(name, data))
            if path == "/api/mods/delete":
                payload = self._read_json() or {}
                return self._json(200, mods_delete(str(payload.get("name", ""))))
            if path == "/api/mods/toggle":
                payload = self._read_json() or {}
                return self._json(200, mods_toggle(str(payload.get("name", "")),
                                                   bool(payload.get("enabled", True))))
            return self._json(404, {"error": "not found"})
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": str(exc)[:300]})

    # -- actions ----------------------------------------------------------- #

    def _redirect(self, location: str) -> None:
        self._send(303, b"", "text/plain", {"Location": location})

    def _login(self) -> None:
        ip = self._client_ip()
        if not login_allowed(ip):
            return self._redirect("/login?e=rate")
        form = self._read_form()
        password = form.get("password", "")
        if not verify_password(password, load_config()["password"]):
            note_login_failure(ip)
            return self._redirect("/login?e=bad")
        token = SESSIONS.issue()
        self._send(303, b"", "text/plain", {
            "Location": "/",
            "Set-Cookie": f"mcpanel_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}",
        })

    def _heartbeat(self) -> None:
        cfg = load_config()
        if self.headers.get("X-Agent-Token") != cfg["agent_token"]:
            return self._json(403, {"error": "forbidden"})
        payload = self._read_json() or {}
        payload["ts"] = time.time()
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "heartbeat.json").write_text(json.dumps(payload))
        return self._json(200, {"ok": True, "server_time": int(time.time())})

    def _power(self) -> None:
        """Schedule a reboot/shutdown with a cancellable grace period.

        The Pi has no power button, so an immediate poweroff means the box stays
        dead until someone physically unplugs and replants it. Everything is
        therefore scheduled with a delay and can be cancelled from the panel.

        Poweroff is additionally gated behind `allow_shutdown` in the config:
        until there is an independent way to restore power (smart plug), the
        panel must not be able to switch the machine off.
        """
        payload = self._read_json() or {}
        action = str(payload.get("action", ""))
        if action not in ("reboot", "shutdown"):
            return self._json(400, {"error": "unsupported action"})
        if payload.get("confirm") != os.uname().nodename:
            return self._json(400, {"error": "confirmation mismatch"})

        cfg = load_config()
        if action == "shutdown" and not cfg.get("allow_shutdown", False):
            return self._json(403, {
                "error": "shutdown disabled: no remote way to power this Pi back on. "
                         "Set allow_shutdown=true in /etc/mcpanel/config.json only after "
                         "a smart plug (or someone on site) can restore power.",
                "allow_shutdown": False,
            })

        try:
            delay = int(payload.get("delay", 120))
        except (TypeError, ValueError):
            delay = 120
        seconds = max(30, min(1800, delay))

        result = schedule_power(action, seconds)
        if not result.get("ok"):
            return self._json(500, result)
        result["action"] = action
        return self._json(200, result)

    def _power_cancel(self) -> None:
        _ = self  # keep the handler signature symmetric
        return self._json(200, cancel_power())


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "init":
        init_config(argv[2] if len(argv) > 2 else None)
        return 0
    if len(argv) >= 3 and argv[1] == "set-password":
        set_password(argv[2])
        return 0
    if len(argv) >= 2 and argv[1] == "show-agent-token":
        print(load_config()["agent_token"])
        return 0
    if len(argv) >= 2 and argv[1] in ("-h", "--help"):
        print("usage: mcpanel [init [password] | set-password <pw> | show-agent-token]")
        return 0

    cfg = load_config()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    httpd = ThreadingHTTPServer((cfg["bind"], cfg["port"]), Handler)
    httpd.daemon_threads = True
    print(f"mcpanel {VERSION} listening on {cfg['bind']}:{cfg['port']}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
