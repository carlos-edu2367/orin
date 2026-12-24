"""AI theme tools (`ListThemes`, `ReadTheme`, `CreateTheme`, `UpdateTheme`) for AgentToolset (Pacote 4C).

Strict security & workflow invariants:
- Always scoped to the active turn's ``user_id``; never accepts ``user_id`` from model arguments.
- Never applies a theme, approves free CSS, or deletes a theme.
- ``CreateTheme`` publishes a new theme (left inactive until the user acts on the proposal card).
- ``UpdateTheme`` ALWAYS writes only to ``draft/`` with ``origin="agent"``, requires the ETag read via
  ``ReadTheme`` (or returned by a previous ``CreateTheme``/``UpdateTheme``), can refine its own
  ``agent`` draft repeatedly, and returns conflict if a ``user`` draft exists or the ETag is stale.
- Workspace image paths are resolved through the same workspace containment checks as file reading tools,
  rejecting path traversal, external paths, symlinks/junctions, and files denied by turn read permissions.
- Pillow and jsonschema are never imported at module load time (lazy imports via ``palette.py`` and ``assets.py``).
"""
from __future__ import annotations

import copy
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from agentos.agentic.tools._shared import AgentToolError, ToolOutcome, WorkspaceError, _TEXT, _schema
from agentos.agentic.tools.spec import ToolSpec
from agentos.pathsafety import absolute_inside, is_drive_path
from agentos.themes.assets import MAX_IMAGE_BYTES, NormalizedAsset, normalize_image
from agentos.themes.models import (
    ThemeConflict,
    ThemeError,
    ThemeLimitError,
    ThemeNotFoundError,
    ThemeValidationError,
    normalize_etag,
    validate_asset_kinds,
    validate_css_text,
    validate_theme,
)
from agentos.themes.palette import extract_palette_from_bytes
from agentos.themes.presets import PresetStore
from agentos.themes.store import ThemeStore, user_themes_root

_BACKGROUND_IMAGE_SLOTS = frozenset({
    "app-background",
    "chat-background",
    "sidebar-background",
    "home-hero",
})
_FIGURE_IMAGE_SLOTS = frozenset({
    "mascot",
    "assistant-avatar",
    "empty-state",
})
_STICKER_IMAGE_SLOTS = frozenset({
    "sticker-top-right",
    "sticker-bottom-right",
})
_ALL_IMAGE_SLOTS = _BACKGROUND_IMAGE_SLOTS | _FIGURE_IMAGE_SLOTS | _STICKER_IMAGE_SLOTS

MAX_WORKSPACE_IMAGES_PER_CALL = 12
READ_THEME_MAX_RESULT_CHARS = 48_000
_DEFAULT_CSS_SLICE_CHARS = 32_000
_READ_THEME_SECTIONS: tuple[str, ...] = (
    "meta",
    "theme",
    "published",
    "variants",
    "parts",
    "images",
    "layout",
    "shape",
    "typography",
    "terminal",
    "assets",
    "css",
)

_THEME_FORMAT_GUIDE = (
    "Theme JSON v1 (`schemaVersion: 1`, required: `schemaVersion`, `name`, `variants` with `dark` and/or `light`, "
    "each with `palette: {background, surface, text, accent}` in `#rrggbb` and optional `tokens` `--orin-*`). "
    "Optional `shape`: `{radius: 0..2, borderWidth: 0..4, glass: 0..2, bubble: {shape: 'rounded'|'square'|'cut'|'manga'|'pixel', tail: bool}}`. "
    "Optional `parts` (18: `app`, `sidebar`, `header`, `composer`, `button`, `button-primary`, `icon-button`, `tab`, `chip`, `badge`, "
    "`card`, `field`, `modal`, `popover`, `bubble-user`, `bubble-assistant`, `code-block`, `tool-card`; colors accept `#hex` or `token:--orin-*`; "
    "frames/textures accept `asset:<64-hex>`). "
    "Optional `images` slots: backgrounds (`app-background`, `chat-background`, `sidebar-background`, `home-hero` with `image`, `fit`, `position`, `opacity`, `blur`, `veil`), "
    "figures (`mascot`, `assistant-avatar`, `empty-state` with `image`, `opacity`), "
    "stickers (`sticker-top-right`, `sticker-bottom-right` with `image`, `opacity`, `maxSize`, `motion`). "
    "`motion` animates a sticker forever: `{preset: 'float'|'sway'|'bounce'|'spin'|'pulse'|'wiggle', intensity: 0.25..2}` or, for a custom animation, "
    "`{steps: [{at: 0..100, x, y (% of its size), rotate (deg), scale, scaleX, scaleY, opacity, easing}]}` (2..24 steps, repeat the first at 100 for a seamless loop); "
    "both accept `duration` (1..60 s), `delay`, `easing`, `alternate`, `origin: {x, y}` (% of the image). Animated GIF/WebP work in any slot. "
    "Optional `layout`, `typography` (`ui`/`code`: orin|system|rounded|serif|mono|pixel|handwritten), and `terminal`. "
    "Copyright: for copyrighted characters/franchises, create original style-inspired art (e.g. via GenerateImage) instead of copying protected works; user-supplied images are the user's responsibility."
)


