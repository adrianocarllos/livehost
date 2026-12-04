# Security

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private report instead:
*Security* tab → *Report a vulnerability*. You will get an answer as soon as possible.

## Security model

LiveHost is a read-only dashboard: it has no endpoint that changes anything on the server, runs no
shell commands and never writes to disk. What it exposes is information (service names, memory and
CPU use, network traffic), so the goal is that **only people with the login can see it**.

| Layer | Protection |
|---|---|
| Transport | HTTPS through nginx + Let's Encrypt (installer option 1). Option 2 is plain HTTP and is only meant for trusted networks. |
| Login | HTTP Basic auth. The password is stored only as a PBKDF2-SHA256 hash (240,000 iterations, random salt) in `/etc/livehost/livehost.conf` (mode 600). Comparisons are constant-time. |
| Guessing | 10 **different** wrong passwords from one IP within 5 minutes lock that IP for 5 minutes. Repeating the same wrong password (an old browser tab) counts once. Failures are logged (`sudo livehost logs`), so tools like fail2ban can use them. |
| Client IP | `X-Real-IP` is trusted only from a local reverse proxy in option 1 (the installer's nginx site overwrites it), or when you set `LIVEHOST_TRUST_PROXY=1`. Without that, a client could fake its IP to dodge the lockout. |
| Flooding | At most 64 simultaneous connections and 20 live viewers. Idle connections are dropped after 30 s. The service is capped at 100 MB RAM and 25 % CPU by systemd, so it can't take the server down. |
| Browser | `Content-Security-Policy` without external sources, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, HSTS behind HTTPS. All server data is inserted as text, never as HTML. |
| Process | Runs as root only to read other processes' memory (`/proc/<pid>/smaps_rollup`). systemd keeps just `CAP_SYS_PTRACE`, `CAP_DAC_READ_SEARCH` and `CAP_NET_BIND_SERVICE`, blocks the syscalls that could *control* other processes (`ptrace`, `process_vm_writev`, mount, module loading…), makes the filesystem read-only and denies new privileges. `systemd-analyze security livehost` rates it **2.4 OK**. |

## Recommendations

- Prefer option 1 (your domain with HTTPS).
- Use a long password. `sudo livehost passwd` changes it at any time.
- With your own proxy (option 3), make the proxy overwrite `X-Real-IP` and set `LIVEHOST_TRUST_PROXY=1` (see `examples/Caddyfile`). Otherwise every visitor looks like `127.0.0.1` and one person guessing passwords locks everyone out.
- To avoid automatically trusting new code, install a tagged release instead of `main`:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/v1.1.0/install.sh | sudo LIVEHOST_VERSION=v1.1.0 bash
  ```
  Read `install.sh` before piping it to `bash`, as with any installer.

## Known limits

- The lockout is per IP: an attacker with many addresses (botnet, IPv6 range) gets 10 guesses per address every 5 minutes. A long password is what really protects you; PBKDF2 makes each guess slow.
- Basic auth has no "log out": closing the browser forgets the password.
- There is no two-factor login. If you need it, put LiveHost behind an identity-aware proxy (Cloudflare Access, Authelia, oauth2-proxy…) with installer option 3.
