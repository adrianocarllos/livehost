#!/usr/bin/env python3
"""
LiveHost - real-time server monitor (CPU, RAM, network, latency and per-app memory).

No history, no database, no dependencies: only the Python 3 standard library.
It reads /proc once per second *while someone has the page open* and pushes the
numbers to the browser with Server-Sent Events (SSE).

Configuration comes from environment variables (systemd loads /etc/livehost/livehost.conf):

  LIVEHOST_BIND        address to listen on              (default 127.0.0.1)
  LIVEHOST_PORT        TCP port                          (default 8097)
  LIVEHOST_IFACE       network interface for the gauge   (default: interface of the default route)
  LIVEHOST_DISK        mount points to measure, comma-separated (default: every real disk partition)
  LIVEHOST_USER        login user  (empty = no login, only safe behind a reverse proxy with its own auth)
  LIVEHOST_PASSWORD_HASH   pbkdf2_sha256:<iterations>:<salt hex>:<hash hex>  (create with --hash-password)
  LIVEHOST_APPS_FILE   optional file with friendly names (default /etc/livehost/apps.conf)
  LIVEHOST_TITLE       title shown on the page           (default: server hostname)
  LIVEHOST_MAX_CLIENTS simultaneous live connections     (default 20)

Usage:
  python3 livehost.py                 run the server
  python3 livehost.py --hash-password generate a password hash (reads the password from stdin/tty)
  python3 livehost.py --version
"""
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.2.0"

BIND = os.environ.get("LIVEHOST_BIND", "127.0.0.1")
PORT = int(os.environ.get("LIVEHOST_PORT", "8097"))
USER = os.environ.get("LIVEHOST_USER", "").strip()
PASSWORD_HASH = os.environ.get("LIVEHOST_PASSWORD_HASH", "").strip()
APPS_FILE = os.environ.get("LIVEHOST_APPS_FILE", "/etc/livehost/apps.conf")
TITLE = os.environ.get("LIVEHOST_TITLE", "").strip() or socket.gethostname()
MAX_CLIENTS = int(os.environ.get("LIVEHOST_MAX_CLIENTS", "20"))
MAX_CONNECTIONS = int(os.environ.get("LIVEHOST_MAX_CONNECTIONS", "64"))
# Trust X-Real-IP / X-Forwarded-Proto only from a local reverse proxy that *overwrites* them
# (the nginx site made by the installer does). Otherwise a client could fake its IP and dodge the lockout.
TRUST_PROXY = os.environ.get("LIVEHOST_TRUST_PROXY",
                             "1" if os.environ.get("LIVEHOST_MODE") == "domain" else "0") == "1"
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
INTERVAL = 1.0
CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_SIZE_KB = os.sysconf("SC_PAGE_SIZE") // 1024
NCPU = os.cpu_count() or 1
PBKDF2_ITERATIONS = 240000


# ---------------------------------------------------------------- passwords

def hash_password(password, iterations=PBKDF2_ITERATIONS):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256:{iterations}:{salt.hex()}:{dk.hex()}"


def verify_password(password, stored):
    try:
        algo, iterations, salt, expected = stored.split(":")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(dk.hex(), expected)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------- /proc readers

def read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def default_iface():
    """Interface of the default route (e.g. eth0, ens3)."""
    try:
        for line in read("/proc/net/route").splitlines()[1:]:
            parts = line.split()
            if len(parts) > 2 and parts[1] == "00000000":
                return parts[0]
    except OSError:
        pass
    return "eth0"


IFACE = os.environ.get("LIVEHOST_IFACE", "").strip() or default_iface()
DISK = os.environ.get("LIVEHOST_DISK", "").strip()  # empty = every real disk partition


def cpu_times():
    v = [int(x) for x in read("/proc/stat").split("\n", 1)[0].split()[1:]]
    idle = v[3] + (v[4] if len(v) > 4 else 0)
    return sum(v), idle


def memory():
    info = {}
    for line in read("/proc/meminfo").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])
    total = info["MemTotal"]
    available = info.get("MemAvailable", info.get("MemFree", 0))
    return total, total - available


