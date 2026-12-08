"""Unified safe file download contract for conversation files and profile files (R-69 & P1-1).

Preserves inline rendering for safe images, PDF, and audio/video media types in full parity
with ``src/agentos/uploads/media.py``, while forcing active/scriptable types (.svg, .html,
.xhtml, .js, .xml) and opaque downloads to ``Content-Disposition: attachment`` with
``application/octet-stream``, ``X-Content-Type-Options: nosniff``, and ``Cache-Control: private, no-store``.

Provides ``open_regular_file_confined(base_anchor_dir, managed_subpath)`` for anti-TOCTOU
confined file opening from a trusted anchor directory without following symlinks or
reparse points in any managed segment (POSIX ``dir_fd`` + ``O_NOFOLLOW``; Windows
``ntdll.NtCreateFile`` with ``RootDirectory`` + ``FILE_OPEN_REPARSE_POINT`` +
``GetFileInformationByHandle`` + ``GetFinalPathNameByHandleW`` + ``msvcrt.open_osfhandle``).
"""
from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import stat
import sys
from typing import BinaryIO
from urllib.parse import quote

INLINE_SAFE_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        # Safe raster images
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        # PDF
        "application/pdf",
        # Audio (parity with uploads/media.py:70-96)
        "audio/mpeg",
        "audio/wav",
        "audio/ogg",
        "audio/opus",
        "audio/flac",
        "audio/aac",
        "audio/mp4",
        "audio/webm",
        # Video (parity with uploads/media.py:70-96)
        "video/mp4",
        "video/webm",
        "video/quicktime",
        "video/x-matroska",
    }
)

INLINE_BLOCKED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".svg",
        ".svgz",
        ".html",
        ".htm",
        ".xhtml",
        ".js",
        ".mjs",
        ".cjs",
        ".xml",
        ".xsl",
        ".xslt",
    }
)

INLINE_BLOCKED_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        "image/svg+xml",
        "text/html",
        "application/xhtml+xml",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "text/xml",
        "application/xml",
    }
)

_ASCII_FALLBACK_RE = re.compile(r"[^A-Za-z0-9._\- ]+")


class ConfinedFileTooLargeError(ValueError):
    """Raised when an opened confined regular file exceeds ``max_bytes``."""

    def __init__(self, size: int, max_bytes: int) -> None:
        super().__init__(f"File size {size} exceeds maximum allowed {max_bytes} bytes")
        self.size = int(size)
        self.max_bytes = int(max_bytes)


def _safe_filename(filename: str) -> str:
    base = Path(str(filename or "download")).name
    cleaned = base.replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    return cleaned or "download"


