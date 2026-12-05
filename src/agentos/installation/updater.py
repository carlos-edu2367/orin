"""The one engine that installs a release: ``orin update``, the app's update
button and (later) the graphical installer all run this.

A packaged install is versioned side by side (``<root>/<version>`` plus a
``current`` pointer), and user data never lives inside either, so an update is
"stage the new version next to the old one, prove it starts, flip the pointer".
Every step before the flip leaves the running installation untouched, and a flip
whose result fails its smoke test is flipped straight back. The user is never
left with a half-installed Orin.

Progress is reported as plain ``UpdateEvent`` values to whatever front end is
listening (a terminal, a JSON stream, a window); this module prints nothing.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import errno
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from typing import Any, Callable, Iterator, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile

from .signing import (
    RELEASE_SIGNING_PUBLIC_KEYS,
    ReleasePublicKey,
    SignatureVerificationError,
    archive_signing_payload,
    verify_signature_bytes,
)

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")
STATE_FILE = "update-state.json"
PREPARED_FILE = "prepared.json"
READY_SUFFIX = ".ready"
CHUNK = 256 * 1024
MANIFEST_ATTEMPTS = 3
DOWNLOAD_ATTEMPTS = 2
NETWORK_TIMEOUT = 20.0
SMOKE_TIMEOUT = 30.0
SELF_CHECK_SMOKE_TIMEOUT = 45.0
_log = logging.getLogger("orin.update")

#: The visible stages, in order. ``index`` in an event is a position in this list.
STEPS: tuple[tuple[str, str], ...] = (
    ("check", "Procurando a versão mais recente"),
    ("download", "Baixando"),
    ("verify", "Verificando a integridade"),
    ("extract", "Extraindo os arquivos"),
    ("validate", "Testando a nova versão"),
    ("activate", "Ativando"),
)


def version_key(value: str) -> tuple[int, int, int, int, str]:
    match = SEMVER.fullmatch(value)
    if match is None:
        raise ValueError("invalid semantic version")
    major, minor, patch = (int(match.group(index)) for index in range(1, 4))
    prerelease = match.group(4) or ""
    return major, minor, patch, 1 if not prerelease else 0, prerelease


@dataclass(frozen=True, slots=True)
class UpdateEvent:
    """One thing a front end may want to show.

    ``phase`` is ``start`` | ``progress`` | ``done`` | ``info`` | ``rolled_back``.
    Byte counts are set while downloading; ``progress`` is 0..1 when known.
    """

    phase: str
    step: str
    index: int
    total: int
    label: str
    progress: float | None = None
    bytes_done: int | None = None
    bytes_total: int | None = None
    speed: float | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


class UpdateError(Exception):
    """A failure with a message fit to show to the person, and what to do next."""

    def __init__(self, message: str, *, step: str = "", hint: str | None = None, rolled_back: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.step = step
        self.hint = hint
        self.rolled_back = rolled_back


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    archive_url: str
    archive_sha256: str
    release_url: str | None = None
    notes: str | None = None
    archive_sig_url: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateResult:
    status: str  # "updated" | "up_to_date" | "available" | "rolled_back"
    previous_version: str
    version: str
    release_url: str | None = None
    notes: str | None = None
    downloaded_bytes: int = 0
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


Emit = Callable[[UpdateEvent], None]
Opener = Callable[..., Any]


def default_repository() -> str:
    return os.environ.get("ORIN_RELEASE_REPOSITORY", "carlos-edu2367/orin")


def _validate_base_url(url: str, *, allow_insecure_http_for_tests: bool = False) -> str:
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme == "https" and parsed.netloc:
        return cleaned
    if (
        allow_insecure_http_for_tests
        and parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost"}
    ):
        return cleaned
    raise UpdateError(
        "O endereço do servidor de releases precisa usar HTTPS.",
        step="check",
        hint="Corrija ORIN_RELEASE_BASE_URL para usar https://.",
    )


def default_base_url(*, allow_insecure_http_for_tests: bool = False) -> str:
    # Overridable purely so tests and local release rehearsals can point the
    # whole flow (manifest and origin pin together) at another server.
    raw = os.environ.get("ORIN_RELEASE_BASE_URL", f"https://github.com/{default_repository()}/releases")
    return _validate_base_url(raw, allow_insecure_http_for_tests=allow_insecure_http_for_tests)


def current_platform() -> str:
    return "windows-x64" if os.name == "nt" else "linux-x64"


def runtime_relative_path(system: str | None = None) -> Path:
    system = system or current_platform()
    return Path("resources") / "runtime" / ("orin.exe" if system.startswith("windows") else "orin")


class Updater:
    def __init__(
        self,
        *,
        versions_root: Path,
        current_version: str,
        emit: Emit | None = None,
        base_url: str | None = None,
        platform: str | None = None,
        opener: Opener | None = None,
        before_activate: Callable[[], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        signing_keys: Sequence[ReleasePublicKey] = RELEASE_SIGNING_PUBLIC_KEYS,
        require_signature: bool = True,
        allow_insecure_http_for_tests: bool = False,
    ) -> None:
        self.root = versions_root
        self.current_version = current_version
        self._emit = emit or (lambda event: None)
        self._allow_insecure_http_for_tests = bool(allow_insecure_http_for_tests)
        self._base_url = _validate_base_url(
            base_url if base_url is not None else default_base_url(allow_insecure_http_for_tests=self._allow_insecure_http_for_tests),
            allow_insecure_http_for_tests=self._allow_insecure_http_for_tests,
        )
        self._platform = platform or current_platform()
        self._open = opener or urlopen
        self._before_activate = before_activate
        self._sleep = sleep
        self._clock = clock
        self._started = clock()
        self._signing_keys: tuple[ReleasePublicKey, ...] = tuple(signing_keys)
        self._require_signature = bool(require_signature)

    # -- public ---------------------------------------------------------

    def check(self, requested: str = "latest") -> Release:
        """Fetch and validate the manifest. Changes nothing on disk."""
        self._step("check", "start")
        release = self._fetch_release(requested)
        self._step("check", "done", detail=f"versão {release.version}")
        return release

    def check_manifest(self, requested: str = "latest") -> dict[str, Any]:
        """Fetch and verify the Ed25519-signed release.json manifest without parsing a single platform."""
        return self._fetch_manifest_dict(requested)

    def run(self, requested: str = "latest", *, force: bool = False, check_only: bool = False) -> UpdateResult:
        """Prepare and immediately activate (``orin update`` in a terminal)."""
        if check_only:
            self._started = self._clock()
            release = self.check(requested)
            newer = version_key(release.version) > version_key(self.current_version)
            return self._result("available" if newer else "up_to_date", release)
        prepared = self.prepare(requested, force=force)
        if prepared.status != "ready":
            return prepared
        applied = self.apply_prepared()
        return UpdateResult(
            applied.status, applied.previous_version, applied.version, applied.release_url, applied.notes,
            prepared.downloaded_bytes, self._clock() - self._started,
        )

    def prepare(self, requested: str = "latest", *, force: bool = False) -> UpdateResult:
        """Download, verify, extract and test a release, then leave it ready to activate.

        Nothing the running installation uses is touched, so this can run in the
        background of a live Orin. The result is ``<version>.ready`` plus
        ``prepared.json``; ``apply_prepared`` turns it into the active version.
        """
        self._started = self._clock()
        release = self.check(requested)
        if release.version == self.current_version and not force:
            return self._result("up_to_date", release)
        if release.version == self.active_version():
            if not force:
                return self._result("up_to_date", release)
            raise UpdateError(
                f"A versão {release.version} é a que está ativa agora e não pode ser reinstalada por cima de si mesma.",
                step="check", hint="Instale outra versão ou aguarde a próxima release.",
            )

        self.root.mkdir(parents=True, exist_ok=True)
        ready = self.root / f"{release.version}{READY_SUFFIX}"
        if self._ready_matches(release):
            # Downloaded and verified earlier (e.g. by the app, minutes ago).
            for name, _ in STEPS[1:5]:
                self._step(name, "done", detail="já preparada")
            return self._result("ready", release)
        staging = self.root / f"{release.version}.staging"
        archive = self.root / f".download-{release.version}-{os.getpid()}"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(ready, ignore_errors=True)
        self._clear_prepared()
        try:
            size = self._download(release, archive)
            self._extract(archive, staging)
            self._validate(release, staging)
            os.replace(staging, ready)
            self._write_prepared(release)
        finally:
            archive.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)
        return self._result("ready", release, downloaded_bytes=size)

    def prepared_release(self) -> Release | None:
        """The release waiting to be activated, if one is on disk and still intact."""
        try:
            data = json.loads((self.root / PREPARED_FILE).read_text(encoding="utf-8"))
            release = Release(str(data["version"]), "", str(data["sha256"]), data.get("release_url"), data.get("notes"))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if SEMVER.fullmatch(release.version) is None or not (self.root / f"{release.version}{READY_SUFFIX}").is_dir():
            return None
        if version_key(release.version) <= version_key(self.active_version() or self.current_version):
            return None
        return release

    def reconcile(self) -> None:
        """Clean up prepared/state artifacts after an apply interrupted mid-switch."""
        active = self.active_version()
        if active is None:
            return
        cleared_prepared = False
        prepared_path = self.root / PREPARED_FILE
        if prepared_path.is_file():
            try:
                data = json.loads(prepared_path.read_text(encoding="utf-8"))
                prepared_version = str(data.get("version") or "")
            except (OSError, ValueError, TypeError, AttributeError):
                prepared_version = ""
            if SEMVER.fullmatch(prepared_version) and version_key(active) >= version_key(prepared_version):
                self._clear_prepared()
                cleared_prepared = True
        state = self._read_state()
        recorded_current = state.get("current")
        last_attempt = state.get("last_attempt")
        stale_failed_attempt = (
            isinstance(last_attempt, dict)
            and last_attempt.get("status") == "failed"
            and isinstance(last_attempt.get("version"), str)
            and bool(SEMVER.fullmatch(last_attempt["version"]))
            and version_key(active) >= version_key(last_attempt["version"])
        )
        if (recorded_current != active and (recorded_current is not None or cleared_prepared)) or stale_failed_attempt:
            if recorded_current != active and isinstance(recorded_current, str) and SEMVER.fullmatch(recorded_current):
                previous: str | None = recorded_current
            else:
                existing_prev = state.get("previous")
                previous = existing_prev if isinstance(existing_prev, str) and SEMVER.fullmatch(existing_prev) else None
            preserved_rolled_back = (
                isinstance(last_attempt, dict)
                and last_attempt.get("status") == "rolled_back"
                and last_attempt.get("restored") == active
            )
            self._write_state(
                previous=previous,
                current=active,
                attempt=last_attempt if preserved_rolled_back else {"status": "updated", "version": active},
            )

    def apply_prepared(self) -> UpdateResult:
        """Activate the prepared release (stops the running Orin first, via ``before_activate``)."""
        self._started = self._clock()
        release = self.prepared_release()
        if release is None:
            raise UpdateError("Não há uma atualização preparada para instalar.", step="activate", hint="Rode `orin update` para baixar a versão mais recente.")
        ready = self.root / f"{release.version}{READY_SUFFIX}"
        try:
            validate_started = self._clock()
            try:
                self._run_version_check(ready / runtime_relative_path(self._platform), release.version, step="validate")
            except BaseException as error:
                _log.error("step=validate outcome=failed duration=%.3fs error=%s", self._clock() - validate_started, error)
                raise
            _log.info("step=validate outcome=ok duration=%.3fs", self._clock() - validate_started)
            self._activate(release, ready, self.root / release.version)
        except UpdateError as error:
            if not error.rolled_back:
                self.record_failure(release.version, error.message)
            raise
        except Exception as error:
            self.record_failure(release.version, f"Erro inesperado ao ativar a versão {release.version} ({type(error).__name__}).")
            raise
        finally:
            # ``_activate`` consumes the ready directory (a rename). If it is still
            # there, activation never started (e.g. the running Orin could not be
            # stopped) and the downloaded update stays available for a retry.
            if not ready.exists():
                self._clear_prepared()
        return self._result("updated", release)

    def record_failure(self, version: str, message: str) -> None:
        state = self._read_state()
        active = self.active_version() or self.current_version
        previous = state.get("previous") if isinstance(state.get("previous"), str) else None
        self._write_state(
            previous=previous,
            current=active,
            attempt={"status": "failed", "version": version, "message": message},
        )

    def last_attempt(self) -> dict[str, Any] | None:
        attempt = self._read_state().get("last_attempt")
        return attempt if isinstance(attempt, dict) else None

    def active_version(self) -> str | None:
        link = self.root / "current"
        if not os.path.lexists(link):
            return None
        name = Path(os.path.realpath(link)).name
        return name if SEMVER.fullmatch(name) else None

    def previous_version(self) -> str | None:
        state = self._read_state()
        previous = state.get("previous")
        if isinstance(previous, str) and SEMVER.fullmatch(previous) and (self.root / previous).is_dir():
            return previous
        return None

    def rollback(
        self,
        *,
        restore_db: bool = False,
        confirm_restore: bool = False,
        db_path: Path | None = None,
        lock_check: Callable[[], bool] | None = None,
    ) -> UpdateResult:
        """Point ``current`` back at the version the last update replaced.

        When the local SQLite database schema has advanced past the target
        version's recorded Alembic revision, requires ``restore_db=True`` and
        ``confirm_restore=True`` (D-02). Always validates the snapshot and runs
        ``_smoke(target)`` **before** stopping the active instance or touching
        ``orin.db``.
        """
        from agentos.launcher.db_backup import (
            DatabaseBackupError,
            current_alembic_revision,
            find_matching_backup,
            restore_verified_backup,
            revert_pre_restore,
            verify_sqlite_integrity,
        )

        active = self.active_version()
        previous = self.previous_version()
        if previous is None or previous == active:
            raise UpdateError("Não há uma versão anterior guardada para voltar.", step="activate")

        state = self._read_state()
        version_revisions = state.get("version_revisions") if isinstance(state.get("version_revisions"), dict) else {}
        target_revision = version_revisions.get(previous) if isinstance(version_revisions.get(previous), str) else None
        current_revision = current_alembic_revision(db_path) if (db_path is not None and db_path.is_file()) else None
        schema_diverged = bool(target_revision and current_revision and current_revision != target_revision)

        snapshot_info = (
            find_matching_backup(db_path, target_revision=target_revision, target_version=previous)
            if (db_path is not None and db_path.is_file())
            else None
        )
        snapshot_path: Path | None = snapshot_info["path"] if snapshot_info is not None else None

        if schema_diverged and not restore_db:
            snap_hint = (
                f" Snapshot disponível: {snapshot_info['name']} ({snapshot_info.get('created_at', 'data desconhecida')})."
                if snapshot_info is not None
                else " Nenhum snapshot compatível foi encontrado na pasta backups/."
            )
            raise UpdateError(
                f"O banco de dados local avançou para a revisão {current_revision}, incompatível com a versão {previous} "
                f"(revisão {target_revision}).{snap_hint} "
                "Para voltar também o banco de dados, execute `orin update --rollback --restore-db` "
                "(ATENÇÃO: dados e conversas criados após a migração serão perdidos).",
                step="activate",
                hint="Execute `orin update --rollback --restore-db` apenas se aceitar descartar dados posteriores à migração.",
            )

        if restore_db:
            if not confirm_restore:
                raise UpdateError(
                    "Restaurar o banco de dados durante o rollback descarta dados criados após a migração e exige confirmação explícita.",
                    step="activate",
                    hint="Confirme interativamente ou passe `--yes` junto com `--restore-db`.",
                )
            if db_path is None or snapshot_path is None:
                raise UpdateError(
                    "Não há backup verificado do banco disponível para restaurar neste rollback.",
                    step="activate",
                )
            try:
                verify_sqlite_integrity(snapshot_path)
            except DatabaseBackupError as exc:
                raise UpdateError(str(exc), step="activate") from exc

        self._step("activate", "start", label=f"Voltando para a versão {previous}")
        target = self.root / previous
        # 1. Smoke-test target binary FIRST while orin.db and running instance are still untouched.
        self._smoke(target)
        # 2. Only after smoke passes, stop the running instance and verify InstanceLock is free.
        if self._before_activate is not None:
            self._before_activate()
        if lock_check is not None and lock_check():
            raise UpdateError(
                "Ainda existe uma instância ativa do Orin usando o banco de dados (InstanceLock ativo).",
                step="activate",
                hint="Encerre o Orin completamente (`orin stop`) antes de restaurar o banco.",
            )

        # 3. Restore snapshot keeping orin.db.pre-restore until point_current succeeds.
        pre_restore: Path | None = None
        if restore_db and db_path is not None and snapshot_path is not None:
            try:
                pre_restore = restore_verified_backup(db_path, snapshot_path, keep_pre_restore=True)
            except DatabaseBackupError as exc:
                raise UpdateError(str(exc), step="activate") from exc
        try:
            point_current(self.root, target)
        except Exception:
            if pre_restore is not None and db_path is not None:
                try:
                    revert_pre_restore(db_path, pre_restore)
                except OSError:
                    pass
            raise
        if pre_restore is not None:
            from agentos.launcher.db_backup import cleanup_pre_restore

            cleanup_pre_restore(pre_restore)

        self._write_state(previous=active, current=previous)
        self._step("activate", "done", label=f"Voltou para a versão {previous}")
        return UpdateResult("rolled_back", active or self.current_version, previous, seconds=self._clock() - self._started)

    # -- steps ----------------------------------------------------------

    def _fetch_manifest_dict(self, requested: str) -> dict[str, Any]:
        if requested == "latest":
            asset = "latest/download/release.json"
        else:
            normalized = requested.strip().lstrip("v")
            if SEMVER.fullmatch(normalized) is None:
                raise UpdateError("A versão precisa ter o formato 1.2.3.", step="check")
            asset = f"download/v{normalized}/release.json"
        manifest_url = f"{self._base_url}/{asset}"
        body = self._get_bytes(manifest_url, step="check", what="a lista de versões")
        if self._require_signature:
            try:
                sig_body = self._get_bytes(f"{manifest_url}.sig", step="check", what="a assinatura da lista de versões")
            except UpdateError as exc:
                raise UpdateError(
                    "A assinatura criptográfica Ed25519 do manifesto está ausente ou inacessível.",
                    step="check",
                    hint=exc.hint,
                ) from None
            try:
                verify_signature_bytes(body, sig_body, public_keys=self._signing_keys)
            except SignatureVerificationError as exc:
                raise UpdateError(
                    f"A assinatura criptográfica Ed25519 do manifesto é inválida ({exc}).",
                    step="check",
                    hint="Nada foi instalado. Verifique se a release oficial foi assinada corretamente.",
                ) from None
        try:
            manifest = json.loads(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise UpdateError("A lista de versões publicada está corrompida.", step="check", hint="Tente de novo em alguns minutos.") from None
        if not isinstance(manifest, dict):
            raise UpdateError("A lista de versões publicada não tem o formato esperado.", step="check")
        return manifest

    def _fetch_release(self, requested: str) -> Release:
        return self._release_from(self._fetch_manifest_dict(requested))

    def _validate_release_download_url(self, candidate: str, *, label: str) -> str:
        parsed = urlparse(candidate)
        if not self._allow_insecure_http_for_tests and parsed.scheme != "https":
            raise UpdateError(f"O endereço de {label} precisa usar HTTPS.", step="check")
        if not candidate.startswith(f"{self._base_url}/download/"):
            raise UpdateError(f"O endereço de {label} não pertence à release oficial do Orin.", step="check")
        return candidate

    def _release_from(self, manifest: Any) -> Release:
        if not isinstance(manifest, dict):
            raise UpdateError("A lista de versões publicada não tem o formato esperado.", step="check")
        version = str(manifest.get("version") or "")
        if SEMVER.fullmatch(version) is None:
            raise UpdateError("A lista de versões publicada traz uma versão inválida.", step="check")
        source: Any = manifest
        if self._platform != "windows-x64":
            platforms = manifest.get("platforms")
            source = platforms.get(self._platform) if isinstance(platforms, dict) else None
        if not isinstance(source, dict) or not source.get("archive_url") or not source.get("archive_sha256"):
            raise UpdateError(f"A versão {version} ainda não tem um pacote para este sistema ({self._platform}).", step="check")
        url, digest = str(source["archive_url"]), str(source["archive_sha256"])
        self._validate_release_download_url(url, label="o pacote")
        sig_url_raw = source.get("archive_sig_url")
        sig_url = str(sig_url_raw) if isinstance(sig_url_raw, str) and sig_url_raw.strip() else f"{url}.sig"
        self._validate_release_download_url(sig_url, label="a assinatura do pacote")
        if re.fullmatch(r"[A-Fa-f0-9]{64}", digest) is None:
            raise UpdateError("A lista de versões traz um hash SHA-256 inválido.", step="check")
        release_url = manifest.get("release_url")
        notes = manifest.get("notes")
        return Release(
            version,
            url,
            digest.lower(),
            release_url if isinstance(release_url, str) else None,
            notes if isinstance(notes, str) else None,
            archive_sig_url=sig_url,
        )

    def _download(self, release: Release, destination: Path) -> int:
        label = f"Baixando a versão {release.version}"
        last_error: UpdateError | None = None
        for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
            self._step("download", "start", label=label if attempt == 1 else f"{label} (nova tentativa)")
            try:
                digest, size = self._stream_to(release.archive_url, destination, label)
            except UpdateError as error:
                last_error = error
                destination.unlink(missing_ok=True)
                if attempt < DOWNLOAD_ATTEMPTS:
                    self._sleep(2.0)
                continue
            self._step("download", "done", label=f"Baixado ({_megabytes(size)})")
            self._step("verify", "start")
            if digest != release.archive_sha256:
                destination.unlink(missing_ok=True)
                raise UpdateError(
                    "O arquivo baixado não confere com o hash SHA-256 publicado e foi descartado.",
                    step="verify", hint="Nada foi instalado. Tente de novo; se persistir, a conexão pode estar corrompendo o download.",
                )
            if self._require_signature:
                sig_url = release.archive_sig_url or f"{release.archive_url}.sig"
                try:
                    sig_bytes = self._get_bytes(sig_url, step="verify", what="a assinatura do pacote")
                except UpdateError:
                    destination.unlink(missing_ok=True)
                    raise UpdateError(
                        "A assinatura criptográfica Ed25519 do pacote é inválida ou ausente.",
                        step="verify",
                        hint="Nada foi instalado.",
                    ) from None
                archive_name = PurePosixPath(urlparse(release.archive_url).path).name
                try:
                    payload = archive_signing_payload(archive_name, digest)
                    verify_signature_bytes(payload, sig_bytes, public_keys=self._signing_keys)
                except (ValueError, SignatureVerificationError) as exc:
                    destination.unlink(missing_ok=True)
                    raise UpdateError(
                        f"A assinatura criptográfica Ed25519 do pacote é inválida ({exc}).",
                        step="verify",
                        hint="Nada foi instalado. O pacote foi descartado.",
                    ) from None
            self._step("verify", "done", label="Integridade confirmada")
            return size
        assert last_error is not None
        raise last_error

    def _stream_to(self, url: str, destination: Path, label: str) -> tuple[str, int]:
        hasher = hashlib.sha256()
        done = 0
        started = self._clock()
        last_emit = 0.0
        try:
            with self._open(_request(url), timeout=NETWORK_TIMEOUT) as response, destination.open("wb") as out:
                header = response.headers.get("Content-Length") if getattr(response, "headers", None) else None
                total = int(header) if header and header.isdigit() else None
                if total is not None:
                    self._require_space(total)
                while chunk := response.read(CHUNK):
                    out.write(chunk)
                    hasher.update(chunk)
                    done += len(chunk)
                    now = self._clock()
                    if now - last_emit >= 0.1 or (total is not None and done >= total):
                        last_emit = now
                        elapsed = max(now - started, 1e-6)
                        self._emit(UpdateEvent(
                            "progress", "download", 1, len(STEPS), label,
                            progress=(done / total) if total else None, bytes_done=done, bytes_total=total, speed=done / elapsed,
                        ))
        except HTTPError as error:
            raise UpdateError(_http_message(error.code, "o pacote"), step="download") from None
        except (URLError, TimeoutError, ConnectionError) as error:
            raise UpdateError("A conexão caiu durante o download.", step="download", hint=_network_hint(error)) from None
        except OSError as error:
            raise _disk_error(error, "download") from None
        if total is not None and done != total:
            raise UpdateError("O download terminou antes do fim do arquivo.", step="download", hint="Verifique sua conexão e tente de novo.")
        return hasher.hexdigest(), done

    def _extract(self, archive: Path, staging: Path) -> None:
        self._step("extract", "start")
        try:
            staging.mkdir(parents=True)
            with _open_archive(archive) as bundle:
                members = list(_safe_members(bundle))
                for index, extract_one in enumerate(members, start=1):
                    extract_one(staging)
                    if index % 50 == 0 or index == len(members):
                        self._emit(UpdateEvent("progress", "extract", 3, len(STEPS), "Extraindo os arquivos", progress=index / len(members)))
        except UpdateError:
            raise
        except (zipfile.BadZipFile, tarfile.TarError, EOFError):
            raise UpdateError("O pacote baixado está corrompido e não pôde ser aberto.", step="extract", hint="Tente de novo.") from None
        except OSError as error:
            raise _disk_error(error, "extract") from None
        self._step("extract", "done")

    def _validate(self, release: Release, staging: Path) -> None:
        self._step("validate", "start")
        runtime = staging / runtime_relative_path(self._platform)
        desktop_name = "Orin Desktop.exe" if self._platform.startswith("windows") else "Orin Desktop"
        if not runtime.is_file() or not (staging / desktop_name).is_file():
            raise UpdateError("O pacote não contém o programa do Orin. Nada foi instalado.", step="validate", hint="Tente de novo; se persistir, avise a equipe.")
        if os.name != "nt":
            for executable in (runtime, staging / desktop_name):
                executable.chmod(executable.stat().st_mode | 0o111)
        self._run_version_check(runtime, release.version, step="validate")
        self._step("validate", "done", label="A nova versão responde corretamente")

    def _activate(self, release: Release, staging: Path, target: Path) -> None:
        stop_started = self._clock()
        if self._before_activate is not None:
            try:
                self._before_activate()
            except BaseException as error:
                _log.error("step=stop outcome=failed duration=%.3fs error=%s", self._clock() - stop_started, error)
                raise
        _log.info("step=stop outcome=ok duration=%.3fs", self._clock() - stop_started)
        self._step("activate", "start", label=f"Ativando a versão {release.version}")
        previous = self.active_version()
        previous_target = (self.root / previous) if previous else None
        activate_started = self._clock()
        if target.exists():
            # A leftover from an interrupted run or an earlier rollback; the
            # staged copy was just verified, so it supersedes it.
            shutil.rmtree(target, ignore_errors=True)
            if target.exists():
                _log.error("step=activate outcome=failed duration=%.3fs error=target directory still exists", self._clock() - activate_started)
                raise UpdateError(f"Não foi possível substituir a pasta da versão {release.version}.", step="activate", hint="Feche o Orin por completo e tente de novo.")
        last_replace_error: OSError | None = None
        for attempt in range(1, 6):
            try:
                os.replace(staging, target)
                last_replace_error = None
                break
            except PermissionError as error:
                last_replace_error = error
                if attempt < 5:
                    self._sleep(0.2 * attempt)
            except OSError as error:
                last_replace_error = error
                break
        if last_replace_error is not None:
            _log.error("step=activate outcome=failed duration=%.3fs error=%s", self._clock() - activate_started, last_replace_error)
            raise UpdateError(
                f"Não foi possível ativar a versão {release.version}: não foi possível trocar a pasta da instalação (um arquivo pode estar em uso).",
                step="activate",
                hint="Feche o Orin por completo e tente de novo.",
            ) from None
        try:
            try:
                point_current(self.root, target)
            except BaseException as error:
                _log.error("step=activate outcome=failed duration=%.3fs error=%s", self._clock() - activate_started, error)
                raise
            _log.info("step=activate outcome=ok duration=%.3fs", self._clock() - activate_started)
            smoke_started = self._clock()
            try:
                self._smoke(target, expected=release.version)
            except BaseException as error:
                _log.error("step=smoke outcome=failed duration=%.3fs error=%s", self._clock() - smoke_started, error)
                raise
            _log.info("step=smoke outcome=ok duration=%.3fs", self._clock() - smoke_started)
        except BaseException as error:
            restored = self._restore(previous_target)
            shutil.rmtree(target, ignore_errors=True)
            reason = error.message if isinstance(error, UpdateError) else "a nova versão não iniciou depois de ativada"
            self._write_state(attempt={"status": "rolled_back", "version": release.version, "restored": previous, "message": reason})
            if restored or previous_target is None:
                self._emit(UpdateEvent("rolled_back", "activate", 5, len(STEPS), "Voltando à versão anterior", detail=reason))
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            raise UpdateError(
                f"A versão {release.version} não passou no teste final ({reason}).",
                step="activate", rolled_back=restored,
                hint=(f"A versão {previous} foi restaurada e continua funcionando. Nada foi perdido." if restored else None),
            ) from None
        self._write_state(previous=previous, current=release.version, attempt={"status": "updated", "version": release.version})
        self._step("activate", "done", label=f"Versão {release.version} ativa")

    # -- helpers --------------------------------------------------------

    def _restore(self, previous_target: Path | None) -> bool:
        if previous_target is None or not previous_target.is_dir():
            return False
        try:
            point_current(self.root, previous_target)
            return True
        except OSError:
            return False

    def _smoke(self, version_dir: Path, expected: str | None = None) -> None:
        runtime = version_dir / runtime_relative_path(self._platform)
        # Through ``current`` when it already points here: that is the exact
        # path the shim and the desktop shortcut will launch.
        via_current = self.root / "current" / runtime_relative_path(self._platform)
        candidate = via_current if os.path.realpath(self.root / "current") == os.path.realpath(version_dir) else runtime
        self._run_version_check(candidate, expected or version_dir.name, step="activate")
        self._run_backend_self_check(candidate, step="activate")

    def _run_backend_self_check(self, runtime: Path, *, step: str) -> None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        with tempfile.TemporaryDirectory(prefix="orin-smoke-") as tmp:
            root = Path(tmp)
            env = dict(os.environ)
            env.pop("DATABASE_URL", None)
            env["ORIN_HOME"] = str(root)
            env["ORIN_DATA_DIR"] = str(root / "data")
            env["ORIN_CONFIG_DIR"] = str(root / "config")
            env["ORIN_LOGS_DIR"] = str(root / "logs")
            env["ORIN_CACHE_DIR"] = str(root / "cache")
            env["ORIN_RUN_DIR"] = str(root / "run")
            try:
                result = subprocess.run(
                    [str(runtime), "internal-service", "backend", "--self-check"],
                    capture_output=True,
                    text=True,
                    timeout=SELF_CHECK_SMOKE_TIMEOUT,
                    stdin=subprocess.DEVNULL,
                    env=env,
                    creationflags=creationflags,
                )
            except subprocess.TimeoutExpired:
                raise UpdateError("O teste interno do backend não respondeu a tempo.", step=step) from None
            except OSError as error:
                raise UpdateError(
                    f"Não foi possível executar o teste interno do backend ({type(error).__name__}).",
                    step=step,
                ) from None
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()[:240]
                raise UpdateError(
                    f"O teste interno do backend falhou na nova versão{f' ({detail})' if detail else ''}.",
                    step=step,
                )

    def _run_version_check(self, runtime: Path, version: str, *, step: str) -> None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            result = subprocess.run([str(runtime), "--version"], capture_output=True, text=True, timeout=SMOKE_TIMEOUT, stdin=subprocess.DEVNULL, creationflags=creationflags)
        except subprocess.TimeoutExpired:
            raise UpdateError("A nova versão não respondeu a tempo.", step=step) from None
        except OSError as error:
            raise UpdateError(f"A nova versão não pôde ser executada ({type(error).__name__}).", step=step) from None
        if result.returncode != 0 or f"orin {version}" not in result.stdout:
            raise UpdateError("A nova versão respondeu de forma inesperada.", step=step)

    def _get_bytes(self, url: str, *, step: str, what: str) -> bytes:
        failure: UpdateError | None = None
        for attempt in range(1, MANIFEST_ATTEMPTS + 1):
            try:
                with self._open(_request(url), timeout=NETWORK_TIMEOUT) as response:
                    return response.read()
            except HTTPError as error:
                # A missing release is an answer, not a flaky network: retrying cannot change it.
                raise UpdateError(_http_message(error.code, what), step=step) from None
            except (URLError, TimeoutError, ConnectionError) as error:
                failure = UpdateError(f"Não consegui buscar {what}: sem conexão com o servidor de releases.", step=step, hint=_network_hint(error))
                if attempt < MANIFEST_ATTEMPTS:
                    self._sleep(1.5 * attempt)
        assert failure is not None
        raise failure

    def _require_space(self, archive_bytes: int) -> None:
        # The archive, its extracted copy, and headroom for the swap.
        needed = archive_bytes * 4
        free = shutil.disk_usage(self.root).free
        if free < needed:
            raise UpdateError(
                f"Falta espaço em disco: preciso de cerca de {_megabytes(needed)} livres e há {_megabytes(free)}.",
                step="download", hint="Libere espaço (ou apague versões antigas em Configurações > Sobre) e tente de novo.",
            )

    def _step(self, step: str, phase: str, *, label: str | None = None, detail: str | None = None) -> None:
        names = [name for name, _ in STEPS]
        index = names.index(step)
        self._emit(UpdateEvent(phase, step, index, len(STEPS), label or STEPS[index][1], detail=detail))

    def _ready_matches(self, release: Release) -> bool:
        found = self.prepared_release()
        return found is not None and found.version == release.version and found.archive_sha256 == release.archive_sha256

    def _write_prepared(self, release: Release) -> None:
        payload = {"version": release.version, "sha256": release.archive_sha256, "release_url": release.release_url, "notes": release.notes}
        temporary = self.root / f".{PREPARED_FILE}.{os.getpid()}"
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temporary, self.root / PREPARED_FILE)

    def _clear_prepared(self) -> None:
        (self.root / PREPARED_FILE).unlink(missing_ok=True)

    def _read_state(self) -> dict[str, Any]:
        try:
            data = json.loads((self.root / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_state(
        self,
        *,
        previous: str | None = None,
        current: str | None = None,
        attempt: dict[str, Any] | None = None,
        version_revisions: dict[str, str] | None = None,
    ) -> None:
        state_started = self._clock()
        payload = self._read_state()
        if current is not None:
            payload.update({"previous": previous, "current": current})
        if version_revisions:
            existing_revs = payload.get("version_revisions")
            merged = dict(existing_revs) if isinstance(existing_revs, dict) else {}
            merged.update(version_revisions)
            payload["version_revisions"] = merged
        if attempt is not None:
            payload["last_attempt"] = {**attempt, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        payload["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        temporary = self.root / f".{STATE_FILE}.{os.getpid()}"
        try:
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, self.root / STATE_FILE)
            _log.info("step=state outcome=ok duration=%.3fs", self._clock() - state_started)
        except OSError as error:
            _log.warning("step=state outcome=failed duration=%.3fs error=%s", self._clock() - state_started, error)
            temporary.unlink(missing_ok=True)

    def _result(self, status: str, release: Release, *, downloaded_bytes: int = 0) -> UpdateResult:
        return UpdateResult(
            status, self.current_version, release.version, release.release_url, release.notes,
            downloaded_bytes, self._clock() - self._started,
        )


def point_current(root: Path, target: Path) -> None:
    """Repoint ``<root>/current`` at ``target``.

    A symlink swap on POSIX (atomic: build the new link, rename over the old). A
    junction on Windows, where a directory link cannot be renamed over, so the
    old one is removed first; callers restore the previous target on failure.
    """
    link = root / "current"
    if os.name == "nt":
        import _winapi  # type: ignore[import-not-found]

        if os.path.lexists(link):
            os.rmdir(link)
        _winapi.CreateJunction(str(target), str(link))
        return
    temporary = root / f".current.{os.getpid()}"
    if os.path.lexists(temporary):
        temporary.unlink()
    os.symlink(target, temporary)
    os.replace(temporary, link)


def _request(url: str) -> Request:
    return Request(url, headers={"User-Agent": "Orin-updater", "Accept": "*/*"})


def _open_archive(archive: Path) -> zipfile.ZipFile | tarfile.TarFile:
    return zipfile.ZipFile(archive) if zipfile.is_zipfile(archive) else tarfile.open(archive, "r:*")


def _safe_members(bundle: zipfile.ZipFile | tarfile.TarFile) -> Iterator[Callable[[Path], None]]:
    """One extraction callable per member, refusing anything that escapes the destination."""
    if isinstance(bundle, zipfile.ZipFile):
        for info in bundle.infolist():
            yield _guarded(info.filename, lambda destination, info=info: bundle.extract(info, destination))
        return
    for member in bundle.getmembers():
        if member.issym() or member.islnk():
            # The runtime ships no links; refusing them closes the classic
            # "link out of the tree, then write through it" archive attack.
            raise UpdateError("O pacote contém um atalho não permitido e foi recusado.", step="extract")
        if not (member.isfile() or member.isdir()):
            continue
        yield _guarded(member.name, lambda destination, member=member: bundle.extract(member, destination, filter="data"))


def _guarded(name: str, extract: Callable[[Path], None]) -> Callable[[Path], None]:
    def run(destination: Path) -> None:
        resolved = (destination / name).resolve()
        if os.path.isabs(name) or not resolved.is_relative_to(destination.resolve()):
            raise UpdateError("O pacote contém um caminho inseguro e foi recusado.", step="extract")
        extract(destination)
    return run


def _megabytes(value: float) -> str:
    return f"{value / 1_048_576:.1f} MB".replace(".", ",")


def _http_message(code: int, what: str) -> str:
    if code == 404:
        return f"Não encontrei {what} publicado. Talvez essa versão ainda não exista."
    if code in (403, 429):
        return f"O servidor recusou o pedido por excesso de acessos ({code}). Aguarde alguns minutos."
    return f"O servidor respondeu com erro {code} ao buscar {what}."


def _network_hint(error: BaseException) -> str:
    return "Verifique sua conexão com a internet (e proxy/firewall) e tente de novo."


def _disk_error(error: OSError, step: str) -> UpdateError:
    if error.errno == errno.ENOSPC:
        return UpdateError("O disco ficou sem espaço durante a atualização.", step=step, hint="Libere espaço e tente de novo. Nada foi alterado.")
    if error.errno in (errno.EACCES, errno.EPERM):
        return UpdateError("Sem permissão para gravar na pasta do Orin.", step=step, hint="Feche o Orin por completo (e antivírus que bloqueie a pasta) e tente de novo.")
    return UpdateError(f"Erro ao gravar arquivos ({type(error).__name__}).", step=step, hint="Tente de novo.")


__all__ = [
    "Release", "STEPS", "UpdateError", "UpdateEvent", "UpdateResult", "Updater", "current_platform",
    "default_base_url", "point_current", "runtime_relative_path", "version_key",
]
