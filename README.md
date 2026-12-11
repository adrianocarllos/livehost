# LiveHost

**Real-time server monitor in one command.** Hairline gauges for CPU, memory, disk, network and latency, plus how much RAM and CPU each of your applications is using *right now*.

No history, no database, no agents, no dependencies — a single Python file that reads `/proc` and streams to your browser.

🇧🇷 [Leia em português](README.pt-BR.md)

![LiveHost dashboard: gauges for CPU, memory, disk, network and latency above a table of applications with their RAM and CPU use](docs/screenshot.png)

<sub>Screenshot with sample data.</sub>

## Features

- **5 live gauges** with a mechanical needle: CPU, RAM, disk space (free and total, all partitions added up, turning red when any one is nearly full), network traffic (↓/↑), and latency from *your browser* to the server.
- **Per-application memory and CPU**, grouped by systemd service and Docker container. Memory is **PSS**: shared memory is split between the processes that share it, so nothing is counted twice (unlike the RES column in `top`/`htop`).
- Linux's own services (ssh, cron, systemd-*…) are folded into one *System* row, so the table shows **your** apps.
- **Tiny footprint: about 10–15 MB of RAM.** It only collects while a page is open: with nobody watching it uses no CPU at all; with the page open, about 10 % of one CPU core (1 reading per second).
- Login with a hashed password (PBKDF2), 5-minute lockout after 10 different wrong passwords (failures are logged: `sudo livehost logs`), hardened systemd sandbox — see [SECURITY.md](SECURITY.md), HTTPS via nginx + Let's Encrypt set up by the installer.
- English and Portuguese UI (follows the browser language). Works on phones.

## Install

On the server (Ubuntu, Debian, Fedora, RHEL/Alma/Rocky, any Linux with systemd and Python 3.8+):

```bash
curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/main/install.sh | sudo bash
```

The installer asks:

| Question | Default | Notes |
|---|---|---|
| How will you open it? | 1 | **1** your domain with HTTPS (installs/uses nginx + certbot) · **2** `http://SERVER_IP:PORT` · **3** local only / your own proxy |
| Domain | – | option 1. Create a DNS **A** record pointing to the server first |
| E-mail | – | option 1, optional: Let's Encrypt expiry notices |
| Internal port | `8097` | must be free |
| Network interface | default route's | e.g. `eth0`, `ens3` |
| Name shown on the page | hostname | |
| Login user / password | `admin` / generated | password is stored only as a hash |

Running the same command again **updates** LiveHost and keeps your settings.

### Without questions (automation)

Every answer can come from an environment variable:

```bash
curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/main/install.sh | sudo \
  LIVEHOST_MODE=domain LIVEHOST_DOMAIN=monitor.example.com LIVEHOST_EMAIL=you@example.com \
  LIVEHOST_USER=admin LIVEHOST_PASSWORD='a long password' bash
```

| Variable | Values |
|---|---|
| `LIVEHOST_MODE` | `domain`, `direct`, `local` |
| `LIVEHOST_DOMAIN`, `LIVEHOST_EMAIL` | for `domain` |
| `LIVEHOST_PORT` | default `8097` |
| `LIVEHOST_IFACE`, `LIVEHOST_TITLE` | optional |
| `LIVEHOST_DISK` | mount points for the disk gauge, comma-separated (e.g. `/,/var`); default: every real disk partition. Set in `/etc/livehost/livehost.conf` |
| `LIVEHOST_USER`, `LIVEHOST_PASSWORD` | login (password ≥ 8 chars; generated if empty) |
| `LIVEHOST_NO_AUTH=1` | `local` mode only: no login (when your proxy already authenticates) |
| `LIVEHOST_RECONFIGURE=1` | ask everything again on an existing install |
| `LIVEHOST_NONINTERACTIVE=1` | never prompt, use defaults |
| `LIVEHOST_VERSION` | install a release tag (e.g. `v1.2.0`) instead of the latest `main` |
| `LIVEHOST_TRUST_PROXY=1` | `local` mode behind your own proxy that overwrites `X-Real-IP` (set in `/etc/livehost/livehost.conf`) |

