"""Configuration the runtime needs, resolved once and handed to every child.

The launcher is the only process that reads configuration files. Children get
their settings through the inherited environment, so a worker started from
``C:\\`` is configured identically to one started from the repository, and no
secret ever appears on a command line.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from agentos.installation import OrinPaths, RuntimeProfile
from agentos.persistence.sqlite import sqlite_url


_SECRET_NAME = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL)", re.IGNORECASE)


class ConfigurationError(RuntimeError):
    """Configuration is missing or contradictory, described for a human."""


def redact(name: str, value: str) -> str:
    """What may be written to a log for a given setting."""
    if _SECRET_NAME.search(name):
        return "***"
    if "://" in value and "@" in value:
        scheme, _, rest = value.partition("://")
        return f"{scheme}://***@{rest.rpartition('@')[2]}"
    return value


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise ConfigurationError(f"{path} could not be read: {error.strerror or error}") from error
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name.strip()] = value
    return values


def _generated_encryption_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()


def write_default_configuration(path: Path, *, database_url: str = "sqlite+pysqlite:///orin.db") -> Path:
    """Create a first-run configuration file without plaintext encryption secrets (R-63)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            (
                "# Orin local configuration. Generated on first run.",
                "# Provider API keys and the master Fernet encryption key are NOT stored here;",
                "# the master key is stored protected by DPAPI / system keyring.",
                f"DATABASE_URL={database_url}",
                "AGENTOS_ENV=local",
                "LOCALHOST_TRUST_ENABLED=true",
                "",
            )
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        path.chmod(0o600)
    return path


@dataclass(frozen=True, slots=True)
class RuntimeEnvironment:
    """Everything a child process needs to know, already resolved."""

    values: dict[str, str]
    sources: tuple[Path, ...]
    created_configuration: Path | None

    @property
    def database_url(self) -> str:
        return self.values["DATABASE_URL"]

    def for_port(self, port: int) -> dict[str, str]:
        return {**self.values, "ORIN_BACKEND_PORT": str(port), "ORIN_BACKEND_HOST": "127.0.0.1"}

    def describe(self) -> str:
        return "\n".join(f"{name}={redact(name, value)}" for name, value in sorted(self.values.items()) if name.startswith(("DATABASE", "AGENTOS", "ORIN", "WEB", "LOCALHOST")))


def browser_directory(paths: OrinPaths, profile: RuntimeProfile) -> Path:
    """Where the agent's Chromium lives.

    Chromium is no longer shipped inside the release. An older bundle that still
    carries one keeps working; otherwise the browser is downloaded on demand into
    the per-user cache, which stays writable (the installation directory is
    read-only at runtime).
    """
    return next(
        (candidate for candidate in (profile.root / "playwright", profile.root / "_internal" / "playwright") if candidate.is_dir()),
        paths.cache / "playwright",
    )


def load_environment(paths: OrinPaths, profile: RuntimeProfile) -> RuntimeEnvironment:
    """Assemble the runtime environment.

    Precedence, lowest first: the launcher's own environment, then each
    configuration file in profile order, then the values the launcher must
    control itself (paths, web bundle). An operator who exported ``DATABASE_URL``
    before running ``orin`` still wins over a stale file, because the file is
    read before that value is re-applied only when the file did not set it.
    """
    files = profile.environment_files(paths.config)
    created: Path | None = None
    default_database_url = sqlite_url(paths.data / "orin.db")
    if not files:
        created = write_default_configuration(paths.config / "orin.env", database_url=default_database_url)
        files = (created,)

    values: dict[str, str] = dict(os.environ)
    explicitly_blank_key = False
    for path in files:
        parsed = parse_env_file(path)
        if "AGENTOS_PROVIDER_ENCRYPTION_KEY" in parsed and not parsed["AGENTOS_PROVIDER_ENCRYPTION_KEY"].strip():
            explicitly_blank_key = True
        values.update(parsed)

    from agentos.persistence.master_key import load_or_migrate_master_key

    master_key = load_or_migrate_master_key(
        paths,
        values,
        env_files=tuple(files),
        generate_if_missing=not explicitly_blank_key,
    )
    if master_key:
        values["AGENTOS_PROVIDER_ENCRYPTION_KEY"] = master_key

    # A personal install is deliberately self-contained. Ignore legacy
    # Postgres values left in a checkout/config rather than making Docker an
    # accidental runtime dependency again.
    values["DATABASE_URL"] = default_database_url
    values.setdefault("AGENTOS_ENV", "local")
    values.setdefault("LOCALHOST_TRUST_ENABLED", "true")

    web = profile.web_dist
    if web is None or not (web / "index.html").is_file():
        raise ConfigurationError(
            "The Orin web interface is missing from this installation.\n"
            + (
                f"Expected a build at {web}.\nBuild it with: npm --prefix frontend run build"
                if profile.is_development
                else f"Expected {web}. Reinstall Orin to restore it."
            )
        )
    # Absolute, always: the backend must not resolve its own UI through a cwd.
    values["WEB_DIST_DIR"] = str(web.resolve())
    values.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browser_directory(paths, profile).resolve()))
    values.update(paths.as_environment())

    _validate(values, profile)
    return RuntimeEnvironment(values, files, created)


