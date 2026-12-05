#!/usr/bin/env bash
# Orin 1.0.0 — One-command Linux VPS server installer
#
# Supported distributions: Ubuntu 22.04/24.04+ and Debian 12+
# Supported architectures: x86_64 (amd64) and arm64 (aarch64)
#
# Example:
#   curl -fsSL https://orin.sh/install-server.sh | sudo bash -s -- --domain orin.example.com
set -euo pipefail

REPOSITORY="${ORIN_RELEASE_REPOSITORY:-carlos-edu2367/orin}"
BASE_URL="${ORIN_RELEASE_BASE_URL:-https://github.com/$REPOSITORY/releases}"
ORIN_USER="orin-daemon"
ORIN_GROUP="orin-daemon"
ORIN_INSTALL_DIR="/opt/orin"
ORIN_DATA_DIR="/var/lib/orin"
ORIN_CONFIG_DIR="/etc/orin"
ORIN_BIN="/usr/local/bin/orin"

DOMAIN=""
PORT="49200"
USE_CADDY="1"
NON_INTERACTIVE="0"
VERSION="latest"

usage() {
  cat <<'EOF'
Usage: install-server.sh [options]

Options:
  --domain DOMAIN       Public domain name (enables automatic HTTPS via Caddy)
  --port PORT           Local backend listen port (default: 49200)
  --no-caddy            Do not install or configure Caddy reverse proxy
  --non-interactive     Run without interactive prompts
  --version VERSION     Orin version to install (default: latest)
  -h, --help            Show this help message
EOF
}

log() {
  printf '[orin-install] %s\n' "$*"
}

die() {
  printf '[orin-install] ERROR: %s\n' "$*" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --domain)
      DOMAIN="${2:?--domain requires a value}"
      shift 2
      ;;
    --port)
      PORT="${2:?--port requires a value}"
      shift 2
      ;;
    --no-caddy)
      USE_CADDY="0"
      shift
      ;;
    --non-interactive)
      NON_INTERACTIVE="1"
      shift
      ;;
    --version)
      VERSION="${2:?--version requires a value}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown argument: $1"
      ;;
  esac
done

validate_inputs() {
  if [ -n "$DOMAIN" ]; then
    local domain_re='^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$'
    if [ "${#DOMAIN}" -gt 253 ] || ! [[ "$DOMAIN" =~ $domain_re ]]; then
      die "Invalid --domain value: must be a valid RFC hostname."
    fi
  fi

  if ! [[ "$PORT" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
    die "Invalid --port value: must be an integer between 1 and 65535."
  fi
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "This installer must be run as root (use sudo)."
  fi
}

detect_platform() {
  local raw_arch
  raw_arch="$(uname -m)"
  case "$raw_arch" in
    x86_64|amd64)
      ARCH="x86_64"
      ASSET_ARCH="x64"
      ;;
    aarch64|arm64)
      ARCH="arm64"
      ASSET_ARCH="arm64"
      ;;
    *)
      die "Unsupported CPU architecture: $raw_arch (supported: x86_64, arm64)"
      ;;
  esac

  if [ ! -r /etc/os-release ]; then
    die "Cannot detect Linux distribution (/etc/os-release not found)."
  fi
  # shellcheck disable=SC1091
  . /etc/os-release
  OS_ID="${ID:-unknown}"
  OS_VERSION_ID="${VERSION_ID:-0}"

  case "$OS_ID" in
    ubuntu)
      case "$OS_VERSION_ID" in
        22.*|24.*|25.*|26.*) ;;
        *) die "Ubuntu $OS_VERSION_ID is not supported (requires Ubuntu 22.04+)." ;;
      esac
      ;;
    debian)
      local major="${OS_VERSION_ID%%.*}"
      if [ "$major" -lt 12 ] 2>/dev/null; then
        die "Debian $OS_VERSION_ID is not supported (requires Debian 12+)."
      fi
      ;;
    *)
      die "Unsupported OS: $OS_ID (supported: Ubuntu 22.04/24.04+, Debian 12+)."
      ;;
  esac
  log "Detected ${OS_ID} ${OS_VERSION_ID} (${ARCH})"
}

install_dependencies() {
  export DEBIAN_FRONTEND=noninteractive
  log "Installing system dependencies (bubblewrap, passt/slirp4netns, iproute2, util-linux, uidmap, sqlite3, python3)..."
  apt-get update -qq
  apt-get install -y -qq \
    bubblewrap \
    iproute2 \
    util-linux \
    uidmap \
    ca-certificates \
    curl \
    sqlite3 \
    python3 \
    python3-venv \
    gnupg \
    debian-keyring \
    debian-archive-keyring \
    apt-transport-https

  if apt-cache show passt >/dev/null 2>&1; then
    apt-get install -y -qq passt || apt-get install -y -qq slirp4netns
  else
    apt-get install -y -qq slirp4netns
  fi
}

