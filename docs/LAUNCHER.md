# The `orin` Launcher (`v1.0.0`)

Orin ships as a single self-contained command rather than a stack of services you assemble by hand. On a personal Windows or Linux machine, there is one entry point:

```powershell
orin
```

It works from any directory, starts every local service Orin needs, waits for real readiness evidence, and opens the interface in your browser (or in the native Electron window with `orin --desktop`).

```text
  ORIN

  [ok] Services
  [ok] Backend
  [ok] Workers
  [ok] OmniRouter
  [ok] Frontend

  Orin is ready
  http://127.0.0.1:49200
```

Pressing `Ctrl+C` (or running `orin stop`) shuts down Orin cleanly and terminates every child process it started.

For 24/7 multi-profile Linux VPS deployments (`orin serve` and `orin server`), see [`docs/SERVER.md`](./SERVER.md).

---

## Installing the Command

End users install official signed releases through `OrinSetup.exe` (Windows), `install.ps1`, `install.sh`, or `scripts/install-server.sh` (Linux VPS); see *Release Build, Ed25519 Signing, and Updates* below.

From a source checkout, install `orin` and `orin-code` as editable tools:

```bash
uv tool install --editable .
```

That places `orin` and `orin-code` on your `PATH` pointing at the repository checkout so changes take effect immediately. `uv tool uninstall agentos` removes the shims while preserving your data, configuration, and logs.

---

## Local / Desktop Mode vs. Unified Server Mode

The same `orin` multi-call binary powers both personal desktop usage and multi-profile Linux server hosting:

| Mode | Command | Runtime Topology | Isolation & Bind |
| :--- | :--- | :--- | :--- |
| **Local Web** | `orin` | Supervised local services (`backend`, `worker`, `scheduler`, optional `OmniRouter`) with single-instance lock and browser launch | `127.0.0.1` loopback only; single local user |
| **Desktop (Electron)** | `orin --desktop [--background]` | Same local `Supervisor` plus Electron `BrowserWindow`, system tray, and optional sign-in autostart | `127.0.0.1` loopback only; single local user |
| **Unified Server** | `orin serve [--local-voice] [--multiprocess]` | Defaults to a single lightweight **`combined`** process (FastAPI + turn worker + scheduler + Pulse loop) in the foreground with stdout logs; `--local-voice` (`ORIN_LOCAL_VOICE=1`) adds the local STT/TTS sidecar; `--multiprocess` (`ORIN_SERVE_MULTIPROCESS=1`) runs separate `backend`, `worker`, and `scheduler` processes | Multi-profile auth + `ProfileSandboxManager` (`bwrap`/rootless `podman`); reverse-proxied behind HTTPS (see [`docs/SERVER.md`](./SERVER.md)) |

---

## Startup Sequence (Local & Desktop Mode)

| Step | What It Is | Ready When |
| :--- | :--- | :--- |
| **Services** | Local SQLite database and Alembic schema migrations | SQLite answers `SELECT 1` and migrations reach linear head (`0085_discord_multi_pulse_and_mobile_push`) |
| **Backend** | HTTP API, SSE streams, Live Voice WebSocket, and static web bundle | `/healthz` responds, then `/readyz` confirms database and queue health |
| **Workers** | Durable concurrent turn worker, scheduled-chat worker, and Pulse loop | The chat worker writes a fresh heartbeat |
| **OmniRouter** | Optional local gateway — **only started if enabled in Settings** | `GET <gateway>/v1/models` returns 2xx |
| **Frontend** | Built Liquid Glass SPA served by the backend | `GET /` returns the application document |

No step sleeps for an arbitrary timeout and hopes. Every step waits for concrete readiness evidence with a deadline and aborts early if a child exits. If any step fails, already-started steps shut down in reverse order and `orin` exits non-zero pointing to the relevant log file — never leaving a half-running installation behind.

### OmniRouter

Whether OmniRouter starts with local Orin is controlled solely by one preference:

**Settings -> Models & Providers -> OmniRoute -> "Start OmniRoute when Orin launches"**

- **Off:** OmniRouter is skipped with no probe and no warning.
- **On:** The launcher briefly awaits cold start and then continues without blocking Orin, reporting when the gateway comes online. Orin only stops an OmniRouter process that it started itself and leaves externally started gateways untouched.

---

