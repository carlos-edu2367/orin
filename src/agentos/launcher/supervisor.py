"""The startup plan, and the supervision that follows it.

Startup is a sequence of steps, each of which starts something and then waits for
evidence that it works. A step that fails takes down everything the steps before
it started, in reverse, before the launcher exits — a half-running Orin is worse
than one that did not start, because the user cannot tell which half they have.

The browser opens after the last step, never before, because the last step is the
one that proves the interface is actually being served.
"""

from __future__ import annotations

import logging
import signal
import threading
import webbrowser
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep

from agentos.installation import OrinPaths, RuntimeProfile
from agentos.installation.api_token import ApiTokenError, issue_api_token, revoke_api_token
from agentos.installation.layout import migrate_data_layout
from agentos.omniroute import OmniRouteRuntimeSettingsStore
from agentos.provider_catalog.omniroute import DEFAULT_OMNIROUTE_BASE_URL

from .environment import RuntimeEnvironment, load_environment
from .desktop import DesktopProcess, DesktopUnavailable, launch_desktop
from .desktop_status import DesktopStatusWriter
from .ports import PortChoice, select_port
from .probes import ProbeResult, frontend_probe, heartbeat_probe, http_probe, readyz_probe, wait_until
from .processes import ProcessGroup, SupervisedProcess, child_environment
from .services import apply_migrations, ensure_datastores
from .state import (
    InstanceLock,
    InstanceState,
    clear_state,
    clear_stop_request,
    request_stop,
    stop_requested,
    write_state,
)
from .ui import Console

BACKEND_READY_TIMEOUT = 60.0
WORKERS_READY_TIMEOUT = 60.0
BACKEND_WATCHDOG_INTERVAL = 5.0
BACKEND_WATCHDOG_TIMEOUT = 3.0
BACKEND_WATCHDOG_FAILURE_THRESHOLD = 3
WORKER_WATCHDOG_INTERVAL = 15.0
WORKER_WATCHDOG_FAILURE_THRESHOLD = 3
WORKER_HEARTBEAT_MAX_AGE = timedelta(seconds=35)
SERVICE_RESTART_MAX_ATTEMPTS = 3
SERVICE_RESTART_WINDOW = 120.0
# Short on purpose. A cold OmniRoute can take minutes to serve its first
# request, and Orin does not need it to work — so the launcher gives it a
# moment to appear and then gets out of the way, watching for it in the
# background instead of making the user wait.
OMNIROUTE_GRACE = 8.0
OMNIROUTE_WATCH_INTERVAL = 5.0
OMNIROUTE_WATCH_WINDOW = 300.0
FRONTEND_READY_TIMEOUT = 20.0


class StartupFailed(RuntimeError):
    """A startup step failed; the message is written for the person reading it."""


class StartupCancelled(StartupFailed):
    """The desktop window asked the launcher to stop while it was starting."""


@dataclass(frozen=True, slots=True)
class LaunchOptions:
    port: int | None = None
    explicit_port: bool = False
    open_browser: bool = True
    verbose: bool = False
    desktop: bool = False
    background: bool = False
    desktop_devtools: bool = False
    desktop_reuse: bool = False


