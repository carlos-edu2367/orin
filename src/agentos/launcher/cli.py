"""``orin`` — the command.

``orin`` with no arguments is the product: start everything, wait until it really
works, open the browser. The subcommands exist for the times that is not what you
want, and none of them are required to use Orin.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import monotonic, sleep, time

from agentos.installation import OrinPaths, RuntimeProfile, orin_paths, runtime_profile

from .internal import SERVICES, run_service
from .desktop import open_or_focus_desktop
from .log_rotation import follow_file, tail_file
from .ports import DEFAULT_PORT, port_is_listening
from .probes import http_probe
from .state import (
    InstanceLock,
    kill_process_tree,
    process_is_alive,
    read_state,
    request_stop,
    running_instance,
    stop_requested,
)
from .supervisor import LaunchOptions, Supervisor, attach_to_running, wait_for_exit
from .ui import Console, default_console

PROGRAM = "orin"
STOP_TIMEOUT = 30.0


def _start_options() -> argparse.ArgumentParser:
    """Options shared by the bare command and by ``start``/``restart``.

    Defaults are suppressed so a subcommand's copy never overwrites a value the
    top-level parser already accepted: ``orin --port 9000 start`` and
    ``orin start --port 9000`` have to mean the same thing.
    """
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--port", type=int, default=argparse.SUPPRESS, help=f"port for the Orin interface (default {DEFAULT_PORT})")
    shared.add_argument("--no-browser", action="store_true", default=argparse.SUPPRESS, help="do not open a browser window")
    shared.add_argument("--desktop", action="store_true", default=argparse.SUPPRESS, help="open Orin in the Electron desktop window")
    shared.add_argument("--background", action="store_true", default=argparse.SUPPRESS, help="with --desktop: start without a window, in the system tray")
    shared.add_argument("--desktop-devtools", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared.add_argument("--desktop-reuse", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help="show startup detail on the console")
    return shared


def build_parser() -> argparse.ArgumentParser:
    shared = _start_options()
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="Orin — a local-first agent workspace. Run 'orin' to start it.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[shared],
        epilog=(
            "examples:\n"
            "  orin                    start Orin and open it in your browser\n"
            "  orin --port 9000        start on a specific port\n"
            "  orin status             show whether Orin is running\n"
            "  orin logs --follow      watch the launcher log\n"
            "  orin stop               stop a running Orin\n"
            "  orin serve              run as a server (behind a reverse proxy)\n"
            "  orin user create ana    create a server profile\n"
        ),
    )
    parser.add_argument("--version", action="store_true", help="print the Orin version and exit")
    parser.add_argument("--update", action="store_true", help="install the latest verified Orin release")
    parser.add_argument("--uninstall", action="store_true", help="completely remove this installed Orin runtime and its local data (asks first)")
    parser.add_argument("--yes", action="store_true", help="with --uninstall: do not ask for confirmation")
    parser.set_defaults(port=None, no_browser=False, verbose=False, desktop=False, background=False, desktop_devtools=False, desktop_reuse=False, update=False, uninstall=False, yes=False, command=None)

    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.add_parser("start", parents=[shared], help="start the Orin runtime (the default)")
    commands.add_parser("code", add_help=False, help="Orin Code from a terminal or an SDK host (`orin code --help`)")
    commands.add_parser("stop", help="stop a running Orin")
    commands.add_parser("restart", parents=[shared], help="stop a running Orin and start it again")
    update = commands.add_parser("update", help="install the latest verified Orin release")
    update.add_argument("--check", action="store_true", help="only check whether a newer release exists")
    update.add_argument("--to", dest="target", metavar="VERSION", default=None, help="install this exact version instead of the latest")
    update.add_argument("--force", action="store_true", help="reinstall even if this version is already installed")
    update.add_argument("--rollback", action="store_true", help="go back to the version this one replaced")
    update.add_argument("--restore-db", action="store_true", help="with --rollback: restore the verified pre-migration SQLite backup (discards data created after migration)")
    update.add_argument("--yes", action="store_true", help="with --rollback --restore-db: confirm destructive database restore without prompting")
    update.add_argument("--apply", action="store_true", help="activate the update the app already downloaded (stops Orin first)")
    update.add_argument("--restart", action="store_true", help="with --apply: reopen Orin Desktop afterwards, on the new version (or the old one if the update was undone)")
    update.add_argument("--detach", action="store_true", help="with --apply on Windows: respawn outside the launcher job object and exit")
    update.add_argument("--json", action="store_true", help="print machine-readable progress, one JSON object per line")
    commands.add_parser("status", help="show whether Orin is running, and where")
    autostart = commands.add_parser("autostart", help="start Orin in the background when you sign in to the computer")
    autostart.add_argument("action", choices=("on", "off", "status"), nargs="?", default="status")
    serve = commands.add_parser("serve", help="run Orin as a multi-profile server in the foreground (needs ORIN_PUBLIC_URL)")
    serve.add_argument("--local-voice", action="store_true", help="also start the local STT/TTS voice sidecar")
    serve.add_argument(
        "--multiprocess",
        action="store_true",
        help="run backend, worker, and scheduler in separate processes instead of unified combined mode",
    )

    from .server_ops import add_server_parser
    from .users import add_invite_parser, add_token_parser, add_user_parser

    add_server_parser(commands)
    add_user_parser(commands)
    add_invite_parser(commands)
    add_token_parser(commands)
    from .pipelines import add_pipeline_parser

    add_pipeline_parser(commands)

    logs = commands.add_parser("logs", help="show Orin's logs")
    logs.add_argument("--service", choices=("launcher", *SERVICES), default="launcher", help="which log to show")
    logs.add_argument("-n", "--lines", type=int, default=50, help="how many lines to show (default 50)")
    logs.add_argument("-f", "--follow", action="store_true", help="keep printing new lines until interrupted")

    doctor = commands.add_parser("doctor", help="collect redacted diagnostics for troubleshooting")
    doctor.add_argument("--output", dest="output", metavar="PATH", default=None, help="write diagnostics .zip to PATH")
    doctor.add_argument("--json", action="store_true", help="print summary JSON to stdout")
    doctor.add_argument("--timeout", type=float, default=20.0, help="collection deadline in seconds (default 20)")

    db_parser = commands.add_parser("db", help="local SQLite database maintenance")
    db_sub = db_parser.add_subparsers(dest="db_command")
    db_compact = db_sub.add_parser("compact", help="checkpoint WAL, VACUUM, and verify SQLite integrity")
    db_compact.add_argument(
        "--prune-days",
        type=int,
        default=None,
        help="optionally prune conversation_activity_events older than N days before VACUUM",
    )
    db_compact.add_argument("--json", action="store_true", help="print compact result as JSON")

    # No `help=`: that is what keeps this verb out of the public command list.
    # It is a contract between the launcher and the children it spawns.
    internal = commands.add_parser("internal-service")
    internal.add_argument("service", choices=SERVICES)
    internal.add_argument("--self-check", action="store_true", help="validate backend imports and isolated health endpoints without binding a port")
    commands.add_parser("internal-agy-media-gate")

    return parser


def configure_logging(paths: OrinPaths, verbose: bool) -> logging.Logger:
    """Full detail to the file, always. The console stays minimal."""
    paths.logs.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("orin")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    handler = RotatingFileHandler(paths.logs / "launcher.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s"))
    handler.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    if verbose:
        stderr = logging.StreamHandler(sys.stderr)
        stderr.setFormatter(logging.Formatter("    %(levelname)-7s %(message)s"))
        stderr.setLevel(logging.INFO)
        logger.addHandler(stderr)
    logger.propagate = False
    return logger.getChild("launcher")


def configure_update_logging(paths: OrinPaths) -> logging.Handler:
    """Attach the ``<logs>/update.log`` file handler to ``orin.update``."""
    paths.logs.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("orin.update")
    logger.setLevel(logging.DEBUG)
    handler = RotatingFileHandler(paths.logs / "update.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s"))
    handler.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    return handler


# -- commands -----------------------------------------------------------


def command_start(arguments: argparse.Namespace, paths: OrinPaths, profile: RuntimeProfile, console: Console) -> int:
    existing = running_instance(paths)
    lock = InstanceLock(paths.instance_lock)
    acquired = existing is None and lock.acquire()
    if not acquired and stop_requested(paths):
        # The previous desktop instance may still be finishing shutdown right
        # after the user closed the window and reopened Orin immediately.
        deadline = monotonic() + min(STOP_TIMEOUT, 15.0)
        while monotonic() < deadline:
            sleep(0.15)
            if lock.acquire():
                acquired = True
                existing = None
                break
            if not stop_requested(paths):
                existing = running_instance(paths)
                break
    if not acquired:
        state = existing or read_state(paths)
        if arguments.background:
            # Signing in while Orin is already up must not pop its window open.
            return 0
        if arguments.desktop and open_or_focus_desktop(
            paths,
            profile,
            url=state.url if state is not None else None,
            devtools=arguments.desktop_devtools,
        ):
            if state is not None:
                return attach_to_running(console, state, open_browser=False)
            console.line("\n  Orin is already starting in the desktop window.\n")
            return 0
        if state is not None:
            return attach_to_running(console, state, open_browser=not arguments.no_browser and not arguments.desktop)
        console.error("Another Orin launcher is starting on this installation. Try again in a moment.")
        return 1

    log = configure_logging(paths, arguments.verbose)
    supervisor = Supervisor(
        paths=paths,
        profile=profile,
        console=console,
        options=LaunchOptions(
            port=arguments.port,
            explicit_port=arguments.port is not None,
            open_browser=not arguments.no_browser and not arguments.desktop,
            verbose=arguments.verbose,
            desktop=arguments.desktop,
            background=arguments.desktop and arguments.background,
            desktop_devtools=arguments.desktop_devtools,
            desktop_reuse=arguments.desktop_reuse,
        ),
        log=log,
    )
    try:
        return supervisor.start(lock)
    finally:
        lock.release()


def command_stop(paths: OrinPaths, console: Console) -> int:
    state = running_instance(paths)
    if state is None:
        console.line("\n  Orin is not running.\n")
        return 0
    console.line(f"\n  Stopping Orin (pid {state.pid})...")
    request_stop(paths)
    if wait_for_exit(state.pid, STOP_TIMEOUT):
        console.line("  Orin stopped.\n")
        return 0
    # The supervisor did not act on the request. Its children are inside its job
    # object, so killing the tree cannot leave them behind.
    console.line("  Orin did not stop on request; terminating it.")
    if kill_process_tree(state.pid) and wait_for_exit(state.pid, 10.0):
        console.line("  Orin stopped.\n")
        return 0
    console.error(f"Could not stop the Orin process with pid {state.pid}.")
    return 1


def command_status(paths: OrinPaths, profile: RuntimeProfile, console: Console) -> int:
    state = running_instance(paths)
    console.line("")
    if state is None:
        console.line("  Orin is not running.")
        console.line(f"  Profile   {profile.kind} ({profile.root})")
        console.line(f"  Data      {paths.data}")
        console.line(f"  Logs      {paths.logs}")
        console.line("")
        return 3
    reachable = port_is_listening(state.port) and bool(http_probe(f"{state.url}/healthz", timeout=2.0))
    console.line("  Orin is running." if reachable else "  Orin is starting.")
    console.line(f"  URL       {state.url}")
    console.line(f"  Process   {state.pid}" + ("" if process_is_alive(state.pid) else " (not responding)"))
    console.line(f"  Version   {state.version}")
    console.line(f"  Profile   {state.profile} ({profile.root})")
    console.line(f"  Started   {state.started_at}")
    console.line(f"  Logs      {paths.logs}")
    console.line("")
    return 0


def command_logs(arguments: argparse.Namespace, paths: OrinPaths, console: Console) -> int:
    path = paths.logs / "launcher.log" if arguments.service == "launcher" else paths.service_log(arguments.service)
    if not path.is_file():
        console.line(f"\n  No log yet at {path}\n")
        return 1
    console.line(f"\n  {path}\n")
    for line in _tail(path, arguments.lines):
        console.line(line)
    if not arguments.follow:
        return 0
    try:
        _follow(path, console)
    except KeyboardInterrupt:
        console.line("")
    return 0


def _tail(path: Path, lines: int) -> list[str]:
    return tail_file(path, lines)


def _follow(path: Path, console: Console) -> None:
    follow_file(path, console.line)


def command_autostart(arguments: argparse.Namespace, profile: RuntimeProfile, console: Console) -> int:
    from agentos.installation.autostart import autostart_for

    autostart = autostart_for(profile)
    try:
        status = autostart.status() if arguments.action == "status" else autostart.set(arguments.action == "on")
    except Exception as error:  # noqa: BLE001 - shown as a sentence, never a traceback
        console.error(str(error) or "Não foi possível alterar o início com o computador.")
        return 1
    if not status.supported:
        console.line("\n  Iniciar com o computador só existe no Orin instalado.\n")
        return 1
    console.line("\n  Orin " + ("inicia em segundo plano ao ligar o computador." if status.enabled else "não inicia sozinho ao ligar o computador.") + "\n")
    return 0


def command_restart(arguments: argparse.Namespace, paths: OrinPaths, profile: RuntimeProfile, console: Console) -> int:
    code = command_stop(paths, console)
    if code != 0:
        return code
    return command_start(arguments, paths, profile, console)


def command_update(
    paths: OrinPaths,
    profile: RuntimeProfile,
    console: Console,
    arguments: argparse.Namespace | None = None,
    *,
    opener=None,
    sleep=None,
    popen=None,
) -> int:
    """``orin update``: the engine in ``agentos.installation.updater``, rendered for a terminal."""
    from agentos.installation.updater import UpdateError, Updater
    from agentos.installation.versions import installation_root

    from .update_ui import JsonRenderer, UpdateRenderer

    options = arguments or argparse.Namespace()
    as_json = bool(getattr(options, "json", False))
    check_only = bool(getattr(options, "check", False))
    rollback = bool(getattr(options, "rollback", False))
    apply = bool(getattr(options, "apply", False))
    restart = bool(getattr(options, "restart", False))
    detach = bool(getattr(options, "detach", False))
    json_out = JsonRenderer() if as_json else None
    renderer = None if as_json else UpdateRenderer(console, current_version=profile.version)

    def refuse(message: str) -> int:
        if json_out is not None:
            json_out.failed(UpdateError(message))
        else:
            console.error(message)
        return 2

    if profile.is_development:
        return refuse("Esta é uma cópia de desenvolvimento (código-fonte); atualize com `git pull`. O `orin update` só se aplica à versão instalada.")
    root = installation_root(profile)
    if root is None:
        return refuse("Este Orin não foi instalado pelo instalador oficial, então não sei atualizá-lo daqui. Reinstale pelo instalador.")
    is_mutating = apply or rollback
    log_handler = configure_update_logging(paths) if is_mutating else None
    lock_path = paths.run / UPDATE_APPLY_LOCK
    lock_acquired = False
    try:
        if is_mutating and _apply_lock_held_by_live_pid(lock_path):
            logging.getLogger("orin.update").info("update apply/rollback: skipped because lock %s is held by a live pid", lock_path)
            return 0
        if is_mutating:
            if not _acquire_apply_lock(lock_path):
                logging.getLogger("orin.update").info("update apply/rollback: skipped because lock %s is held by a live pid", lock_path)
                return 0
            lock_acquired = True
        if detach and is_mutating and os.name == "nt":
            _spawn_detached_apply(
                _detached_update_argv(profile, options),
                lock_path=lock_path,
                **({"popen": popen} if popen is not None else {}),
            )
            if _lock_handed_off(lock_path):
                lock_acquired = False
            return 0

        def stop_before_switching() -> None:
            if running_instance(paths) is None:
                return
            if command_stop(paths, Console(console.stream, quiet=True)) != 0:
                raise UpdateError("Não consegui encerrar o Orin que está rodando.", step="activate", hint="Feche o Orin e tente de novo.")

        updater = Updater(
            versions_root=root, current_version=profile.version,
            emit=json_out if json_out is not None else renderer, before_activate=stop_before_switching,
            **({"opener": opener} if opener is not None else {}),
        )
        if renderer is not None:
            renderer.header()
        prepared = updater.prepared_release() if apply else None
        target_version = (prepared.version if prepared is not None else None) or getattr(options, "target", None) or profile.version
        restore_db = bool(getattr(options, "restore_db", False))
        yes = bool(getattr(options, "yes", False))
        db_path = paths.data / "orin.db"
        confirm_restore = False
        if rollback and restore_db:
            from .db_backup import find_matching_backup

            snapshot_info = find_matching_backup(db_path, target_version=updater.previous_version()) if db_path.is_file() else None
            if yes:
                confirm_restore = True
            else:
                snap_name = snapshot_info["name"] if snapshot_info is not None else "backup mais recente"
                snap_date = snapshot_info.get("created_at", "data desconhecida") if snapshot_info is not None else "data desconhecida"
                prompt = (
                    f"ATENÇÃO: restaurar o backup {snap_name} descartará todas as conversas e alterações "
                    f"criadas após {snap_date}. Digite 'restaurar' para confirmar: "
                )
                try:
                    answer = input(prompt).strip().lower()
                except EOFError:
                    answer = ""
                if answer != "restaurar":
                    console.stream.write("Rollback cancelado: confirmação não recebida.\n")
                    return 1
                confirm_restore = True
        try:
            result = (
                updater.rollback(
                    restore_db=restore_db,
                    confirm_restore=confirm_restore,
                    db_path=db_path,
                    lock_check=lambda: running_instance(paths) is not None,
                )
                if rollback
                else updater.apply_prepared()
                if apply
                else updater.run(
                    getattr(options, "target", None) or "latest", force=bool(getattr(options, "force", False)), check_only=check_only,
                )
            )
        except UpdateError as error:
            if apply and prepared is not None and not error.rolled_back:
                updater.record_failure(target_version, error.message)
            if json_out is not None:
                json_out.failed(error)
            elif renderer is not None:
                renderer.failed(error)
            # The person pressed "restart to update": whatever happened, Orin was
            # closed for it, so reopen the version that is active now (the old one
            # after a rollback) instead of leaving them with no window at all.
            if restart and running_instance(paths) is None:
                _relaunch_desktop(root, **({"sleep": sleep} if sleep else {}), **({"popen": popen} if popen else {}))
            return 1
        except Exception as error:  # noqa: BLE001 - unexpected apply errors must be recorded and still reopen Orin
            logging.getLogger("orin.update").exception("update failed with unexpected exception")
            message = f"Erro inesperado durante a atualização ({type(error).__name__})."
            if apply and prepared is not None:
                updater.record_failure(target_version, message)
            wrapped = UpdateError(message, step="activate", hint="Tente de novo.")
            if json_out is not None:
                json_out.failed(wrapped)
            elif renderer is not None:
                renderer.failed(wrapped)
            if restart and running_instance(paths) is None:
                _relaunch_desktop(root, **({"sleep": sleep} if sleep else {}), **({"popen": popen} if popen else {}))
            return 1
        if restart:
            _relaunch_desktop(root, **({"sleep": sleep} if sleep else {}), **({"popen": popen} if popen else {}))
        if json_out is not None:
            json_out.result(result)
        elif renderer is not None:
            {"available": renderer.available, "up_to_date": renderer.up_to_date, "updated": renderer.updated, "rolled_back": renderer.rolled_back}[result.status](result)
        return 0
    finally:
        if lock_acquired:
            _release_apply_lock(lock_path)
        if log_handler is not None:
            logging.getLogger("orin.update").removeHandler(log_handler)
            log_handler.close()


RESTART_GRACE_SECONDS = 3.0
UPDATE_APPLY_LOCK = "update-apply.lock"
APPLY_LOCK_MAX_AGE_SECONDS = 600.0


def _process_creation_time(pid: int) -> float | None:
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _FileTime(ctypes.Structure):
                _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            kernel32.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
                if not kernel32.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
                ):
                    return None
                ticks = (int(created.high) << 32) | int(created.low)
                return (ticks - 116_444_736_000_000_000) / 10_000_000.0
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        raw_stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        after_comm = raw_stat.rsplit(")", 1)[1].split()
        start_ticks = int(after_comm[19])
        clk_tck = float(os.sysconf("SC_CLK_TCK"))
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                return float(line.split()[1]) + (start_ticks / clk_tck)
    except Exception:
        return None
    return None


def _apply_lock_held_by_live_pid(lock_path: Path) -> bool:
    try:
        stat = lock_path.stat()
        raw = lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if time() - stat.st_mtime > APPLY_LOCK_MAX_AGE_SECONDS:
        return False
    tokens = raw.split()
    if not tokens:
        return False
    try:
        pid = int(tokens[0])
    except ValueError:
        return False
    if len(tokens) >= 2 and tokens[1] == "handoff" and pid == os.getpid():
        return False
    if not process_is_alive(pid):
        return False
    created_at = _process_creation_time(pid)
    if created_at is not None and created_at > stat.st_mtime + 1.0:
        return False
    return True


def _lock_handed_off(lock_path: Path) -> bool:
    try:
        tokens = lock_path.read_text(encoding="utf-8").split()
    except OSError:
        return False
    return len(tokens) >= 2 and tokens[1] == "handoff"


def _acquire_apply_lock(lock_path: Path) -> bool:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if _apply_lock_held_by_live_pid(lock_path):
                return False
            try:
                lock_path.unlink()
            except OSError:
                return False
            continue
        except OSError:
            return False
        try:
            os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        finally:
            os.close(fd)
        return True
    return False


def _release_apply_lock(lock_path: Path) -> None:
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
        if raw.split()[:1] == [str(os.getpid())]:
            lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def _detached_update_argv(profile: RuntimeProfile, options: argparse.Namespace) -> list[str]:
    is_rollback = bool(getattr(options, "rollback", False))
    command = [*profile.launcher_command(), "update", "--rollback" if is_rollback else "--apply"]
    if is_rollback and getattr(options, "restore_db", False):
        command.append("--restore-db")
    if getattr(options, "yes", False):
        command.append("--yes")
    if getattr(options, "restart", False):
        command.append("--restart")
    if getattr(options, "json", False):
        command.append("--json")
    if getattr(options, "detach", False):
        command.append("--detach")
    return command


_detached_apply_argv = _detached_update_argv


def _spawn_detached_apply(argv: list[str], *, popen=subprocess.Popen, lock_path: Path | None = None) -> bool:
    """Respawn ``orin update --apply`` outside the launcher's Job Object on Windows."""
    command = [arg for arg in argv if arg != "--detach"]
    kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    base = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | getattr(
        subprocess, "CREATE_NO_WINDOW", 0x08000000
    )
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    used_breakaway = True
    try:
        proc = popen(command, creationflags=base | breakaway, **kwargs)
    except OSError as error:
        logging.getLogger("orin.update").warning(
            "update apply: breakaway=denied (%s); falling back to in-job spawn", error
        )
        proc = popen(command, creationflags=base, **kwargs)
        used_breakaway = False
    child_pid = getattr(proc, "pid", None)
    if lock_path is not None and isinstance(child_pid, int) and child_pid > 0:
        try:
            lock_path.write_text(f"{child_pid} handoff\n", encoding="utf-8")
        except OSError:
            pass
    return used_breakaway