To install a fixed version (see [releases](https://github.com/adrianocarllos/livehost/tags)):

```bash
curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/v1.2.0/install.sh | sudo LIVEHOST_VERSION=v1.2.0 bash
```

> Option 1 runs `certbot --agree-tos`: by choosing it you accept the [Let's Encrypt Subscriber Agreement](https://letsencrypt.org/repository/).

## Commands

```bash
sudo livehost status      # state, address, version
sudo livehost logs        # follow the log
sudo livehost passwd      # change user/password
sudo livehost config      # show settings (no password hash)
sudo livehost restart     # after editing /etc/livehost/*.conf
sudo livehost update      # latest version, keeps settings
sudo livehost uninstall   # remove (asks before touching nginx)
```

## Change or reset the password

Forgot the password, or want a new one? On the server run:

```bash
sudo livehost passwd
```

It asks for the user (Enter keeps the current one) and the new password twice, then restarts LiveHost. The old password stops working immediately; no reinstall needed.

After changing it:

- **Close the old LiveHost tabs**, or open the page in a private window. Browsers keep sending the old password until they are closed.
- **Login refused even with the right password?** Run `sudo livehost logs` and look for `login failed` lines. After 10 *different* wrong passwords from the same IP, that IP is locked for 5 minutes. `sudo livehost restart` clears the lock right away.

## How it works

```mermaid
flowchart LR
    B["Your browser"] -- "HTTPS :443<br/>login" --> N["nginx<br/>(TLS)"]
    N -- "HTTP 127.0.0.1:8097<br/>(never exposed)" --> L["livehost.py<br/>systemd service"]
    L -- "reads every 1 s<br/>while someone watches" --> P["/proc<br/>stat · meminfo · net/dev<br/>&lt;pid&gt;/smaps_rollup · cgroup"]
```

1. You open the page. nginx terminates HTTPS on port **443** and forwards to LiveHost on **127.0.0.1:8097**, which is only reachable from inside the server.
2. The page opens one long-lived connection to **`/stream`** ([Server-Sent Events](https://developer.mozilla.org/docs/Web/API/Server-sent_events)). While at least one viewer is connected, LiveHost reads `/proc` once per second and pushes a small JSON (~3 KB) down that connection. When the last viewer leaves, the collector sleeps.
3. Every 2 s the page calls **`/ping`** (an empty `204` response) and times the round trip: that is the latency gauge — network + TLS + proxy from where *you* are.
4. Nothing is written to disk. Close the tab and the numbers are gone — by design.

| Endpoint | What |
|---|---|
| `GET /` | the page (single HTML file, no external requests) |
| `GET /stream` | live data, `text/event-stream`, one event per second |
| `GET /ping` | `204`, used for latency |
| `GET /healthz` | `200 ok` |

All endpoints require the login when it is enabled.

### Ports

| Port | Who listens | Open in the firewall? |
|---|---|---|
| `443` (and `80` → redirect) | nginx | yes (option 1) |
| `8097` (configurable) | LiveHost, on `127.0.0.1` | **no** — options 1 and 3 |
| `8097` | LiveHost, on `0.0.0.0` | yes — option 2 only, plain HTTP |

### Where the numbers come from

| Gauge / column | Source |
|---|---|
| CPU | `/proc/stat` (busy time between two reads) |
| RAM | `/proc/meminfo`: `MemTotal − MemAvailable` (cache the kernel can free doesn't count) |
| Disk | `statvfs()` of every real disk partition in `/proc/1/mountinfo` (ext4, xfs, btrfs…; not `/boot`, tmpfs, Docker layers or snaps), added up, like `df`; space reserved for root is not counted as free. Hover the text under the gauge to see each partition |
| Network | `/proc/net/dev` bytes on the chosen interface |
| App RAM | sum of `Pss` from `/proc/<pid>/smaps_rollup` of each process in the service/container |
| App CPU | `utime + stime` from `/proc/<pid>/stat`, as % of the whole machine |
| App name | systemd unit (`/proc/<pid>/cgroup`) and its `Description=`; Docker container name |

## Friendly names

Edit `/etc/livehost/apps.conf`:

```ini
tomcat.service = Tomcat | Java web apps
my-api.service = Orders API | Spring Boot
```

then `sudo livehost restart`.

## Files

```
/opt/livehost/livehost.py          the server (Python standard library only)
/opt/livehost/web/index.html       the page
/etc/livehost/livehost.conf        settings (chmod 600)
/etc/livehost/apps.conf            optional friendly names
/etc/systemd/system/livehost.service
/usr/local/bin/livehost            helper command
```

## Security notes

- LiveHost runs as root **only to read other processes' memory** (`smaps_rollup`); the systemd unit drops every capability except the ones needed, mounts the filesystem read-only and caps it at 100 MB RAM / 25 % CPU.
- Prefer option 1 (HTTPS). Option 2 sends the password with HTTP Basic auth **unencrypted**.
- The page shows service names and resource usage — keep the login on.
- Behind your own proxy (option 3), make it overwrite `X-Real-IP` and set `LIVEHOST_TRUST_PROXY=1`.

Full security model, limits and how to report a vulnerability: [SECURITY.md](SECURITY.md).

## FAQ

**The numbers differ from `htop`.** `htop` shows RES, which counts shared memory in every process (PostgreSQL looks huge). LiveHost uses PSS, which adds up to the real total.

**Can I see each app inside Tomcat / one JVM?** No — they share one process and one heap; the OS can't split them.

**Docker containers?** Each running container is a row, named after the container.

## Uninstall

```bash
sudo livehost uninstall
```

## License

[MIT](LICENSE)
