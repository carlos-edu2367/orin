# Vendored ripgrep binary (build-time only)

Orin bundles a pinned release of [BurntSushi/ripgrep](https://github.com/BurntSushi/ripgrep) inside the frozen runtime (`_internal/bin/rg.exe` on Windows, `_internal/bin/rg` on Linux) so the `Grep` tool runs fast without looking up `PATH` or reading repository-controlled binaries.

The binaries themselves are **never committed** to this repository (they are ignored in `.gitignore`). Release builds download and verify them automatically before invoking PyInstaller.

## Pinned release

- **Version:** `14.1.1`
- **Windows (`x86_64-pc-windows-msvc`):**
  - URL: `https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/ripgrep-14.1.1-x86_64-pc-windows-msvc.zip`
  - SHA-256: `d0f534024c42afd6cb4d38907c25cd2b249b79bbe6cc1dbee8e3e37c2b6e25a1`
  - Extracted binary: `packaging/vendor/ripgrep/rg.exe`
- **Linux (`x86_64-unknown-linux-musl`):**
  - URL: `https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/ripgrep-14.1.1-x86_64-unknown-linux-musl.tar.gz`
  - SHA-256: `4cf9f2741e6c465ffdb7c26f38056a59e2a2544b51f7cc128ef28337eeae4d8e`
  - Extracted binary: `packaging/vendor/ripgrep/rg`

## Usage

- Windows: `pwsh -File scripts/fetch-ripgrep.ps1` (pass `-Force` to redownload)
- Linux: `bash scripts/fetch-ripgrep.sh` (pass `--force` to redownload)

`packaging/orin.spec` requires the platform binary to be present and aborts packaging if it is missing. For offline local development only, set `ORIN_ALLOW_MISSING_RIPGREP=1` to bypass the check (never set this in CI/release).
