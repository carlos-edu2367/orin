"""End-to-end smoke test for a frozen Orin release bundle (Onda 2 / R-29).

Starts the packaged ``orin`` executable inside an isolated temporary directory
with ``DATABASE_URL`` cleared and an ephemeral port, waits for ``/healthz``,
``/readyz`` and ``GET /`` containing ``<div id="root"``, then shuts it down
cleanly and exits 0.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _default_executable(runtime_dir: Path) -> Path:
    exe_name = "orin.exe" if os.name == "nt" else "orin"
    direct = runtime_dir / exe_name
    if direct.is_file():
        return direct
    for candidate in runtime_dir.rglob(exe_name):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Packaged runtime executable '{exe_name}' not found under {runtime_dir}")


def _http_get(url: str, timeout: float = 3.0) -> tuple[int, str]:
    with urlopen(url, timeout=timeout) as resp:  # noqa: S310 - loopback smoke target only
        return int(resp.status), resp.read().decode("utf-8", errors="replace")


def run_bundle_smoke(executable: Path, *, timeout_seconds: float = 60.0) -> None:
    port = _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="orin-bundle-smoke-") as tmp:
        root = Path(tmp)
        env = dict(os.environ)
        env.pop("DATABASE_URL", None)
        env["ORIN_HOME"] = str(root)
        env["ORIN_CONFIG_DIR"] = str(root / "config")
        env["ORIN_DATA_DIR"] = str(root / "data")
        env["ORIN_LOGS_DIR"] = str(root / "logs")
        env["ORIN_CACHE_DIR"] = str(root / "cache")
        env["ORIN_RUN_DIR"] = str(root / "run")
        env["ORIN_NO_BROWSER"] = "1"

        # 1. Verify --version and backend --self-check first
        ver = subprocess.run([str(executable), "--version"], env=env, capture_output=True, text=True, timeout=30)
        if ver.returncode != 0 or "orin " not in ver.stdout.lower():
            raise RuntimeError(f"--version failed (rc={ver.returncode}): {ver.stdout} {ver.stderr}")

        sc = subprocess.run(
            [str(executable), "internal-service", "backend", "--self-check"],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        if sc.returncode != 0:
            raise RuntimeError(f"backend --self-check failed (rc={sc.returncode}): {sc.stdout} {sc.stderr}")

        # 2. Boot the runtime on an ephemeral port and verify /healthz, /readyz and GET /
        proc = subprocess.Popen(
            [str(executable), "start", "--no-browser", "--port", str(port)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + timeout_seconds
            healthy = False
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise RuntimeError(f"orin exited early (rc={proc.returncode}): {out[-1500:]}")
                try:
                    if not healthy:
                        code, _ = _http_get(f"{base_url}/healthz")
                        healthy = code == 200
                    if healthy and not ready:
                        code, _ = _http_get(f"{base_url}/readyz")
                        ready = code == 200
                    if healthy and ready:
                        break
                except (URLError, OSError):
                    pass
                time.sleep(0.5)
            if not (healthy and ready):
                raise RuntimeError(f"Timed out waiting for /healthz and /readyz on {base_url}")

            root_code, root_body = _http_get(f"{base_url}/", timeout=5.0)
            if root_code != 200 or '<div id="root"' not in root_body:
                raise RuntimeError(f"GET / did not serve the built frontend (status={root_code})")
        finally:
            try:
                subprocess.run([str(executable), "stop"], env=env, capture_output=True, timeout=20)
            except Exception:
                pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a frozen Orin release bundle.")
    parser.add_argument("--runtime-dir", type=Path, default=Path("dist/runtime"))
    parser.add_argument("--executable", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args(argv)

    exe = args.executable or _default_executable(args.runtime_dir)
    run_bundle_smoke(exe, timeout_seconds=args.timeout)
    print(f"bundle smoke OK: {exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
