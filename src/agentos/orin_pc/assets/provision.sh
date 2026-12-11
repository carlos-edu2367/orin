#!/bin/sh
# Idempotent provisioning script for the Orin PC WSL2 Debian 13 distro.
# Executed as root via: wsl.exe -d <distro> -u root --exec /bin/sh /opt/orin-pc/staging/provision.sh (stdin /dev/null)
# Expects staged assets in /opt/orin-pc/staging/.

set -eu

export DEBIAN_FRONTEND=noninteractive
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

STAGING="/opt/orin-pc/staging"
LOG_FILE="/var/log/orin-pc-provision.log"
HEARTBEAT_PID=""
VSIX_DIR=""

cleanup() {
  if [ -n "$HEARTBEAT_PID" ]; then
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    wait "$HEARTBEAT_PID" 2>/dev/null || true
    HEARTBEAT_PID=""
  fi
  if [ -n "$VSIX_DIR" ] && [ -d "$VSIX_DIR" ]; then
    rm -rf "$VSIX_DIR" || true
    VSIX_DIR=""
  fi
}

trap cleanup EXIT
# A signal must end the script (POSIX sh keeps running after a plain handler); EXIT still runs cleanup.
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

progress() {
  printf 'ORIN_PC_PROGRESS %s %s\n' "$1" "$2"
}

fail() {
  echo "ERROR: $1" >&2
  if [ -f "$LOG_FILE" ]; then
    echo "--- tail of $LOG_FILE ---" >&2
    tail -n 30 "$LOG_FILE" >&2 || true
  fi
  exit 1
}

if [ "$(id -u)" -ne 0 ]; then
  fail "provision.sh must run as root"
fi

mkdir -p "$(dirname "$LOG_FILE")"
: > "$LOG_FILE"

# Emit periodic heartbeats so the Windows idle watchdog distinguishes active apt/dpkg work from a hang.
(
  SLEEP_PID=""
  trap 'if [ -n "$SLEEP_PID" ]; then kill "$SLEEP_PID" 2>/dev/null || true; fi; exit 0' INT TERM
  while true; do
    sleep 30 >/dev/null 2>&1 &
    SLEEP_PID=$!
    wait "$SLEEP_PID" || break
    SLEEP_PID=""
    printf 'ORIN_PC_HEARTBEAT\n' || break
  done
) &
HEARTBEAT_PID=$!

progress 5 init

if [ ! -d "$STAGING" ]; then
  fail "Staging directory $STAGING does not exist"
fi

APT_INSTALL="apt-get install -y -qq --no-install-recommends -o Dpkg::Options::=--force-confold"

# A stalled mirror fails and retries instead of hanging until the 45-minute watchdog.
cat > /etc/apt/apt.conf.d/99orin-pc-timeouts <<'EOF'
Acquire::http::Timeout "60";
Acquire::https::Timeout "60";
Acquire::Retries "3";
EOF

progress 8 update
apt-get update -qq >>"$LOG_FILE" 2>&1 || fail "apt-get update failed"

progress 12 upgrade
# Security updates for the base image; keep existing config files untouched.
apt-get -y -qq -o Dpkg::Options::=--force-confold upgrade >>"$LOG_FILE" 2>&1 || fail "apt-get upgrade failed"

progress 20 tools
$APT_INSTALL \
  tigervnc-standalone-server tigervnc-tools \
  xdotool wmctrl xclip maim x11-utils x11-xserver-utils \
  socat python3 ca-certificates curl gpg locales sudo procps >>"$LOG_FILE" 2>&1 || fail "apt-get install tools failed"

progress 30 desktop
$APT_INSTALL \
  xfce4 xfce4-terminal thunar dbus-x11 \
  xfonts-base fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji >>"$LOG_FILE" 2>&1 \
  || fail "apt-get install desktop failed"

progress 45 browser
$APT_INSTALL chromium >>"$LOG_FILE" 2>&1 || fail "apt-get install chromium failed"