@dataclass
class Supervisor:
    paths: OrinPaths
    profile: RuntimeProfile
    console: Console
    options: LaunchOptions = field(default_factory=LaunchOptions)
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("orin.launcher"))

    group: ProcessGroup = field(default_factory=ProcessGroup, init=False)
    children: list[SupervisedProcess] = field(default_factory=list, init=False)
    environment: RuntimeEnvironment | None = field(default=None, init=False)
    choice: PortChoice | None = field(default=None, init=False)
    omniroute_expected: bool = field(default=False, init=False)
    omniroute_ready: bool = field(default=False, init=False)
    _omniroute_next_check: float = field(default=0.0, init=False)
    _omniroute_deadline: float = field(default=0.0, init=False)
    _backend_next_health_check: float = field(default=0.0, init=False)
    _backend_health_failures: int = field(default=0, init=False)
    _worker_next_heartbeat_check: float = field(default=0.0, init=False)
    _worker_heartbeat_failures: dict[str, int] = field(default_factory=dict, init=False)
    _terminal_error_published: bool = field(default=False, init=False)
    _restart_history: dict[str, list[float]] = field(default_factory=dict, init=False)
    _stop: threading.Event = field(default_factory=threading.Event, init=False)
    desktop_status: DesktopStatusWriter | None = field(default=None, init=False)
    desktop_process: DesktopProcess | None = field(default=None, init=False)
    _desktop_current_service: str = field(default="database", init=False)

    # -- addresses ------------------------------------------------------

    @property
    def port(self) -> int:
        return self.choice.port if self.choice is not None else 0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _single_process_enabled(self) -> bool:
        raw = ""
        if self.environment is not None:
            raw = str(self.environment.values.get("ORIN_SINGLE_PROCESS", "") or "").strip()
        if not raw:
            import os

            raw = os.getenv("ORIN_SINGLE_PROCESS", "").strip()
        return raw.lower() in {"1", "true", "yes", "on"}

    # -- startup --------------------------------------------------------

    def start(self, lock: InstanceLock) -> int:
        self.console.banner()
        try:
            self._prepare()
            self._step_services()
            self._step_backend()
            self._step_workers()
            self._step_omnirouter()
            self._step_frontend()
        except StartupCancelled as error:
            self._rollback()
            self._desktop_stopped(str(error))
            self.console.stopped()
            return 130
        except StartupFailed as error:
            self._rollback()
            self._desktop_failed(str(error))
            self.console.error(str(error))
            self.log.error("startup failed: %s", error)
            return 1
        except KeyboardInterrupt:
            self._rollback()
            self.console.stopped()
            return 130

        write_state(
            self.paths,
            InstanceState.create(port=self.port, url=self.base_url, version=self.profile.version, profile=self.profile.kind),
        )
        if self.desktop_status is not None:
            self.desktop_status.ready(self.base_url)
        self.console.ready(self.base_url)
        if self.choice is not None and self.choice.message:
            self.console.detail(self.choice.message)
        if self.options.open_browser:
            self._open_browser()
        return self._supervise(lock)

    def _prepare(self) -> None:
        self.paths.ensure()
        try:
            self.environment = load_environment(self.paths, self.profile)
        except Exception as error:
            raise StartupFailed(str(error)) from error
        if self.environment.created_configuration is not None:
            self.console.detail(f"created {self.environment.created_configuration}")
        self.log.info("profile=%s root=%s", self.profile.kind, self.profile.root)
        self.log.debug("configuration sources: %s", ", ".join(str(path) for path in self.environment.sources))
        try:
            self.choice = select_port(self.options.port, explicit=self.options.explicit_port)
        except Exception as error:
            raise StartupFailed(str(error)) from error
        if self.choice.message:
            self.console.warning(self.choice.message)
        clear_stop_request(self.paths)
        try:
            from agentos.code_mode.workspace_lock import sweep_stale_workspace_locks

            sweep_stale_workspace_locks(self.paths.run / "workspace-locks")
        except Exception as error:
            self.log.debug("could not sweep stale workspace locks: %s", error)
        try:
            # A fresh token for every run: `orin code` reads it from the run directory (W6, spec §9.1).
            issue_api_token(self.paths.run)
        except ApiTokenError as error:
            # The interface does not need it; only `orin code` stops working, and says why.
            revoke_api_token(self.paths.run)
            self.log.warning("no API token for orin code this run: %s", error)
        if self.options.desktop:
            self.desktop_status = DesktopStatusWriter(self.paths, restart_command=self.profile.launcher_command())
            self.desktop_status.set_url(self.base_url)
            self._desktop_service("database", "starting", "Preparando banco de dados local")
            if not self.options.desktop_reuse:
                try:
                    self.desktop_process = launch_desktop(
                        self.paths,
                        self.profile,
                        self.desktop_status,
                        devtools=self.options.desktop_devtools,
                        background=self.options.background,
                    )
                except DesktopUnavailable as error:
                    self._desktop_failed(str(error))
                    raise StartupFailed(str(error)) from error

    def _step_services(self) -> None:
        assert self.environment is not None
        self._desktop_current_service = "database"
        try:
            status = ensure_datastores(self.environment, self.profile, log=self.log)
            if stop_requested(self.paths):
                raise StartupCancelled("A inicialização foi cancelada.")
            self._desktop_service("database", "ready", status.database.detail)
            self._desktop_current_service = "migrations"
            self._desktop_service("migrations", "starting", "Aplicando atualizações do banco")
            from agentos.installation.versions import installation_root
            from .db_backup import read_previous_version_from_state

            install_root = installation_root(self.profile)
            previous_version = read_previous_version_from_state(install_root)
            apply_migrations(
                self.environment,
                self.profile,
                log=self.log,
                previous_version=previous_version,
                progress_cb=lambda msg: self._desktop_service("migrations", "starting", msg),
                install_versions_root=install_root,
            )
            if migrate_data_layout(self.paths):
                self.log.info("moved managed workspaces into %s", self.paths.user_workspaces("local-user"))
        except StartupCancelled:
            raise
        except Exception as error:
            self.console.failed("Services")
            self._desktop_failed(str(error))
            raise StartupFailed(str(error)) from error
        self._desktop_service("migrations", "ready", "Banco de dados atualizado")
        self.console.step("Services")

    def _step_backend(self) -> None:
        self._desktop_current_service = "backend"
        self._desktop_service("backend", "starting", "Iniciando API local")
        service_name = "combined" if self._single_process_enabled() else "backend"
        process = self._spawn(service_name)
        self._desktop_current_service = "health"
        self._desktop_service("health", "starting", "Aguardando /healthz")
        ready = wait_until(
            lambda: http_probe(f"{self.base_url}/healthz", timeout=2.0),
            timeout=BACKEND_READY_TIMEOUT,
            abort=lambda: self._startup_abort(process),
        )
        if ready:
            self._desktop_service("health", "ready", ready.detail)
            self._desktop_current_service = "ready"
            self._desktop_service("ready", "starting", "Aguardando /readyz")
            # /healthz says the process is up; /readyz says it can reach the
            # database and the queue, which is what the workers depend on.
            ready = wait_until(
                lambda: http_probe(f"{self.base_url}/readyz", timeout=3.0),
                timeout=BACKEND_READY_TIMEOUT,
                abort=lambda: self._startup_abort(process),
            )
        if not ready:
            self.console.failed("Backend")
            self._raise_if_startup_cancelled(ready)
            raise StartupFailed(self._child_failure("Backend", process, ready))
        self._desktop_service("ready", "ready", ready.detail)
        self._desktop_service("backend", "ready", "API local pronta")
        self.console.step("Backend")

    def _step_workers(self) -> None:
        assert self.environment is not None
        if self._single_process_enabled():
            combined = next((child for child in self.children if child.name == "combined"), None)
            self._desktop_current_service = "worker"
            self._desktop_service("worker", "starting", "Aguardando worker embutido")
            self._desktop_current_service = "scheduler"
            self._desktop_service("scheduler", "starting", "Aguardando tarefas agendadas")
            ready = wait_until(
                lambda: heartbeat_probe(self.environment.database_url, ("chat-worker", "scheduled-chat-worker")),  # type: ignore[union-attr]
                timeout=WORKERS_READY_TIMEOUT,
                interval=0.5,
                abort=lambda: self._startup_abort(combined),
            )
            if not ready:
                self.console.failed("Workers")
                self._raise_if_startup_cancelled(ready)
                assert combined is not None
                raise StartupFailed(self._child_failure("Workers", combined, ready))
            self._desktop_service("worker", "ready", "Worker conectado")
            self._desktop_service("scheduler", "ready", "Tarefas agendadas conectadas")
            self.console.step("Workers")
            return
        self._desktop_current_service = "worker"
        self._desktop_service("worker", "starting", "Iniciando worker")
        worker = self._spawn("worker")
        self._desktop_current_service = "scheduler"
        self._desktop_service("scheduler", "starting", "Iniciando tarefas agendadas")
        scheduler = self._spawn("scheduler")
        ready = wait_until(
            lambda: heartbeat_probe(self.environment.database_url, ("chat-worker", "scheduled-chat-worker")),  # type: ignore[union-attr]
            timeout=WORKERS_READY_TIMEOUT,
            interval=0.5,
            abort=lambda: self._startup_abort(worker) or self._startup_abort(scheduler),
        )
        if not ready:
            self.console.failed("Workers")
            self._raise_if_startup_cancelled(ready)
            dead = next((child for child in (worker, scheduler) if child.exited() is not None), None)
            raise StartupFailed(self._child_failure("Workers", dead or worker, ready))
        self._desktop_service("worker", "ready", "Worker conectado")
        self._desktop_service("scheduler", "ready", "Tarefas agendadas conectadas")
        self.console.step("Workers")

    def _step_omnirouter(self) -> None:
        """Only if the user's existing preference says so.

        The preference lives in the OmniRoute settings store and is written only
        by Settings -> OmniRoute. The launcher reads it and never touches it. The
        gateway process itself stays owned by the backend, because that is what
        the Start/Stop/Restart controls in the interface act on.
        """
        self.omniroute_expected = self._omniroute_enabled()
        if stop_requested(self.paths):
            raise StartupCancelled("A inicialização foi cancelada.")
        if not self.omniroute_expected:
            # Disabled is an ordinary choice, not a warning and not a log line
            # the user has to read. The step simply does not exist.
            self.log.info("omniroute auto-start is disabled; not part of this startup")
            return
        ready = wait_until(
            lambda: self._omniroute_probe(),
            timeout=OMNIROUTE_GRACE,
            interval=0.5,
            abort=self._startup_abort,
        )
        self._raise_if_startup_cancelled(ready)
        if ready:
            self.omniroute_ready = True
            self.console.step("OmniRouter")
            return
        # Still coming up. Orin does not depend on it, so nothing waits: the
        # supervise loop reports it the moment it answers.
        self.console.line("  · OmniRouter starting")
        self._omniroute_deadline = monotonic() + OMNIROUTE_WATCH_WINDOW
        self.log.info("omniroute not ready within the grace window: %s", ready.detail)

    def _step_frontend(self) -> None:
        self._desktop_current_service = "frontend"
        self._desktop_service("frontend", "starting", "Verificando a interface do Orin")
        ready = wait_until(
            lambda: frontend_probe(self.base_url),
            timeout=FRONTEND_READY_TIMEOUT,
            abort=lambda: self._startup_abort(self.children[0]) if self.children else self._startup_abort(),
        )
        if not ready:
            self.console.failed("Frontend")
            self._raise_if_startup_cancelled(ready)
            raise StartupFailed(
                "The web interface is not being served.\n"
                f"  {ready.detail}\n"
                f"  Backend log: {self.paths.service_log('backend')}"
            )
        self._desktop_service("frontend", "ready", ready.detail)
        self.console.step("Frontend")

    # -- omniroute ------------------------------------------------------

    def _omniroute_store(self) -> OmniRouteRuntimeSettingsStore:
        return OmniRouteRuntimeSettingsStore(self.paths.data / "omniroute-runtime.json")

    def _omniroute_enabled(self) -> bool:
        try:
            return self._omniroute_store().any_enabled()
        except Exception:
            self.log.exception("could not read the omniroute preference; treating it as disabled")
            return False

    def _omniroute_probe(self) -> ProbeResult:
        return http_probe(f"{self._omniroute_base_url()}/models", timeout=2.0)

    def _watch_omniroute(self) -> None:
        """Report the optional gateway once it answers, without ever waiting for it.

        Polled sparsely and only for a bounded window: a gateway that has not
        appeared after several minutes is not appearing, and Orin has been fully
        usable the whole time regardless.
        """
        if not self.omniroute_expected or self.omniroute_ready:
            return
        now = monotonic()
        if now < self._omniroute_next_check:
            return
        if now > self._omniroute_deadline:
            self.omniroute_expected = False
            self.log.warning("stopped watching for omniroute; it never became ready")
            return
        self._omniroute_next_check = now + OMNIROUTE_WATCH_INTERVAL
        if self._omniroute_probe():
            self.omniroute_ready = True
            self.console.step("OmniRouter")

    def _owned_omniroute_is_gone(self) -> bool:
        """Whether the gateway went away with the backend that owned it.

        Only the process the backend spawned is stopped; an instance that was
        already running when Orin started is left alone. Rather than claim
        credit either way, the shutdown line is printed only when the gateway
        has actually stopped answering.
        """
        return not http_probe(f"{self._omniroute_base_url()}/models", timeout=2.0)

    def _omniroute_base_url(self) -> str:
        assert self.environment is not None
        configured = self.environment.values.get("AGENTOS_OMNIROUTE_BASE_URL", "").strip()
        return (configured or DEFAULT_OMNIROUTE_BASE_URL).rstrip("/")

    # -- children -------------------------------------------------------

    def _spawn(self, service: str, *, replace_at: int | None = None) -> SupervisedProcess:
        assert self.environment is not None
        command = self.profile.service_command(service)
        child = SupervisedProcess(service, command, self.paths.service_log(service))
        self.log.info("starting %s: %s", service, " ".join(command))
        child.start(
            environment=child_environment(self.environment.for_port(self.port), {}),
            # A fixed, existing directory the launcher controls. Never the
            # caller's cwd, which may vanish or be a network path.
            cwd=self._child_cwd(),
            group=self.group,
        )
        if replace_at is not None and 0 <= replace_at < len(self.children):
            self.children[replace_at] = child
        else:
            self.children.append(child)
        return child

    def _restart_child(self, service: str, reason: str) -> bool:
        """Restart a single child in-place without disturbing sibling services."""
        if self._stop.is_set() or stop_requested(self.paths):
            return False
        now = monotonic()
        history = [
            ts for ts in self._restart_history.get(service, ()) if now - ts <= SERVICE_RESTART_WINDOW
        ]
        self._restart_history[service] = history
        if len(history) >= SERVICE_RESTART_MAX_ATTEMPTS:
            self.log.error(
                "circuit breaker tripped for %s after %d restarts in %.0fs (%s)",
                service,
                len(history),
                SERVICE_RESTART_WINDOW,
                reason,
            )
            return False
        history.append(now)

        idx: int | None = None
        old: SupervisedProcess | None = None
        for i, candidate in enumerate(self.children):
            if candidate.name == service:
                idx = i
                old = candidate
                break

        if old is not None:
            self.log.warning("restarting %s (pid %s): %s", service, old.pid, reason)
            old.stop()

        if self._stop.is_set() or stop_requested(self.paths):
            return False

        restart_started_at = datetime.now(UTC)
        new_child = self._spawn(service, replace_at=idx)

        if service in {"backend", "combined"}:
            ready = wait_until(
                lambda: http_probe(f"{self.base_url}/healthz", timeout=2.0),
                timeout=BACKEND_READY_TIMEOUT,
                abort=lambda: self._startup_abort(new_child),
            )
            if ready:
                ready = wait_until(
                    lambda: http_probe(f"{self.base_url}/readyz", timeout=3.0),
                    timeout=BACKEND_READY_TIMEOUT,
                    abort=lambda: self._startup_abort(new_child),
                )
            if ready and service == "combined" and self.environment is not None:
                ready = wait_until(
                    lambda: heartbeat_probe(
                        self.environment.database_url,  # type: ignore[union-attr]
                        ("chat-worker", "scheduled-chat-worker"),
                        minimum_updated_at=restart_started_at,
                    ),
                    timeout=WORKERS_READY_TIMEOUT,
                    interval=0.5,
                    abort=lambda: self._startup_abort(new_child),
                )
            if ready:
                self._backend_health_failures = 0
                self._backend_next_health_check = monotonic() + BACKEND_WATCHDOG_INTERVAL
                return True
            return False

        if service in {"worker", "scheduler"}:
            dsn = self.environment.database_url if self.environment is not None else ""
            components = ("chat-worker",) if service == "worker" else ("scheduled-chat-worker",)
            ready = wait_until(
                lambda: heartbeat_probe(dsn, components, minimum_updated_at=restart_started_at),
                timeout=WORKERS_READY_TIMEOUT,
                interval=0.5,
                abort=lambda: self._startup_abort(new_child),
            )
            return bool(ready)

        return new_child.exited() is None

    def _child_cwd(self) -> Path:
        return self.profile.repository if self.profile.repository is not None else self.paths.data

    @staticmethod
    def _child_died(child: SupervisedProcess) -> str | None:
        code = child.exited()
        if code is None:
            return None
        return f"{child.name} exited with code {code} before becoming ready"

    def _child_failure(self, label: str, child: SupervisedProcess, result: ProbeResult) -> str:
        tail = child.tail()
        message = [f"{label} did not become ready.", f"  {result.detail}", f"  Log: {child.log_path}"]
        if tail:
            message.append("")
            message.extend(f"  {line}" for line in tail.splitlines()[-8:])
        return "\n".join(message)

    def _startup_abort(self, child: SupervisedProcess | None = None) -> str | None:
        if self._stop.is_set() or stop_requested(self.paths):
            return "startup canceled by the desktop window"
        return self._child_died(child) if child is not None else None

    @staticmethod
    def _raise_if_startup_cancelled(result: ProbeResult) -> None:
        if "startup canceled" in result.detail:
            raise StartupCancelled("A inicialização foi cancelada.")

    def _desktop_service(self, name: str, state: str, detail: str = "") -> None:
        if self.desktop_status is not None:
            self.desktop_status.service(name, state, detail)  # type: ignore[arg-type]

    def _desktop_failed(self, message: str) -> None:
        if self.desktop_status is not None:
            self.desktop_status.failed(self._desktop_current_service, message)

    def _desktop_stopped(self, message: str) -> None:
        if self.desktop_status is not None:
            self.desktop_status.stopped(message)

    def _close_desktop_logs(self) -> None:
        desktop_process = self.desktop_process
        if desktop_process is None:
            return
        close_logs = getattr(desktop_process, "close_logs", None)
        if callable(close_logs):
            # Never block supervisor shutdown if Electron is still exiting.
            process = getattr(desktop_process, "process", None)
            exited = process is not None and process.poll() is not None
            try:
                close_logs(timeout=2.0 if exited else 0.1)
            except Exception:
                self.log.debug("could not close desktop log pump cleanly", exc_info=True)

    # -- shutdown -------------------------------------------------------

    def _rollback(self) -> None:
        """Undo a partial startup, newest first."""
        revoke_api_token(self.paths.run)
        if not self.children:
            self._close_desktop_logs()
            self.group.close()
            return
        request_stop(self.paths)
        try:
            self.console.stopping()
            self._stop_children()
            self._close_desktop_logs()
            self.group.close()
        finally:
            clear_stop_request(self.paths)

    def _stop_children(self) -> None:
        reported: set[str] = set()
        for child in reversed(self.children):
            if child.process is None:
                continue
            self.log.info("stopping %s (pid %s)", child.name, child.pid)
            child.stop()
            # The chat and scheduler workers are one thing to the user, so they
            # get one line rather than two identical ones.
            label = _label(child.name)
            if label not in reported:
                reported.add(label)
                self.console.step(f"{label} stopped")
        self.children.clear()

    def shutdown(self, *, preserve_error_state: bool = False) -> None:
        request_stop(self.paths)
        self.console.stopping()
        self._stop_children()
        if self.omniroute_ready and self._owned_omniroute_is_gone():
            self.console.step("OmniRouter stopped")
        # Backstop: anything that ignored a graceful stop, and any grandchild,
        # dies with the job object.
        self.group.terminate_all()
        self.group.close()
        clear_state(self.paths)
        clear_stop_request(self.paths)
        revoke_api_token(self.paths.run)
        if not preserve_error_state:
            self._desktop_stopped("Orin foi encerrado.")
        self._close_desktop_logs()
        self.console.stopped()

    # -- supervision ----------------------------------------------------

    def _supervise(self, lock: InstanceLock) -> int:
        self._install_signal_handlers()
        exit_code = 0
        self._terminal_error_published = False
        self._backend_next_health_check = monotonic() + BACKEND_WATCHDOG_INTERVAL
        self._backend_health_failures = 0
        self._worker_next_heartbeat_check = monotonic() + WORKER_WATCHDOG_INTERVAL
        self._worker_heartbeat_failures = {"worker": 0, "scheduler": 0}
        hb_engine = None
        if self.environment is not None and self.environment.database_url.startswith("sqlite"):
            try:
                from agentos.persistence.sqlite import create_local_engine

                hb_engine = create_local_engine(self.environment.database_url)
            except Exception:
                hb_engine = None
        try:
            while not self._stop.is_set():
                if stop_requested(self.paths):
                    self.log.info("stop requested by another process")
                    break
                self._watch_omniroute()
                dead = next((child for child in self.children if child.exited() is not None), None)
                if dead is not None:
                    exit_status = dead.exited()
                    self.log.warning("%s exited with %s; attempting auto-restart", dead.name, exit_status)
                    if self._restart_child(dead.name, f"process exited with code {exit_status}"):
                        continue
                    if self._stop.is_set() or stop_requested(self.paths):
                        break
                    self._desktop_current_service = {"backend": "backend", "worker": "worker", "scheduler": "scheduler"}.get(dead.name, "backend")
                    self._desktop_failed(f"{_label(dead.name)} parou inesperadamente. Veja os logs para mais detalhes.")
                    self._terminal_error_published = True
                    self.console.error(
                        f"{_label(dead.name)} stopped unexpectedly (exit code {exit_status}).\n"
                        f"  Log: {dead.log_path}"
                    )
                    self.log.error("%s exited with %s", dead.name, exit_status)
                    exit_code = 1
                    break
                now = monotonic()
                if now >= self._backend_next_health_check:
                    self._backend_next_health_check = now + BACKEND_WATCHDOG_INTERVAL
                    hz_probe = http_probe(f"{self.base_url}/healthz", timeout=BACKEND_WATCHDOG_TIMEOUT)
                    rz_probe = (
                        readyz_probe(self.base_url, timeout=BACKEND_WATCHDOG_TIMEOUT)
                        if hz_probe.ready
                        else hz_probe
                    )
                    if hz_probe.ready and rz_probe.ready:
                        self._backend_health_failures = 0
                    else:
                        failed_probe = hz_probe if not hz_probe.ready else rz_probe
                        which = "/healthz" if not hz_probe.ready else "/readyz"
                        self._backend_health_failures += 1
                        self.log.warning(
                            "backend %s check failed (%d/%d): %s",
                            which,
                            self._backend_health_failures,
                            BACKEND_WATCHDOG_FAILURE_THRESHOLD,
                            failed_probe.detail,
                        )
                        if self._backend_health_failures >= BACKEND_WATCHDOG_FAILURE_THRESHOLD:
                            target_backend = "combined" if self._single_process_enabled() else "backend"
                            if self._restart_child(
                                target_backend,
                                f"{which} failed {self._backend_health_failures} consecutive times ({failed_probe.detail})",
                            ):
                                self._backend_health_failures = 0
                                continue
                            if self._stop.is_set() or stop_requested(self.paths):
                                break
                            backend_child = next(
                                (c for c in self.children if c.name == target_backend),
                                self.children[0] if self.children else None,
                            )
                            self._desktop_current_service = "backend"
                            self._desktop_failed(
                                "Backend parou de responder e não pôde ser recuperado. Veja os logs para mais detalhes."
                            )
                            self._terminal_error_published = True
                            log_path = (
                                backend_child.log_path
                                if backend_child is not None
                                else self.paths.service_log("backend")
                            )
                            self.console.error(f"Backend stopped responding to {which}.\n  Log: {log_path}")
                            exit_code = 1
                            break

                if now >= self._worker_next_heartbeat_check and self.environment is not None:
                    self._worker_next_heartbeat_check = now + WORKER_WATCHDOG_INTERVAL
                    worker_failed_terminal = False
                    for service_name, component_name in (
                        ("worker", "chat-worker"),
                        ("scheduler", "scheduled-chat-worker"),
                    ):
                        restart_target = "combined" if self._single_process_enabled() else service_name
                        if not any(child.name == restart_target for child in self.children):
                            continue
                        hb = heartbeat_probe(
                            self.environment.database_url,
                            (component_name,),
                            maximum_age=WORKER_HEARTBEAT_MAX_AGE,
                            engine=hb_engine,
                        )
                        if hb.ready:
                            self._worker_heartbeat_failures[service_name] = 0
                            continue
                        failures = self._worker_heartbeat_failures.get(service_name, 0) + 1
                        self._worker_heartbeat_failures[service_name] = failures
                        self.log.warning(
                            "%s heartbeat check failed (%d/%d): %s",
                            component_name,
                            failures,
                            WORKER_WATCHDOG_FAILURE_THRESHOLD,
                            hb.detail,
                        )
                        if failures >= WORKER_WATCHDOG_FAILURE_THRESHOLD:
                            if self._restart_child(
                                restart_target,
                                f"{component_name} heartbeat stale {failures} consecutive times ({hb.detail})",
                            ):
                                self._worker_heartbeat_failures[service_name] = 0
                                break
                            if self._stop.is_set() or stop_requested(self.paths):
                                worker_failed_terminal = True
                                break
                            self._desktop_current_service = service_name
                            self._desktop_failed(
                                f"{_label(service_name)} parou de responder ({component_name}) e não pôde ser recuperado."
                            )
                            self._terminal_error_published = True
                            self.console.error(f"{component_name} stopped reporting heartbeats ({hb.detail}).")
                            exit_code = 1
                            worker_failed_terminal = True
                            break
                    if worker_failed_terminal:
                        break
                self._stop.wait(0.5)
        except KeyboardInterrupt:
            exit_code = 130
        finally:
            if hb_engine is not None:
                try:
                    hb_engine.dispose()
                except Exception:
                    pass
            self.shutdown(preserve_error_state=self._terminal_error_published)
            lock.release()
        return exit_code

    def _install_signal_handlers(self) -> None:
        def request_stop(signum, _frame) -> None:  # noqa: ANN001 - signal handler signature
            self.log.info("received signal %s", signum)
            self._stop.set()

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            handler = getattr(signal, name, None)
            if handler is None:
                continue
            try:
                signal.signal(handler, request_stop)
            except (ValueError, OSError):
                # Not the main thread, or unsupported on this platform. The
                # stop-request file still works either way.
                continue

    # -- browser --------------------------------------------------------

    def _open_browser(self) -> None:
        """Open exactly one tab, and only once the interface answered."""
        try:
            opened = webbrowser.open(self.base_url, new=2, autoraise=True)
        except Exception:
            opened = False
        if not opened:
            self.console.detail(f"Could not open a browser automatically. Open {self.base_url} yourself.")