configure_user_namespaces() {
  log "Checking Linux user namespaces and AppArmor profile for bwrap..."
  if [ -f /proc/sys/kernel/unprivileged_userns_clone ]; then
    if [ "$(cat /proc/sys/kernel/unprivileged_userns_clone)" = "0" ]; then
      cat >/etc/sysctl.d/99-orin-sandbox.conf <<'EOF'
kernel.unprivileged_userns_clone = 1
EOF
      sysctl -p /etc/sysctl.d/99-orin-sandbox.conf >/dev/null || true
    fi
  fi

  # Ubuntu 24.04 restricts unprivileged userns via AppArmor unless a profile permits userns.
  if [ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] \
    && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)" = "1" ] \
    && [ -d /etc/apparmor.d ]; then
    log "Installing dedicated AppArmor profile for /usr/bin/bwrap (Ubuntu 24.04 userns policy)..."
    cat >/etc/apparmor.d/orin-bwrap <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile orin-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/orin-bwrap>
}
EOF
    if command -v apparmor_parser >/dev/null 2>&1; then
      apparmor_parser -r /etc/apparmor.d/orin-bwrap || true
    fi
  fi
}

ensure_swap_if_low_ram() {
  local mem_kb
  mem_kb="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
  if [ "$mem_kb" -gt 0 ] && [ "$mem_kb" -le 4194304 ]; then
    if [ -z "$(swapon --show --noheadings 2>/dev/null || true)" ] && [ ! -f /swapfile ]; then
      log "Host RAM <= 4 GB and no swap active; creating 2 GB swapfile at /swapfile..."
      fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
      chmod 600 /swapfile
      mkswap /swapfile >/dev/null
      swapon /swapfile
      if ! grep -q '^/swapfile ' /etc/fstab 2>/dev/null; then
        printf '/swapfile none swap sw 0 0\n' >>/etc/fstab
      fi
    fi
  fi
}

provision_user_and_dirs() {
  if ! id -u "$ORIN_USER" >/dev/null 2>&1; then
    log "Creating system user ${ORIN_USER}..."
    useradd --system --home-dir "$ORIN_DATA_DIR" --shell /usr/sbin/nologin --user-group "$ORIN_USER"
  fi
  mkdir -p "$ORIN_INSTALL_DIR" "$ORIN_DATA_DIR" "$ORIN_DATA_DIR/data" "$ORIN_DATA_DIR/logs" \
    "$ORIN_DATA_DIR/cache" "$ORIN_DATA_DIR/run" "$ORIN_CONFIG_DIR"
  chown -R "${ORIN_USER}:${ORIN_GROUP}" "$ORIN_DATA_DIR" "$ORIN_CONFIG_DIR"
  chmod 0750 "$ORIN_DATA_DIR" "$ORIN_CONFIG_DIR"
}

install_orin_runtime() {
  local asset="orin-linux-${ASSET_ARCH}.tar.gz"
  local url
  if [ "$VERSION" = "latest" ]; then
    url="$BASE_URL/latest/download/$asset"
  else
    local normalized="${VERSION#v}"
    if ! [[ "$normalized" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$ ]]; then
      die "Invalid semantic version: $VERSION"
    fi
    url="$BASE_URL/download/v$normalized/$asset"
  fi

  if [ -x "${ORIN_INSTALL_DIR}/orin" ] && [ "${ORIN_SKIP_DOWNLOAD:-0}" = "1" ]; then
    log "Using existing runtime at ${ORIN_INSTALL_DIR}/orin"
  else
    log "Downloading Orin server runtime (${asset})..."
    local workdir
    workdir="$(mktemp -d)"
    trap 'rm -rf "$workdir"' RETURN
    curl -fsSL "$url" -o "$workdir/$asset" || die "Could not download Orin runtime from $url"
    tar -xzf "$workdir/$asset" -C "$ORIN_INSTALL_DIR" --strip-components=1
  fi

  if [ -x "${ORIN_INSTALL_DIR}/orin" ]; then
    ln -sf "${ORIN_INSTALL_DIR}/orin" "$ORIN_BIN"
  elif [ -x "${ORIN_INSTALL_DIR}/runtime/orin" ]; then
    ln -sf "${ORIN_INSTALL_DIR}/runtime/orin" "$ORIN_BIN"
  else
    die "Orin binary not found inside ${ORIN_INSTALL_DIR}"
  fi
}