## Single Instance and Loopback Ports

In local/desktop mode, only one Orin runs per installation. The launcher holds an OS-enforced exclusive file lock (`instance.lock`) for its lifetime; the kernel releases the lock immediately on crash so stale lock files never wedge startup. Running `orin` while already running opens or focuses the running instance instead of spawning a duplicate.

Local Orin binds `127.0.0.1` only (never a LAN interface), defaulting to port `49200`:
- Port free -> bound immediately.
- Port already owned by your running Orin -> existing instance is opened/focused.
- Port used by other software -> Orin selects the next free loopback port and reports it.
- Explicit `--port <N>` already taken -> Orin refuses to bind a different port silently.

---

## Commands Reference

```text
# Local and Desktop
orin                                             start local Orin and open in browser
orin --port 9000                                 start on a specific loopback port
orin --no-browser                                start without opening a browser tab
orin --desktop                                   start and host the UI inside Electron
orin --desktop --background                      start hidden in the system tray
orin autostart on|off|status                     launch in the tray at OS sign-in
orin start | stop | restart | status             lifecycle control (`status` exits 0 running, 3 stopped)
orin -v | --verbose                              print startup diagnostics to stderr
orin logs [--service launcher|backend|worker|scheduler|combined|voice-sidecar] [-n 50] [-f|--follow]

# Orin Code & Pipelines
orin code [prompt | -p ...]                      open or run an Orin Code session (see docs/ORIN_CODE.md)
orin pipeline list|status|resume|cancel          inspect or control declarative YAML pipelines

# Server Mode & Multi-Profile Administration (see docs/SERVER.md)
orin serve [--local-voice] [--multiprocess]      run unified multi-profile server in foreground
orin server init|status|doctor|backup            provision, diagnose, and back up a Linux VPS server
orin user create|list|reset-password|disable|enable|quota
orin invite create|list|revoke                   manage Magic Invite links and terminal QR codes
orin token create|list|revoke                    manage scoped Personal Access Tokens (orin_pat_...)

# Maintenance, Diagnostics, and Updates
orin doctor [--output PATH] [--json]             collect a redacted troubleshooting archive
orin db compact [--prune-days N] [--json]        WAL checkpoint, VACUUM, and SQLite integrity check
orin update [--check|--to VER|--force|--rollback [--restore-db --yes]|--apply [--restart]|--json]
orin --uninstall [--yes]                         remove installed runtime and local data
orin --version | --help
```

---

## Orin Desktop (Electron)

`orin --desktop` uses the same `Supervisor` and local services as the browser launcher. It launches Electron before datastore work begins and writes atomic startup snapshots to `<run>/desktop-startup.json`, which the splash screen polls to display real stage progress (SQLite, migrations, API, `/healthz`, `/readyz`, worker, scheduler, frontend probe).

Electron never spawns backend services itself. Once ready, it loads `http://127.0.0.1:<port>` inside a single `BrowserWindow`, preserving cookies, SSE, Live Voice WebSockets, uploads, and routing identically to the browser. Electron menus, splash strings, and native dialogs follow the active `ui_locale` (native **English `en`** default with full **Brazilian Portuguese `pt-BR`** localization).

In a source checkout, install Electron dependencies once:

```bash
cd desktop && npm ci
```

Use `orin --desktop --desktop-devtools` while working on shell files (`desktop/electron/main.cjs`).

### Background Tray Mode and Autostart

Because scheduled routines and proactive Pulse checks only run while Orin is active on a personal computer, closing the desktop window can either **Quit Orin** (stopping all services) or **Keep running in the background** (hiding the window to the system tray with **Open Orin** / **Quit Orin** actions). The preference is stored in Electron's `orin-preferences.json` (`closeBehavior`: `ask`, `background`, or `quit`) and can be changed anytime in **Settings -> General / Background**.

`orin autostart on` (also available in `OrinSetup` and in Settings) registers a per-user sign-in entry running `orin --desktop --background` (HKCU `Run` on Windows; `~/.config/autostart/orin.desktop` on Linux). Because it targets `<install_root>/current`, updates never invalidate it, and `orin --uninstall` removes it cleanly.

---

## Logs and Mutable Data Layout