DISK_FSTYPES = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "jfs", "reiserfs", "bcachefs",
                "vfat", "exfat", "ntfs", "ntfs3", "fuseblk"}
DISK_SKIP = ("/boot/", "/snap/", "/var/snap/", "/var/lib/docker/", "/var/lib/kubelet/")
# The service runs in its own mount namespace (ProtectHome hides /home, for example), so mounts are
# listed and measured through PID 1's view of the filesystem: /proc/1/mountinfo and /proc/1/root.
HOST_ROOT = "/proc/1/root" if os.path.isdir("/proc/1/root/proc") else ""


def unescape_mount(path):
    return path.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def disk_mounts():
    """Mount points of real disk filesystems, one per device (bind mounts and btrfs subvolumes of the
    same device count once). LIVEHOST_DISK=/,/var picks them by hand."""
    if DISK:
        return [p.strip() for p in DISK.split(",") if p.strip()]
    for src in ("/proc/1/mountinfo", "/proc/self/mountinfo"):
        try:
            lines = read(src).splitlines()
            break
        except OSError:
            lines = []
    seen, mounts = set(), []
    for line in lines:
        left, _, right = line.partition(" - ")
        f, r = left.split(), right.split()
        if len(f) < 5 or not r or r[0] not in DISK_FSTYPES:
            continue
        dev, mp = f[2], unescape_mount(f[4])
        if dev in seen or mp == "/boot" or mp.startswith(DISK_SKIP):
            continue
        seen.add(dev)
        mounts.append(mp)
    return mounts or ["/"]


def disk_usage(mp):
    """Like `df`: (device, total, used, available) bytes. 'available' excludes the blocks reserved for root."""
    for path in ((HOST_ROOT + mp) if HOST_ROOT else None, mp):
        if not path:
            continue
        try:
            st, dev = os.statvfs(path), os.stat(path).st_dev
        except OSError:
            continue
        if st.f_blocks:
            return (dev, st.f_blocks * st.f_frsize, (st.f_blocks - st.f_bfree) * st.f_frsize,
                    st.f_bavail * st.f_frsize)
    return None


def net_bytes(iface):
    for line in read("/proc/net/dev").splitlines():
        if line.strip().startswith(iface + ":"):
            c = line.split(":", 1)[1].split()
            return int(c[0]), int(c[8])
    return 0, 0


def process_unit(pid):
    """systemd unit (or docker container scope) that owns the process, from /proc/<pid>/cgroup.
    Works with cgroup v2 ('0::/system.slice/x.service') and v1 ('1:name=systemd:/system.slice/x.service')."""
    try:
        lines = read(f"/proc/{pid}/cgroup").strip().splitlines()
    except OSError:
        return None
    for line in lines:
        path = line.split(":", 2)[-1]
        for part in reversed(path.split("/")):
            if part.startswith("docker-") and part.endswith(".scope"):
                return "docker:" + part[7:-6]
            if part.endswith(".service"):
                return part
            if part.endswith(".scope") and part.startswith("session-"):
                return "__user__"
    return "__system__"


def process_memory_kb(pid):
    """PSS: shared pages are split between the processes that share them, so nothing is counted twice."""
    try:
        for line in read(f"/proc/{pid}/smaps_rollup").splitlines():
            if line.startswith("Pss:"):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    try:  # older kernels: RSS
        return int(read(f"/proc/{pid}/statm").split()[1]) * PAGE_SIZE_KB
    except (OSError, ValueError, IndexError):
        return 0


def process_stat(pid):
    """(comm, utime+stime ticks)"""
    try:
        s = read(f"/proc/{pid}/stat")
        comm = s[s.find("(") + 1:s.rfind(")")]
        fields = s[s.rfind(")") + 2:].split()
        return comm, int(fields[11]) + int(fields[12])
    except (OSError, ValueError, IndexError):
        return None, None


# ---------------------------------------------------------------- app naming

