#!/usr/bin/env python3
"""Verify executed pytest count does not silently drop below OS-calibrated floor (Etapa 3.24 / R-76)."""
from __future__ import annotations

import argparse
from pathlib import Path
import platform
import sys
import xml.etree.ElementTree as ET

# Calibrated to ~95% of executed Python tests per OS (accommodating legitimate OS-specific skips
# such as Windows DPAPI / Job Objects on Linux).
TEST_FLOOR_BY_OS: dict[str, int] = {
    "windows": 950,
    "ubuntu": 900,
    "linux": 900,
}


def detect_os_key(override: str | None = None) -> str:
    raw = (override or platform.system()).strip().lower()
    if raw.startswith("win"):
        return "windows"
    if raw in ("ubuntu", "linux"):
        return "ubuntu"
    return raw


def count_executed_from_junit(xml_path: Path) -> tuple[int, int, int]:
    """Return (executed_passed, skipped, failed_or_errored) from a pytest JUnit XML report."""
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    total = 0
    skipped = 0
    failures = 0
    errors = 0
    for suite in suites:
        total += int(suite.attrib.get("tests", 0))
        skipped += int(suite.attrib.get("skipped", 0))
        failures += int(suite.attrib.get("failures", 0))
        errors += int(suite.attrib.get("errors", 0))
    passed = max(0, total - skipped - failures - errors)
    return passed, skipped, failures + errors


def check_floor(passed: int, *, os_key: str) -> tuple[bool, int]:
    key = detect_os_key(os_key)
    floor = TEST_FLOOR_BY_OS.get(key, 900)
    return passed >= floor, floor


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify pytest executed count meets OS floor.")
    parser.add_argument("--junit-xml", type=Path, default=None)
    parser.add_argument("--passed", type=int, default=None)
    parser.add_argument("--os", dest="os_name", default=None)
    args = parser.parse_args(argv)

    os_key = detect_os_key(args.os_name)
    if args.passed is not None:
        passed = args.passed
    elif args.junit_xml is not None:
        if not args.junit_xml.exists():
            print(f"JUnit XML file not found: {args.junit_xml}", file=sys.stderr)
            return 2
        passed, _skipped, failed = count_executed_from_junit(args.junit_xml)
        if failed > 0:
            print(f"Test suite reported {failed} failure(s)/error(s).", file=sys.stderr)
            return 1
    else:
        print("Provide either --junit-xml or --passed.", file=sys.stderr)
        return 2

    ok, floor = check_floor(passed, os_key=os_key)
    if not ok:
        print(f"Test floor FAILED for {os_key}: passed={passed} < floor={floor}", file=sys.stderr)
        return 1
    print(f"Test floor OK for {os_key}: passed={passed} >= floor={floor}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