configure_caddy() {
  if [ "$USE_CADDY" != "1" ] || [ -z "$DOMAIN" ]; then
    return 0
  fi
  log "Installing and configuring Caddy for automatic TLS on ${DOMAIN}..."
  if ! command -v caddy >/dev/null 2>&1; then
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' >/etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq
    apt-get install -y -qq caddy
  fi

  cat >/etc/caddy/Caddyfile <<EOF
${DOMAIN} {
    encode zstd gzip

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "SAMEORIGIN"
        Referrer-Policy "strict-origin-when-cross-origin"
    }

    reverse_proxy 127.0.0.1:${PORT} {
        flush_interval -1
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
        header_up X-Forwarded-Proto {scheme}
    }
}
EOF
  systemctl enable --now caddy
  systemctl reload caddy || systemctl restart caddy
}

install_systemd_units() {
  log "Installing hardened systemd units (orin-server.service, orin-backup.service, orin-backup.timer)..."
  cat >/etc/systemd/system/orin-server.service <<EOF
[Unit]
Description=Orin Multi-Profile AI Workspace Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${ORIN_USER}
Group=${ORIN_GROUP}
WorkingDirectory=${ORIN_DATA_DIR}
Environment=ORIN_CONFIG_DIR=${ORIN_CONFIG_DIR}
Environment=ORIN_DATA_DIR=${ORIN_DATA_DIR}/data
Environment=ORIN_LOGS_DIR=${ORIN_DATA_DIR}/logs
Environment=ORIN_CACHE_DIR=${ORIN_DATA_DIR}/cache
Environment=ORIN_RUN_DIR=${ORIN_DATA_DIR}/run
EnvironmentFile=-${ORIN_CONFIG_DIR}/orin.env
ExecStart=${ORIN_BIN} serve
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=${ORIN_DATA_DIR} ${ORIN_CONFIG_DIR}
# Rootless bubblewrap sandboxes require unprivileged user namespaces.
NoNewPrivileges=no

[Install]
WantedBy=multi-user.target
EOF

  cat >/etc/systemd/system/orin-backup.service <<EOF
[Unit]
Description=Orin Daily Verified SQLite Backup
After=local-fs.target

[Service]
Type=oneshot
User=${ORIN_USER}
Group=${ORIN_GROUP}
Environment=ORIN_CONFIG_DIR=${ORIN_CONFIG_DIR}
Environment=ORIN_DATA_DIR=${ORIN_DATA_DIR}/data
Environment=ORIN_LOGS_DIR=${ORIN_DATA_DIR}/logs
Environment=ORIN_CACHE_DIR=${ORIN_DATA_DIR}/cache
Environment=ORIN_RUN_DIR=${ORIN_DATA_DIR}/run
EnvironmentFile=-${ORIN_CONFIG_DIR}/orin.env
ExecStart=${ORIN_BIN} server backup --now
EOF

  cat >/etc/systemd/system/orin-backup.timer <<'EOF'
[Unit]
Description=Run Orin SQLite backup daily at 03:00

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF

  systemctl daemon-reload
}

run_as_orin() {
  local -a orin_env=(
    "ORIN_CONFIG_DIR=${ORIN_CONFIG_DIR}"
    "ORIN_DATA_DIR=${ORIN_DATA_DIR}/data"
    "ORIN_LOGS_DIR=${ORIN_DATA_DIR}/logs"
    "ORIN_CACHE_DIR=${ORIN_DATA_DIR}/cache"
    "ORIN_RUN_DIR=${ORIN_DATA_DIR}/run"
  )
  if command -v runuser >/dev/null 2>&1; then
    runuser -u "$ORIN_USER" -- env "${orin_env[@]}" "$@"
  else
    su -s /bin/bash "$ORIN_USER" -- -c 'exec env "$@"' _ "${orin_env[@]}" "$@"
  fi
}

initialize_and_start() {
  local public_url
  if [ -n "$DOMAIN" ]; then
    public_url="https://${DOMAIN}"
  else
    public_url="http://127.0.0.1:${PORT}"
  fi

  local -a init_flags=(
    --public-url "$public_url"
    --host 127.0.0.1
    --port "$PORT"
    --trusted-proxies 127.0.0.1
    --sandbox-mode auto
  )
  if [ "$NON_INTERACTIVE" = "1" ]; then
    init_flags+=(--non-interactive)
  fi

  log "Initializing Orin server configuration and database..."
  run_as_orin "$ORIN_BIN" server init "${init_flags[@]}"

  systemctl enable --now orin-server.service
  systemctl enable --now orin-backup.timer

  log "Running post-install diagnostics (orin server doctor)..."
  run_as_orin "$ORIN_BIN" server doctor || true
}

main() {
  validate_inputs
  require_root
  detect_platform
  install_dependencies
  configure_user_namespaces
  ensure_swap_if_low_ram
  provision_user_and_dirs
  install_orin_runtime
  configure_caddy
  install_systemd_units
  initialize_and_start
  log "Installation complete. Use 'orin server status' and 'orin invite create' to manage your server."
}

main "$@"