KIND_BY_COMM = [
    (("java",), "java"),
    (("node", "next-server", "bun", "deno", "pm2"), "node"),
    (("python", "python3", "gunicorn", "uvicorn", "celery"), "python"),
    (("php-fpm", "php"), "php"),
    (("ruby", "puma", "unicorn"), "ruby"),
    (("dotnet",), "dotnet"),
    (("postgres", "mysqld", "mariadbd", "mongod", "redis-server", "valkey-server", "memcached",
      "clickhouse-serv", "influxd"), "db"),
    (("nginx", "apache2", "httpd", "caddy", "traefik", "haproxy", "envoy"), "web"),
    (("dockerd", "containerd", "containerd-shim", "containerd-shim-runc-v2", "podman"), "infra"),
]


def kind_for(comms):
    for comm in comms:
        c = comm.lower()
        for names, kind in KIND_BY_COMM:
            if any(c == n or c.startswith(n) for n in names):
                return kind
    return "app"


def load_overrides():
    """apps.conf:  <unit or container name> = Friendly name | description"""
    overrides = {}
    try:
        for raw in read(APPS_FILE).splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = (x.strip() for x in line.split("=", 1))
            name, _, desc = value.partition("|")
            overrides[key] = (name.strip(), desc.strip())
    except OSError:
        pass
    return overrides


# Operating-system services are folded into a single "System" row so the table shows *your* apps.
OS_SERVICES = {
    "ssh", "sshd", "cron", "crond", "atd", "dbus", "dbus-broker", "polkit", "rsyslog", "syslog",
    "ModemManager", "NetworkManager", "udisks2", "multipathd", "fwupd", "unattended-upgrades",
    "snapd", "irqbalance", "qemu-guest-agent", "open-vm-tools", "vmtoolsd", "cloud-init",
    "networkd-dispatcher", "packagekit", "accounts-daemon", "chrony", "chronyd", "ntp", "ntpd",
    "lxcfs", "iscsid", "auditd", "firewalld", "ufw", "thermald", "upower", "rtkit-daemon",
    "avahi-daemon", "cups", "bluetooth", "wpa_supplicant", "smartd", "lvm2-lvmpolld",
    "postfix", "exim4", "tuned", "rngd", "haveged", "acpid", "mdmonitor", "do-agent",
    "droplet-agent", "google-guest-agent", "amazon-ssm-agent", "walinuxagent", "hv-kvp-daemon",
}
OS_PREFIXES = ("systemd-", "getty@", "serial-getty@", "user@", "user-runtime-dir@", "lvm2-", "snap.")


def is_os_service(short):
    return short in OS_SERVICES or short.startswith(OS_PREFIXES)


class Names:
    """Friendly names for units/containers, refreshed every minute."""

    GROUP_UNITS = {"docker.service": "docker", "containerd.service": "docker"}

    def __init__(self):
        self.cache = {}
        self.overrides = {}
        self.loaded = 0

    def refresh(self):
        if time.monotonic() - self.loaded > 60:
            self.cache.clear()
            self.overrides = load_overrides()
            self.loaded = time.monotonic()

    def unit_description(self, unit):
        for base in ("/etc/systemd/system", "/run/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system"):
            candidates = [unit]
            if "@" in unit:  # template instance: foo@bar.service -> foo@.service
                candidates.append(unit.split("@")[0] + "@.service")
            for c in candidates:
                try:
                    for line in read(os.path.join(base, c)).splitlines():
                        if line.strip().startswith("Description="):
                            desc = line.split("=", 1)[1].strip()
                            if "@" in unit:  # fill the template instance: "Cluster %i" -> "Cluster 16-main"
                                instance = unit.split("@", 1)[1].rsplit(".", 1)[0]
                                desc = desc.replace("%i", instance).replace("%I", instance)
                            return desc
                except OSError:
                    continue
        return ""

    def container_name(self, cid):
        try:
            cfg = json.loads(read(f"/var/lib/docker/containers/{cid}/config.v2.json"))
            return cfg.get("Name", "").lstrip("/") or cid[:12], cfg.get("Config", {}).get("Image", "")
        except (OSError, ValueError):
            return cid[:12], ""

    def lookup(self, key):
        """-> (group key, name, description)"""
        if key in self.cache:
            return self.cache[key]
        if key.endswith(".service") and key not in self.overrides and is_os_service(key[:-8]):
            key_os = True
        else:
            key_os = False
        if key == "__system__" or key_os:
            result = ("__system__", "System", "Linux services: systemd, ssh, cron, logs…")
        elif key == "__user__":
            result = ("__user__", "User sessions", "logged-in shells and their commands")
        elif key.startswith("docker:"):
            name, image = self.container_name(key[7:])
            result = (key, name, ("container · " + image) if image else "container")
        else:
            group = self.GROUP_UNITS.get(key, key)
            if group == "docker":
                result = ("docker", "Docker", "dockerd + containerd")
            else:
                short = key[:-8] if key.endswith(".service") else key
                result = (key, short, self.unit_description(key))
        gkey, name, desc = result
        for k in (key, gkey, name):
            if k in self.overrides:
                oname, odesc = self.overrides[k]
                name, desc = oname or name, odesc or desc
                break
        result = (gkey, name, desc)
        self.cache[key] = result
        return result