progress 55 vscode_repo

install -d -m 0755 /usr/share/keyrings
if [ ! -s /usr/share/keyrings/microsoft.gpg ]; then
  curl -fsSL --connect-timeout 30 --max-time 300 https://packages.microsoft.com/keys/microsoft.asc \
    | gpg --dearmor --yes -o /usr/share/keyrings/microsoft.gpg >>"$LOG_FILE" 2>&1 \
    || fail "Failed to install Microsoft GPG key"
  chmod 0644 /usr/share/keyrings/microsoft.gpg
fi

cat > /etc/apt/sources.list.d/vscode.list <<'EOF'
deb [arch=amd64,arm64,armhf signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/code stable main
EOF

apt-get update -qq >>"$LOG_FILE" 2>&1 || fail "apt-get update (vscode repo) failed"
apt-get install -y -qq --no-install-recommends code >>"$LOG_FILE" 2>&1 \
  || fail "apt-get install code failed"

progress 70 locale_user

if grep -q '^# *pt_BR\.UTF-8 UTF-8' /etc/locale.gen; then
  sed -i 's/^# *pt_BR\.UTF-8 UTF-8/pt_BR.UTF-8 UTF-8/' /etc/locale.gen
elif ! grep -q '^pt_BR\.UTF-8 UTF-8' /etc/locale.gen; then
  echo 'pt_BR.UTF-8 UTF-8' >> /etc/locale.gen
fi
locale-gen pt_BR.UTF-8 >>"$LOG_FILE" 2>&1 || fail "locale-gen failed"
update-locale LANG=pt_BR.UTF-8 >>"$LOG_FILE" 2>&1 || true

if ! id -u orin >/dev/null 2>&1; then
  if ! getent passwd 1000 >/dev/null 2>&1; then
    useradd -m -u 1000 -s /bin/bash -G sudo orin
  else
    useradd -m -s /bin/bash -G sudo orin
  fi
else
  usermod -a -G sudo -s /bin/bash orin
fi

# Security invariant: user 'orin' must NEVER have passwordless sudo.
rm -f /etc/sudoers.d/orin

# On the first provisioning WSLg is still active (wsl.conf applies after the next restart) and mounts
# /tmp/.X11-unix read-only; the Orin manager fixes the directory on every start, after WSLg is off.
if ! mountpoint -q /tmp/.X11-unix 2>/dev/null; then
  mkdir -p /tmp/.X11-unix
  chmod 1777 /tmp/.X11-unix
fi

touch /etc/environment
if ! grep -q '^DONT_PROMPT_WSL_INSTALL=' /etc/environment; then
  echo 'DONT_PROMPT_WSL_INSTALL=1' >> /etc/environment
else
  sed -i 's/^DONT_PROMPT_WSL_INSTALL=.*/DONT_PROMPT_WSL_INSTALL=1/' /etc/environment
fi

progress 80 assets

install -m 0644 -o root -g root "$STAGING/wsl.conf" /etc/wsl.conf

install -d -m 0755 -o root -g root /opt/orin-pc /opt/orin-pc/bin /opt/orin-pc/share
install -m 0755 -o root -g root "$STAGING/orin-pc-agent" /opt/orin-pc/bin/orin-pc-agent
install -m 0755 -o root -g root "$STAGING/orin-pc-chromium" /usr/local/bin/chromium
install -m 0644 -o root -g root "$STAGING/terminal-log.sh" /opt/orin-pc/share/terminal-log.sh

if ! grep -q '# >>> orin-pc terminal-log >>>' /etc/bash.bashrc; then
  cat >> /etc/bash.bashrc <<'EOF'

# >>> orin-pc terminal-log >>>
if [ -r /opt/orin-pc/share/terminal-log.sh ]; then
  . /opt/orin-pc/share/terminal-log.sh
fi
# <<< orin-pc terminal-log <<<
EOF
fi

install -d -m 0700 -o orin -g orin \
  /home/orin/.orin-pc \
  /home/orin/.orin-pc/run \
  /home/orin/.orin-pc/state \
  /home/orin/.orin-pc/term

progress 88 xfce

install -d -m 0755 /usr/local/share/applications /usr/share/xfce4/helpers /etc/xdg/xfce4
install -m 0644 "$STAGING/xfce/chromium.desktop" /usr/local/share/applications/chromium.desktop
install -m 0644 "$STAGING/xfce/orin-chromium-helper.desktop" /usr/share/xfce4/helpers/orin-chromium.desktop
install -m 0644 "$STAGING/xfce/helpers.rc" /etc/xdg/xfce4/helpers.rc

XFCONF_DIR="/home/orin/.config/xfce4/xfconf/xfce-perchannel-xml"
install -d -m 0755 -o orin -g orin /home/orin/.config /home/orin/.config/xfce4 /home/orin/.config/xfce4/xfconf "$XFCONF_DIR"
install -m 0644 -o orin -g orin "$STAGING/xfce/xfwm4.xml" "$XFCONF_DIR/xfwm4.xml"
install -m 0644 -o orin -g orin "$STAGING/xfce/xfce4-desktop.xml" "$XFCONF_DIR/xfce4-desktop.xml"
install -m 0644 -o orin -g orin "$STAGING/xfce/xfce4-panel.xml" "$XFCONF_DIR/xfce4-panel.xml"
install -m 0644 -o orin -g orin "$STAGING/xfce/helpers.rc" /home/orin/.config/xfce4/helpers.rc
# Clear any legacy spike panel launcher cache so xfce4-panel loads our panel defaults cleanly.
rm -rf /home/orin/.config/xfce4/panel
chown -R orin:orin /home/orin/.config/xfce4

progress 94 vscode

CODE_USER_DIR="/home/orin/.config/Code/User"
install -d -m 0755 -o orin -g orin /home/orin/.config/Code "$CODE_USER_DIR"
python3 - "$CODE_USER_DIR/settings.json" <<'PYEOF'
import json
import os
import sys

path = sys.argv[1]
data = {}
if os.path.exists(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}

data["workbench.startupEditor"] = "none"
data["telemetry.telemetryLevel"] = "off"
data["update.mode"] = "none"
data["window.titleBarStyle"] = "custom"

tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
os.replace(tmp, path)
PYEOF
chown -R orin:orin /home/orin/.config/Code

install -d -m 0755 -o root -g root /opt/orin-pc/share/vscode-extension
install -m 0644 -o root -g root "$STAGING/vscode-extension/package.json" /opt/orin-pc/share/vscode-extension/package.json
install -m 0644 -o root -g root "$STAGING/vscode-extension/extension.js" /opt/orin-pc/share/vscode-extension/extension.js

VSIX_DIR="$(mktemp -d /tmp/orin-pc-vsix.XXXXXX)"
chmod 0755 "$VSIX_DIR"
VSIX_TMP="$VSIX_DIR/orin-pc-context.vsix"
python3 /opt/orin-pc/bin/orin-pc-agent build-vsix /opt/orin-pc/share/vscode-extension "$VSIX_TMP" \
  || fail "Failed to build VSIX package"
chmod 0644 "$VSIX_TMP"

su -s /bin/sh orin -c "HOME=/home/orin DONT_PROMPT_WSL_INSTALL=1 code --install-extension '$VSIX_TMP' --force" \
  >>"$LOG_FILE" 2>&1 || fail "Failed to install VS Code extension"
rm -rf "$VSIX_DIR"
VSIX_DIR=""

su -s /bin/sh orin -c "HOME=/home/orin DONT_PROMPT_WSL_INSTALL=1 code --list-extensions" \
  | grep -qi '^orin\.orin-pc-context$' \
  || fail "VS Code extension orin.orin-pc-context not listed after installation"

progress 98 finalize

progress 100 done