def _content_disposition_value(disposition: str, filename: str) -> str:
    clean_name = _safe_filename(filename)
    ascii_fallback = _ASCII_FALLBACK_RE.sub("_", clean_name).replace('"', "'").strip() or "download"
    encoded = quote(clean_name, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def resolve_safe_download(
    filename: str,
    media_type: str,
    *,
    disposition: str = "attachment",
    opaque: bool = False,
) -> tuple[str, str, dict[str, str]]:
    """Return ``(effective_media_type, effective_disposition, headers)`` enforcing R-69."""
    clean_name = _safe_filename(filename)
    ext = Path(clean_name).suffix.lower()
    raw_mime = str(media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    requested = "inline" if str(disposition or "").strip().lower() == "inline" else "attachment"

    is_blocked = ext in INLINE_BLOCKED_EXTENSIONS or raw_mime in INLINE_BLOCKED_MEDIA_TYPES
    if opaque or is_blocked:
        effective_disposition = "attachment"
        effective_media_type = "application/octet-stream"
    elif requested == "inline" and raw_mime in INLINE_SAFE_MEDIA_TYPES:
        effective_disposition = "inline"
        effective_media_type = raw_mime
    else:
        effective_disposition = "attachment"
        effective_media_type = raw_mime or "application/octet-stream"

    headers = download_headers(clean_name, effective_media_type, effective_disposition)
    return effective_media_type, effective_disposition, headers


def download_headers(
    filename: str,
    media_type: str = "application/octet-stream",
    disposition: str = "attachment",
) -> dict[str, str]:
    """Build hardened HTTP download headers with RFC 5987 ``filename*``, ``nosniff``, and ``no-store``."""
    clean_name = _safe_filename(filename)
    ext = Path(clean_name).suffix.lower()
    raw_mime = str(media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    effective_disp = "inline" if str(disposition or "").strip().lower() == "inline" else "attachment"
    if (
        effective_disp == "inline"
        and (
            ext in INLINE_BLOCKED_EXTENSIONS
            or raw_mime in INLINE_BLOCKED_MEDIA_TYPES
            or raw_mime not in INLINE_SAFE_MEDIA_TYPES
        )
    ):
        effective_disp = "attachment"
    return {
        "Content-Disposition": _content_disposition_value(effective_disp, clean_name),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }


def _parse_managed_subpath(managed_subpath: str) -> tuple[str, ...]:
    """Validate and split a relative POSIX-style ``managed_subpath`` with zero traversal or Windows drive escapes."""
    if not isinstance(managed_subpath, str):
        raise PermissionError("managed_subpath must be a string")
    raw = managed_subpath
    if not raw or "\x00" in raw or "\\" in raw or ":" in raw:
        raise PermissionError("Invalid characters in managed_subpath")
    if raw.startswith("/") or raw.endswith("/"):
        raise PermissionError("managed_subpath must be relative without leading/trailing slash")
    parts = raw.split("/")
    for seg in parts:
        if not seg or seg in {".", ".."}:
            raise PermissionError("Invalid path segment in managed_subpath")
    return tuple(parts)


# ---------------------------------------------------------------------------
# Windows kernel-handle relative walk (ntdll.NtCreateFile + RootDirectory)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _OBJ_CASE_INSENSITIVE = 0x00000040
    _FILE_OPEN = 0x00000001
    _FILE_DIRECTORY_FILE = 0x00000001
    _FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
    _FILE_NON_DIRECTORY_FILE = 0x00000040
    _FILE_OPEN_REPARSE_POINT = 0x00200000
    _FILE_LIST_DIRECTORY = 0x00000001
    _FILE_READ_DATA = 0x00000001
    _FILE_TRAVERSE = 0x00000020
    _FILE_READ_ATTRIBUTES = 0x00000080
    _SYNCHRONIZE = 0x00100000
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _OPEN_EXISTING = 3
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
    _STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
    _STATUS_OBJECT_NAME_INVALID = 0xC0000033

    class _UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", ctypes.c_ushort),
            ("MaximumLength", ctypes.c_ushort),
            ("Buffer", ctypes.c_wchar_p),
        ]

    class _OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Length", ctypes.c_ulong),
            ("RootDirectory", ctypes.c_void_p),
            ("ObjectName", ctypes.POINTER(_UNICODE_STRING)),
            ("Attributes", ctypes.c_ulong),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    class _IO_STATUS_BLOCK(ctypes.Structure):
        _fields_ = [
            ("Status", ctypes.c_void_p),
            ("Information", ctypes.c_size_t),
        ]

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=False)

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
    ]
    _kernel32.GetFileInformationByHandle.restype = wintypes.BOOL

    _kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD

    _ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.ULONG,
        ctypes.POINTER(_OBJECT_ATTRIBUTES),
        ctypes.POINTER(_IO_STATUS_BLOCK),
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
    ]
    _ntdll.NtCreateFile.restype = ctypes.c_uint32

    def _win_normalize_nt_path(raw_path: str) -> str:
        text = str(raw_path or "")
        if text.startswith("\\\\?\\UNC\\"):
            text = "\\\\" + text[8:]
        elif text.startswith("\\\\?\\"):
            text = text[4:]
        return os.path.normcase(os.path.normpath(text))

    def _win_open_anchor_dir(base_anchor_dir: Path) -> int:
        handle = _kernel32.CreateFileW(
            str(base_anchor_dir),
            _FILE_LIST_DIRECTORY | _FILE_TRAVERSE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (2, 3):
                raise FileNotFoundError(f"Anchor directory not found: {base_anchor_dir}")
            raise PermissionError(f"Unable to open anchor directory (winerr={err})")
        return int(handle)

    def _win_nt_open_relative(
        parent_handle: int,
        segment: str,
        *,
        is_directory: bool,
    ) -> int:
        buf = ctypes.create_unicode_buffer(segment)
        ustr = _UNICODE_STRING()
        ustr.Length = len(segment) * 2
        ustr.MaximumLength = (len(segment) + 1) * 2
        ustr.Buffer = ctypes.cast(buf, ctypes.c_wchar_p)

        obj_attr = _OBJECT_ATTRIBUTES()
        obj_attr.Length = ctypes.sizeof(_OBJECT_ATTRIBUTES)
        obj_attr.RootDirectory = ctypes.c_void_p(parent_handle)
        obj_attr.ObjectName = ctypes.pointer(ustr)
        obj_attr.Attributes = _OBJ_CASE_INSENSITIVE
        obj_attr.SecurityDescriptor = None
        obj_attr.SecurityQualityOfService = None

        iosb = _IO_STATUS_BLOCK()
        out_handle = wintypes.HANDLE()

        if is_directory:
            desired_access = _FILE_LIST_DIRECTORY | _FILE_TRAVERSE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
            create_options = _FILE_OPEN_REPARSE_POINT | _FILE_DIRECTORY_FILE
        else:
            desired_access = _FILE_READ_DATA | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
            create_options = (
                _FILE_OPEN_REPARSE_POINT | _FILE_NON_DIRECTORY_FILE | _FILE_SYNCHRONOUS_IO_NONALERT
            )

        status = int(
            _ntdll.NtCreateFile(
                ctypes.byref(out_handle),
                desired_access,
                ctypes.byref(obj_attr),
                ctypes.byref(iosb),
                None,
                0,
                _FILE_SHARE_ALL,
                _FILE_OPEN,
                create_options,
                None,
                0,
            )
        )
        if status != 0:
            if status in (_STATUS_OBJECT_NAME_NOT_FOUND, _STATUS_OBJECT_PATH_NOT_FOUND):
                raise FileNotFoundError(f"Path segment not found: {segment}")
            if status == _STATUS_OBJECT_NAME_INVALID:
                raise PermissionError(f"Invalid path segment: {segment}")
            raise PermissionError(f"Confined NtCreateFile rejected segment {segment!r} (status=0x{status:08X})")
        return int(out_handle.value)

    def _win_get_file_attributes(handle: int) -> int:
        info = _BY_HANDLE_FILE_INFORMATION()
        ok = _kernel32.GetFileInformationByHandle(wintypes.HANDLE(handle), ctypes.byref(info))
        if not ok:
            err = ctypes.get_last_error()
            raise PermissionError(f"GetFileInformationByHandle failed (winerr={err})")
        return int(info.dwFileAttributes)

    def _win_get_final_path(handle: int) -> str:
        needed = _kernel32.GetFinalPathNameByHandleW(wintypes.HANDLE(handle), None, 0, 0)
        if needed == 0:
            err = ctypes.get_last_error()
            raise PermissionError(f"GetFinalPathNameByHandleW failed (winerr={err})")
        buf = ctypes.create_unicode_buffer(needed + 1)
        written = _kernel32.GetFinalPathNameByHandleW(wintypes.HANDLE(handle), buf, needed + 1, 0)
        if written == 0:
            err = ctypes.get_last_error()
            raise PermissionError(f"GetFinalPathNameByHandleW failed (winerr={err})")
        return buf.value

    def _open_confined_windows(
        base_anchor_dir: Path,
        segments: tuple[str, ...],
        *,
        max_bytes: int | None,
    ) -> tuple[BinaryIO, int]:
        cur_handle: int | None = None
        leaf_handle: int | None = None
        try:
            cur_handle = _win_open_anchor_dir(base_anchor_dir)
            anchor_final = _win_normalize_nt_path(_win_get_final_path(cur_handle))

            for seg in segments[:-1]:
                next_handle = _win_nt_open_relative(cur_handle, seg, is_directory=True)
                try:
                    attrs = _win_get_file_attributes(next_handle)
                    if (attrs & _FILE_ATTRIBUTE_REPARSE_POINT) != 0:
                        raise PermissionError(f"Reparse point/symlink blocked in directory segment: {seg}")
                    if (attrs & _FILE_ATTRIBUTE_DIRECTORY) == 0:
                        raise PermissionError(f"Path segment is not a directory: {seg}")
                except BaseException:
                    _kernel32.CloseHandle(wintypes.HANDLE(next_handle))
                    raise
                _kernel32.CloseHandle(wintypes.HANDLE(cur_handle))
                cur_handle = next_handle

            leaf_name = segments[-1]
            leaf_handle = _win_nt_open_relative(cur_handle, leaf_name, is_directory=False)
            leaf_attrs = _win_get_file_attributes(leaf_handle)
            if (leaf_attrs & _FILE_ATTRIBUTE_REPARSE_POINT) != 0:
                raise PermissionError(f"Reparse point/symlink blocked on leaf file: {leaf_name}")
            if (leaf_attrs & _FILE_ATTRIBUTE_DIRECTORY) != 0:
                raise PermissionError(f"Target is a directory, not a regular file: {leaf_name}")

            # Defense in depth: verify final canonical path is strictly inside base_anchor_dir.
            leaf_final = _win_normalize_nt_path(_win_get_final_path(leaf_handle))
            anchor_prefix = anchor_final.rstrip("\\/") + os.sep
            if not leaf_final.startswith(anchor_prefix):
                raise PermissionError("Confined final path escaped base_anchor_dir")

            fd = msvcrt.open_osfhandle(leaf_handle, os.O_RDONLY | os.O_BINARY)
            # Ownership of leaf_handle has transferred to fd.
            leaf_handle = None
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise PermissionError("Target is not a regular file")
                if max_bytes is not None and st.st_size > int(max_bytes):
                    raise ConfinedFileTooLargeError(int(st.st_size), int(max_bytes))
                file_obj = os.fdopen(fd, "rb")
                return file_obj, int(st.st_size)
            except BaseException:
                os.close(fd)
                raise
        finally:
            if leaf_handle is not None:
                _kernel32.CloseHandle(wintypes.HANDLE(leaf_handle))
            if cur_handle is not None:
                _kernel32.CloseHandle(wintypes.HANDLE(cur_handle))


def _open_confined_posix(
    base_anchor_dir: Path,
    segments: tuple[str, ...],
    *,
    max_bytes: int | None,
) -> tuple[BinaryIO, int]:
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)

    cur_fd: int | None = None
    leaf_fd: int | None = None
    try:
        cur_fd = os.open(str(base_anchor_dir), os.O_RDONLY | o_dir | o_cloexec)
        for seg in segments[:-1]:
            try:
                next_fd = os.open(seg, os.O_RDONLY | o_dir | o_nofollow | o_cloexec, dir_fd=cur_fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES, errno.EPERM):
                    raise PermissionError(f"Symlink or invalid directory segment blocked: {seg}") from exc
                if exc.errno == errno.ENOENT:
                    raise FileNotFoundError(f"Path segment not found: {seg}") from exc
                raise PermissionError(f"Unable to traverse confined segment: {seg}") from exc
            os.close(cur_fd)
            cur_fd = next_fd

        leaf_name = segments[-1]
        try:
            leaf_fd = os.open(leaf_name, os.O_RDONLY | o_nofollow | o_cloexec, dir_fd=cur_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EISDIR, errno.EACCES, errno.EPERM):
                raise PermissionError(f"Symlink or invalid file blocked: {leaf_name}") from exc
            if exc.errno == errno.ENOENT:
                raise FileNotFoundError(f"File not found: {leaf_name}") from exc
            raise PermissionError(f"Unable to open confined file: {leaf_name}") from exc

        st = os.fstat(leaf_fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError("Target is not a regular file")
        if max_bytes is not None and st.st_size > int(max_bytes):
            raise ConfinedFileTooLargeError(int(st.st_size), int(max_bytes))

        fd_to_wrap = leaf_fd
        leaf_fd = None
        return os.fdopen(fd_to_wrap, "rb"), int(st.st_size)
    finally:
        if leaf_fd is not None:
            os.close(leaf_fd)
        if cur_fd is not None:
            os.close(cur_fd)


def open_regular_file_confined(
    base_anchor_dir: Path | str,
    managed_subpath: str,
    *,
    max_bytes: int | None = None,
) -> tuple[BinaryIO, int]:
    """Open a regular file confined strictly inside ``base_anchor_dir`` without following any symlink/reparse point.

    Returns ``(binary_file_object, file_size_bytes)``.
    Raises:
    - ``PermissionError`` (HTTP 403): traversal, symlink/reparse point in any managed segment or leaf, non-regular file.
    - ``FileNotFoundError`` (HTTP 404): missing segment or file.
    - ``ConfinedFileTooLargeError`` (HTTP 413): file size exceeds ``max_bytes``.
    """
    anchor = Path(base_anchor_dir)
    if not anchor.is_dir():
        raise FileNotFoundError(f"Anchor directory does not exist: {anchor}")
    segments = _parse_managed_subpath(managed_subpath)
    if sys.platform == "win32":
        return _open_confined_windows(anchor, segments, max_bytes=max_bytes)
    return _open_confined_posix(anchor, segments, max_bytes=max_bytes)


__all__ = [
    "ConfinedFileTooLargeError",
    "INLINE_BLOCKED_EXTENSIONS",
    "INLINE_BLOCKED_MEDIA_TYPES",
    "INLINE_SAFE_MEDIA_TYPES",
    "download_headers",
    "open_regular_file_confined",
    "resolve_safe_download",
]