def load_server_environment(paths: OrinPaths, profile: RuntimeProfile) -> RuntimeEnvironment:
    """The environment for ``orin serve``: the same files, never loopback trust."""
    files = profile.environment_files(paths.config)
    created: Path | None = None
    default_database_url = sqlite_url(paths.data / "orin.db")
    if not files:
        created = write_default_configuration(paths.config / "orin.env", database_url=default_database_url)
        files = (created,)
    values: dict[str, str] = {}
    for path in files:
        values.update(parse_env_file(path))
    # Exported variables win over files: a container is configured through its
    # environment, the file only carries local defaults.
    values.update(os.environ)
    from agentos.persistence.master_key import load_or_migrate_master_key

    master_key = load_or_migrate_master_key(
        paths,
        values,
        env_files=tuple(files),
        generate_if_missing=True,
    )
    if master_key and not values.get("AGENTOS_PROVIDER_ENCRYPTION_KEY", "").strip():
        values["AGENTOS_PROVIDER_ENCRYPTION_KEY"] = master_key
    values.setdefault("DATABASE_URL", default_database_url)
    values["ORIN_MODE"] = "server"
    values["LOCALHOST_TRUST_ENABLED"] = "false"
    # The generated orin.env says AGENTOS_ENV=local for the personal install;
    # a server only keeps "local" when the operator exported it on purpose.
    if values.get("AGENTOS_ENV", "").strip().lower() in {"", "local"} and not os.environ.get("AGENTOS_ENV", "").strip():
        values["AGENTOS_ENV"] = "production"
    values.setdefault("ORIN_BACKEND_HOST", "127.0.0.1")
    values.setdefault("ORIN_BACKEND_PORT", "49200")
    web = profile.web_dist
    if web is None or not (web / "index.html").is_file():
        raise ConfigurationError(f"The Orin web interface is missing from this installation (expected {web}).")
    values["WEB_DIST_DIR"] = str(web.resolve())
    values.update(paths.as_environment())
    if not values.get("ORIN_PUBLIC_URL", "").strip():
        raise ConfigurationError(
            "ORIN_PUBLIC_URL is not set. It is the address people open in the browser, e.g.\n"
            "  ORIN_PUBLIC_URL=https://orin.example.com"
        )
    if not values.get("AGENTOS_PROVIDER_ENCRYPTION_KEY", "").strip():
        raise ConfigurationError("AGENTOS_PROVIDER_ENCRYPTION_KEY is not set and no configuration file provides one.")
    if not values["DATABASE_URL"].startswith("sqlite"):
        raise ConfigurationError("Orin server mode only supports the bundled SQLite database.")
    return RuntimeEnvironment(values, tuple(files), created)


def _validate(values: dict[str, str], profile: RuntimeProfile) -> None:
    trust = values.get("LOCALHOST_TRUST_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    environment = values.get("AGENTOS_ENV", "").strip().lower()
    if trust and environment not in {"local", "development"}:
        raise ConfigurationError(
            "LOCALHOST_TRUST_ENABLED is only allowed when AGENTOS_ENV is 'local' or 'development'.\n"
            f"AGENTOS_ENV is currently '{values.get('AGENTOS_ENV', '')}'."
        )
    if not values.get("AGENTOS_PROVIDER_ENCRYPTION_KEY", "").strip():
        raise ConfigurationError(
            "AGENTOS_PROVIDER_ENCRYPTION_KEY is not set. It encrypts provider credentials at rest.\n"
            "Generate one with:\n"
            "  python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"\n"
            + ("and put it in .env.local." if profile.is_development else "and put it in your Orin configuration file.")
        )
    if not values.get("DATABASE_URL", "").startswith("sqlite"):
        raise ConfigurationError("The local Orin runtime only supports the bundled SQLite database.")


__all__ = [
    "ConfigurationError",
    "RuntimeEnvironment",
    "browser_directory",
    "load_environment",
    "load_server_environment",
    "parse_env_file",
    "redact",
    "write_default_configuration",
]