def _relaunch_desktop(root: Path, *, sleep=sleep, popen=subprocess.Popen) -> bool:
    """Open Orin Desktop from ``current``, detached from this (soon to exit) process.

    The old window quits within a second of the supervisor stopping, and Electron
    allows only one instance; starting the new one before then would make it
    hand focus to the dying one and exit. Hence the short grace.
    """
    from agentos.installation.updater import runtime_relative_path

    started = monotonic()
    log = logging.getLogger("orin.update")
    runtime = root / "current" / runtime_relative_path("windows-x64" if os.name == "nt" else "linux-x64")
    if not runtime.is_file():
        log.error("step=relaunch outcome=failed duration=%.3fs error=runtime missing at %s", monotonic() - started, runtime)
        return False
    sleep(RESTART_GRACE_SECONDS)
    flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
    try:
        popen([str(runtime), "--desktop"], cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              close_fds=True, start_new_session=os.name != "nt", creationflags=flags)
    except OSError as error:
        log.error("step=relaunch outcome=failed duration=%.3fs error=%s", monotonic() - started, error)
        return False
    log.info("step=relaunch outcome=ok duration=%.3fs", monotonic() - started)
    return True



def command_uninstall(
    paths: OrinPaths,
    profile: RuntimeProfile,
    console: Console,
    arguments: argparse.Namespace | None = None,
    *,
    ask=input,
    popen=subprocess.Popen,
) -> int:
    """Remove a packaged installation without ever targeting a source checkout."""
    from agentos.installation.uninstaller import plan_uninstall, uninstall
    from agentos.installation.updater import UpdateError
    from agentos.installation.versions import installation_root

    if profile.is_development:
        console.error("--uninstall only applies to an installed Orin runtime. It will not delete this source checkout.")
        return 2
    root = installation_root(profile)
    if root is None:
        console.error("Este Orin não foi instalado pelo instalador oficial, então não sei removê-lo daqui. Apague a pasta de instalação manualmente.")
        return 2
    try:
        plan = plan_uninstall(root, paths)
    except UpdateError as error:
        console.error(f"{error.message}\n{error.hint or ''}".rstrip())
        return 2

    console.line("")
    console.line("  " + console.paint("Remover o Orin", "bold", "red"))
    console.line("")
    console.line("  Serão apagados, junto com o comando e os atalhos:")
    for target in plan.targets:
        console.line(f"    {target}")
    console.line("  " + console.paint("Isso inclui suas conversas, memórias, chaves e configurações locais.", "yellow"))
    for kept in plan.kept:
        console.line("  " + console.paint(f"Mantido (fora dos locais padrão): {kept}", "dim"))
    console.line("")
    if not getattr(arguments, "yes", False):
        interactive = sys.stdin is not None and sys.stdin.isatty()
        if not interactive:
            console.error("Sem um terminal para confirmar, não removo nada. Rode de um terminal ou passe --yes.")
            return 2
        if ask("  Remover tudo isso? [s/N] ").strip().lower() not in {"s", "sim", "y", "yes"}:
            console.line("  Nada foi removido.\n")
            return 0
    if running_instance(paths) is not None:
        code = command_stop(paths, console)
        if code != 0:
            return code
    try:
        uninstall(plan, wait_for_pid=os.getpid(), popen=popen)
    except UpdateError as error:
        console.error(f"{error.message}\n{error.hint or ''}".rstrip())
        return 1
    console.line("  " + console.paint("✓", "green") + " Comando e atalhos removidos.")
    console.line("  " + console.paint("As pastas serão apagadas assim que este programa terminar.", "dim"))
    console.line("")
    return 0


