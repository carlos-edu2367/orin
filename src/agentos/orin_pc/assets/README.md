# Orin PC — Linux Guest Assets

Static assets staged into `/opt/orin-pc/staging/` inside the dedicated Debian 13 WSL2 distro (`orin-pc`) and installed by `provision.sh`. All files use LF line endings and require only the Python 3 standard library plus the apt packages listed in the contract.

| Path | Installed Location | Purpose |
|---|---|---|
| `provision.sh` | Run via stdin (`sh -s`) as root | Idempotent distro provisioning: apt packages, VS Code repo, locale `pt_BR.UTF-8`, user `orin` (no NOPASSWD sudo), assets, XFCE defaults, VSIX extension, `PROVISION_VERSION`. Emits `ORIN_PC_PROGRESS <0-100> <phase>`. |
| `wsl.conf` | `/etc/wsl.conf` | Disables `systemd`, `automount`, `interop`, `guiApplications` (WSLg), and `gpu`; sets default user `orin` and hostname `orin-pc`. |
| `orin-pc-agent` | `/opt/orin-pc/bin/orin-pc-agent` | Observer-mode Linux agent supporting persistent `serve` (JSON-lines stdin/stdout, threaded), single-shot `call <op>`, and `build-vsix`. |
| `orin-pc-chromium` | `/usr/local/bin/chromium` | Chromium wrapper launching `--remote-debugging-pipe` (fds 3/4) and bridging NUL-delimited CDP messages to `/home/orin/.orin-pc/run/cdp.sock` (`0600`, no TCP port). |
| `terminal-log.sh` | `/opt/orin-pc/share/terminal-log.sh` | Sourced by `/etc/bash.bashrc` for interactive X11 shells of non-root users; records terminal output via `script -q -f` into `~/.orin-pc/term/`. |
| `vscode-extension/` | `/opt/orin-pc/share/vscode-extension/` | Pure-JS VS Code extension (`orin.orin-pc-context`) that atomically writes active editor state, visible text, selection, and diagnostics to `~/.orin-pc/state/vscode.json` (300 ms debounce). |
| `xfce/` | `/home/orin/.config/xfce4/`, `/etc/xdg/xfce4/`, `/usr/local/share/applications/` | XFCE defaults: xfwm4 compositing disabled, solid background, panel with Terminal, Thunar, Chromium, and VS Code, default browser `/usr/local/bin/chromium`. |