# ---------------------------------------------------------------- collector

class Collector:
    def __init__(self):
        self.cond = threading.Condition()
        self.snapshot = None
        self.seq = 0
        self.clients = 0
        self.names = Names()
        self._reset()

    def _reset(self):
        self._cpu_prev = cpu_times()
        self._net_prev = net_bytes(IFACE)
        self._ticks_prev = {}
        self._t_prev = time.monotonic()
        self._mounts, self._mounts_at = [], 0.0

    def disks(self):
        if time.monotonic() - self._mounts_at > 30:  # mounts rarely change: re-list every 30 s
            self._mounts, self._mounts_at = disk_mounts(), time.monotonic()
        result, seen = [], set()
        for mp in self._mounts:
            u = disk_usage(mp)
            if u and u[0] not in seen:  # two paths on the same filesystem count once
                seen.add(u[0])
                result.append({"path": mp, "total_mb": round(u[1] / 1048576),
                               "used_mb": round(u[2] / 1048576), "avail_mb": round(u[3] / 1048576)})
        return result

    def collect(self):
        now = time.monotonic()
        dt = max(now - self._t_prev, 0.001)
        self._t_prev = now
        self.names.refresh()

        total, idle = cpu_times()
        total0, idle0 = self._cpu_prev
        self._cpu_prev = (total, idle)
        cpu = max(0.0, min(100.0, 100.0 * (1 - (idle - idle0) / max(total - total0, 1))))

        mem_total_kb, mem_used_kb = memory()
        disks = self.disks()

        rx, tx = net_bytes(IFACE)
        rx0, tx0 = self._net_prev
        self._net_prev = (rx, tx)

        groups = {}
        ticks_now = {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            unit = process_unit(pid)
            if unit is None:
                continue
            kb = process_memory_kb(pid)
            comm, ticks = process_stat(pid)
            if kb == 0:
                continue  # kernel threads
            gkey, name, desc = self.names.lookup(unit)
            g = groups.setdefault(gkey, {"name": name, "desc": desc, "kb": 0, "ticks": 0, "procs": 0, "comms": []})
            g["kb"] += kb
            g["procs"] += 1
            if comm and len(g["comms"]) < 8:
                g["comms"].append(comm)
            if ticks is not None:
                ticks_now[pid] = ticks
                before = self._ticks_prev.get(pid)
                if before is not None:
                    g["ticks"] += max(0, ticks - before)
        self._ticks_prev = ticks_now

        apps = []
        for gkey, g in groups.items():
            if gkey == "__system__":
                kind = "sys"
            elif gkey == "__user__":
                kind = "user"
            elif gkey.startswith("docker:"):
                kind = "container"
            else:
                kind = kind_for(g["comms"])
            apps.append({
                "name": g["name"],
                "desc": g["desc"],
                "kind": kind,
                "mem_mb": round(g["kb"] / 1024, 1),
                "cpu": round(min(100.0, 100.0 * g["ticks"] / CLK_TCK / dt / NCPU), 1),
                "procs": g["procs"],
            })
        apps.sort(key=lambda a: a["mem_mb"], reverse=True)

        try:
            uptime = int(float(read("/proc/uptime").split()[0]))
        except (OSError, ValueError):
            uptime = 0

        return {
            "t": int(time.time() * 1000),
            "title": TITLE,
            "version": VERSION,
            "cpu": round(cpu, 1),
            "ncpu": NCPU,
            "load": [float(x) for x in read("/proc/loadavg").split()[:3]],
            "mem_total_mb": round(mem_total_kb / 1024),
            "mem_used_mb": round(mem_used_kb / 1024),
            # all partitions added up; "disks" has each one, so the page can warn when one fills up
            "disk_total_mb": sum(d["total_mb"] for d in disks),
            "disk_used_mb": sum(d["used_mb"] for d in disks),
            "disk_avail_mb": sum(d["avail_mb"] for d in disks),
            "disks": disks,
            "iface": IFACE,
            "rx_mbps": round(max(0, rx - rx0) * 8 / dt / 1e6, 3),
            "tx_mbps": round(max(0, tx - tx0) * 8 / dt / 1e6, 3),
            "uptime_s": uptime,
            "apps": apps,
        }

    def loop(self):
        while True:
            # Nobody watching -> sleep. LiveHost costs nothing while the page is closed.
            with self.cond:
                idle = self.clients == 0
                if idle:
                    self.cond.wait_for(lambda: self.clients > 0)
            if idle:
                self._reset()
                time.sleep(0.5)
            start = time.monotonic()
            try:
                data = json.dumps(self.collect(), ensure_ascii=False)
                with self.cond:
                    self.snapshot = data
                    self.seq += 1
                    self.cond.notify_all()
            except Exception as exc:  # never let one bad read kill the collector
                print("collect error:", exc, file=sys.stderr, flush=True)
            time.sleep(max(0.05, INTERVAL - (time.monotonic() - start)))


collector = Collector()


# ---------------------------------------------------------------- HTTP

CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".ico": "image/x-icon"}


