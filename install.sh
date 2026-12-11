#!/usr/bin/env bash
# LiveHost installer
#
#   curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/main/install.sh | sudo bash
#
# Running it again updates LiveHost and keeps your settings.
# Every question can be answered with an environment variable (see README), e.g.:
#   curl -fsSL .../install.sh | sudo LIVEHOST_MODE=domain LIVEHOST_DOMAIN=monitor.example.com \
#        LIVEHOST_USER=admin LIVEHOST_PASSWORD='a long password' LIVEHOST_EMAIL=you@example.com bash
set -euo pipefail

REPO="${LIVEHOST_REPO:-adrianocarllos/livehost}"
# LIVEHOST_VERSION=v1.2.0 installs that release; default: latest code on main
BRANCH="${LIVEHOST_VERSION:-${LIVEHOST_BRANCH:-main}}"
PREFIX=/opt/livehost
CONF_DIR=/etc/livehost
CONF="$CONF_DIR/livehost.conf"
UNIT=/etc/systemd/system/livehost.service
CLI=/usr/local/bin/livehost

# ------------------------------------------------------------------ helpers
if [ -t 1 ]; then B=$'\e[1m'; D=$'\e[2m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; P=$'\e[35m'; N=$'\e[0m'; else B= D= G= Y= R= P= N=; fi
say()  { printf '%s\n' "$*"; }
info() { printf '%s==>%s %s\n' "$P" "$N" "$*"; }
ok()   { printf '%s ✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '%s !%s %s\n' "$Y" "$N" "$*" >&2; }
die()  { printf '%s ✗ %s%s\n' "$R" "$*" "$N" >&2; exit 1; }

INTERACTIVE=1
if [ "${LIVEHOST_NONINTERACTIVE:-0}" = 1 ] || ! { : </dev/tty; } 2>/dev/null; then INTERACTIVE=0; fi

# ask VAR "Question" "default"   (env var wins; non-interactive uses the default)
ask() {
    local var=$1 question=$2 default=${3:-} answer
    if [ -n "${!var:-}" ]; then return; fi
    if [ "$INTERACTIVE" = 1 ]; then
        if [ -n "$default" ]; then printf '%s %s[%s]%s: ' "$question" "$D" "$default" "$N" >/dev/tty
        else printf '%s: ' "$question" >/dev/tty; fi
        IFS= read -r answer </dev/tty || true
        printf -v "$var" '%s' "${answer:-$default}"
    else
        printf -v "$var" '%s' "$default"
    fi
}

yesno() { # yesno "Question" default(y/n) -> 0 for yes
    local q=$1 def=${2:-y} a
    if [ "$INTERACTIVE" = 0 ]; then [ "$def" = y ]; return; fi
    printf '%s %s[%s]%s: ' "$q" "$D" "$([ "$def" = y ] && echo Y/n || echo y/N)" "$N" >/dev/tty
    IFS= read -r a </dev/tty || true
    a=${a:-$def}; [[ "$a" =~ ^[YySs] ]]
}

port_in_use() { ss -Hltn "sport = :$1" 2>/dev/null | grep -q .; }

random_password() { tr -dc 'abcdefghjkmnpqrstuvwxyz23456789' </dev/urandom 2>/dev/null | head -c 20 || true; }

pkg_install() {
    if command -v apt-get >/dev/null; then DEBIAN_FRONTEND=noninteractive apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >/dev/null
    elif command -v dnf >/dev/null; then dnf install -y -q "$@" >/dev/null
    elif command -v yum >/dev/null; then yum install -y -q "$@" >/dev/null
    else return 1; fi
}

# ------------------------------------------------------------------ checks
[ "$(id -u)" = 0 ] || die "Run as root:  curl -fsSL https://raw.githubusercontent.com/$REPO/$BRANCH/install.sh | sudo bash"
[ "$(uname -s)" = Linux ] || die "LiveHost only runs on Linux."
command -v systemctl >/dev/null && [ -d /run/systemd/system ] || die "systemd is required."

say ""
say "  ${B}LiveHost${N} ${D}· real-time server monitor${N}"
say ""

if ! command -v python3 >/dev/null; then
    info "Installing python3…"
    pkg_install python3 || die "Could not install python3. Install it and run again."
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || die "Python 3.8+ is required (found $(python3 -V 2>&1))."

# ------------------------------------------------------------------ fetch files
SRC=""
SELF_DIR=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)
if [ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/livehost/livehost.py" ]; then
    SRC=$SELF_DIR
else
    TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
    SRC_URL="https://github.com/$REPO/archive/$BRANCH.tar.gz"   # works for branches and tags
    info "Downloading LiveHost ($REPO@$BRANCH)…"
    if command -v curl >/dev/null; then curl -fsSL "$SRC_URL" -o "$TMP/src.tgz"
    elif command -v wget >/dev/null; then wget -qO "$TMP/src.tgz" "$SRC_URL"
    else die "curl or wget is required."; fi
    tar -xzf "$TMP/src.tgz" -C "$TMP"
    SRC=$(find "$TMP" -maxdepth 3 -name livehost.py -path '*/livehost/*' -printf '%h\n' | head -1)
    SRC=${SRC%/livehost}
    [ -f "$SRC/livehost/livehost.py" ] || die "Download looks incomplete."
fi

# ------------------------------------------------------------------ settings
UPDATE=0
if [ -f "$CONF" ] && [ "${LIVEHOST_RECONFIGURE:-0}" != 1 ]; then
    UPDATE=1
    info "Existing install found: updating and keeping $CONF  ${D}(LIVEHOST_RECONFIGURE=1 to start over)${N}"
fi

if [ "$UPDATE" = 0 ]; then
    DEFAULT_IFACE=$(awk '$2 == "00000000" { print $1; exit }' /proc/net/route 2>/dev/null || true)
    PUBLIC_IP=$(hostname -I 2>/dev/null | awk '{print $1}')

    if [ -z "${LIVEHOST_MODE:-}" ]; then
        say "How will you open LiveHost?"
        say "  ${B}1${N}) My own domain with HTTPS, e.g. monitor.example.com  ${D}(recommended · uses nginx + Let's Encrypt)${N}"
        say "  ${B}2${N}) Server IP and port, e.g. http://${PUBLIC_IP:-SERVER_IP}:8097  ${D}(no HTTPS: the password travels unencrypted)${N}"
        say "  ${B}3${N}) Only on this server / behind my own reverse proxy"
    fi
    ask LIVEHOST_MODE "Choose 1, 2 or 3" 1
    case "$LIVEHOST_MODE" in 1|domain) MODE=domain ;; 2|ip|direct) MODE=direct ;; 3|local|proxy) MODE=local ;; *) die "Unknown option: $LIVEHOST_MODE" ;; esac

    if [ "$MODE" = domain ]; then
        # Check the DNS before touching nginx: a typo here would leave the domain without HTTPS
        # (and nginx would answer it with another site of this server).
        while :; do
            ask LIVEHOST_DOMAIN "Domain (create a DNS A record pointing to this server first)" ""
            LIVEHOST_DOMAIN=$(printf '%s' "$LIVEHOST_DOMAIN" | tr 'A-Z' 'a-z' | sed 's|^https\?://||; s|/.*$||')
            [ -n "$LIVEHOST_DOMAIN" ] || die "A domain is required for option 1."
            [[ "$LIVEHOST_DOMAIN" =~ ^[a-z0-9.-]+\.[a-z]{2,}$ ]] || die "Invalid domain: $LIVEHOST_DOMAIN"
            RESOLVED=$( (getent ahostsv4 "$LIVEHOST_DOMAIN" 2>/dev/null || true) | awk '{print $1}' | sort -u | tr '\n' ' ')
            if [ -z "$RESOLVED" ]; then
                warn "$LIVEHOST_DOMAIN does not exist in DNS yet (typo? record not created/propagated?)."
                [ "$INTERACTIVE" = 1 ] || die "Create the DNS A record for $LIVEHOST_DOMAIN and run again."
                LIVEHOST_DOMAIN=""; continue
            fi
            LOCAL_IPS=" $(hostname -I 2>/dev/null) "
            HERE=0; for ip in $RESOLVED; do case "$LOCAL_IPS" in *" $ip "*) HERE=1 ;; esac; done
            if [ "$HERE" = 0 ]; then
                warn "$LIVEHOST_DOMAIN points to ${RESOLVED% }, which is not an address of this server (${LOCAL_IPS# })."
                warn "That is fine behind NAT or a cloud load balancer; otherwise fix the DNS record first."
                if ! yesno "Continue with $LIVEHOST_DOMAIN anyway?" n; then
                    [ "$INTERACTIVE" = 1 ] || die "DNS of $LIVEHOST_DOMAIN does not point to this server."
                    LIVEHOST_DOMAIN=""; continue
                fi
            else
                ok "DNS ok: $LIVEHOST_DOMAIN -> ${RESOLVED% }"
            fi
            break
        done
        ask LIVEHOST_EMAIL "E-mail for Let's Encrypt expiry notices (optional)" ""
        BIND=127.0.0.1
    elif [ "$MODE" = direct ]; then
        BIND=0.0.0.0
    else
        BIND=127.0.0.1
    fi

    # when reconfiguring, the port LiveHost already uses is not a conflict
    OWN_PORT=$(grep -E '^LIVEHOST_PORT=' "$CONF" 2>/dev/null | cut -d= -f2 || true)
    while :; do
        ask LIVEHOST_PORT "Internal port for LiveHost" 8097
        PORT=$LIVEHOST_PORT
        [[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "Invalid port: $PORT"
        if [ "$PORT" != "$OWN_PORT" ] && port_in_use "$PORT"; then
            [ "$INTERACTIVE" = 1 ] || die "Port $PORT is already in use. Choose another with LIVEHOST_PORT=..."
            warn "Port $PORT is already in use by another program. Choose another."
            LIVEHOST_PORT=""
            continue
        fi
        break
    done

    ask LIVEHOST_IFACE "Network interface for the traffic gauge" "${DEFAULT_IFACE:-eth0}"
    [ -e "/sys/class/net/$LIVEHOST_IFACE" ] || warn "Interface $LIVEHOST_IFACE not found; the network gauge will stay at zero."

    ask LIVEHOST_TITLE "Name shown on the page" "$(hostname)"
    LIVEHOST_TITLE=$(printf '%s' "$LIVEHOST_TITLE" | tr -d '"$`\\')

    # login
    WANT_LOGIN=1
    if [ "$MODE" = local ] && [ "${LIVEHOST_NO_AUTH:-0}" = 1 ]; then WANT_LOGIN=0
    elif [ "$MODE" = local ] && [ -z "${LIVEHOST_USER:-}" ] && ! yesno "Protect the page with a login?" y; then WANT_LOGIN=0; fi

    LOGIN_USER=""; HASH=""; SHOW_PASSWORD=""
    if [ "$WANT_LOGIN" = 1 ]; then
        ask LIVEHOST_USER "Login user" admin
        LOGIN_USER=$LIVEHOST_USER
        PASSWORD=${LIVEHOST_PASSWORD:-}
        if [ -z "$PASSWORD" ] && [ "$INTERACTIVE" = 1 ]; then
            while :; do
                printf 'Password %s(min. 8 characters, empty = generate one)%s: ' "$D" "$N" >/dev/tty
                IFS= read -rs PASSWORD </dev/tty || true; printf '\n' >/dev/tty
                [ -z "$PASSWORD" ] && break
                if [ ${#PASSWORD} -lt 8 ]; then warn "Too short."; continue; fi
                printf 'Repeat password: ' >/dev/tty; IFS= read -rs P2 </dev/tty || true; printf '\n' >/dev/tty
                [ "$PASSWORD" = "$P2" ] && break
                warn "Passwords do not match."
            done
        fi
        if [ -z "$PASSWORD" ]; then PASSWORD=$(random_password); SHOW_PASSWORD=$PASSWORD; fi
        [ ${#PASSWORD} -ge 8 ] || die "The password needs at least 8 characters."
        HASH=$(printf '%s\n' "$PASSWORD" | python3 "$SRC/livehost/livehost.py" --hash-password)
        unset PASSWORD P2
    fi
fi

# ------------------------------------------------------------------ install files
info "Installing to $PREFIX…"
systemctl stop livehost 2>/dev/null || true
mkdir -p "$PREFIX/web" "$CONF_DIR"
install -m 0755 "$SRC/livehost/livehost.py" "$PREFIX/livehost.py"
install -m 0644 "$SRC/livehost/web/index.html" "$PREFIX/web/index.html"
install -m 0755 "$SRC/bin/livehost" "$CLI"
install -m 0644 "$SRC/systemd/livehost.service" "$UNIT"
[ -f "$CONF_DIR/apps.conf" ] || install -m 0644 "$SRC/examples/apps.conf" "$CONF_DIR/apps.conf"
printf '%s\n' "$REPO" > "$PREFIX/REPO"

if [ "$UPDATE" = 0 ]; then
    # reconfiguring: remember the nginx site the previous run created, to clean it up below
    OLD_SITE=$(grep -E '^LIVEHOST_NGINX_SITE=' "$CONF" 2>/dev/null | cut -d= -f2 || true)
    umask 077
    cat > "$CONF" <<EOF
# LiveHost settings. After editing:  sudo systemctl restart livehost
# Change the password with:  sudo livehost passwd
LIVEHOST_MODE=$MODE
LIVEHOST_BIND=$BIND
LIVEHOST_PORT=$PORT
LIVEHOST_IFACE=$LIVEHOST_IFACE
LIVEHOST_TITLE="$LIVEHOST_TITLE"
LIVEHOST_USER=$LOGIN_USER
LIVEHOST_PASSWORD_HASH=$HASH
LIVEHOST_DOMAIN=${LIVEHOST_DOMAIN:-}
LIVEHOST_NGINX_SITE=
EOF
    chmod 600 "$CONF"
    umask 022
fi
# shellcheck disable=SC1090
. "$CONF"

systemctl daemon-reload
systemctl enable --now livehost >/dev/null 2>&1
sleep 1
systemctl is-active --quiet livehost || { journalctl -u livehost -n 20 --no-pager >&2; die "LiveHost did not start (see log above)."; }
ok "Service livehost running on $LIVEHOST_BIND:$LIVEHOST_PORT"

# reconfigured to another domain or mode: remove the nginx site LiveHost created before
if [ "$UPDATE" = 0 ] && [ -n "${OLD_SITE:-}" ] && [ -f "$OLD_SITE" ] && [[ "$(basename "$OLD_SITE")" == livehost-* ]] \
   && [ "$OLD_SITE" != "/etc/nginx/sites-available/livehost-${LIVEHOST_DOMAIN:-}" ] \
   && [ "$OLD_SITE" != "/etc/nginx/conf.d/livehost-${LIVEHOST_DOMAIN:-}.conf" ]; then
    rm -f "$OLD_SITE" "/etc/nginx/sites-enabled/$(basename "$OLD_SITE")"
    nginx -t >/dev/null 2>&1 && systemctl reload nginx
    ok "Removed the previous nginx site $(basename "$OLD_SITE")"
fi

# ------------------------------------------------------------------ nginx + HTTPS (option 1)
if [ "$UPDATE" = 0 ] && [ "$MODE" = domain ]; then
    if ! command -v nginx >/dev/null; then
        if yesno "nginx is not installed. Install it now?" y; then info "Installing nginx…"; pkg_install nginx || die "Could not install nginx."
        else die "nginx is needed for option 1. LiveHost is running on 127.0.0.1:$PORT; put your own proxy in front of it."; fi
    fi
    if [ -d /etc/nginx/sites-available ]; then SITE=/etc/nginx/sites-available/livehost-$LIVEHOST_DOMAIN; LINK=/etc/nginx/sites-enabled/livehost-$LIVEHOST_DOMAIN
    else SITE=/etc/nginx/conf.d/livehost-$LIVEHOST_DOMAIN.conf; LINK=""; fi
    if [ -e "$SITE" ]; then cp "$SITE" "$SITE.bak.$(date +%s)"; fi
    sed -e "s/__DOMAIN__/$LIVEHOST_DOMAIN/g" -e "s/__PORT__/$PORT/g" "$SRC/examples/nginx.conf" > "$SITE"
    [ -n "$LINK" ] && ln -sf "$SITE" "$LINK"
    nginx -t >/dev/null 2>&1 || { nginx -t; die "nginx configuration test failed; nothing was reloaded."; }
    systemctl enable --now nginx >/dev/null 2>&1 || true
    systemctl reload nginx
    sed -i "s|^LIVEHOST_NGINX_SITE=.*|LIVEHOST_NGINX_SITE=$SITE|" "$CONF"
    ok "nginx site for $LIVEHOST_DOMAIN"

    if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
        ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null; ok "Firewall: ports 80 and 443 open"
    fi

    if ! command -v certbot >/dev/null; then info "Installing certbot…"; pkg_install certbot python3-certbot-nginx || warn "Could not install certbot."; fi
    if command -v certbot >/dev/null; then
        info "Requesting HTTPS certificate for $LIVEHOST_DOMAIN…"
        if [ -n "${LIVEHOST_EMAIL:-}" ]; then EMAIL_ARG=(-m "$LIVEHOST_EMAIL"); else EMAIL_ARG=(--register-unsafely-without-email); fi
        if certbot --nginx -d "$LIVEHOST_DOMAIN" --redirect --non-interactive --agree-tos "${EMAIL_ARG[@]}" >/tmp/livehost-certbot.log 2>&1; then
            ok "HTTPS enabled (renews automatically)"
            URL="https://$LIVEHOST_DOMAIN"
        else
            warn "Certificate failed (is the DNS pointing here and port 80 open?). Details: /tmp/livehost-certbot.log"
            warn "Until it works, https://$LIVEHOST_DOMAIN may show another site of this server."
            warn "Fix it and run:  sudo certbot --nginx -d $LIVEHOST_DOMAIN --redirect"
            URL="http://$LIVEHOST_DOMAIN"
        fi
    else
        URL="http://$LIVEHOST_DOMAIN"
    fi
fi

if [ "$UPDATE" = 0 ] && [ "$MODE" = direct ] && command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    if yesno "The firewall (ufw) is active. Open port $PORT?" y; then ufw allow "$PORT/tcp" >/dev/null; ok "Firewall: port $PORT open"; fi
fi

# ------------------------------------------------------------------ done
case "${LIVEHOST_MODE:-local}" in
    domain) URL=${URL:-"https://$LIVEHOST_DOMAIN"} ;;
    direct) URL="http://$(hostname -I 2>/dev/null | awk '{print $1}'):$LIVEHOST_PORT" ;;
    *)      URL="http://127.0.0.1:$LIVEHOST_PORT  (from your computer: ssh -L $LIVEHOST_PORT:127.0.0.1:$LIVEHOST_PORT this-server)" ;;
esac

say ""
say "  ${G}${B}LiveHost is ready${N}  $(python3 "$PREFIX/livehost.py" --version | awk '{print "v"$2}')"
say "  Open:      ${B}$URL${N}"
[ -n "${LIVEHOST_USER:-}" ] && say "  User:      ${B}$LIVEHOST_USER${N}"
[ -n "${SHOW_PASSWORD:-}" ] && say "  Password:  ${B}$SHOW_PASSWORD${N}   ${D}(generated now, shown only once · change with: sudo livehost passwd)${N}"
say ""
say "  ${D}sudo livehost status | logs | passwd | config | update | uninstall${N}"
say ""
