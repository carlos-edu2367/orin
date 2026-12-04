"""Profile-isolated ``SOUL.md`` synchronization for Pulse instances.

Resolves isolated paths per ``(user_id, slug)``:
- Server mode (``profile_files=True``): ``orin_paths().user_root(user_id) / "pulses" / slug / "SOUL.md"``
- Explicit multi-profile ``data_dir``: ``Path(data_dir) / "users" / user_id / "pulses" / slug / "SOUL.md"``
- Local mode (``profile_files=False``): ``orin_user_dir() / "pulses" / slug / "SOUL.md"``
  with idempotent runtime copy of legacy ``<user_dir>/friend/SOUL.md`` on first access for ``slug == "main"``.
"""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import re
import shutil
from typing import Any
import uuid

from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import current_mode
from agentos.installation import orin_paths
from agentos.profile_files.binding import ProfileFolderRejected, resolve_inside
from agentos.settings.paths import orin_user_dir

from .models import (
    PulseInstance,
    PulsePrimaryDeleteError,
    PulseValidationError,
    VALID_MASCOT_FAMILIES,
)
from .persona import (
    DEFAULT_DISPLAY_NAME,
    DEFAULT_MOOD,
    DEFAULT_TRAITS,
    MAX_STYLE_NOTES,
    TRAIT_BOUNDS,
    VALID_BOND_STAGES,
    clamp_traits,
    normalize_orb_theme,
    validate_display_name,
    validate_style_note,
)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_SAFE_PROFILE_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MIN_CANDOR: float = float(TRAIT_BOUNDS["candor"][0])
_CANDOR_LINE_RE = re.compile(
    r"""^([ \t]+['"]?candor['"]?[ \t]*:[ \t]*)([^\r\n#]*?)([ \t]*(?:#[^\r\n]*)?)(\r?\n?)$"""
)
_FLOW_CANDOR_RE = re.compile(
    r"""((?:^|,)[ \t]*['"]?candor['"]?[ \t]*:[ \t]*)([^,}#\r\n]+?)([ \t]*(?=,|$))"""
)
_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}\s+")
_STYLE_NOTES_HEADING_RE = re.compile(
    r"^#{1,6}\s+.*(?:style|collaboration\s+notes|notes|notas)",
    re.IGNORECASE,
)
_YAML_NON_FINITE_TOKENS = frozenset({".nan", ".inf", "+.inf", "-.inf"})
_EMPTY_NOTE_PLACEHOLDERS = frozenset({
    "Sem notas adicionais registradas ainda.",
    "No additional style notes recorded yet.",
})


def validate_pulse_slug(slug: str) -> str:
    clean = str(slug or "").strip()
    if not SLUG_RE.fullmatch(clean):
        raise PulseValidationError(f"Invalid pulse slug: {slug!r}")
    return clean


def _validate_profile_user_id(user_id: str) -> str:
    clean = str(user_id or "").strip()
    if not _SAFE_PROFILE_USER_ID_RE.fullmatch(clean):
        raise PulseValidationError(f"Unsafe user_id for profile-isolated SOUL path: {user_id!r}")
    return clean


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def render_soul_markdown(instance: PulseInstance) -> str:
    """Render a Pulse instance's glass-box persona state to ``SOUL.md`` markdown."""
    norm_traits = clamp_traits(instance.traits)
    traits_lines = "\n".join(f"  {k}: {norm_traits[k]:.2f}" for k in DEFAULT_TRAITS)
    notes_lines = (
        "\n".join(f"- {note}" for note in instance.style_notes)
        if instance.style_notes
        else "- No additional style notes recorded yet."
    )
    nickname = instance.user_nickname or ""
    role_summary = instance.role_summary or ""
    response_language = instance.response_language or "auto"
    legacy_orb = ""
    if isinstance(instance.mascot_config, dict):
        legacy_orb = str(
            instance.mascot_config.get("legacy_orb_theme")
            or instance.mascot_config.get("palette")
            or ""
        )

    lines = [
        "---",
        f"pulse_id: {instance.pulse_id}",
        f"slug: {instance.slug}",
        f"user_id: {instance.user_id}",
        f"bond_stage: {instance.bond_stage}",
        f"affinity_score: {float(instance.affinity_score):.1f}",
        f"current_mood: {instance.current_mood}",
        f"display_name: {instance.display_name}",
        f"user_nickname: {nickname}",
        f"response_language: {response_language}",
        f"role_summary: {role_summary}",
        f"mascot_family: {instance.mascot_family}",
        f"mascot_preset: {instance.mascot_preset}",
        f"autonomy_level: {instance.autonomy_level}",
    ]
    if legacy_orb:
        lines.append(f"orb_theme: {legacy_orb}")
    lines += [
        "traits:",
        traits_lines,
        "---",
        f"# {instance.display_name} — SOUL.md",
        "",
        "## Style & Collaboration Notes",
        notes_lines,
        "",
    ]
    return "\n".join(lines)