class Auth:
    """HTTP Basic auth with PBKDF2 hashes and a per-IP lockout.

    The lockout counts *different* wrong passwords. A browser tab that keeps sending the
    same old password (e.g. after the password was changed) counts once, so it can't lock
    out the person who now types the right one.
    """

    MAX_WRONG = 10      # different wrong passwords per IP...
    WINDOW = 300        # ...within 5 minutes -> locked until the window ends

    def __init__(self):
        self.lock = threading.Lock()
        self.good = {}      # sha256(header) -> expiry
        self.failures = {}  # ip -> {"first": t, "bad": {sha256(header)}}

    def enabled(self):
        return bool(USER and PASSWORD_HASH)

    def _entry(self, ip, now):
        if len(self.failures) > 2000:  # forget expired entries so many attacking IPs can't grow memory
            for old in [k for k, v in self.failures.items() if now - v["first"] > self.WINDOW]:
                del self.failures[old]
            if len(self.failures) > 2000:
                self.failures.clear()
        if len(self.good) > 200:
            for old in [k for k, exp in self.good.items() if exp <= now]:
                del self.good[old]
        e = self.failures.get(ip)
        if e is None or now - e["first"] > self.WINDOW:
            e = {"first": now, "bad": set()}
            self.failures[ip] = e
        return e

    def check(self, header, ip):
        if not self.enabled():
            return True
        if not header or not header.startswith("Basic "):
            return False
        now = time.monotonic()
        key = hashlib.sha256(header.encode()).hexdigest()
        with self.lock:
            if self.good.get(key, 0) > now:
                return True
            e = self._entry(ip, now)
            if key in e["bad"]:
                return False  # same wrong password again: refuse fast, don't count it twice
            if len(e["bad"]) >= self.MAX_WRONG:
                return False  # locked
        try:
            user, _, password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
        except (ValueError, UnicodeDecodeError):
            user, password = "", ""
        ok = hmac.compare_digest(user.encode(), USER.encode()) and verify_password(password, PASSWORD_HASH)
        with self.lock:
            if ok:
                self.good[key] = now + 600
                self.failures.pop(ip, None)
            else:
                e = self._entry(ip, now)
                e["bad"].add(key)
                locked = len(e["bad"]) >= self.MAX_WRONG
                print(f"login failed: user={user[:40]!r} ip={ip}"
                      + (f" -> {ip} locked for {self.WINDOW // 60} min" if locked else ""),
                      file=sys.stderr, flush=True)
        return ok


