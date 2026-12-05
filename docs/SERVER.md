# Orin Server Mode (`v1.0.0`)

Orin Server Mode runs Orin 24/7 on a Linux VPS or container host with multi-profile authentication, cryptographic per-profile secret isolation, and per-profile Linux sandboxing. Every profile gets its own conversations, Pulse instances, directional memory, projects, workspaces, files, Discord routes, and optional personal provider keys — while admins can share an **Instance Shared AI Pool** so non-technical members start immediately without configuring any API key.

For the full security and architectural specification, see [`docs/orin-1.0/02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md`](./orin-1.0/02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md). For local and desktop launcher usage, see [`docs/LAUNCHER.md`](./LAUNCHER.md).

---

## 1. Runtime Topology (`orin serve`)

`orin serve` runs the multi-profile server in the foreground (designed for `systemd` or containers: no browser launch, no desktop window, no single-user instance lock, logs written to stdout/stderr).

| Topology | How to Enable | Processes Started | Recommended For |
| :--- | :--- | :--- | :--- |
| **`combined` (default)** | `orin serve` | Single unified process running the FastAPI gateway, turn worker, scheduler, and Pulse proactive loop | Most VPS and Docker deployments (low RAM footprint, zero inter-process overhead) |
| **`combined + voice-sidecar`** | `orin serve --local-voice` or `ORIN_LOCAL_VOICE=1` | `combined` plus the local STT/TTS voice sidecar | Self-hosted servers with dedicated CPU/GPU for local speech synthesis/transcription |
| **Multiprocess escape hatch** | `orin serve --multiprocess` or `ORIN_SERVE_MULTIPROCESS=1` | Separate `backend`, `worker`, and `scheduler` processes (plus optional `voice-sidecar`) | Operators who want independent OS process boundaries for API and workers |

If any supervised process exits unexpectedly, `orin serve` terminates the remaining children and returns the exit code so `systemd` or Docker restarts the unit cleanly.

---

## 2. Deployment Options

### 2.1 One-Command Linux VPS Installer (`scripts/install-server.sh`)

Supported distributions: **Ubuntu 22.04 / 24.04+** and **Debian 12+** on **`x86_64` (`amd64`)** and **`arm64` (`aarch64`)**.

```bash
curl -fsSL https://orin.sh/install-server.sh | sudo bash -s -- --domain orin.example.com
```

Installer flags:
- `--domain DOMAIN` — Public hostname; enables automatic Let's Encrypt HTTPS via Caddy.
- `--port PORT` — Local backend listen port (default `49200`).
- `--no-caddy` — Skip Caddy installation when terminating TLS behind an existing Nginx, Traefik, or Cloudflare Tunnel.
- `--non-interactive` — Skip interactive prompts for automated provisioning.
- `--version VERSION` — Pin a specific release version (default `latest`).

The script creates the unprivileged `orin-daemon` system user, installs Orin under `/opt/orin` (`/usr/local/bin/orin`), configures `/var/lib/orin` and `/etc/orin`, installs sandbox prerequisites (`bubblewrap`, `slirp4netns`/`passt`), sets up swap on low-RAM hosts, runs `orin server init`, and installs `systemd` units.

### 2.2 Ready-to-Use Templates in `deploy/`

| File | Purpose |
| :--- | :--- |
| [`deploy/Dockerfile.server`](../deploy/Dockerfile.server) | Multi-stage lightweight server image (Node 22 frontend build + Python 3.13 slim runtime with `bubblewrap`, `slirp4netns`, `passt`, non-root user `orin`, entrypoint `orin serve`). |
| [`deploy/docker-compose.yml`](../deploy/docker-compose.yml) | Production Compose stack pairing `orin-server` with `caddy:2-alpine` auto-HTTPS, healthchecks, and persistent volumes (`orin_data`, `orin_config`). |
| [`deploy/Caddyfile`](../deploy/Caddyfile) | Reverse proxy with HSTS/security headers and `flush_interval -1` so SSE streams and Live Voice WebSockets remain unbuffered. |
| [`deploy/cloud-init.yaml`](../deploy/cloud-init.yaml) | Cloud-Init bootstrap for Hetzner, DigitalOcean, AWS, and Oracle Cloud. |
| [`deploy/coolify-template.json`](../deploy/coolify-template.json) | One-click Coolify service template with environment schema and healthcheck definitions. |