# -- entry point --------------------------------------------------------


def command_doctor(
    paths: OrinPaths,
    profile: RuntimeProfile,
    console: Console,
    options: argparse.Namespace,
) -> int:
    from .diagnostics import collect_diagnostics, export_diagnostics_zip

    timeout = float(getattr(options, "timeout", 20.0) or 20.0)
    output_arg = getattr(options, "output", None)
    as_json = bool(getattr(options, "json", False))
    if output_arg:
        out_path = Path(str(output_arg))
        zip_path, summary = export_diagnostics_zip(out_path, paths, profile, deadline_seconds=timeout)
        if as_json:
            sys.stdout.write(json.dumps({"path": str(zip_path), "summary": summary}, ensure_ascii=False) + "\n")
        else:
            console.line(f"Diagnóstico salvo em: {zip_path}")
            for warn in summary.get("warnings") or []:
                console.line(f"Aviso: {warn}")
        return 0
    bundle = collect_diagnostics(paths, profile, deadline_seconds=timeout)
    summary = bundle["summary"]
    if as_json:
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    else:
        console.line(f"Orin doctor — versão {profile.version} ({profile.kind})")
        db_stats = summary.get("sections", {}).get("database_stats", {})
        if isinstance(db_stats, dict) and db_stats.get("exists"):
            total_bytes = int(db_stats.get("total_bytes") or 0)
            mb = total_bytes / (1024 * 1024)
            console.line(f"Banco SQLite: {mb:.1f} MB (revisão {db_stats.get('alembic_revision')})")
            from agentos.persistence.db_maintenance import DB_SIZE_ALERT_BYTES

            if total_bytes >= DB_SIZE_ALERT_BYTES:
                console.line("Aviso: banco SQLite >= 500 MB. Feche o Orin e execute `orin db compact`.")
        for warn in summary.get("warnings") or []:
            console.line(f"Aviso: {warn}")
        if summary.get("not_collected"):
            console.line(f"Não coletados ({len(summary['not_collected'])}):")
            for item in summary["not_collected"]:
                console.line(f"  - {item['name']}: {item['reason']}")
    return 0


