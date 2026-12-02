#!/usr/bin/env python3
"""Fail CI on any new Ruff (F, E9, B) violation above .ruff-baseline.json (Etapa 3.24 / R-76)."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = REPO_ROOT / ".ruff-baseline.json"
DEFAULT_TARGETS = ("src", "tests")


def _normalize_path(raw: str, root: Path) -> str:
    p = Path(raw)
    try:
        rel = p.resolve().relative_to(root.resolve())
        return rel.as_posix()
    except Exception:
        return raw.replace("\\", "/")


def count_violations(items: list[dict], *, root: Path = REPO_ROOT) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for item in items:
        code = str(item.get("code") or "UNKNOWN").strip()
        filename = _normalize_path(str(item.get("filename") or ""), root)
        counts[f"{filename}::{code}"] += 1
    return dict(sorted(counts.items()))


def compare_against_baseline(
    current: dict[str, int],
    baseline: dict[str, int],
) -> list[tuple[str, int, int]]:
    regressions: list[tuple[str, int, int]] = []
    for key, count in sorted(current.items()):
        allowed = int(baseline.get(key, 0))
        if count > allowed:
            regressions.append((key, allowed, count))
    return regressions


def run_ruff_json(targets: tuple[str, ...] = DEFAULT_TARGETS, *, root: Path = REPO_ROOT) -> list[dict]:
    cmd = [sys.executable, "-m", "ruff", "check", "--output-format", "json", *targets]
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"ruff failed (exit {proc.returncode}): {proc.stderr.strip()}")
    raw = proc.stdout.strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    if not isinstance(parsed, list):
        raise RuntimeError("Unexpected ruff JSON output")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Ruff violations do not exceed baseline.")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("targets", nargs="*", default=list(DEFAULT_TARGETS))
    args = parser.parse_args(argv)

    items = run_ruff_json(tuple(args.targets), root=REPO_ROOT)
    current = count_violations(items, root=REPO_ROOT)

    if args.update_baseline:
        args.baseline.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Updated {args.baseline} with {sum(current.values())} baseline violation(s) across {len(current)} entries.")
        return 0

    if not args.baseline.exists():
        print(f"Baseline file missing: {args.baseline}", file=sys.stderr)
        return 2
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    regressions = compare_against_baseline(current, baseline)
    if regressions:
        print("New Ruff violations above baseline:", file=sys.stderr)
        for key, allowed, actual in regressions:
            print(f"  {key}: allowed={allowed}, actual={actual}", file=sys.stderr)
        return 1
    print(f"Ruff baseline OK ({sum(current.values())} existing <= {sum(baseline.values())} baseline).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