> [!IMPORTANT]
> **Docker & Bubblewrap User Namespaces:** `bwrap` creates unprivileged Linux user namespaces per profile. Docker's default AppArmor and seccomp profiles block `unshare(CLONE_NEWUSER)`, which causes Orin's fail-closed startup sandbox self-test to abort. `deploy/docker-compose.yml` already sets the required container options:
> ```yaml
> security_opt:
>   - apparmor:unconfined
>   - seccomp:unconfined
> cap_add:
>   - SYS_ADMIN
> ```

### 2.3 Manual Quick Start (Local Testing or Custom Reverse Proxy)

```bash
export ORIN_PUBLIC_URL=https://orin.example.com
export ORIN_TRUSTED_PROXIES=127.0.0.1
export ORIN_BACKEND_HOST=127.0.0.1
export ORIN_BACKEND_PORT=49200

orin server init --public-url https://orin.example.com
orin serve
```

For local loopback testing without TLS, set `ORIN_PUBLIC_URL=http://127.0.0.1:49200`. On first boot without an admin account, Orin prints a one-time `ORIN SETUP TOKEN` and `/setup` URL (plus an ASCII QR code) to create the first administrator. The first admin automatically inherits any pre-existing local single-user data in the same data directory.

---

## 3. Server Operations CLI

### `orin server` Subcommands

```bash
# Provision config, 256-bit master key (0600), SQLite migrations, and one-time /setup link + QR
orin server init [--public-url URL] [--host 127.0.0.1] [--port 49200] \
  [--trusted-proxies 127.0.0.1] [--sandbox-mode auto|bwrap|podman] [--non-interactive] [--json]

# Inspect server mode, database revision, active profiles, sandbox backend, and /healthz probe
orin server status [--json]

# Run security, TLS/public URL, master key permission, disk space, and sandbox diagnostics
orin server doctor [--json]

# Consistent online SQLite backups and verified restore
orin server backup --now [--output /path/to/backup.db] [--json]
orin server backup --list [--json]
orin server backup --restore /path/to/backup.db [--yes] [--json]
```

### Profiles (`orin user`), Magic Invites (`orin invite`), and API Keys (`orin token`)

```bash
# Manage profiles directly from the terminal
orin user create <username> [--admin] [--display-name "Full Name"]
orin user list [--json]
orin user reset-password <username>        # Issues a temporary password and revokes active sessions
orin user disable <username>               # Disables profile and revokes sessions + mobile devices
orin user enable <username>
orin user quota <username> [--daily-usd 5.0] [--json]

# Create, inspect, and revoke Magic Invites (web link + orin://invite terminal QR code)
orin invite create [--name "Alex"] [--role member|admin] [--locale en|pt-BR] \
  [--lang auto] [--max-uses 1] [--expires-days 7] [--daily-budget-usd 3.0] [--json]
orin invite list [--json]
orin invite revoke <invite_id>

# Create, inspect, and revoke scoped Personal Access Tokens (orin_pat_..., shown once)
orin token create <username> --name "Android Pulse" \
  --scopes pulse:read,pulse:interact,pulse:approve [--expires-days 90] [--json]
orin token list <username> [--include-revoked] [--json]
orin token revoke <username> <credential_ref>
```

---

## 4. Per-Profile Execution Sandbox (`ProfileSandboxManager`)

In server mode, Orin unlocks full execution capabilities — shell commands (`Bash`), coding CLIs (`claude`, `codex`, `agy`), `mcp_stdio` servers, hooks, `VerifyProject`, and authenticated `PreviewStart` tunnels — inside an isolated Linux sandbox dedicated to each `user_id`.

