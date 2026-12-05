import json
import subprocess
import sys
from pathlib import Path

from scripts.merge_release_manifest import merge_manifest


def test_merge_keeps_windows_fields_flat_for_backward_compatibility():
    windows = {"version": "0.3.0", "archive_url": "https://x/Orin-0.3.0-windows-x64.zip", "archive_sha256": "a" * 64}
    linux = {"archive_url": "https://x/Orin-0.3.0-linux-x64.tar.gz", "archive_sha256": "b" * 64}

    manifest = merge_manifest(windows, linux, release_url="https://x/releases/tag/v0.3.0")

    assert manifest["version"] == "0.3.0"
    assert manifest["archive_url"] == windows["archive_url"]
    assert manifest["archive_sha256"] == windows["archive_sha256"]
    assert manifest["release_url"] == "https://x/releases/tag/v0.3.0"


def test_merge_nests_linux_under_platforms():
    windows = {"version": "0.3.0", "archive_url": "https://x/win.zip", "archive_sha256": "a" * 64}
    linux = {"archive_url": "https://x/Orin-0.3.0-linux-x64.tar.gz", "archive_sha256": "b" * 64}

    manifest = merge_manifest(windows, linux, release_url="https://x/releases/tag/v0.3.0")

    assert manifest["platforms"]["linux-x64"] == {
        "archive_url": "https://x/Orin-0.3.0-linux-x64.tar.gz",
        "archive_sha256": "b" * 64,
    }
    # A raiz do manifesto não ganha nenhuma chave nova além de "platforms":
    # um install.ps1 já instalado só sabe procurar as quatro chaves originais.
    assert set(manifest.keys()) == {"version", "archive_url", "archive_sha256", "release_url", "platforms"}


def test_merge_rejects_a_windows_manifest_missing_required_fields():
    import pytest

    with pytest.raises(ValueError, match="archive_sha256"):
        merge_manifest({"version": "0.3.0", "archive_url": "https://x/win.zip"}, {"archive_url": "https://x/l.tar.gz", "archive_sha256": "b" * 64}, release_url="https://x")


def test_cli_writes_the_merged_manifest_to_stdout(tmp_path: Path):
    windows_file = tmp_path / "windows.json"
    linux_file = tmp_path / "linux.json"
    windows_file.write_text(json.dumps({"version": "0.3.0", "archive_url": "https://x/win.zip", "archive_sha256": "a" * 64}), encoding="utf-8")
    linux_file.write_text(json.dumps({"archive_url": "https://x/l.tar.gz", "archive_sha256": "b" * 64}), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "scripts/merge_release_manifest.py", str(windows_file), str(linux_file), "https://x/releases/tag/v0.3.0"],
        capture_output=True, text=True, check=True,
    )

    output = json.loads(result.stdout)
    assert output["version"] == "0.3.0"
    assert output["platforms"]["linux-x64"]["archive_url"] == "https://x/l.tar.gz"


def test_merge_propagates_optional_archive_sig_urls():
    windows = {
        "version": "0.14.0",
        "archive_url": "https://x/Orin-0.14.0-windows-x64.zip",
        "archive_sha256": "a" * 64,
        "archive_sig_url": "https://x/Orin-0.14.0-windows-x64.zip.sig",
    }
    linux = {
        "archive_url": "https://x/Orin-0.14.0-linux-x64.tar.gz",
        "archive_sha256": "b" * 64,
        "archive_sig_url": "https://x/Orin-0.14.0-linux-x64.tar.gz.sig",
    }
    manifest = merge_manifest(windows, linux, release_url="https://x/releases/tag/v0.14.0")
    assert manifest["archive_sig_url"] == windows["archive_sig_url"]
    assert manifest["platforms"]["linux-x64"]["archive_sig_url"] == linux["archive_sig_url"]
    assert "android-apk" not in manifest["platforms"]