def _label(name: str) -> str:
    return {
        "backend": "Backend",
        "combined": "Orin",
        "worker": "Workers",
        "scheduler": "Workers",
        "frontend": "Frontend",
    }.get(name, name.title())


def attach_to_running(console: Console, state: InstanceState, *, open_browser: bool = True) -> int:
    """A second ``orin`` opens the instance that already exists."""
    console.already_running(state.url, opening=open_browser)
    if open_browser:
        try:
            webbrowser.open(state.url, new=2, autoraise=True)
        except Exception:
            console.detail(f"Open {state.url} manually.")
    return 0


def wait_for_exit(pid: int, timeout: float) -> bool:
    from .state import process_is_alive

    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if not process_is_alive(pid):
            return True
        sleep(0.25)
    return not process_is_alive(pid)


__all__ = [
    "BACKEND_WATCHDOG_FAILURE_THRESHOLD",
    "BACKEND_WATCHDOG_INTERVAL",
    "BACKEND_WATCHDOG_TIMEOUT",
    "WORKER_HEARTBEAT_MAX_AGE",
    "WORKER_WATCHDOG_FAILURE_THRESHOLD",
    "WORKER_WATCHDOG_INTERVAL",
    "LaunchOptions",
    "SERVICE_RESTART_MAX_ATTEMPTS",
    "SERVICE_RESTART_WINDOW",
    "StartupFailed",
    "Supervisor",
    "attach_to_running",
    "wait_for_exit",
]