def _strip_yaml_scalar_value(raw: str) -> str:
    """Extract a YAML scalar token before an inline ``# ...`` comment and strip surrounding quotes."""
    text_val = raw.strip()
    if not text_val:
        return ""
    if text_val[0] in {"'", '"'}:
        quote = text_val[0]
        end = text_val.find(quote, 1)
        if end != -1:
            return text_val[1:end].strip()
        return text_val.strip("\"'").strip()
    if "#" in text_val:
        text_val = text_val.split("#", 1)[0]
    return text_val.strip().strip("\"'").strip()


def _parse_yaml_float_state(raw: str) -> tuple[float | None, bool]:
    """Parse a YAML numeric scalar into ``(finite_value, is_non_finite)``."""
    cleaned = _strip_yaml_scalar_value(raw)
    if not cleaned:
        return None, False
    if cleaned.lower() in _YAML_NON_FINITE_TOKENS:
        return None, True
    try:
        val = float(cleaned)
    except ValueError:
        return None, False
    if not math.isfinite(val):
        return None, True
    return val, False


def _patch_flow_candor_segment(segment: str, min_candor: float) -> tuple[str, bool]:
    """Surgically clamp ``candor`` inside a YAML flow mapping segment (between ``{`` and ``}``)."""
    changed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal changed
        prefix, raw_val, suffix = match.groups()
        val, is_non_finite = _parse_yaml_float_state(raw_val)
        if is_non_finite or (val is not None and val < min_candor):
            changed = True
            return f"{prefix}{min_candor:.2f}{suffix}"
        return match.group(0)

    updated = _FLOW_CANDOR_RE.sub(_replace, segment)
    return updated, changed


def _parse_flow_traits_body(body: str, target: dict[str, float]) -> None:
    """Parse ``key: value`` trait pairs from inside a YAML flow mapping ``{...}``."""
    for entry in body.split(","):
        if ":" not in entry:
            continue
        raw_k, raw_v = entry.split(":", 1)
        key = raw_k.strip().strip("\"'")
        if key in DEFAULT_TRAITS:
            val, _ = _parse_yaml_float_state(raw_v)
            if val is not None:
                target[key] = val


def patch_frontmatter_candor(
    markdown: str,
    min_candor: float = MIN_CANDOR,
) -> tuple[str, bool]:
    """Surgically clamp ``traits.candor`` in YAML frontmatter without altering free-form Markdown body."""
    text = str(markdown or "")
    if not text.startswith("---"):
        return text, False
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return text, False
    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break
    if closing_idx is None:
        return text, False

    in_traits = False
    in_flow_traits = False
    patched = False
    out_lines = list(lines)
    for idx in range(1, closing_idx):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if in_flow_traits:
            eol_len = 2 if raw_line.endswith("\r\n") else (1 if raw_line.endswith(("\n", "\r")) else 0)
            line_body = raw_line[:-eol_len] if eol_len else raw_line
            eol = raw_line[len(line_body) :]
            close_idx = line_body.find("}")
            if close_idx != -1:
                inner = line_body[:close_idx]
                patched_inner, seg_changed = _patch_flow_candor_segment(inner, min_candor)
                if seg_changed:
                    out_lines[idx] = patched_inner + line_body[close_idx:] + eol
                    patched = True
                in_flow_traits = False
            else:
                code_part, sep, comment_part = line_body.partition("#")
                patched_code, seg_changed = _patch_flow_candor_segment(code_part, min_candor)
                if seg_changed:
                    out_lines[idx] = patched_code + sep + comment_part + eol
                    patched = True
            continue
        if not stripped or stripped.startswith("#"):
            continue
        if in_traits and (raw_line.startswith("  ") or raw_line.startswith("\t")):
            match = _CANDOR_LINE_RE.match(raw_line)
            if match:
                prefix, raw_val, comment, eol = match.groups()
                val, is_non_finite = _parse_yaml_float_state(raw_val)
                if is_non_finite or (val is not None and val < min_candor):
                    out_lines[idx] = f"{prefix}{min_candor:.2f}{comment}{eol}"
                    patched = True
            continue
        in_traits = False
        if ":" in raw_line:
            colon_idx = raw_line.find(":")
            key = raw_line[:colon_idx].strip()
            if key == "traits":
                after_colon = raw_line[colon_idx + 1 :]
                if after_colon.lstrip().startswith("{"):
                    open_idx = raw_line.find("{", colon_idx + 1)
                    close_idx = raw_line.find("}", open_idx + 1)
                    if close_idx != -1:
                        inner = raw_line[open_idx + 1 : close_idx]
                        patched_inner, seg_changed = _patch_flow_candor_segment(inner, min_candor)
                        if seg_changed:
                            out_lines[idx] = raw_line[: open_idx + 1] + patched_inner + raw_line[close_idx:]
                            patched = True
                    else:
                        eol_len = 2 if raw_line.endswith("\r\n") else (1 if raw_line.endswith(("\n", "\r")) else 0)
                        line_body = raw_line[:-eol_len] if eol_len else raw_line
                        eol = raw_line[len(line_body) :]
                        after_open = line_body[open_idx + 1 :]
                        code_part, sep, comment_part = after_open.partition("#")
                        patched_code, seg_changed = _patch_flow_candor_segment(code_part, min_candor)
                        if seg_changed:
                            out_lines[idx] = line_body[: open_idx + 1] + patched_code + sep + comment_part + eol
                            patched = True
                        in_flow_traits = True
                else:
                    in_traits = True

    if not patched:
        return text, False
    return "".join(out_lines), True