def _compact_assets(assets: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Strip verbose fields like per-region luma while keeping everything needed to reference assets."""
    if not isinstance(assets, Mapping):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, raw in assets.items():
        if not isinstance(raw, Mapping):
            continue
        entry: dict[str, Any] = {}
        for key in ("kind", "width", "height", "bytes", "size", "sha256"):
            if key in raw and raw[key] is not None:
                entry[key] = raw[key]
        out[str(name)] = entry
    return out


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _section_sizes(
    editable_theme: Mapping[str, Any],
    compact_assets: Mapping[str, Any],
    editable_css: str,
) -> dict[str, int]:
    sizes: dict[str, int] = {
        "theme": len(_compact_json(editable_theme)),
        "assets": len(_compact_json(compact_assets)),
        "css": len(editable_css),
    }
    for key in ("variants", "parts", "images", "layout", "shape", "typography", "terminal"):
        if key in editable_theme:
            sizes[key] = len(_compact_json(editable_theme[key]))
    return sizes


def _strip_custom_prefix(theme_id: str) -> str:
    cleaned = str(theme_id or "").strip()
    if cleaned.startswith("custom:"):
        cleaned = cleaned[len("custom:") :]
    return cleaned


def _preview_from_theme(theme: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    variants = theme.get("variants")
    if not isinstance(variants, Mapping):
        return {}
    out: dict[str, dict[str, str]] = {}
    for variant_name in ("dark", "light"):
        variant = variants.get(variant_name)
        if not isinstance(variant, Mapping):
            continue
        palette = variant.get("palette")
        if not isinstance(palette, Mapping):
            continue
        if all(isinstance(palette.get(k), str) for k in ("background", "surface", "text", "accent")):
            out[variant_name] = {
                "background": str(palette["background"]),
                "surface": str(palette["surface"]),
                "text": str(palette["text"]),
                "accent": str(palette["accent"]),
            }
    return out


def _replace_asset_aliases(node: Any, alias_to_ref: Mapping[str, str]) -> Any:
    if not alias_to_ref:
        return node
    if isinstance(node, str):
        return alias_to_ref.get(node, node)
    if isinstance(node, list):
        return [_replace_asset_aliases(item, alias_to_ref) for item in node]
    if isinstance(node, Mapping):
        return {k: _replace_asset_aliases(v, alias_to_ref) for k, v in node.items()}
    return node


def _default_slot_entry(slot: str, asset_ref: str) -> dict[str, Any]:
    if slot in _BACKGROUND_IMAGE_SLOTS:
        return {"image": asset_ref, "fit": "cover", "opacity": 0.35}
    if slot in _STICKER_IMAGE_SLOTS:
        return {"image": asset_ref, "opacity": 0.9, "maxSize": 180}
    return {"image": asset_ref, "opacity": 0.9}


def _theme_error_outcome(error: ThemeError) -> ToolOutcome:
    if isinstance(error, ThemeValidationError):
        code = "THEME_VALIDATION_ERROR"
    elif isinstance(error, ThemeConflict):
        code = "THEME_CONFLICT"
    elif isinstance(error, ThemeNotFoundError):
        code = "THEME_NOT_FOUND"
    elif isinstance(error, ThemeLimitError):
        code = "THEME_LIMIT_EXCEEDED"
    else:
        code = "THEME_ERROR"
    detail = error.to_error_dict()
    detail["error_code"] = code
    return ToolOutcome(
        "failed",
        error.message[:240],
        json.dumps(detail, ensure_ascii=False, indent=2),
        {"tool_kind": "theme", "error_code": code, "problems": detail.get("problems", [])},
        code,
    )


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


class ThemeTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def _resolve_theme_user_id_optional(self) -> str | None:
        for attr in ("_user_id", "_project_user_id", "_skill_user_id"):
            val = getattr(self, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None

    def _require_theme_user_id(self) -> str:
        uid = self._resolve_theme_user_id_optional()
        if not uid:
            raise AgentToolError(
                "Usuário do turno indisponível para operações de tema.",
                error_code="THEME_UNAVAILABLE",
            )
        return uid

    def _get_theme_store(self) -> ThemeStore:
        uid = self._require_theme_user_id()
        return ThemeStore(user_themes_root(uid))

    def _resolve_workspace_image_file(self, raw_path: str) -> tuple[Path, str]:
        """Resolve a workspace image path strictly inside the workspace with zero symlinks and turn read permission checks."""
        if not isinstance(raw_path, str):
            raise AgentToolError("Caminho de imagem deve ser uma string.", error_code="INVALID_ARGUMENTS")
        if "\x00" in raw_path:
            raise AgentToolError("Caminho de imagem inválido.", error_code="INVALID_ARGUMENTS")

        cleaned = raw_path.strip()
        had_workspace_scheme = cleaned.lower().startswith("workspace://")
        if had_workspace_scheme:
            cleaned = cleaned[len("workspace://") :]
        cleaned = unquote(cleaned).strip().replace("\\", "/")
        if not cleaned or len(cleaned) > 512:
            raise AgentToolError("Caminho de imagem inválido.", error_code="INVALID_ARGUMENTS")

        workspace_root = self.workspace.root.resolve()
        additional_roots: tuple[Path, ...] = tuple(
            Path(extra).resolve() for extra in getattr(self.workspace, "additional_roots", ())
        )

        # Determine which allowed root owns this path (never escape workspace roots even if workspace.unrestricted is True)
        base_root: Path | None = None
        rel_candidate: str | None = None

        if not had_workspace_scheme and (is_drive_path(cleaned) or cleaned.startswith("/")):
            inside_main = absolute_inside(cleaned, workspace_root)
            if inside_main is not None:
                base_root = workspace_root
                rel_candidate = inside_main
            else:
                for extra in additional_roots:
                    inside_extra = absolute_inside(cleaned, extra)
                    if inside_extra is not None:
                        base_root = extra
                        rel_candidate = inside_extra
                        break
            if base_root is None or rel_candidate is None:
                raise AgentToolError(
                    "Caminho de imagem fora do workspace não é permitido.",
                    error_code="INVALID_ARGUMENTS",
                )
        else:
            base_root = workspace_root
            rel_candidate = cleaned.lstrip("/")

        segments = [seg for seg in rel_candidate.split("/") if seg not in ("", ".")]
        if not segments or any(seg == ".." for seg in segments):
            raise AgentToolError(
                "Caminho de imagem inválido (travessia de diretório não permitida).",
                error_code="INVALID_ARGUMENTS",
            )

        # Reject symlinks/junctions on EVERY path segment inside the root
        cursor = base_root
        if _is_link(cursor):
            raise AgentToolError("Link simbólico no workspace não é permitido.", error_code="INVALID_ARGUMENTS")
        for seg in segments:
            cursor = cursor / seg
            if _is_link(cursor):
                raise AgentToolError(
                    "Caminho de imagem com link simbólico ou junction não é permitido.",
                    error_code="INVALID_ARGUMENTS",
                )

        # Also validate via workspace.resolve to match all file-read protections
        try:
            resolved = self.workspace.resolve(cleaned if not had_workspace_scheme else rel_candidate)
        except WorkspaceError as error:
            raise AgentToolError(str(error), error_code="INVALID_ARGUMENTS") from error

        # Re-check containment after resolution
        try:
            resolved.relative_to(base_root)
        except ValueError as error:
            raise AgentToolError(
                "Caminho de imagem deve permanecer dentro do workspace.",
                error_code="INVALID_ARGUMENTS",
            ) from error

        if _is_link(resolved) or not resolved.exists() or not resolved.is_file():
            raise AgentToolError(
                f"Imagem não encontrada no workspace: {raw_path}",
                error_code="INVALID_ARGUMENTS",
            )

        rel_key = self.workspace.key(resolved)

        # Enforce turn read permissions (e.g. deny Read(secrets/**))
        broker = getattr(self, "_permission_broker", None)
        if broker is not None:
            try:
                read_def = self.resolve("read_file")
            except Exception:
                read_def = None
            if read_def is not None:
                decision = self._decide_permission("read_file", {"path": rel_key}, read_def)
                if getattr(decision, "behavior", "allow") != "allow":
                    reason = str(getattr(decision, "reason", "") or "Permissão negada para ler o arquivo de imagem.")
                    raise AgentToolError(reason, error_code="PERMISSION_DENIED")

        return resolved, rel_key

    def _read_and_normalize_workspace_image(
        self,
        raw_path: str,
        *,
        cache: dict[Path, NormalizedAsset] | None = None,
    ) -> tuple[NormalizedAsset, str]:
        resolved, rel_key = self._resolve_workspace_image_file(raw_path)
        if cache is not None and resolved in cache:
            return cache[resolved], rel_key
        try:
            stat = resolved.stat()
        except OSError as error:
            raise AgentToolError(f"Não foi possível acessar a imagem '{raw_path}': {error}", error_code="INVALID_ARGUMENTS") from error
        if stat.st_size <= 0:
            raise AgentToolError(f"Arquivo de imagem vazio: {raw_path}", error_code="INVALID_ARGUMENTS")
        if stat.st_size > MAX_IMAGE_BYTES:
            raise AgentToolError(
                f"Imagem '{raw_path}' excede o limite de {MAX_IMAGE_BYTES // (1024 * 1024)} MB.",
                error_code="INVALID_ARGUMENTS",
            )
        try:
            raw_bytes = resolved.read_bytes()
        except OSError as error:
            raise AgentToolError(f"Não foi possível ler a imagem '{raw_path}': {error}", error_code="INVALID_ARGUMENTS") from error
        normalized = normalize_image(raw_bytes)
        if cache is not None:
            cache[resolved] = normalized
        return normalized, rel_key

    def _prepare_theme_images_and_palette(
        self,
        theme_obj: dict[str, Any],
        *,
        workspace_images: Mapping[str, Any] | None,
        palette_image: str | None,
    ) -> tuple[dict[str, Any], list[tuple[str, NormalizedAsset, str]], dict[str, dict[str, str]] | None]:
        """Resolve workspace images, inject slot refs / aliases, and extract palette if requested or needed."""
        working = copy.deepcopy(theme_obj)
        if "schemaVersion" not in working:
            working["schemaVersion"] = 1

        normalized_items: list[tuple[str, NormalizedAsset, str]] = []
        alias_to_ref: dict[str, str] = {}
        first_image_bytes: bytes | None = None
        image_cache: dict[Path, NormalizedAsset] = {}

        if workspace_images is not None:
            if not isinstance(workspace_images, Mapping):
                raise AgentToolError(
                    "'workspace_images' deve ser um objeto mapeando posição ou alias -> caminho no workspace.",
                    error_code="INVALID_ARGUMENTS",
                )
            if len(workspace_images) > MAX_WORKSPACE_IMAGES_PER_CALL:
                raise AgentToolError(
                    f"No máximo {MAX_WORKSPACE_IMAGES_PER_CALL} imagens por chamada em 'workspace_images' "
                    f"(recebido: {len(workspace_images)}).",
                    error_code="INVALID_ARGUMENTS",
                )
            for slot_or_alias, img_path in workspace_images.items():
                key = str(slot_or_alias or "").strip()
                if not key:
                    raise AgentToolError("Chave vazia em 'workspace_images'.", error_code="INVALID_ARGUMENTS")
                if not isinstance(img_path, str) or not img_path.strip():
                    raise AgentToolError(
                        f"Caminho inválido em workspace_images[{key!r}].",
                        error_code="INVALID_ARGUMENTS",
                    )
                normalized, rel_key = self._read_and_normalize_workspace_image(img_path, cache=image_cache)
                normalized_items.append((key, normalized, rel_key))
                if first_image_bytes is None:
                    first_image_bytes = normalized.data
                asset_ref = f"asset:{normalized.sha256}"
                alias_to_ref[f"asset:{key}"] = asset_ref
                if key in _ALL_IMAGE_SLOTS:
                    images_map = working.get("images")
                    if not isinstance(images_map, dict):
                        images_map = {}
                        working["images"] = images_map
                    existing_slot = images_map.get(key)
                    if isinstance(existing_slot, dict):
                        existing_slot["image"] = asset_ref
                    else:
                        images_map[key] = _default_slot_entry(key, asset_ref)

        if alias_to_ref:
            working = _replace_asset_aliases(working, alias_to_ref)

        extracted_palette: dict[str, dict[str, str]] | None = None
        if palette_image is not None and str(palette_image).strip():
            norm_pal, _ = self._read_and_normalize_workspace_image(str(palette_image), cache=image_cache)
            extracted_palette = extract_palette_from_bytes(norm_pal.data)
        elif not working.get("variants") and first_image_bytes is not None:
            extracted_palette = extract_palette_from_bytes(first_image_bytes)

        if extracted_palette is not None:
            existing_variants = working.get("variants")
            if not isinstance(existing_variants, dict) or not existing_variants:
                working["variants"] = {
                    "dark": {"palette": extracted_palette["dark"]},
                    "light": {"palette": extracted_palette["light"]},
                }
            elif palette_image is not None and str(palette_image).strip():
                # Explicit palette_image fills missing palettes in provided variants
                for vname in ("dark", "light"):
                    vobj = existing_variants.get(vname)
                    if isinstance(vobj, dict) and not vobj.get("palette"):
                        vobj["palette"] = extracted_palette[vname]

        return working, normalized_items, extracted_palette

    def list_themes(self, include_presets: bool = True) -> ToolOutcome:
        store = self._get_theme_store()
        try:
            themes = store.list_themes()
        except ThemeError as exc:
            return _theme_error_outcome(exc)

        presets: list[dict[str, Any]] = []
        if include_presets:
            try:
                presets = PresetStore().list_presets()
            except Exception:
                presets = []

        result = {
            "themes": themes,
            "presets": presets,
            "count": len(themes),
        }
        summary = f"Listou {len(themes)} tema(s) personalizado(s)"
        return ToolOutcome(
            "succeeded",
            summary,
            json.dumps(result, ensure_ascii=False, indent=2),
            {"tool_kind": "theme", "theme_action": "listed", "count": len(themes)},
        )

    def read_theme(
        self,
        theme_id: str,
        include_css: bool = False,
        section: str | None = None,
        offset: int | None = None,
        limit: int | None = None,
    ) -> ToolOutcome:
        clean_id = _strip_custom_prefix(theme_id)
        if not clean_id:
            raise AgentToolError("theme_id é obrigatório.", error_code="INVALID_ARGUMENTS")
        if not isinstance(include_css, bool):
            raise AgentToolError("'include_css' deve ser booleano.", error_code="INVALID_ARGUMENTS")
        if offset is not None and (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0):
            raise AgentToolError("'offset' deve ser um inteiro >= 0.", error_code="INVALID_ARGUMENTS")
        if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
            raise AgentToolError("'limit' deve ser um inteiro >= 1.", error_code="INVALID_ARGUMENTS")
        clean_section: str | None = None
        if section is not None:
            if not isinstance(section, str) or section.strip() not in _READ_THEME_SECTIONS:
                raise AgentToolError(
                    f"'section' inválido: {section!r}. Use um de: {', '.join(_READ_THEME_SECTIONS)}.",
                    error_code="INVALID_ARGUMENTS",
                )
            clean_section = section.strip()

        store = self._get_theme_store()
        try:
            detail = store.get_theme(clean_id)
            draft = store.get_draft(clean_id)
            published_css, published_css_sha = store.get_css(clean_id, draft=False)
            if draft is not None:
                editable_source = "draft"
                editable_theme = draft["theme"]
                editable_etag = draft["etag"]
                editable_css = str(draft.get("css") or "")
                editable_css_sha = draft.get("css_sha256")
                editable_assets = _compact_assets(draft.get("assets") or detail.get("assets"))
                draft_base_etag = draft["base_etag"]
                draft_base_stale = draft["base_etag"] != detail["etag"]
            else:
                editable_source = "published"
                editable_theme = detail["theme"]
                editable_etag = detail["etag"]
                editable_css = published_css
                editable_css_sha = published_css_sha
                editable_assets = _compact_assets(detail.get("assets"))
                draft_base_etag = None
                draft_base_stale = False
        except ThemeError as exc:
            return _theme_error_outcome(exc)

        css_bytes = len(editable_css.encode("utf-8"))
        published_css_bytes = len(published_css.encode("utf-8"))
        meta_fields: dict[str, Any] = {
            "id": detail["id"],
            "ref": detail["ref"],
            "editable_source": editable_source,
            "editable_etag": editable_etag,
            "published_etag": detail["etag"],
            "has_draft": draft is not None,
            "draft_origin": draft["origin"] if draft is not None else None,
            "draft_base_etag": draft_base_etag,
            "draft_base_stale": draft_base_stale,
            "css_status": detail.get("css", "none"),
            "css_bytes": css_bytes,
            "css_sha256": editable_css_sha,
            "published_css_bytes": published_css_bytes,
            "published_css_sha256": published_css_sha,
        }

        def _build_css_slice(css_text: str, base: dict[str, Any]) -> dict[str, Any]:
            total = len(css_text)
            start = offset if offset is not None else 0
            remaining = max(0, total - start)
            if limit is not None:
                take = min(limit, remaining)
                chunk = css_text[start : start + take]
                next_off = start + len(chunk)
                has_more = next_off < total
                return {
                    **base,
                    "css": chunk,
                    "css_offset": start,
                    "css_length": len(chunk),
                    "css_total_chars": total,
                    "css_has_more": has_more,
                    "css_next_offset": next_off if has_more else None,
                }
            take = min(_DEFAULT_CSS_SLICE_CHARS, remaining)
            while True:
                chunk = css_text[start : start + take]
                next_off = start + len(chunk)
                has_more = next_off < total
                candidate = {
                    **base,
                    "css": chunk,
                    "css_offset": start,
                    "css_length": len(chunk),
                    "css_total_chars": total,
                    "css_has_more": has_more,
                    "css_next_offset": next_off if has_more else None,
                }
                if len(_compact_json(candidate)) <= READ_THEME_MAX_RESULT_CHARS or take <= 1:
                    return candidate
                take = max(1, take // 2)

        if clean_section is None:
            result: dict[str, Any] = {
                "theme": editable_theme,
                **meta_fields,
                "assets": editable_assets,
            }
            if include_css:
                result["css"] = editable_css
        elif clean_section == "meta":
            result = {
                **meta_fields,
                "section": "meta",
                "asset_count": len(editable_assets),
                "available_sections": _section_sizes(editable_theme, editable_assets, editable_css),
            }
        elif clean_section == "theme":
            result = {
                "theme": editable_theme,
                "section": "theme",
                **meta_fields,
            }
        elif clean_section == "published":
            pub_base = {
                "theme": detail["theme"],
                "section": "published",
                **meta_fields,
            }
            if include_css:
                if offset is not None or limit is not None:
                    result = _build_css_slice(published_css, pub_base)
                else:
                    result = {**pub_base, "css": published_css}
            else:
                result = pub_base
        elif clean_section == "assets":
            result = {
                "section": "assets",
                "data": editable_assets,
                **meta_fields,
            }
        elif clean_section == "css":
            result = _build_css_slice(editable_css, {"section": "css", **meta_fields})
        else:
            result = {
                "section": clean_section,
                "data": editable_theme.get(clean_section),
                **meta_fields,
            }

        encoded = _compact_json(result)
        if len(encoded) > READ_THEME_MAX_RESULT_CHARS:
            sizes = _section_sizes(editable_theme, editable_assets, editable_css)
            hint_css = (
                " For large CSS, read it in chunks with `section='css'` (or `section='published'` with `include_css=true`) "
                "using `offset` and `limit` (e.g. offset=0, limit=32000)."
                if (include_css or clean_section in {"css", "published"})
                else ""
            )
            err_payload = {
                "error_code": "THEME_OUTPUT_TOO_LARGE",
                "message": (
                    f"Theme output ({len(encoded)} chars) exceeds the {READ_THEME_MAX_RESULT_CHARS}-char budget. "
                    f"Read it in parts using the `section` parameter (one of: {', '.join(_READ_THEME_SECTIONS)})."
                    + hint_css
                ),
                **meta_fields,
                "size_chars": len(encoded),
                "budget_chars": READ_THEME_MAX_RESULT_CHARS,
                "available_sections": sizes,
            }
            return ToolOutcome(
                "failed",
                f"Tema excede o orçamento de saída ({len(encoded)} > {READ_THEME_MAX_RESULT_CHARS} chars); use `section`.",
                _compact_json(err_payload),
                {
                    "tool_kind": "theme",
                    "error_code": "THEME_OUTPUT_TOO_LARGE",
                    "max_result_chars": READ_THEME_MAX_RESULT_CHARS,
                },
                "THEME_OUTPUT_TOO_LARGE",
            )

        summary = f"Leu o tema '{editable_theme.get('name') or detail.get('name') or clean_id}'"
        return ToolOutcome(
            "succeeded",
            summary[:240],
            encoded,
            {
                "tool_kind": "theme",
                "theme_action": "read",
                "theme_id": detail["id"],
                "has_draft": draft is not None,
                "max_result_chars": READ_THEME_MAX_RESULT_CHARS,
            },
        )

    def create_theme(
        self,
        theme: Mapping[str, Any],
        css: str = "",
        workspace_images: Mapping[str, str] | None = None,
        palette_image: str | None = None,
    ) -> ToolOutcome:
        if not isinstance(theme, Mapping):
            raise AgentToolError("'theme' deve ser um objeto JSON do tema.", error_code="INVALID_ARGUMENTS")
        if css is not None and not isinstance(css, str):
            raise AgentToolError("'css' deve ser uma string.", error_code="INVALID_ARGUMENTS")

        store = self._get_theme_store()
        try:
            prepared_theme, normalized_items, extracted_palette = self._prepare_theme_images_and_palette(
                dict(theme),
                workspace_images=workspace_images,
                palette_image=palette_image,
            )
            asset_entries: dict[str, tuple[bytes, dict[str, Any] | None]] = {
                norm.name: (norm.data, norm.to_metadata_dict())
                for _slot, norm, _rel in normalized_items
            }
            created = store.create_theme_with_files(
                prepared_theme,
                css=css or "",
                assets=asset_entries or None,
            )
        except ThemeError as exc:
            return _theme_error_outcome(exc)

        has_pending_css = bool(created.get("css_sha256"))
        proposal: dict[str, Any] = {
            "theme_id": created["id"],
            "ref": created["ref"],
            "name": created["name"],
            "description": created.get("description", ""),
            "action": "created",
            "etag": created["etag"],
            "base_etag": created["etag"],
            "has_draft": False,
            "draft_origin": None,
            "has_pending_css": has_pending_css,
            "variants": list(created.get("variants") or []),
            "preview": created.get("preview") or _preview_from_theme(created["theme"]),
        }
        response_body: dict[str, Any] = {
            "id": created["id"],
            "ref": created["ref"],
            "name": created["name"],
            "etag": created["etag"],
            "has_draft": False,
            "css_status": "pending" if has_pending_css else "none",
            "assets_added": [
                {"slot": slot, "ref": f"asset:{norm.sha256}", "name": norm.name, "source": rel}
                for slot, norm, rel in normalized_items
            ],
            "extracted_palette": extracted_palette,
            "note": (
                "Theme created (not applied). Present the proposal card to the user so they can preview, apply, or edit it."
                + (" Free CSS is pending user approval." if has_pending_css else "")
            ),
        }
        summary = f"Tema criado: {created['name']}"
        return ToolOutcome(
            "succeeded",
            summary[:240],
            json.dumps(response_body, ensure_ascii=False, indent=2),
            {
                "tool_kind": "theme",
                "theme_action": "created",
                "theme_id": created["id"],
                "theme_proposal": proposal,
            },
        )

    def update_theme(
        self,
        theme_id: str,
        etag: str,
        theme: Mapping[str, Any],
        css: str | None = None,
        workspace_images: Mapping[str, str] | None = None,
        palette_image: str | None = None,
        base_etag: str | None = None,
    ) -> ToolOutcome:
        clean_id = _strip_custom_prefix(theme_id)
        if not clean_id:
            raise AgentToolError("theme_id é obrigatório.", error_code="INVALID_ARGUMENTS")
        if not isinstance(etag, str) or not normalize_etag(etag):
            raise AgentToolError(
                "etag é obrigatório em UpdateTheme (leia o tema antes com ReadTheme).",
                error_code="INVALID_ARGUMENTS",
            )
        if not isinstance(theme, Mapping):
            raise AgentToolError("'theme' deve ser um objeto JSON do tema.", error_code="INVALID_ARGUMENTS")
        if css is not None and not isinstance(css, str):
            raise AgentToolError("'css' deve ser uma string.", error_code="INVALID_ARGUMENTS")
        norm_base: str | None = None
        if base_etag is not None:
            if not isinstance(base_etag, str) or not normalize_etag(base_etag):
                raise AgentToolError("'base_etag' deve ser uma string de ETag válida.", error_code="INVALID_ARGUMENTS")
            norm_base = normalize_etag(base_etag)

        store = self._get_theme_store()
        norm_expected = normalize_etag(etag)
        try:
            # Pre-check existence, ownership, ETag, and stale draft base BEFORE adding any assets
            published = store.get_theme(clean_id)
            existing_draft = store.get_draft(clean_id)
            pub_etag = published["etag"]
            if existing_draft is not None:
                if existing_draft["origin"] == "user":
                    raise ThemeConflict("Agent cannot overwrite a draft owned by the user")
                if existing_draft["etag"] != norm_expected:
                    raise ThemeConflict(
                        f"Draft ETag mismatch: expected {norm_expected}, current {existing_draft['etag']}"
                    )
                if existing_draft["base_etag"] != pub_etag:
                    pub_css_sha = published.get("css_sha256")
                    draft_css_sha = existing_draft.get("css_sha256")
                    css_diverged = pub_css_sha != draft_css_sha
                    if norm_base is None:
                        css_note = (
                            " Published CSS also differs from the draft; read it with section='published' and "
                            "include_css=true and pass explicit `css` when rebasing."
                            if css_diverged
                            else ""
                        )
                        raise ThemeConflict(
                            f"Agent draft base_etag ({existing_draft['base_etag']}) is stale because the published "
                            f"theme changed to {pub_etag}. Call ReadTheme (and section='published' if needed) to "
                            f"review the published changes, merge them, and call UpdateTheme again with "
                            f"etag='{existing_draft['etag']}' and base_etag='{pub_etag}' to rebase explicitly."
                            + css_note
                        )
                    if norm_base != pub_etag:
                        raise ThemeConflict(
                            f"base_etag mismatch: expected published ETag {pub_etag}, got {norm_base}. "
                            "Call ReadTheme to get the latest published_etag."
                        )
                    if css is None and css_diverged:
                        raise ThemeConflict(
                            "Published CSS differs from the stale draft's CSS; omitting `css` during rebase would "
                            "revert it. Call ReadTheme with section='published' and include_css=true (and "
                            "section='css' if needed) to inspect both, then call UpdateTheme again with explicit "
                            f"`css` (pass \"\" to clear it) and base_etag='{pub_etag}'."
                        )
                elif norm_base is not None and norm_base != pub_etag:
                    raise ThemeConflict(
                        f"base_etag mismatch: expected published ETag {pub_etag}, got {norm_base}."
                    )
            else:
                if pub_etag != norm_expected:
                    raise ThemeConflict(
                        f"Published ETag mismatch: expected {norm_expected}, current {pub_etag}"
                    )
                if norm_base is not None and norm_base != pub_etag:
                    raise ThemeConflict(
                        f"base_etag mismatch: expected published ETag {pub_etag}, got {norm_base}."
                    )

            prepared_theme, normalized_items, extracted_palette = self._prepare_theme_images_and_palette(
                dict(theme),
                workspace_images=workspace_images,
                palette_image=palette_image,
            )

            # Validate theme, CSS and projected asset references BEFORE writing any assets to disk (no orphans on failure)
            validated_theme = validate_theme(prepared_theme)
            if css is not None:
                validate_css_text(css)
            projected_kinds: dict[str, str] = {}
            for asset_name, info in (published.get("assets") or {}).items():
                sha = str(asset_name).split(".", 1)[0]
                if len(sha) == 64:
                    projected_kinds[sha] = str(info.get("kind") or "image") if isinstance(info, Mapping) else "image"
            for _slot, norm, _rel in normalized_items:
                projected_kinds[norm.sha256] = "image"
            validate_asset_kinds(validated_theme, projected_kinds)

            added_shas: set[str] = set()
            for _slot, norm, _rel in normalized_items:
                if norm.sha256 not in added_shas:
                    store.add_asset(clean_id, norm.data, kind="image")
                    added_shas.add(norm.sha256)

            saved = store.save_draft(
                clean_id,
                validated_theme,
                origin="agent",
                css=css,
                expected_etag=norm_expected,
                base_etag=norm_base,
            )
        except ThemeError as exc:
            return _theme_error_outcome(exc)

        draft_theme = saved["theme"]
        has_pending_css = bool(saved.get("css_sha256"))
        variants = [v for v in ("dark", "light") if v in (draft_theme.get("variants") or {})]
        proposal: dict[str, Any] = {
            "theme_id": clean_id,
            "ref": f"custom:{clean_id}",
            "name": str(draft_theme.get("name") or published.get("name") or clean_id),
            "description": str(draft_theme.get("description") or ""),
            "action": "updated",
            "etag": saved["etag"],
            "base_etag": saved["base_etag"],
            "has_draft": True,
            "draft_origin": "agent",
            "has_pending_css": has_pending_css,
            "variants": variants,
            "preview": _preview_from_theme(draft_theme),
        }
        response_body: dict[str, Any] = {
            "id": clean_id,
            "ref": f"custom:{clean_id}",
            "name": proposal["name"],
            "etag": saved["etag"],
            "base_etag": saved["base_etag"],
            "has_draft": True,
            "draft_origin": "agent",
            "css_status": "pending" if has_pending_css else "none",
            "assets_added": [
                {"slot": slot, "ref": f"asset:{norm.sha256}", "name": norm.name, "source": rel}
                for slot, norm, rel in normalized_items
            ],
            "extracted_palette": extracted_palette,
            "note": (
                "Draft saved with origin='agent' (published theme unchanged and not applied). "
                "Use this new etag if you need to refine the draft again."
                + (" Free CSS is pending user approval." if has_pending_css else "")
            ),
        }
        summary = f"Rascunho do tema atualizado: {proposal['name']}"
        return ToolOutcome(
            "succeeded",
            summary[:240],
            json.dumps(response_body, ensure_ascii=False, indent=2),
            {
                "tool_kind": "theme",
                "theme_action": "updated",
                "theme_id": clean_id,
                "theme_proposal": proposal,
            },
        )


_WORKSPACE_IMAGES_SCHEMA = {
    "type": "object",
    "description": (
        f"Optional map (max {MAX_WORKSPACE_IMAGES_PER_CALL} entries per call) of image slot name "
        "(app-background, chat-background, sidebar-background, home-hero, mascot, assistant-avatar, "
        "sticker-top-right, sticker-bottom-right, empty-state) or custom alias to a workspace-relative "
        "image path (e.g. '.orin/uploads/bg.png' or 'workspace://generated/art.png'). "
        "Images are normalized and copied into the theme automatically."
    ),
    "additionalProperties": _TEXT,
}

SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="list_themes",
        description=(
            "List the current user's custom themes (with id, name, variants, preview palettes, etag, has_draft, css status) "
            "and optionally built-in example presets. Read-only; never applies or modifies themes."
        ),
        legacy_schema=_schema(
            {
                "include_presets": {
                    "type": "boolean",
                    "description": "Include built-in example theme presets in the listing (default true).",
                }
            }
        ),
        handler="list_themes",
        kind="theme",
        read_only=True,
        available=lambda self: bool(self._resolve_theme_user_id_optional()),
        order=660,
    ),
    ToolSpec(
        key="read_theme",
        description=(
            "Read a custom theme's current editable version (the draft if one exists, otherwise published) as compact JSON "
            "with `theme` first, plus `editable_etag`, `published_etag`, `has_draft`, `draft_origin`, `draft_base_stale`, "
            "CSS summary, and assets. Free CSS text is omitted unless `include_css=true`. For very large themes, read a "
            "single part with `section`. Always call ReadTheme before UpdateTheme to get the latest editable_etag."
        ),
        legacy_schema=_schema(
            {
                "theme_id": {
                    **_TEXT,
                    "description": "Theme ID (e.g. 'thm_...') or ref ('custom:thm_...').",
                },
                "include_css": {
                    "type": "boolean",
                    "description": "Set true to include free CSS text (default false; works with default read and section='published').",
                },
                "section": {
                    "type": "string",
                    "enum": list(_READ_THEME_SECTIONS),
                    "description": "Optional section when exceeding budget ('css' supports offset/limit; 'published' inspects the published version).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Optional character offset when reading CSS (`section='css'` or `section='published'` with `include_css=true`).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional max CSS characters to return in one slice (default auto-fits within budget).",
                },
            },
            ("theme_id",),
        ),
        handler="read_theme",
        kind="theme",
        read_only=True,
        max_result_chars=READ_THEME_MAX_RESULT_CHARS,
        available=lambda self: bool(self._resolve_theme_user_id_optional()),
        order=661,
    ),
    ToolSpec(
        key="create_theme",
        description=(
            "Create and publish a new custom theme for the current user without applying it; shows a theme_proposal card "
            "so the person can preview, apply, or edit it. Never applies the theme, approves CSS, or deletes themes. "
            "Accepts workspace images to normalize and copy into the theme and automatically extracts dark+light palettes "
            "(>= 4.5:1 contrast) when `variants` is omitted or `palette_image` is passed. Free CSS stays pending user approval. "
            + _THEME_FORMAT_GUIDE
        ),
        legacy_schema=_schema(
            {
                "theme": {
                    "type": "object",
                    "description": "Theme JSON v1 document (`schemaVersion: 1`, `name`, `variants`, plus optional `shape`, `parts`, `images`, `layout`, `typography`, `terminal`). `variants` may be omitted when `workspace_images` or `palette_image` is provided.",
                },
                "css": {
                    **_TEXT,
                    "description": "Optional free-form CSS text (always stays pending explicit user approval).",
                },
                "workspace_images": _WORKSPACE_IMAGES_SCHEMA,
                "palette_image": {
                    **_TEXT,
                    "description": "Optional workspace image path used to extract accessible dark and light palettes.",
                },
            },
            ("theme",),
        ),
        handler="create_theme",
        kind="theme",
        policy_tags=("mutates",),
        available=lambda self: bool(self._resolve_theme_user_id_optional()) and not self._read_only_mode,
        order=662,
    ),
    ToolSpec(
        key="update_theme",
        description=(
            "Save a proposed update to an existing custom theme into `draft/` with `origin='agent'` without modifying the "
            "published theme or applying it; shows a theme_proposal card. Requires `etag` from ReadTheme (or a prior "
            "CreateTheme/UpdateTheme). Refines your own agent draft across turns and returns conflict if a `user` draft "
            "exists, `etag` is stale, or the draft's base is behind the published theme (in that case re-read and pass "
            "`base_etag` equal to `published_etag` to rebase explicitly). Free CSS stays pending user approval. "
            "Uses the same Theme JSON v1 format and copyright/art rules described in CreateTheme."
        ),
        legacy_schema=_schema(
            {
                "theme_id": {
                    **_TEXT,
                    "description": "Target custom theme ID (`thm_...` or `custom:thm_...`).",
                },
                "etag": {
                    **_TEXT,
                    "description": "Current editable ETag read from ReadTheme (draft ETag if a draft exists, else published ETag).",
                },
                "base_etag": {
                    **_TEXT,
                    "description": "Optional current `published_etag` from ReadTheme to explicitly rebase a stale agent draft onto the latest published version.",
                },
                "theme": {
                    "type": "object",
                    "description": "Full updated Theme JSON v1 document.",
                },
                "css": {
                    **_TEXT,
                    "description": "Optional updated free-form CSS text (stays pending user approval; omit to keep current CSS).",
                },
                "workspace_images": _WORKSPACE_IMAGES_SCHEMA,
                "palette_image": {
                    **_TEXT,
                    "description": "Optional workspace image path used to extract accessible dark and light palettes.",
                },
            },
            ("theme_id", "etag", "theme"),
        ),
        handler="update_theme",
        kind="theme",
        policy_tags=("mutates",),
        available=lambda self: bool(self._resolve_theme_user_id_optional()) and not self._read_only_mode,
        order=663,
    ),
)

__all__ = ["SPECS", "ThemeTools"]
