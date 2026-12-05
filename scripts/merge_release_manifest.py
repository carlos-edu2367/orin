"""Fold the Windows and Linux build outputs into one release manifest.

The flat top-level fields (``archive_url``, ``archive_sha256``) keep
representing Windows exactly as they always have: an ``install.ps1`` already
sitting on someone's machine only ever reads those four names, and it has no
way to learn about a ``platforms`` key it was written before. Breaking that
would silently break ``orin update`` for every existing Windows install the
next time this script runs. Linux — which never existed in the manifest
before this script did — is added purely as a new nested key, never as a
replacement for the flat shape.
"""
from __future__ import annotations

import argparse
import json
import sys

_REQUIRED_WINDOWS_FIELDS = ("version", "archive_url", "archive_sha256")
_REQUIRED_LINUX_FIELDS = ("archive_url", "archive_sha256")
_REQUIRED_ANDROID_ABIS = ("arm64-v8a", "universal")
_REQUIRED_ANDROID_FIELDS = ("apk_url", "apk_sha256")


def _validate_android_manifest(android: dict) -> dict[str, dict[str, str]]:
    if not isinstance(android, dict):
        raise ValueError("android manifest must be a JSON object")
    android_entry: dict[str, dict[str, str]] = {}
    for abi in _REQUIRED_ANDROID_ABIS:
        raw_abi = android.get(abi)
        if not isinstance(raw_abi, dict):
            raise ValueError(f"android manifest is missing '{abi}'")
        abi_entry: dict[str, str] = {}
        for field in _REQUIRED_ANDROID_FIELDS:
            value = raw_abi.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"android manifest '{abi}' is missing '{field}'")
            abi_entry[field] = value
        sig_url = raw_abi.get("apk_sig_url")
        if isinstance(sig_url, str) and sig_url.strip():
            abi_entry["apk_sig_url"] = sig_url
        android_entry[abi] = abi_entry
    return android_entry


def merge_manifest(
    windows: dict,
    linux: dict,
    *,
    release_url: str,
    android: dict | None = None,
) -> dict:
    for field in _REQUIRED_WINDOWS_FIELDS:
        if not windows.get(field):
            raise ValueError(f"windows manifest is missing '{field}'")
    for field in _REQUIRED_LINUX_FIELDS:
        if not linux.get(field):
            raise ValueError(f"linux manifest is missing '{field}'")
    linux_entry = {
        "archive_url": linux["archive_url"],
        "archive_sha256": linux["archive_sha256"],
    }
    if linux.get("archive_sig_url"):
        linux_entry["archive_sig_url"] = linux["archive_sig_url"]
    platforms: dict[str, object] = {
        "linux-x64": linux_entry,
    }
    if android is not None:
        platforms["android-apk"] = _validate_android_manifest(android)
    manifest = {
        "version": windows["version"],
        "archive_url": windows["archive_url"],
        "archive_sha256": windows["archive_sha256"],
        "release_url": release_url,
        "platforms": platforms,
    }
    if windows.get("archive_sig_url"):
        manifest["archive_sig_url"] = windows["archive_sig_url"]
    return manifest


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="merge_release_manifest.py",
        usage="merge_release_manifest.py <windows.json> <linux.json> <release_url> [--android <android.json>]",
    )
    parser.add_argument("windows_path")
    parser.add_argument("linux_path")
    parser.add_argument("release_url")
    parser.add_argument("--android", dest="android_path", default=None)
    try:
        args = parser.parse_args(argv[1:])
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    with open(args.windows_path, encoding="utf-8") as handle:
        windows = json.load(handle)
    with open(args.linux_path, encoding="utf-8") as handle:
        linux = json.load(handle)
    android = None
    if args.android_path is not None:
        with open(args.android_path, encoding="utf-8") as handle:
            android = json.load(handle)
    manifest = merge_manifest(windows, linux, release_url=args.release_url, android=android)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