### Isolation Layers

1. **Filesystem & PID Namespaces (`bwrap` default):** Each profile's execution sees only its own writable root (`<data>/users/<user_id>/workspaces/` and isolated per-profile `HOME`), read-only system binaries, and no access to `/etc/orin`, the server master key, `orin.db`, or other profiles' directories.
2. **Resource Governance (`cgroups v2` / `prlimit`):** Memory, CPU, and PID caps prevent a runaway build or fork bomb in one profile from starving the host or neighboring profiles.
3. **User-Mode Network Isolation (`pasta` / `slirp4netns`):** Outbound internet access runs through a rootless user-mode network stack that blocks access to host loopback (`127.0.0.1` / `::1`), private RFC1918 LAN ranges, and cloud metadata services (`169.254.169.254`), mitigating SSRF from untrusted prompts or repositories.
4. **Per-Turn UDS MCP Bridge:** Tool callbacks from sandboxed CLIs communicate with Orin over a short-lived Unix domain socket bound to that turn, without exposing the host loopback HTTP port inside the sandbox.
5. **Optional Rootless `podman` Backend (`ORIN_SANDBOX_MODE=podman`):** Runs each active profile inside a dedicated rootless Podman container for operators who want full container rootfs images and instant environment resets.
6. **Fail-Closed Startup Self-Test (`ORIN_REQUIRE_SANDBOX=1`):** Before accepting server traffic, `ProfileSandboxManager` executes a live isolation self-test (verifying that a sentinel file outside the sandbox is unreachable). If the sandbox backend is unavailable or misconfigured, startup fails closed instead of silently running unsandboxed.

---

## 5. Zero-Config Onboarding for Members

### Instance Shared AI Pool & `Orin Auto`

Administrators can designate one or more instance-configured providers (OpenRouter, OpenAI, Anthropic, Gemini, web search, voice/TTS) as part of the **Instance Shared AI Pool** with optional per-profile daily fair-use budgets (`orin user quota <username> --daily-usd <amount>` or via **Settings -> Server & Profiles**).

- Raw provider API keys are never exposed to `member` profiles.
- Invited members can immediately use **Pulse**, **Orin Chat**, **Live Voice**, and **`Orin Auto`** smart routing without creating a provider account or entering a single API key.
- Power users can still add their own personal API keys or CLI subscriptions in their own profile at any time.

### Magic Invites & Mobile QR Pairing

- **Magic Invites (`security_invites`):** Admins generate a single-use or multi-use invite link and QR code (`orin://invite?server=...&token=...`) from **Settings -> Profiles -> Invite Person** or `orin invite create`. Opening the link in a browser or scanning it in the **Orin Pulse** Android `.apk` pre-fills the server URL, lets the person set their name, conversation language, and password, and (on Android) atomically issues an authenticated `DeviceSession` in the same database transaction.
- **Mobile Pairing QR (`security_pairing_codes`):** Logged-in users open **Settings -> Channels & Devices -> Pair Mobile** to display a one-time 120-second QR code (`orin://pair?...`). Scanning it in the Android app binds a hardware-backed keypair and issues a short-lived Access Token + rotating Refresh Token with replay detection (token reuse revokes the entire token family).

---

## 6. Environment Variables Reference