def parse_soul_markdown(markdown_text: str) -> dict[str, Any]:
    """Parse YAML frontmatter and markdown bullet style notes from ``SOUL.md`` without external YAML libs."""
    text_val = str(markdown_text or "")
    frontmatter = ""
    body = text_val
    if text_val.startswith("---"):
        parts = text_val.split("---", 2)
        if len(parts) >= 3:
            frontmatter = parts[1]
            body = parts[2]

    parsed: dict[str, Any] = {"traits": {}, "style_notes": []}
    in_traits = False
    in_flow_traits = False
    for raw_line in frontmatter.splitlines():
        if in_flow_traits:
            if "}" in raw_line:
                _parse_flow_traits_body(raw_line.split("}", 1)[0], parsed["traits"])
                in_flow_traits = False
            else:
                _parse_flow_traits_body(raw_line.split("#", 1)[0], parsed["traits"])
            continue
        if not raw_line.strip() or raw_line.strip().startswith("#"):
            continue
        if in_traits and (raw_line.startswith("  ") or raw_line.startswith("\t")):
            if ":" in raw_line:
                k, v = raw_line.strip().split(":", 1)
                k = k.strip().strip("\"'")
                if k in DEFAULT_TRAITS:
                    val_num, _ = _parse_yaml_float_state(v)
                    if val_num is not None:
                        parsed["traits"][k] = val_num
            continue
        in_traits = False
        if ":" in raw_line:
            key, raw_val = raw_line.split(":", 1)
            key = key.strip()
            if key == "traits":
                stripped_val = raw_val.strip()
                if stripped_val.startswith("{"):
                    after_open = stripped_val[1:]
                    if "}" in after_open:
                        _parse_flow_traits_body(after_open.split("}", 1)[0], parsed["traits"])
                    else:
                        _parse_flow_traits_body(after_open.split("#", 1)[0], parsed["traits"])
                        in_flow_traits = True
                else:
                    in_traits = True
                continue
            val = raw_val.strip().strip("\"'")
            if key in {
                "pulse_id",
                "slug",
                "bond_stage",
                "current_mood",
                "user_id",
                "display_name",
                "user_nickname",
                "orb_theme",
                "response_language",
                "role_summary",
                "mascot_family",
                "mascot_preset",
            }:
                parsed[key] = val
            elif key == "affinity_score":
                score_val, _ = _parse_yaml_float_state(raw_val)
                if score_val is not None:
                    parsed["affinity_score"] = score_val
            elif key in {"version", "autonomy_level"}:
                try:
                    parsed[key] = int(_strip_yaml_scalar_value(raw_val))
                except ValueError:
                    pass

    notes: list[str] = []
    has_style_notes_section = False
    in_style_notes_section = False
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if _STYLE_NOTES_HEADING_RE.match(stripped):
            has_style_notes_section = True
            in_style_notes_section = True
            continue
        if _MARKDOWN_HEADING_RE.match(stripped):
            in_style_notes_section = False
            continue
        if in_style_notes_section and stripped.startswith("- "):
            candidate = stripped[2:].strip()
            if candidate in _EMPTY_NOTE_PLACEHOLDERS:
                has_style_notes_section = True
            elif candidate:
                try:
                    cleaned = validate_style_note(candidate)
                    if cleaned not in notes:
                        notes.append(cleaned)
                except ValueError:
                    continue
    parsed["style_notes"] = notes[:MAX_STYLE_NOTES]
    parsed["has_style_notes_section"] = has_style_notes_section
    return parsed