def command_db(paths: OrinPaths, console: Console, options: argparse.Namespace) -> int:
    from datetime import UTC, datetime, timedelta
    from agentos.persistence.db_maintenance import (
        DatabaseBusyError,
        DatabaseMaintenanceError,
        InsufficientDiskSpaceError,
        compact_database,
    )

    sub = getattr(options, "db_command", None)
    if sub != "compact":
        console.error("Uso: orin db compact [--prune-days N] [--json]")
        return 2
    db_path = paths.data / "orin.db"
    prune_days = getattr(options, "prune_days", None)
    prune_before = (
        datetime.now(UTC) - timedelta(days=max(1, int(prune_days)))
        if prune_days is not None
        else None
    )
    as_json = bool(getattr(options, "json", False))
    try:
        result = compact_database(db_path, prune_activity_before=prune_before)
    except (FileNotFoundError, DatabaseBusyError, InsufficientDiskSpaceError, DatabaseMaintenanceError) as exc:
        if as_json:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n")
        else:
            console.error(str(exc))
        return 1
    if as_json:
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    else:
        before_mb = result["before_bytes"] / (1024 * 1024)
        after_mb = result["after_bytes"] / (1024 * 1024)
        console.line(f"Banco compactado: {before_mb:.1f} MB -> {after_mb:.1f} MB (integridade OK)")
    return 0