The console stays concise; full rotating logs are always written to disk with automatic secret redaction (`launcher.log`, `backend.log`, `worker.log`, `scheduler.log`, `desktop.log`, `update.log`). Secrets are passed to child processes only via environment variables, never via CLI arguments.

Mutable state never lives inside the read-only installation directory, allowing atomic upgrades and rollbacks without touching user data:

| Location | Development Checkout | Installed (Windows) | Installed (Linux) |
| :--- | :--- | :--- | :--- |
| Installation | Repository root | `%LOCALAPPDATA%\Programs\Orin\current` | `~/.local/share/Orin/versions/current` |
| Config | `.env.local` | `%APPDATA%\Orin\config` | `~/.config/Orin` |
| Data & workspaces | `data/` | `%LOCALAPPDATA%\Orin\data` | `~/.local/share/Orin/data` |
| Logs | `.logs/` | `%LOCALAPPDATA%\Orin\logs` | `~/.local/state/Orin/logs` |
| Cache | `.cache/` | `%LOCALAPPDATA%\Orin\cache` | `~/.cache/Orin` |
| Run state | `data/run/` | `%LOCALAPPDATA%\Orin\run` | `~/.local/state/Orin/run` |

Set `ORIN_HOME` to relocate the entire layout, or override individual roots with `ORIN_DATA_DIR`, `ORIN_LOGS_DIR`, `ORIN_CONFIG_DIR`, `ORIN_CACHE_DIR`, and `ORIN_RUN_DIR`.

---

## Process Supervision and Shutdown

`Ctrl+C`, `SIGINT`, `SIGTERM`, and `orin stop` follow the same cooperative shutdown sequence in reverse startup order (`Workers -> Backend -> OmniRouter`).

On Windows, every spawned child and grandchild process is additionally placed inside a Win32 Job Object created with `KILL_ON_JOB_CLOSE`. Even if the launcher is terminated forcefully, the kernel closes the job handle and guarantees no orphaned backend, worker, or gateway processes remain.

---

## Release Build, Ed25519 Signing, and Updates

The installed desktop runtime requires **no Python, Node.js, Docker, PostgreSQL, or Redis** on the host machine:

1. **Multi-Call Frozen Runtime:** CI builds `frontend/dist` and freezes the launcher + backend into a PyInstaller onedir bundle (`orin` / `orin.exe`). Services are spawned by re-executing the frozen binary with hidden internal verbs (`orin internal-service <name>`), and `orin-code` dispatches directly to `orin code`.
2. **Unified Installation Engine (`agentos.installation`):** `OrinSetup.exe`, `install.ps1`, `install.sh`, `orin update`, and `orin --uninstall` all share one Python installation engine.
3. **Fail-Closed Ed25519 Signature & SHA-256 Verification:** Every official release signs `release.json` and each platform archive (`orin-archive-sha256-v1` payload covering Windows `.zip`, Linux `.tar.gz`, and Android `.apk` builds) with an offline Ed25519 release key (see [`docs/releases/SIGNING-RUNBOOK.md`](./releases/SIGNING-RUNBOOK.md)). Before staging an update, `agentos.installation.updater` verifies both the Ed25519 signatures against the pinned public keys in `RELEASE_SIGNING_PUBLIC_KEYS` (`src/agentos/installation/signing.py`) and the SHA-256 digest of the downloaded archive. Missing or invalid signatures fail closed and abort the update.
4. **Atomic Activation & Automatic Rollback:**
   - The new version downloads and extracts *beside* the active version into `<versions_root>/<version>`.
   - Before flipping the `current` pointer, the updater runs the staged runtime's `--version` self-test.
   - After flipping `current`, it verifies the new runtime through `current`; if that fails, it flips back immediately and deletes the broken staging directory.
   - Prior to applying database schema migrations, Orin writes a verified online SQLite backup so rollback remains lossless.
   - Run `orin update --rollback` to revert to the previously active binary, or `orin update --rollback --restore-db [--yes]` if you also need to restore the pre-migration SQLite snapshot.
5. **In-App Background Updates:** The backend downloads, verifies (Ed25519 + SHA-256), extracts, and tests the new release in a background job (`POST /v1/installation/update/prepare`, polled via `GET /v1/installation/update/status`) while you keep working. When ready, the UI offers **Restart to update**, and Electron runs `orin update --apply --restart` detached to stop Orin, activate the staged build, and reopen cleanly.