class PulseSoulSync:
    """Manages profile-isolated ``SOUL.md`` files for Pulse instances."""

    def __init__(
        self,
        *,
        profile_files: bool | None = None,
        data_dir: Path | str | None = None,
        local_user_dir: Path | str | None = None,
    ) -> None:
        self._profile_files_override = profile_files
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._local_user_dir = Path(local_user_dir) if local_user_dir is not None else None

    def _is_profile_isolated(self) -> bool:
        if self._data_dir is not None:
            return True
        if self._profile_files_override is not None:
            return bool(self._profile_files_override)
        try:
            return bool(InstanceCapabilities.for_mode(current_mode()).profile_files)
        except Exception:  # noqa: BLE001 - invalid ORIN_MODE should not crash helper detection
            return False

    def _pulses_root(self, user_id: str) -> Path:
        if self._data_dir is not None:
            safe_uid = _validate_profile_user_id(user_id)
            try:
                return resolve_inside(self._data_dir, f"users/{safe_uid}/pulses")
            except ProfileFolderRejected as exc:
                raise PulseValidationError(str(exc)) from exc
        if self._is_profile_isolated():
            safe_uid = _validate_profile_user_id(user_id)
            try:
                user_root = orin_paths().user_root(safe_uid)
                return resolve_inside(user_root, "pulses")
            except (ValueError, ProfileFolderRejected) as exc:
                raise PulseValidationError(str(exc)) from exc
        base_local = self._local_user_dir if self._local_user_dir is not None else orin_user_dir()
        return base_local / "pulses"

    def _legacy_local_friend_soul_path(self) -> Path:
        base_local = self._local_user_dir if self._local_user_dir is not None else orin_user_dir()
        return base_local / "friend" / "SOUL.md"

    def _maybe_migrate_legacy_local_soul(self, slug: str, target: Path) -> bool:
        """Idempotently copy legacy ``<user_dir>/friend/SOUL.md`` to ``pulses/main/SOUL.md`` in local mode."""
        if slug != "main" or self._is_profile_isolated():
            return False
        if target.exists():
            return False
        legacy = self._legacy_local_friend_soul_path()
        if not legacy.is_file():
            return False
        try:
            content = legacy.read_text(encoding="utf-8")
            _atomic_write_text(target, content)
            return True
        except OSError:
            return False

    def soul_path(self, user_id: str, slug: str, *, migrate_legacy: bool = True) -> Path:
        """Resolve the isolated ``SOUL.md`` path for ``(user_id, slug)`` with anti-traversal checks."""
        clean_slug = validate_pulse_slug(slug)
        pulses_root = self._pulses_root(user_id)
        try:
            target = resolve_inside(pulses_root, f"{clean_slug}/SOUL.md")
        except ProfileFolderRejected as exc:
            raise PulseValidationError(str(exc)) from exc
        if migrate_legacy:
            self._maybe_migrate_legacy_local_soul(clean_slug, target)
        return target

    def write_soul(self, instance: PulseInstance) -> str:
        """Atomically write ``SOUL.md`` for ``instance`` and return its SHA-256 hex digest."""
        markdown = render_soul_markdown(instance)
        sha = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
        target = self.soul_path(instance.user_id, instance.slug, migrate_legacy=False)
        _atomic_write_text(target, markdown)
        return sha

    def read_or_initialize_soul(self, instance: PulseInstance) -> tuple[Path, str, str]:
        """Read ``SOUL.md`` for ``instance`` (creating it if absent) and return ``(path, content, sha256)``."""
        target = self.soul_path(instance.user_id, instance.slug, migrate_legacy=True)
        if not target.exists():
            self.write_soul(instance)
        content = target.read_text(encoding="utf-8")
        sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return target, content, sha

    def write_raw_soul(self, instance: PulseInstance, content: str) -> tuple[Path, str]:
        """Atomically write raw ``SOUL.md`` content for ``instance`` and return ``(path, sha256)``."""
        target = self.soul_path(instance.user_id, instance.slug, migrate_legacy=False)
        _atomic_write_text(target, content)
        sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return target, sha

    def sync_from_disk_if_modified(
        self,
        store: Any,
        instance: PulseInstance,
        *,
        force: bool = False,
    ) -> PulseInstance:
        """Read external edits to ``SOUL.md``, clamp safety bounds (``candor >= 0.50``), and persist to ``store``."""
        target = self.soul_path(instance.user_id, instance.slug, migrate_legacy=True)
        if not target.exists():
            sha = self.write_soul(instance)
            return store.update_pulse(
                instance.user_id,
                instance.pulse_id,
                soul_sha256=sha,
            )

        try:
            raw_text = target.read_text(encoding="utf-8")
        except OSError:
            return instance

        disk_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        if not force and instance.soul_sha256 and disk_sha == instance.soul_sha256:
            return instance

        parsed = parse_soul_markdown(raw_text)
        merged_traits = dict(instance.traits or DEFAULT_TRAITS)
        for key, value in (parsed.get("traits") or {}).items():
            if key in DEFAULT_TRAITS:
                merged_traits[key] = float(value)
        clamped_traits = clamp_traits(merged_traits)

        raw_stage = str(parsed.get("bond_stage") or instance.bond_stage).strip()
        new_stage = raw_stage if raw_stage in VALID_BOND_STAGES else instance.bond_stage
        new_affinity = (
            round(max(0.0, min(100.0, float(parsed["affinity_score"]))), 2)
            if "affinity_score" in parsed
            else instance.affinity_score
        )
        new_mood = (
            str(parsed.get("current_mood") or instance.current_mood).strip()[:32]
            or instance.current_mood
            or DEFAULT_MOOD
        )
        parsed_notes = list(parsed.get("style_notes") or [])
        if parsed_notes or parsed.get("has_style_notes_section") or force:
            new_notes = parsed_notes
        else:
            new_notes = list(instance.style_notes)
        try:
            new_name = validate_display_name(
                str(parsed.get("display_name") or instance.display_name or DEFAULT_DISPLAY_NAME)
            )
        except ValueError:
            new_name = instance.display_name
        try:
            raw_nick = parsed.get("user_nickname")
            new_nickname = (
                validate_display_name(str(raw_nick), allow_blank=True) or None
                if raw_nick is not None
                else instance.user_nickname
            )
        except ValueError:
            new_nickname = instance.user_nickname

        new_role_summary = (
            str(parsed["role_summary"]).strip()[:280] or None
            if "role_summary" in parsed
            else instance.role_summary
        )
        new_response_language = (
            str(parsed["response_language"]).strip() or None
            if "response_language" in parsed
            else instance.response_language
        )
        new_mascot_family = str(parsed.get("mascot_family") or instance.mascot_family).strip().lower()
        if new_mascot_family not in VALID_MASCOT_FAMILIES:
            new_mascot_family = instance.mascot_family
        new_mascot_preset = (
            str(parsed.get("mascot_preset") or instance.mascot_preset).strip()[:48]
            or instance.mascot_preset
        )
        new_mascot_config = dict(instance.mascot_config)
        if "orb_theme" in parsed and parsed["orb_theme"]:
            theme = normalize_orb_theme(parsed["orb_theme"])
            new_mascot_config["palette"] = theme
            new_mascot_config["legacy_orb_theme"] = theme

        updated = store.update_pulse(
            instance.user_id,
            instance.pulse_id,
            display_name=new_name,
            user_nickname=new_nickname,
            response_language=new_response_language,
            role_summary=new_role_summary,
            mascot_family=new_mascot_family,
            mascot_preset=new_mascot_preset,
            mascot_config=new_mascot_config,
            traits=clamped_traits,
            bond_stage=new_stage,
            affinity_score=new_affinity,
            current_mood=new_mood,
            style_notes=new_notes,
            soul_sha256=disk_sha,
        )
        return updated

    def remove_pulse_dir(self, user_id: str, slug: str) -> bool:
        """Delete an extra Pulse's isolated ``pulses/<slug>`` directory."""
        clean_slug = validate_pulse_slug(slug)
        if clean_slug == "main":
            raise PulsePrimaryDeleteError("Cannot remove the primary Pulse SOUL directory")
        pulses_root = self._pulses_root(user_id)
        try:
            pulse_dir = resolve_inside(pulses_root, clean_slug)
        except ProfileFolderRejected as exc:
            raise PulseValidationError(str(exc)) from exc
        if not pulse_dir.exists() or pulse_dir.is_symlink():
            return False
        shutil.rmtree(pulse_dir)
        return True


__all__ = [
    "MIN_CANDOR",
    "PulseSoulSync",
    "SLUG_RE",
    "parse_soul_markdown",
    "patch_frontmatter_candor",
    "render_soul_markdown",
    "validate_pulse_slug",
]