def _invoked_as_orin_code() -> bool:
    """A frozen build ships one binary; a copy named ``orin-code`` is ``orin code`` (what an SDK's ``cli_path`` runs)."""
    return Path(sys.argv[0]).stem.lower() == "orin-code"


def main(argv: list[str] | None = None) -> int:
    raw = list(argv if argv is not None else sys.argv[1:])
    # The runtime re-executes sys.executable with `internal-service` or `internal-agy-media-gate`
    # (and `orin code` may start it with `start`): a frozen copy named orin-code must still run those as the launcher.
    as_code = argv is None and _invoked_as_orin_code() and raw[:1] not in (
        ["internal-service"],
        ["internal-agy-media-gate"],
        ["start"],
    )
    if raw[:1] == ["code"] or as_code:
        from agentos.cli_code.main import main as code_main

        return code_main(raw[1:] if raw[:1] == ["code"] else raw)
    parser = build_parser()
    arguments = parser.parse_args(raw)

    if getattr(arguments, "command", None) == "internal-service":
        if bool(getattr(arguments, "self_check", False)):
            return run_service(arguments.service, self_check=True)
        return run_service(arguments.service)

    if getattr(arguments, "command", None) == "internal-agy-media-gate":
        from agentos.providers.antigravity_cli.media_gate import main as run_media_gate

        return run_media_gate([])

    profile = runtime_profile()
    if arguments.version:
        sys.stdout.write(f"orin {profile.version} ({profile.kind})\n")
        return 0

    paths = orin_paths()
    console = default_console(verbose=getattr(arguments, "verbose", False))
    command = "uninstall" if arguments.uninstall else "update" if arguments.update else getattr(arguments, "command", None)

    try:
        if command == "serve":
            from .serve import command_serve
            return command_serve(
                paths,
                profile,
                console,
                local_voice=bool(getattr(arguments, "local_voice", False)),
                multiprocess=bool(getattr(arguments, "multiprocess", False)),
            )
        if command == "server":
            from .server_ops import command_server
            return command_server(arguments, paths, console)
        if command == "autostart":
            return command_autostart(arguments, profile, console)
        if command == "user":
            from .users import command_user
            return command_user(arguments, paths, console)
        if command == "invite":
            from .users import command_invite
            return command_invite(arguments, paths, console)
        if command == "token":
            from .users import command_token
            return command_token(arguments, paths, console)
        if command == "pipeline":
            from .pipelines import command_pipeline
            return command_pipeline(arguments, paths, console)
        if command in (None, "start"):
            return command_start(arguments, paths, profile, console)
        if command == "stop":
            return command_stop(paths, console)
        if command == "restart":
            return command_restart(arguments, paths, profile, console)
        if command == "update":
            return command_update(paths, profile, console, arguments)
        if command == "uninstall":
            return command_uninstall(paths, profile, console, arguments)
        if command == "status":
            return command_status(paths, profile, console)
        if command == "doctor":
            return command_doctor(paths, profile, console, arguments)
        if command == "db":
            return command_db(paths, console, arguments)
        if command == "logs":
            return command_logs(arguments, paths, console)
    except KeyboardInterrupt:
        console.line("")
        return 130
    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