def test_merge_attaches_android_dual_apk_with_optional_sig_urls():
    windows = {"version": "1.0.0", "archive_url": "https://x/win.zip", "archive_sha256": "a" * 64}
    linux = {"archive_url": "https://x/linux.tar.gz", "archive_sha256": "b" * 64}
    android = {
        "arm64-v8a": {
            "apk_url": "https://x/orin-pulse-v1.0.0-arm64-v8a.apk",
            "apk_sha256": "c" * 64,
            "apk_sig_url": "https://x/orin-pulse-v1.0.0-arm64-v8a.apk.sig",
        },
        "universal": {
            "apk_url": "https://x/orin-pulse-v1.0.0-universal.apk",
            "apk_sha256": "d" * 64,
        },
    }

    manifest = merge_manifest(
        windows,
        linux,
        release_url="https://x/releases/tag/v1.0.0",
        android=android,
    )

    assert manifest["platforms"]["android-apk"] == {
        "arm64-v8a": {
            "apk_url": "https://x/orin-pulse-v1.0.0-arm64-v8a.apk",
            "apk_sha256": "c" * 64,
            "apk_sig_url": "https://x/orin-pulse-v1.0.0-arm64-v8a.apk.sig",
        },
        "universal": {
            "apk_url": "https://x/orin-pulse-v1.0.0-universal.apk",
            "apk_sha256": "d" * 64,
        },
    }


def test_merge_rejects_invalid_android_manifest():
    import pytest

    windows = {"version": "1.0.0", "archive_url": "https://x/win.zip", "archive_sha256": "a" * 64}
    linux = {"archive_url": "https://x/linux.tar.gz", "archive_sha256": "b" * 64}

    with pytest.raises(ValueError, match="arm64-v8a"):
        merge_manifest(windows, linux, release_url="https://x", android={})

    with pytest.raises(ValueError, match="universal"):
        merge_manifest(
            windows,
            linux,
            release_url="https://x",
            android={"arm64-v8a": {"apk_url": "https://x/a.apk", "apk_sha256": "c" * 64}},
        )

    with pytest.raises(ValueError, match="apk_sha256"):
        merge_manifest(
            windows,
            linux,
            release_url="https://x",
            android={
                "arm64-v8a": {"apk_url": "https://x/a.apk", "apk_sha256": "   "},
                "universal": {"apk_url": "https://x/u.apk", "apk_sha256": "d" * 64},
            },
        )

    with pytest.raises(ValueError, match="apk_url"):
        merge_manifest(
            windows,
            linux,
            release_url="https://x",
            android={
                "arm64-v8a": {"apk_url": "https://x/a.apk", "apk_sha256": "c" * 64},
                "universal": {"apk_sha256": "d" * 64},
            },
        )


def test_cli_supports_optional_android_flag(tmp_path: Path):
    windows_file = tmp_path / "windows.json"
    linux_file = tmp_path / "linux.json"
    android_file = tmp_path / "android.json"
    windows_file.write_text(
        json.dumps({"version": "1.0.0", "archive_url": "https://x/win.zip", "archive_sha256": "a" * 64}),
        encoding="utf-8",
    )
    linux_file.write_text(
        json.dumps({"archive_url": "https://x/l.tar.gz", "archive_sha256": "b" * 64}),
        encoding="utf-8",
    )
    android_file.write_text(
        json.dumps(
            {
                "arm64-v8a": {
                    "apk_url": "https://x/orin-pulse-v1.0.0-arm64-v8a.apk",
                    "apk_sha256": "c" * 64,
                    "apk_sig_url": "https://x/orin-pulse-v1.0.0-arm64-v8a.apk.sig",
                },
                "universal": {
                    "apk_url": "https://x/orin-pulse-v1.0.0-universal.apk",
                    "apk_sha256": "d" * 64,
                    "apk_sig_url": "https://x/orin-pulse-v1.0.0-universal.apk.sig",
                },
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "scripts/merge_release_manifest.py",
            str(windows_file),
            str(linux_file),
            "https://x/releases/tag/v1.0.0",
            "--android",
            str(android_file),
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    output = json.loads(result.stdout)
    assert output["version"] == "1.0.0"
    assert output["platforms"]["android-apk"]["arm64-v8a"]["apk_sig_url"].endswith(".apk.sig")
    assert output["platforms"]["android-apk"]["universal"]["apk_sha256"] == "d" * 64