| Variable | Default | Description |
| :--- | :--- | :--- |
| `ORIN_PUBLIC_URL` | *(required)* | Public HTTPS origin used by browsers, CSRF/Origin checks, invites, and mobile QR payloads (e.g. `https://orin.example.com`). |
| `ORIN_MODE` | `server` | Set automatically by `orin serve`; enables multi-profile authentication and isolation. |
| `AGENTOS_ENV` | `production` | Runtime environment identifier. |
| `LOCALHOST_TRUST_ENABLED` | `false` | Must remain `false` in server deployments so loopback requests never bypass authentication. |
| `ORIN_BACKEND_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` inside Docker containers). |
| `ORIN_BACKEND_PORT` | `49200` | HTTP/SSE/WebSocket listen port. |
| `ORIN_TRUSTED_PROXIES` | `127.0.0.1` | Comma-separated IPs/CIDRs trusted for `X-Forwarded-For` / `X-Forwarded-Proto`. |
| `ORIN_SANDBOX_MODE` | `auto` | Per-profile sandbox backend: `auto`, `bwrap`, `podman`, or `none`. |
| `ORIN_REQUIRE_SANDBOX` | `1` | Fail closed on startup if sandbox self-test does not pass (`1` strongly recommended). |
| `ORIN_LOCAL_VOICE` | `0` | Set to `1` (or pass `--local-voice`) to start the local STT/TTS sidecar on the server host. |
| `ORIN_SERVE_MULTIPROCESS` | `0` | Set to `1` (or pass `--multiprocess`) to run `backend`, `worker`, and `scheduler` as separate processes instead of unified `combined`. |
| `ORIN_INSTANCE_ID` | *(hostname)* | Stable server identifier used to derive `server_id_hash` (`sha256("orin-push-server:" + instance_id)[:32]`) for Zero-Knowledge mobile push routing. Set explicitly in containers so `server_id_hash` stays constant across rebuilds. |
| `ORIN_PUSH_RELAY_URL` | *(unset)* | Optional HTTPS URL of a Zero-Knowledge wake push relay (validated against SSRF). When unset, mobile clients use Google-free `direct_sse` (`/v1/events/mobile-stream`) or `unified_push`. |
| `ORIN_MOBILE_MIN_APK_VERSION` | `1.0.0` | Minimum Android `.apk` version accepted by `GET /v1/mobile/compatibility`. |
| `ORIN_MOBILE_LATEST_APK_VERSION` | `1.0.0` | Latest Android `.apk` version advertised to mobile clients for in-app update banners. |
| `ORIN_MOBILE_APK_DOWNLOAD_URL` | *(unset)* | Optional direct download URL advertised for Android `.apk` updates. |
| `ORIN_MOBILE_APK_SHA256` | *(unset)* | Optional SHA-256 hex digest matching `ORIN_MOBILE_APK_DOWNLOAD_URL`. |

---

## 7. Data Layout & Security Guarantees

### Filesystem Layout

- Database: `<data>/orin.db` (SQLite in WAL mode; backups under `<data>/backups/`)
- Server master key: `<config>/master.key` (mode `0600`, owned by `orin-daemon`, never mounted into profile sandboxes)
- Per-profile workspaces: `<data>/users/<user_id>/workspaces/`
- Per-profile uploaded files: `<data>/users/<user_id>/files/`
- Per-profile Pulses & `SOUL.md`: `<data>/users/<user_id>/pulses/`

### Edge & Auth Hardening

- **Web Sessions:** `HttpOnly`, `Secure`, `SameSite=Lax` cookies with sliding 30-day inactivity expiration, strict CSRF token enforcement, and `Origin == ORIN_PUBLIC_URL` validation on all state-changing routes.
- **Native Clients & Streams:** Mobile devices authenticate with Bearer `access_token` headers and acquire single-use 30-second stream tickets (`POST /v1/auth/stream-ticket`) for SSE (`/v1/events/mobile-stream`) and Live Voice WebSockets so long-lived tokens never appear in URLs or proxy logs.
- **Password & Brute-Force Protection:** Argon2id password hashing, constant-time login verification to prevent username enumeration, and progressive rate limiting by IP subnet and normalized username.
- **Per-Profile Secret Encryption:** All stored provider secrets and OAuth tokens are encrypted via `ProviderSecretCipher` using HKDF keys derived per `user_id`.
- **Zero-Leak Enforcement:** Accessing any resource ID belonging to another `user_id` returns `404 Not Found` (verified continuously by `tests/integration/api/test_profile_isolation.py`).