auth = Auth()


CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LiveHost"
    sys_version = ""
    timeout = 30  # a client that stops sending (slowloris) is dropped after 30 s

    def log_message(self, *args):
        pass

    def from_trusted_proxy(self):
        return TRUST_PROXY and self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def client_ip(self):
        if self.from_trusted_proxy():
            return self.headers.get("X-Real-IP", self.client_address[0]).strip()[:64]
        return self.client_address[0]

    def send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        if self.from_trusted_proxy() and self.headers.get("X-Forwarded-Proto") == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not auth.check(self.headers.get("Authorization"), self.client_ip()):
            return self.send(401, b"login required", extra={"WWW-Authenticate": 'Basic realm="LiveHost", charset="UTF-8"'})
        path = self.path.split("?", 1)[0]
        if path == "/ping":
            return self.send(204)
        if path == "/stream":
            return self.stream()
        if path == "/healthz":
            return self.send(200, b"ok")
        if path == "/":
            path = "/index.html"
        name = os.path.basename(path)
        file = os.path.join(WEB_DIR, name)
        ext = os.path.splitext(name)[1]
        if ext in CONTENT_TYPES and os.path.isfile(file):
            with open(file, "rb") as f:
                return self.send(200, f.read(), CONTENT_TYPES[ext])
        if "text/html" in self.headers.get("Accept", ""):
            # a browser opened an unknown page (old bookmark, autocomplete...): go to the dashboard
            return self.send(302, extra={"Location": "./"})
        return self.send(404, b"not found")

    def stream(self):
        with collector.cond:
            if collector.clients >= MAX_CLIENTS:
                return self.send(503, b"too many viewers")
            collector.clients += 1
            seen = collector.seq
            collector.cond.notify_all()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")  # nginx: don't buffer the stream
            self.end_headers()
            self.wfile.write(b"retry: 3000\n\n")
            while True:
                with collector.cond:
                    collector.cond.wait_for(lambda: collector.seq != seen, timeout=15)
                    data = None
                    if collector.seq != seen:
                        seen, data = collector.seq, collector.snapshot
                self.wfile.write((b"data: " + data.encode() + b"\n\n") if data else b": keep-alive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with collector.cond:
                collector.clients -= 1


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, addr, handler):
        if ":" in addr[0]:
            self.address_family = socket.AF_INET6
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        # cap simultaneous connections (one thread each) so a flood can't exhaust the service
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    if "--version" in sys.argv:
        print("LiveHost", VERSION)
        return
    if "--hash-password" in sys.argv:
        if sys.stdin.isatty():
            pw = getpass.getpass("Password: ")
            if pw != getpass.getpass("Repeat password: "):
                sys.exit("Passwords do not match.")
        else:
            pw = sys.stdin.readline().rstrip("\n")
        if len(pw) < 8:
            sys.exit("Use at least 8 characters.")
        print(hash_password(pw))
        return
    if not os.path.isdir("/proc/self"):
        sys.exit("LiveHost needs Linux (/proc).")
    if not auth.enabled() and BIND not in ("127.0.0.1", "::1", "localhost"):
        print("WARNING: no login configured and listening on a public address. "
              "Anyone who can reach this port can see your server metrics.", file=sys.stderr, flush=True)
    threading.Thread(target=collector.loop, daemon=True).start()
    server = Server((BIND, PORT), Handler)
    print(f"LiveHost {VERSION} listening on http://{BIND}:{PORT} (interface {IFACE}, "
          f"login {'on' if auth.enabled() else 'off'})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
