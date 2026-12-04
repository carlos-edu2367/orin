"""Discord Markdown chunking, `<speak>` sanitization, Live Progress Embeds, and Decision Cards."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
import hashlib
import json
from pathlib import PurePosixPath
import re
from typing import Any

from agentos.agentic.text_sanitize import sanitize_assistant_text
from agentos.i18n.language import normalize_ui_locale
from agentos.i18n.messages import translate

DISCORD_MESSAGE_MAX_CHARS = 2000
DEFAULT_SPLIT_LIMIT = 1950

EMBED_MAX_TITLE_CHARS = 256
EMBED_MAX_DESCRIPTION_CHARS = 4096
EMBED_MAX_FIELD_NAME_CHARS = 256
EMBED_MAX_FIELD_VALUE_CHARS = 1024
EMBED_MAX_FIELDS = 25
EMBED_MAX_FOOTER_CHARS = 2048

BUTTON_MAX_LABEL_CHARS = 80
CUSTOM_ID_MAX_CHARS = 100
SELECT_OPTION_MAX_CHARS = 100
SELECT_MAX_OPTIONS = 25

AGENT_ANSWERS_HEADER = translate("discord.answers_header", locale="en")

# Embed colors by state
COLOR_RUNNING = 0x3B82F6       # Blue
COLOR_WAITING_USER = 0xF59E0B  # Amber
COLOR_COMPLETED = 0x10B981     # Green
COLOR_FAILED = 0xEF4444        # Red
COLOR_CANCELLED = 0x6B7280     # Gray

_SPEAK_TAG_RE = re.compile(r"</?speak(?:\s[^>]*)?>", re.IGNORECASE)
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")
_FENCE_LINE_RE = re.compile(r"^(\s*)(`{3,}|~{3,})([^\n`~]*)$")

_STATUS_META: dict[str, tuple[str, str, int]] = {
    "watching": ("🔄", "discord.status.watching", COLOR_RUNNING),
    "running": ("🔄", "discord.status.running", COLOR_RUNNING),
    "starting": ("🔄", "discord.status.starting", COLOR_RUNNING),
    "queued": ("⏳", "discord.status.queued", COLOR_RUNNING),
    "waiting_user": ("⏸", "discord.status.waiting_user", COLOR_WAITING_USER),
    "completed": ("✅", "discord.status.completed", COLOR_COMPLETED),
    "succeeded": ("✅", "discord.status.succeeded", COLOR_COMPLETED),
    "failed": ("❌", "discord.status.failed", COLOR_FAILED),
    "error": ("❌", "discord.status.error", COLOR_FAILED),
    "cancelled": ("⏹", "discord.status.cancelled", COLOR_CANCELLED),
    "cancelling": ("⏹", "discord.status.cancelling", COLOR_CANCELLED),
}


def _status_badge(raw_state: str, *, locale: str = "en") -> tuple[str, int]:
    icon, key, color = _STATUS_META.get(raw_state, ("🔄", "discord.status.running", COLOR_RUNNING))
    return (f"{icon} {translate(key, locale=locale)}", color)


_STATUS_BADGES: dict[str, tuple[str, int]] = {
    state: _status_badge(state, locale="en") for state in _STATUS_META
}


def iter_markdown_target_spans(
    text: str,
    *,
    include_nested: bool = True,
    _allow_nested_bracket: bool = True,
) -> Iterator[tuple[int, int, bool, str, str]]:
    """Yield `(span_start, span_end, is_image, label, target)` in strict O(N) time without backtracking."""
    n = len(text)
    idx = 0
    unclosed_angle_until = -1
    unclosed_quote_until: dict[str, int] = {'"': -1, "'": -1}

    while idx < n:
        open_br = text.find("[", idx)
        if open_br == -1:
            break
        is_img = open_br > 0 and text[open_br - 1] == "!"
        span_start = open_br - 1 if is_img else open_br

        scan = open_br + 1
        limit = min(n, scan + 1024)
        close_br = -1
        label_depth = 0
        had_nested_bracket = False
        first_inner_bracket = -1

        while scan < limit:
            ch = text[scan]
            if ch == "\\":
                scan += 2
                continue
            if ch == "]":
                if label_depth > 0:
                    label_depth -= 1
                    if scan + 1 >= n or text[scan + 1] != "(":
                        first_inner_bracket = -1
                    scan += 1
                    continue
                close_br = scan
                break
            if ch == "[":
                if _allow_nested_bracket and not is_img and not had_nested_bracket and label_depth == 0:
                    had_nested_bracket = True
                    label_depth = 1
                    first_inner_bracket = scan
                    scan += 1
                    continue
                break
            if ch == "\n" and scan + 1 < n and text[scan + 1] == "\n":
                break
            if ch == "\r" and scan + 3 < n and text[scan : scan + 4] == "\r\n\r\n":
                break
            scan += 1

        if close_br == -1:
            if first_inner_bracket != -1:
                idx = first_inner_bracket
            elif scan < limit and scan < n and text[scan] == "[":
                idx = scan
            else:
                idx = max(open_br + 1, scan)
            continue

        if close_br + 1 >= n or text[close_br + 1] != "(":
            idx = first_inner_bracket if first_inner_bracket != -1 else close_br + 1
            continue

        p = close_br + 2
        while p < n and text[p] in " \t\r\n":
            p += 1
        if p >= n:
            if first_inner_bracket != -1:
                idx = first_inner_bracket
                continue
            break

        target = ""
        raw_angle_range: tuple[int, int] | None = None
        first_target_bracket = -1
        if text[p] == "<":
            if p < unclosed_angle_until:
                idx = first_inner_bracket if first_inner_bracket != -1 else p + 1
                continue
            end_angle = p + 1
            angle_limit = min(n, end_angle + 2048)
            while end_angle < angle_limit and text[end_angle] not in "<>\r\n":
                end_angle += 1
            if end_angle >= angle_limit or text[end_angle] != ">":
                if end_angle >= n or text[end_angle] in "\r\n":
                    unclosed_angle_until = end_angle
                idx = first_inner_bracket if first_inner_bracket != -1 else p + 1
                continue
            raw_angle_range = (p + 1, end_angle)
            p = end_angle + 1
        else:
            start_plain = p
            plain_limit = min(n, start_plain + 2048)
            depth = 0
            aborted_plain = False
            while p < plain_limit:
                ch = text[p]
                if ch in " \t\r\n":
                    break
                if ch == "[" and first_target_bracket == -1:
                    first_target_bracket = p
                if ch == "(":
                    if depth >= 1 or (first_target_bracket != -1 and p > start_plain and text[p - 1] == "]"):
                        aborted_plain = True
                        break
                    depth += 1
                elif ch == ")":
                    if depth == 0:
                        break
                    depth -= 1
                p += 1
            if aborted_plain or depth != 0 or (p == plain_limit and p < n and text[p] not in " \t\r\n)"):
                if first_inner_bracket != -1:
                    idx = first_inner_bracket
                elif first_target_bracket != -1:
                    idx = first_target_bracket
                else:
                    idx = p if p > close_br + 2 else close_br + 2
                continue
            target = text[start_plain:p].strip()

        while p < n and text[p] in " \t\r\n":
            p += 1

        if p < n and text[p] in "\"'":
            quote = text[p]
            quote_pos = p
            if quote_pos < unclosed_quote_until[quote]:
                idx = first_inner_bracket if first_inner_bracket != -1 else quote_pos + 1
                continue
            p += 1
            while p < n and text[p] not in (quote, "\r", "\n"):
                p += 1
            if p >= n or text[p] != quote:
                unclosed_quote_until[quote] = p
                idx = first_inner_bracket if first_inner_bracket != -1 else quote_pos + 1
                continue
            p += 1
            while p < n and text[p] in " \t\r\n":
                p += 1

        if p < n and text[p] == ")":
            span_end = p + 1
            label = text[open_br + 1 : close_br]
            if include_nested and had_nested_bracket:
                for inner_s, inner_e, inner_img, inner_lbl, inner_tgt in iter_markdown_target_spans(
                    label, include_nested=False, _allow_nested_bracket=False
                ):
                    yield (open_br + 1 + inner_s, open_br + 1 + inner_e, inner_img, inner_lbl, inner_tgt)
            if raw_angle_range is not None:
                target = text[raw_angle_range[0] : raw_angle_range[1]].strip()
            if target:
                yield (span_start, span_end, is_img, label, target)
            idx = span_end
        else:
            if first_inner_bracket != -1:
                idx = first_inner_bracket
            elif first_target_bracket != -1:
                idx = first_target_bracket
            else:
                idx = max(close_br + 2, p)


def strip_residual_speak_tags(text: str) -> str:
    """Remove residual tool protocol blocks (`[Tool Use]`, `[Tool Result]`, `&#91;...]`) and `<speak>` tags."""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = sanitize_assistant_text(text)
    cleaned = _SPEAK_TAG_RE.sub("", cleaned)
    cleaned = _EXCESS_NEWLINES_RE.sub("\n\n", cleaned)
    return cleaned.strip()


strip_Residual_speak_tags = strip_residual_speak_tags


def strip_attached_workspace_links(
    text: str,
    attached_targets: Sequence[str],
) -> str:
    """Clean `![alt](workspace://...)` and raw `workspace://...` tokens for files attached natively to Discord."""
    if not isinstance(text, str) or not text or not attached_targets:
        return strip_residual_speak_tags(text)

    normalized_targets = {
        str(t or "").strip()
        for t in attached_targets
        if str(t or "").strip()
    }
    if not normalized_targets:
        return strip_residual_speak_tags(text)

    def _matches_attached(raw_target: str) -> bool:
        cand = str(raw_target or "").strip()
        if not cand:
            return False
        if cand in normalized_targets:
            return True
        if cand.startswith("workspace://"):
            stripped = cand[len("workspace://") :].lstrip("/")
            if stripped in normalized_targets or f"workspace://{stripped}" in normalized_targets:
                return True
        return False

    def _rewrite_md_segment(segment: str, *, allow_nested: bool = True) -> str:
        out: list[str] = []
        cursor = 0
        for s_idx, e_idx, is_img, raw_label, raw_target in iter_markdown_target_spans(
            segment, include_nested=False, _allow_nested_bracket=allow_nested
        ):
            out.append(segment[cursor:s_idx])
            target = raw_target.strip()
            if is_img:
                if not _matches_attached(target):
                    out.append(segment[s_idx:e_idx])
            else:
                label_clean = (
                    _rewrite_md_segment(raw_label, allow_nested=False).strip()
                    if allow_nested and "![" in raw_label
                    else raw_label.strip()
                )
                if target.lower().startswith(("workspace://", "file://")) and _matches_attached(target):
                    raw_name = PurePosixPath(target.replace("\\", "/")).name
                    if not label_clean or label_clean == target or label_clean.startswith("workspace://"):
                        out.append(f"`{raw_name}`" if raw_name else "")
                    else:
                        out.append(f"`{label_clean}`" if not label_clean.startswith("`") else label_clean)
                elif allow_nested and label_clean != raw_label.strip():
                    out.append(f"[{label_clean}]{segment[s_idx + 2 + len(raw_label) : e_idx]}")
                else:
                    out.append(segment[s_idx:e_idx])
            cursor = e_idx
        out.append(segment[cursor:])
        return "".join(out)

    parts = re.split(r"(```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z))", text)
    cleaned_parts: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            cleaned_parts.append(part)
            continue
        seg = _rewrite_md_segment(part)
        for tok in sorted(normalized_targets, key=len, reverse=True):
            if tok.startswith(("workspace://", "file://")) and tok in seg:
                fname = PurePosixPath(tok.replace("\\", "/")).name
                # Remove standalone URI lines cleanly; inline URIs become `filename`
                seg = re.sub(rf"(?m)^[ \t]*{re.escape(tok)}[ \t]*\n?", "", seg)
                if tok in seg:
                    seg = seg.replace(tok, f"`{fname}`" if fname else "")
        cleaned_parts.append(seg)

    merged = "".join(cleaned_parts)
    merged = re.sub(r"[ \t]+\n", "\n", merged)
    merged = _EXCESS_NEWLINES_RE.sub("\n\n", merged)
    return merged.strip()


def _truncate_str(value: object, max_chars: int, *, suffix: str = "…") -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)].rstrip() + suffix


def _next_fence_state(
    open_fence: tuple[str, str] | None,
    line: str,
) -> tuple[str, str] | None:
    match = _FENCE_LINE_RE.match(line)
    if match is None:
        return open_fence
    marker = match.group(2)
    rest = match.group(3).strip()
    if open_fence is None:
        fence_char = marker[0]
        fence_token = fence_char * max(3, min(len(marker), 4))
        lang = rest.split()[0][:32] if rest else ""
        return (fence_token, lang)
    open_marker, _ = open_fence
    if marker[0] == open_marker[0] and len(marker) >= len(open_marker) and not rest:
        return None
    return open_fence


def split_discord_markdown(text: str, limit: int = DEFAULT_SPLIT_LIMIT) -> list[str]:
    """Split Markdown text into Discord-safe chunks (`<= 2000` chars) preserving code fences.

    Every returned chunk is guaranteed to be `<= min(limit, 2000)` characters even after
    appending a closing code fence (`\\n``` `) and prepending a reopened fence (` ```lang\\n`).
    """
    cleaned = strip_residual_speak_tags(text)
    if not cleaned:
        return []

    effective_limit = min(max(int(limit), 120), DISCORD_MESSAGE_MAX_CHARS)
    if len(cleaned) <= effective_limit:
        return [cleaned]

    lines = cleaned.split("\n")
    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0
    open_fence: tuple[str, str] | None = None

    def _reopen_header(fence: tuple[str, str] | None) -> str:
        if fence is None:
            return ""
        marker, lang = fence
        return f"{marker}{lang}"

    def _close_footer(fence: tuple[str, str] | None) -> str:
        if fence is None:
            return ""
        marker, _ = fence
        return f"\n{marker}"

    def _flush_current(fence_at_end: tuple[str, str] | None) -> None:
        nonlocal current_lines, current_len
        if not current_lines:
            return
        body = "\n".join(current_lines)
        footer = _close_footer(fence_at_end)
        chunk = body + footer
        if chunk.strip():
            chunks.append(chunk)
        current_lines = []
        current_len = 0
        if fence_at_end is not None:
            header = _reopen_header(fence_at_end)
            current_lines = [header]
            current_len = len(header)

    for line in lines:
        next_fence = _next_fence_state(open_fence, line)
        footer_if_added = _close_footer(next_fence)
        sep_len = 1 if current_lines else 0
        projected_len = current_len + sep_len + len(line) + len(footer_if_added)

        if projected_len <= effective_limit:
            current_lines.append(line)
            current_len += sep_len + len(line)
            open_fence = next_fence
            continue

        # Flushing existing lines first if we have content beyond just an auto-reopened fence header
        has_real_content = bool(current_lines) and not (
            open_fence is not None
            and len(current_lines) == 1
            and current_lines[0] == _reopen_header(open_fence)
        )
        if has_real_content:
            _flush_current(open_fence)
            sep_len = 1 if current_lines else 0
            projected_len = current_len + sep_len + len(line) + len(footer_if_added)
            if projected_len <= effective_limit:
                current_lines.append(line)
                current_len += sep_len + len(line)
                open_fence = next_fence
                continue

        # The single `line` itself exceeds the available space; split `line` into pieces
        remaining = line
        while remaining:
            header_prefix_len = (current_len + 1) if current_lines else 0
            active_footer = _close_footer(open_fence)
            max_piece_len = effective_limit - header_prefix_len - len(active_footer)
            if max_piece_len < 20:
                _flush_current(open_fence)
                header_prefix_len = (current_len + 1) if current_lines else 0
                max_piece_len = max(20, effective_limit - header_prefix_len - len(active_footer))

            if len(remaining) <= max_piece_len:
                sep = 1 if current_lines else 0
                current_lines.append(remaining)
                current_len += sep + len(remaining)
                remaining = ""
                break

            split_at = remaining.rfind(" ", 0, max_piece_len + 1)
            if split_at <= max_piece_len // 3:
                split_at = max_piece_len

            piece = remaining[:split_at]
            remaining = remaining[split_at:].lstrip(" ") if split_at < len(remaining) and remaining[split_at] == " " else remaining[split_at:]
            sep = 1 if current_lines else 0
            current_lines.append(piece)
            current_len += sep + len(piece)
            _flush_current(open_fence)

        open_fence = next_fence

    if current_lines:
        has_only_reopen_header = (
            open_fence is not None
            and len(current_lines) == 1
            and current_lines[0] == _reopen_header(open_fence)
        )
        if not has_only_reopen_header:
            body = "\n".join(current_lines)
            footer = _close_footer(open_fence)
            final_chunk = body + footer
            if final_chunk.strip():
                chunks.append(final_chunk)

    return chunks


def _format_todos_field(todos: Sequence[Mapping[str, Any]], *, locale: str = "en") -> str:
    is_pt = normalize_ui_locale(locale) == "pt-BR"
    lines: list[str] = []
    for item in todos[:15]:
        if not isinstance(item, Mapping):
            continue
        status = str(item.get("status") or "pending").strip().lower()
        if status == "completed":
            icon = "✅"
        elif status == "in_progress":
            icon = "🔄"
        else:
            icon = "⬜"
        label = str(
            (item.get("activeForm") if status == "in_progress" and item.get("activeForm") else item.get("content"))
            or item.get("title")
            or ("Tarefa" if is_pt else "Task")
        ).strip()
        lines.append(f"{icon} {_truncate_str(label, 90)}")
    if len(todos) > 15:
        extra = len(todos) - 15
        lines.append(f"… e mais {extra} item(ns)" if is_pt else f"… and {extra} more item(s)")
    return _truncate_str("\n".join(lines), EMBED_MAX_FIELD_VALUE_CHARS)


def _format_files_field(files: Sequence[str], *, locale: str = "en") -> str:
    is_pt = normalize_ui_locale(locale) == "pt-BR"
    clean_files = [str(f).strip() for f in files if str(f).strip()]
    if not clean_files:
        return ""
    shown = [f"`{_truncate_str(f, 80)}`" for f in clean_files[:12]]
    if len(clean_files) > 12:
        extra = len(clean_files) - 12
        shown.append(f"… (+{extra} arquivo(s))" if is_pt else f"… (+{extra} file(s))")
    return _truncate_str("\n".join(shown), EMBED_MAX_FIELD_VALUE_CHARS)


def compute_progress_digest_hash(snapshot: Mapping[str, Any], *, locale: str = "en") -> str:
    """Compute a deterministic SHA-256 digest of the visible progress fields for debounce/dedup."""
    embed = build_live_progress_embed(snapshot, locale=locale)
    canonical = json.dumps(embed, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_live_progress_embed(snapshot: Mapping[str, Any], *, locale: str = "en") -> dict[str, Any]:
    """Build a Discord Embed representing the Live Progress Card of a watched session."""
    norm_locale = normalize_ui_locale(locale)
    is_pt = norm_locale == "pt-BR"
    raw_state = str(snapshot.get("state") or snapshot.get("status") or "running").strip().lower()
    badge_text, color = _status_badge(raw_state, locale=norm_locale)

    raw_mode = str(snapshot.get("mode") or "code").strip().lower()
    mode_label = "Orin Code" if raw_mode == "code" else "Orin Chat"
    session_word = translate("discord.session", locale=norm_locale)
    raw_title = str(snapshot.get("title") or snapshot.get("session_title") or session_word).strip() or session_word
    title = _truncate_str(f"{badge_text} · {raw_title}", EMBED_MAX_TITLE_CHARS)

    # Determine current step / description
    current_step = str(snapshot.get("current_step") or snapshot.get("step_summary") or "").strip()
    if not current_step:
        recent = snapshot.get("recent_activities")
        if isinstance(recent, Sequence) and not isinstance(recent, (str, bytes)) and recent:
            last_act = recent[-1]
            if isinstance(last_act, Mapping):
                current_step = str(last_act.get("summary") or last_act.get("event_type") or "").strip()

    pending_block = snapshot.get("pending_block")
    if raw_state == "waiting_user" and isinstance(pending_block, Mapping):
        block_kind = str(pending_block.get("kind") or "")
        if block_kind == "tool_permission":
            req = pending_block.get("request") if isinstance(pending_block.get("request"), Mapping) else {}
            tool_n = str(req.get("tool_name") or ("ferramenta" if is_pt else "tool"))
            current_step = translate("discord.tool_permission", locale=norm_locale, tool_name=tool_n)
        elif block_kind in {"plan_approval", "plan_decision"}:
            current_step = translate("discord.plan_review", locale=norm_locale)
        elif block_kind == "ask_user":
            current_step = translate("discord.status.waiting_user", locale=norm_locale)

    error_text = str(snapshot.get("error") or snapshot.get("last_error") or "").strip()
    if raw_state in {"failed", "error"} and error_text:
        err_prefix = "**Erro:**" if is_pt else "**Error:**"
        description = _truncate_str(f"{err_prefix} {error_text}", EMBED_MAX_DESCRIPTION_CHARS)
    elif current_step:
        step_prefix = "**Etapa atual:**" if is_pt else "**Current step:**"
        description = _truncate_str(f"{step_prefix} {current_step}", EMBED_MAX_DESCRIPTION_CHARS)
    else:
        tracking_msg = f"Acompanhando sessão `{mode_label}`." if is_pt else f"Tracking `{mode_label}` session."
        description = _truncate_str(tracking_msg, EMBED_MAX_DESCRIPTION_CHARS)

    fields: list[dict[str, Any]] = []

    project_label = str(
        snapshot.get("project_name")
        or snapshot.get("project_id")
        or snapshot.get("workspace_path")
        or ("Sem projeto vinculado" if is_pt else "No linked project")
    ).strip()
    fields.append({
        "name": "Projeto / Modo" if is_pt else "Project / Mode",
        "value": _truncate_str(f"**{project_label}** (`{mode_label}`)", EMBED_MAX_FIELD_VALUE_CHARS),
        "inline": True,
    })

    provider = str(snapshot.get("provider") or "").strip()
    model_id = str(snapshot.get("model_id") or "").strip()
    perm_mode = str(snapshot.get("public_permission_mode") or snapshot.get("permission_mode") or "").strip()
    model_parts = [p for p in (provider, model_id) if p]
    model_str = " / ".join(model_parts) if model_parts else translate("discord.default", locale=norm_locale)
    if perm_mode:
        model_str = f"{model_str} · `{perm_mode}`"
    fields.append({
        "name": "Modelo" if is_pt else "Model",
        "value": _truncate_str(model_str, EMBED_MAX_FIELD_VALUE_CHARS),
        "inline": True,
    })

    raw_todos = snapshot.get("todos")
    if isinstance(raw_todos, Sequence) and not isinstance(raw_todos, (str, bytes)) and raw_todos:
        todos_val = _format_todos_field([t for t in raw_todos if isinstance(t, Mapping)], locale=norm_locale)
        if todos_val:
            done_cnt = sum(1 for t in raw_todos if isinstance(t, Mapping) and str(t.get("status") or "") == "completed")
            fields.append({
                "name": _truncate_str(f"Checklist ({done_cnt}/{len(raw_todos)})", EMBED_MAX_FIELD_NAME_CHARS),
                "value": todos_val,
                "inline": False,
            })

    raw_files = snapshot.get("files_modified")
    if isinstance(raw_files, Sequence) and not isinstance(raw_files, (str, bytes)) and raw_files:
        files_val = _format_files_field([str(f) for f in raw_files], locale=norm_locale)
        if files_val:
            files_heading = (
                f"Arquivos Alterados ({len(raw_files)})" if is_pt else f"Modified Files ({len(raw_files)})"
            )
            fields.append({
                "name": _truncate_str(files_heading, EMBED_MAX_FIELD_NAME_CHARS),
                "value": files_val,
                "inline": False,
            })

    conv_id = str(snapshot.get("conversation_id") or snapshot.get("target_conversation_id") or "").strip()
    embed: dict[str, Any] = {
        "title": title,
        "description": description,
        "color": color,
        "fields": fields[:EMBED_MAX_FIELDS],
    }
    if conv_id:
        embed["footer"] = {
            "text": _truncate_str(
                translate("discord.session_footer", locale=norm_locale, conversation_id=conv_id),
                EMBED_MAX_FOOTER_CHARS,
            )
        }
    return embed


def sanitize_custom_id(
    binding_id: str,
    *,
    prefix: str = "orin:v1",
) -> str:
    """Build a Discord component `custom_id` (<= 100 chars) without control characters or extra colons in `prefix`."""
    raw_id = re.sub(r"[\x00-\x1f\x7f]+", "", str(binding_id or "")).strip()
    if not raw_id:
        raise ValueError("binding_id must be a non-empty string")
    if raw_id.startswith("orin:v1:"):
        raw_id = raw_id[len("orin:v1:") :].strip()
    elif raw_id.startswith("orin:"):
        parts = raw_id.split(":", 2)
        raw_id = parts[-1].strip()
    raw_id = raw_id.replace(":", "_")
    if not raw_id:
        raise ValueError("binding_id must contain valid characters")

    clean_prefix = re.sub(r"[\x00-\x1f\x7f]+", "", str(prefix or "orin:v1")).strip().strip(":")
    if clean_prefix == "orin:v1" or not clean_prefix:
        effective_prefix = "orin:v1"
    else:
        # Ensure prefix never injects extra colons that could shift split(":", 2)
        safe_token = re.sub(r"[^a-zA-Z0-9_-]+", "", clean_prefix.replace(":", "_")).strip("_-") or "v1"
        effective_prefix = f"orin:{safe_token}"

    full_id = f"{effective_prefix}:{raw_id}"
    return full_id[:CUSTOM_ID_MAX_CHARS]


def build_progress_components(
    stop_binding_id: str | None,
    *,
    active: bool = True,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Build the ActionRow containing the stop-session button while the session is actively running."""
    if not active or not stop_binding_id or not str(stop_binding_id).strip():
        return []
    custom_id = sanitize_custom_id(str(stop_binding_id))
    stop_label = "Parar sessão" if normalize_ui_locale(locale) == "pt-BR" else "Stop session"
    return [
        {
            "type": 1,
            "components": [
                {
                    "type": 2,
                    "style": 4,  # Danger (Red)
                    "label": stop_label,
                    "custom_id": custom_id,
                }
            ],
        }
    ]


def _extract_binding_info(item: Any) -> dict[str, Any]:
    if isinstance(item, Mapping):
        binding_id = str(item.get("binding_id") or item.get("id") or "").strip()
        action_kind = str(item.get("action_kind") or "").strip()
        payload = dict(item.get("payload") or {}) if isinstance(item.get("payload"), Mapping) else {}
        label = str(item.get("label") or payload.get("label") or "").strip()
        style = item.get("style") or payload.get("style")
        description = str(item.get("description") or payload.get("description") or "").strip()
        is_consumed = bool(item.get("is_consumed") or item.get("consumed_at") is not None)
    else:
        binding_id = str(getattr(item, "binding_id", "") or "").strip()
        action_kind = str(getattr(item, "action_kind", "") or "").strip()
        raw_payload = getattr(item, "payload", None)
        payload = dict(raw_payload) if isinstance(raw_payload, Mapping) else {}
        label = str(payload.get("label") or "").strip()
        style = payload.get("style")
        description = str(payload.get("description") or "").strip()
        is_consumed = bool(getattr(item, "is_consumed", False))

    custom_id = sanitize_custom_id(binding_id) if binding_id else ""
    return {
        "binding_id": binding_id,
        "custom_id": custom_id,
        "action_kind": action_kind,
        "payload": payload,
        "label": label,
        "style": int(style) if isinstance(style, int) and 1 <= style <= 4 else None,
        "description": description,
        "is_consumed": is_consumed,
    }


def format_agent_question_answers(
    qa_pairs: Sequence[tuple[str, str]],
    *,
    locale: str = "en",
) -> str:
    """Format `(question, selected_answer)` pairs using Orin's localized `discord.answers_header`."""
    norm_locale = normalize_ui_locale(locale)
    header = translate("discord.answers_header", locale=norm_locale)
    default_q = translate("discord.question", locale=norm_locale)
    selection_label = "Seleção" if norm_locale == "pt-BR" else "Selection"
    blocks: list[str] = []
    for question_text, selected_text in qa_pairs:
        q_clean = str(question_text or default_q).strip() or default_q
        a_clean = str(selected_text or "").strip()
        if not a_clean:
            continue
        blocks.append(f"{q_clean}\n{selection_label}: {a_clean}")
    if not blocks:
        return header
    return f"{header}\n\n" + "\n\n".join(blocks)


def _is_multi_select_question(question_obj: Mapping[str, Any]) -> bool:
    mode = str(question_obj.get("mode") or "").strip().lower()
    return mode == "checkbox" or bool(question_obj.get("multiSelect") or question_obj.get("multi_select"))


def _build_select_options_list(raw_options: Sequence[Any], *, locale: str = "en") -> list[dict[str, Any]]:
    select_options: list[dict[str, Any]] = []
    used_values: set[str] = set()
    for idx, opt in enumerate(raw_options[:SELECT_MAX_OPTIONS]):
        fallback_option_label = translate("discord.option", locale=locale, index=idx + 1)
        if isinstance(opt, Mapping):
            lbl = str(opt.get("label") or opt.get("value") or opt.get("id") or fallback_option_label).strip()
            raw_val = str(opt.get("value") or lbl).strip()
            fallback_id = str(opt.get("id") or f"opt_{idx + 1}").strip()
            desc = str(opt.get("description") or "").strip()
        else:
            lbl = str(opt).strip() or fallback_option_label
            raw_val = lbl
            fallback_id = f"opt_{idx + 1}"
            desc = ""

        val = _truncate_str(raw_val or fallback_id, SELECT_OPTION_MAX_CHARS)
        if val in used_values or not val:
            candidate = _truncate_str(fallback_id, SELECT_OPTION_MAX_CHARS)
            val = candidate if candidate and candidate not in used_values else f"opt_{idx + 1}"
        used_values.add(val)

        opt_entry: dict[str, Any] = {
            "label": _truncate_str(lbl or val, SELECT_OPTION_MAX_CHARS),
            "value": val,
        }
        if desc:
            opt_entry["description"] = _truncate_str(desc, SELECT_OPTION_MAX_CHARS)
        select_options.append(opt_entry)
    return select_options


def _default_button_label_and_style(
    info: Mapping[str, Any],
    index: int,
    *,
    locale: str = "en",
) -> tuple[str, int]:
    norm_locale = normalize_ui_locale(locale)
    is_pt = norm_locale == "pt-BR"
    payload = info.get("payload") if isinstance(info.get("payload"), Mapping) else {}
    explicit_label = str(info.get("label") or payload.get("label") or payload.get("option_label") or "").strip()
    explicit_style = info.get("style")
    decision = str(payload.get("decision") or "").strip().lower()

    if decision == "approve":
        return (explicit_label or translate("discord.button.approve", locale=norm_locale), explicit_style or 3)
    if decision == "revise":
        return (explicit_label or ("Pedir ajustes" if is_pt else "Request changes"), explicit_style or 2)
    if decision == "reject":
        return (explicit_label or translate("discord.button.reject", locale=norm_locale), explicit_style or 4)
    if decision == "allow_once":
        return (explicit_label or translate("discord.button.allow_once", locale=norm_locale), explicit_style or 1)
    if decision == "allow_always":
        return (explicit_label or ("Sempre permitir" if is_pt else "Always allow"), explicit_style or 3)
    if decision == "deny":
        return (explicit_label or translate("discord.button.deny", locale=norm_locale), explicit_style or 4)
    if decision == "cancel":
        return (explicit_label or translate("discord.button.cancel", locale=norm_locale), explicit_style or 2)
    if decision == "snooze":
        return (explicit_label or translate("discord.button.snooze", locale=norm_locale), explicit_style or 2)

    answer = str(payload.get("answer") or payload.get("value") or "").strip()
    label = explicit_label or answer or translate("discord.option", locale=norm_locale, index=index + 1)
    return (_truncate_str(label, BUTTON_MAX_LABEL_CHARS), explicit_style or 1)


def build_decision_card(
    prompt_data: Mapping[str, Any],
    bindings: Sequence[Any],
    *,
    locale: str = "en",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build a Discord `(embed, components)` pair for a session waiting on user input/permission.

    - Supports `tool_permission`, `plan_approval` / `plan_decision`, and `ask_user`.
    - Automatically switches from `Button` (`type=2`) to `StringSelect` (`type=3`) when a question
      has between 6 and 25 options.
    """
    norm_locale = normalize_ui_locale(locale)
    is_pt = norm_locale == "pt-BR"
    session_word = translate("discord.session", locale=norm_locale)
    kind = str(prompt_data.get("kind") or "ask_user").strip().lower()
    session_title = str(prompt_data.get("title") or prompt_data.get("session_title") or session_word).strip()
    conv_id = str(prompt_data.get("conversation_id") or "").strip()

    normalized_bindings = [_extract_binding_info(b) for b in bindings if _extract_binding_info(b)["binding_id"]]
    fields: list[dict[str, Any]] = []

    if kind == "tool_permission":
        req = prompt_data.get("request") if isinstance(prompt_data.get("request"), Mapping) else prompt_data
        tool_name = str(req.get("tool_name") or ("ferramenta" if is_pt else "tool")).strip()
        summary = str(req.get("summary") or req.get("description") or "").strip()
        suggested_rule = str(req.get("suggested_rule") or "").strip()
        args_obj = req.get("arguments")
        if not summary and isinstance(args_obj, Mapping):
            cmd = args_obj.get("command") or args_obj.get("file_path") or args_obj.get("path")
            if cmd:
                summary = f"`{_truncate_str(cmd, 300)}`"

        perm_title = "🔐 Permissão de Ferramenta" if is_pt else "🔐 Tool Permission"
        embed_title = _truncate_str(f"{perm_title} · {session_title}", EMBED_MAX_TITLE_CHARS)
        desc_lines = [translate("discord.tool_permission", locale=norm_locale, tool_name=tool_name)]
        if summary:
            desc_lines.append(f"\n{summary}")
        description = _truncate_str("\n".join(desc_lines), EMBED_MAX_DESCRIPTION_CHARS)
        if suggested_rule:
            fields.append({
                "name": "Regra sugerida" if is_pt else "Suggested rule",
                "value": _truncate_str(f"`{suggested_rule}`", EMBED_MAX_FIELD_VALUE_CHARS),
                "inline": False,
            })

    elif kind in {"plan_approval", "plan_decision"}:
        plan_path = str(prompt_data.get("plan_path") or "").strip()
        plan_summary = str(
            prompt_data.get("plan_summary")
            or prompt_data.get("plan_content")
            or prompt_data.get("summary")
            or translate("discord.plan_review", locale=norm_locale)
        ).strip()
        plan_title = "📋 Revisão de Plano" if is_pt else "📋 Plan Review"
        embed_title = _truncate_str(f"{plan_title} · {session_title}", EMBED_MAX_TITLE_CHARS)
        description = _truncate_str(plan_summary, EMBED_MAX_DESCRIPTION_CHARS)
        if plan_path:
            fields.append({
                "name": "Arquivo do Plano" if is_pt else "Plan File",
                "value": _truncate_str(f"`{plan_path}`", EMBED_MAX_FIELD_VALUE_CHARS),
                "inline": False,
            })

    else:
        # ask_user / AskUserQuestion
        questions = prompt_data.get("questions")
        valid_questions: list[Mapping[str, Any]] = (
            [q for q in questions if isinstance(q, Mapping)]
            if isinstance(questions, Sequence) and not isinstance(questions, (str, bytes))
            else []
        )
        if len(valid_questions) >= 2:
            q_plural = "Perguntas" if is_pt else "Questions"
            embed_title = _truncate_str(
                f"❓ {q_plural} ({len(valid_questions)}) · {session_title}",
                EMBED_MAX_TITLE_CHARS,
            )
            desc_sections: list[str] = []
            for q_idx, q_item in enumerate(valid_questions[:5]):
                q_header = str(
                    q_item.get("header") or translate("discord.question_numbered", locale=norm_locale, index=q_idx + 1)
                ).strip()
                q_text = str(q_item.get("question") or "").strip()
                multi_tag = (
                    (" *(múltipla escolha)*" if is_pt else " *(multi-select)*")
                    if _is_multi_select_question(q_item)
                    else ""
                )
                sec_lines = [f"**{q_idx + 1}. {q_header}**{multi_tag}\n{q_text}".strip()]
                q_opts = q_item.get("options")
                if isinstance(q_opts, Sequence) and not isinstance(q_opts, (str, bytes)) and q_opts:
                    for o_idx, opt in enumerate(q_opts[:SELECT_MAX_OPTIONS]):
                        if isinstance(opt, Mapping):
                            lbl = str(
                                opt.get("label")
                                or opt.get("value")
                                or translate("discord.option", locale=norm_locale, index=o_idx + 1)
                            ).strip()
                            opt_desc = str(opt.get("description") or "").strip()
                            sec_lines.append(f"• **{lbl}**" + (f" — {opt_desc}" if opt_desc else ""))
                        else:
                            sec_lines.append(f"• **{str(opt).strip()}**")
                desc_sections.append("\n".join(sec_lines))
            description = _truncate_str("\n\n".join(desc_sections), EMBED_MAX_DESCRIPTION_CHARS)
        else:
            first_q: Mapping[str, Any] = valid_questions[0] if valid_questions else {}
            header = str(
                first_q.get("header") or prompt_data.get("header") or translate("discord.question", locale=norm_locale)
            ).strip()
            question_text = str(
                first_q.get("question")
                or prompt_data.get("question")
                or prompt_data.get("summary")
                or translate("discord.select_option", locale=norm_locale)
            ).strip()
            embed_title = _truncate_str(f"❓ {header} · {session_title}", EMBED_MAX_TITLE_CHARS)

            is_multi = _is_multi_select_question(first_q) or _is_multi_select_question(prompt_data)
            multi_hint = (
                f"\n*({translate('discord.select_options', locale=norm_locale)})*"
                if is_multi
                else ""
            )
            desc_parts = [question_text + multi_hint]
            raw_options = first_q.get("options") if isinstance(first_q.get("options"), Sequence) else prompt_data.get("options")
            if isinstance(raw_options, Sequence) and not isinstance(raw_options, (str, bytes)) and raw_options:
                opt_lines: list[str] = []
                for idx, opt in enumerate(raw_options[:SELECT_MAX_OPTIONS]):
                    if isinstance(opt, Mapping):
                        lbl = str(
                            opt.get("label")
                            or opt.get("value")
                            or translate("discord.option", locale=norm_locale, index=idx + 1)
                        ).strip()
                        opt_desc = str(opt.get("description") or "").strip()
                        opt_lines.append(f"• **{lbl}**" + (f" — {opt_desc}" if opt_desc else ""))
                    else:
                        opt_lines.append(f"• **{str(opt).strip()}**")
                if opt_lines:
                    desc_parts.append("\n".join(opt_lines))
            description = _truncate_str("\n\n".join(desc_parts), EMBED_MAX_DESCRIPTION_CHARS)

    embed: dict[str, Any] = {
        "title": embed_title,
        "description": description,
        "color": COLOR_WAITING_USER,
    }
    if fields:
        embed["fields"] = fields[:EMBED_MAX_FIELDS]
    if conv_id:
        embed["footer"] = {
            "text": _truncate_str(
                translate("discord.session_footer", locale=norm_locale, conversation_id=conv_id),
                EMBED_MAX_FOOTER_CHARS,
            )
        }

    # Build interactive components (Buttons for <= 5 single-choice options, StringSelect for 6..25, multi-select, or multi-question)
    components: list[dict[str, Any]] = []
    if not normalized_bindings:
        return embed, components

    first_payload = normalized_bindings[0]["payload"]
    payload_options = first_payload.get("options") if isinstance(first_payload.get("options"), Sequence) else None
    answered_word = translate("discord.answered", locale=norm_locale)
    select_single_placeholder = translate("discord.select_option", locale=norm_locale)
    select_multi_placeholder = translate("discord.select_options", locale=norm_locale)

    if len(normalized_bindings) >= 2 and any(
        bool(b["payload"].get("question_select")) for b in normalized_bindings
    ):
        # Multi-question batch: 1 StringSelect ActionRow per question (up to 5 rows per Discord message)
        for q_row_idx, b_info in enumerate(normalized_bindings[:5]):
            b_payload = b_info["payload"]
            q_opts_raw = b_payload.get("options")
            if not isinstance(q_opts_raw, Sequence) or isinstance(q_opts_raw, (str, bytes)) or not q_opts_raw:
                continue
            select_options = _build_select_options_list(q_opts_raw, locale=norm_locale)
            if not select_options:
                continue
            q_header = str(
                b_payload.get("header")
                or b_info.get("label")
                or translate("discord.question_numbered", locale=norm_locale, index=q_row_idx + 1)
            ).strip()
            selected_display = str(b_payload.get("selected_display") or "").strip()
            is_answered = bool(b_info.get("is_consumed") or selected_display)
            is_multi = bool(b_payload.get("multi_select"))
            placeholder = (
                _truncate_str(f"✔ {q_header}: {selected_display or answered_word}", SELECT_OPTION_MAX_CHARS)
                if is_answered
                else _truncate_str(
                    f"{q_header}: {select_multi_placeholder if is_multi else select_single_placeholder}",
                    SELECT_OPTION_MAX_CHARS,
                )
            )
            select_comp: dict[str, Any] = {
                "type": 3,
                "custom_id": b_info["custom_id"],
                "placeholder": placeholder,
                "min_values": 1,
                "max_values": min(len(select_options), SELECT_MAX_OPTIONS) if is_multi else 1,
                "options": select_options,
            }
            if is_answered:
                select_comp["disabled"] = True
            components.append({"type": 1, "components": [select_comp]})
    elif len(normalized_bindings) >= 6:
        # 6..25 bindings -> render a StringSelect (type=3) where each option's value is the binding_id
        select_options = []
        for idx, b_info in enumerate(normalized_bindings[:SELECT_MAX_OPTIONS]):
            lbl, _ = _default_button_label_and_style(b_info, idx, locale=norm_locale)
            opt_entry: dict[str, Any] = {
                "label": _truncate_str(lbl, SELECT_OPTION_MAX_CHARS),
                "value": _truncate_str(b_info["binding_id"], SELECT_OPTION_MAX_CHARS),
            }
            desc = b_info.get("description") or str(b_info["payload"].get("description") or "").strip()
            if desc:
                opt_entry["description"] = _truncate_str(desc, SELECT_OPTION_MAX_CHARS)
            select_options.append(opt_entry)

        components.append(
            {
                "type": 1,
                "components": [
                    {
                        "type": 3,
                        "custom_id": normalized_bindings[0]["custom_id"],
                        "placeholder": select_single_placeholder,
                        "min_values": 1,
                        "max_values": 1,
                        "options": select_options,
                    }
                ],
            }
        )
    elif (
        len(normalized_bindings) == 1
        and isinstance(payload_options, Sequence)
        and not isinstance(payload_options, (str, bytes))
        and (
            len(payload_options) >= 6
            or bool(first_payload.get("multi_select"))
            or bool(first_payload.get("question_select"))
        )
    ):
        # Single binding carrying 6..25 options OR multi-select checkbox options in its payload
        select_options = _build_select_options_list(payload_options, locale=norm_locale)
        is_multi = bool(first_payload.get("multi_select"))
        components.append(
            {
                "type": 1,
                "components": [
                    {
                        "type": 3,
                        "custom_id": normalized_bindings[0]["custom_id"],
                        "placeholder": select_multi_placeholder if is_multi else select_single_placeholder,
                        "min_values": 1,
                        "max_values": min(len(select_options), SELECT_MAX_OPTIONS) if is_multi else 1,
                        "options": select_options,
                    }
                ],
            }
        )
    else:
        # Up to 5 bindings -> ActionRow(s) of Buttons (type=2)
        buttons: list[dict[str, Any]] = []
        for idx, b_info in enumerate(normalized_bindings[:25]):
            lbl, style = _default_button_label_and_style(b_info, idx, locale=norm_locale)
            buttons.append(
                {
                    "type": 2,
                    "style": style,
                    "label": _truncate_str(lbl, BUTTON_MAX_LABEL_CHARS),
                    "custom_id": b_info["custom_id"],
                }
            )
        for row_start in range(0, len(buttons), 5):
            components.append(
                {
                    "type": 1,
                    "components": buttons[row_start : row_start + 5],
                }
            )

    return embed, components


def build_decision_components(
    prompt_data: Mapping[str, Any],
    bindings: Sequence[Any],
    *,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Convenience wrapper returning only the ActionRow components from `build_decision_card`."""
    _, components = build_decision_card(prompt_data, bindings, locale=locale)
    return components


def build_resolved_decision_components(
    chosen_label: str | None = None,
    *,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Build a disabled ActionRow showing `✔ Answered` / `✔ Respondido` after a user clicks a decision button/select."""
    fallback = translate("discord.answered", locale=locale)
    raw = str(chosen_label or "").lstrip("✔ ").strip() or fallback
    clean_label = _truncate_str(f"✔ {raw}", BUTTON_MAX_LABEL_CHARS)
    return [
        {
            "type": 1,
            "components": [
                {
                    "type": 2,
                    "style": 2,  # Secondary
                    "label": clean_label,
                    "custom_id": "orin:v1:resolved",
                    "disabled": True,
                }
            ],
        }
    ]


_KNOWN_RESOLVED_VIA: frozenset[str] = frozenset({
    "web",
    "desktop",
    "android",
    "mobile",
    "discord",
    "api",
})

_INITIATIVE_OUTCOME_KEYS: dict[str, str] = {
    "approve": "discord.pulse.outcome.approved",
    "approved": "discord.pulse.outcome.approved",
    "reject": "discord.pulse.outcome.rejected",
    "rejected": "discord.pulse.outcome.rejected",
    "dismiss": "discord.pulse.outcome.rejected",
    "dismissed": "discord.pulse.outcome.rejected",
    "snooze": "discord.pulse.outcome.snoozed",
    "snoozed": "discord.pulse.outcome.snoozed",
    "cancel": "discord.pulse.outcome.cancelled",
    "cancelled": "discord.pulse.outcome.cancelled",
    "canceled": "discord.pulse.outcome.cancelled",
}


def _obj_field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _format_resolved_timestamp(value: datetime | str | None) -> str:
    dt: datetime | None = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            sanitized = " ".join(raw.split())
            return _truncate_str(sanitized, 24)
    if dt is None:
        dt = datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.strftime("%H:%M UTC")


def _normalize_resolved_via(resolved_via: str | None) -> str:
    clean = str(resolved_via or "").strip().lower()
    if clean in _KNOWN_RESOLVED_VIA:
        return clean
    return "api"


def _concise_pulse_summary(raw_text: str, *, max_lines: int = 5, max_chars: int = 900) -> str:
    cleaned = strip_residual_speak_tags(raw_text or "").strip()
    if not cleaned:
        return ""
    lines = [line.rstrip() for line in cleaned.splitlines() if line.strip()]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _truncate_str(lines[-1], 180)
        joined = "\n".join(lines)
        if not joined.endswith("…"):
            joined = f"{joined}…"
    else:
        joined = "\n".join(lines)
    return _truncate_str(joined, min(max_chars, EMBED_MAX_DESCRIPTION_CHARS))


_PULSE_CUSTOM_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9:_-]+")


def _pulse_action_custom_id(prefix: str, raw_id: str, action: str) -> str:
    cleaned = str(raw_id or "").strip()
    if cleaned.startswith("orin:"):
        candidate = cleaned
    else:
        safe_id = _PULSE_CUSTOM_ID_SAFE_RE.sub("_", cleaned).strip("_") or "item"
        safe_action = _PULSE_CUSTOM_ID_SAFE_RE.sub("_", str(action or "").strip()).strip("_") or "action"
        candidate = f"orin:{prefix}:{safe_id}:{safe_action}"
    return _PULSE_CUSTOM_ID_SAFE_RE.sub("_", candidate)[:CUSTOM_ID_MAX_CHARS]


def build_pulse_initiative_card(
    pulse: Any,
    initiative: Any,
    *,
    locale: str = "en",
    binding_ids: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build a localized Discord Embed + ActionRow for a proactive Pulse 2.0 initiative."""
    norm_locale = normalize_ui_locale(locale)
    pulse_name = str(_obj_field(pulse, "display_name") or _obj_field(pulse, "slug") or "Pulse").strip() or "Pulse"
    init_id = str(_obj_field(initiative, "initiative_id") or "").strip()
    title = str(_obj_field(initiative, "title") or "").strip() or f"Pulse · {pulse_name}"
    summary_raw = str(
        _obj_field(initiative, "summary_markdown")
        or _obj_field(initiative, "summary")
        or ""
    ).strip()
    why_now = str(
        _obj_field(initiative, "why_now")
        or _obj_field(initiative, "rationale")
        or ""
    ).strip()
    worktree_branch = str(_obj_field(initiative, "worktree_branch") or "").strip()
    tokens_spent = _obj_field(initiative, "tokens_spent", 0)
    estimated_cost = _obj_field(initiative, "estimated_cost_usd", None)
    urgency = str(_obj_field(initiative, "urgency") or "normal").strip().lower()
    state = str(_obj_field(initiative, "state") or "").strip().lower()
    tainted = bool(_obj_field(initiative, "tainted", False))

    description = _concise_pulse_summary(summary_raw)
    fields: list[dict[str, Any]] = []

    if why_now:
        fields.append(
            {
                "name": _truncate_str(
                    translate("discord.pulse.card.why_now", locale=norm_locale),
                    EMBED_MAX_FIELD_NAME_CHARS,
                ),
                "value": _truncate_str(
                    strip_residual_speak_tags(why_now),
                    EMBED_MAX_FIELD_VALUE_CHARS,
                ),
                "inline": False,
            }
        )

    if worktree_branch:
        fields.append(
            {
                "name": _truncate_str(
                    translate("discord.pulse.card.branch", locale=norm_locale),
                    EMBED_MAX_FIELD_NAME_CHARS,
                ),
                "value": _truncate_str(f"`{worktree_branch}`", EMBED_MAX_FIELD_VALUE_CHARS),
                "inline": True,
            }
        )

    cost_parts: list[str] = []
    if isinstance(estimated_cost, (int, float)) and not isinstance(estimated_cost, bool) and estimated_cost > 0:
        cost_parts.append(f"${float(estimated_cost):.4f}")
    if isinstance(tokens_spent, int) and not isinstance(tokens_spent, bool) and tokens_spent > 0:
        cost_parts.append(f"{tokens_spent:,} tokens")
    if cost_parts:
        fields.append(
            {
                "name": "Custo estimado" if norm_locale == "pt-BR" else "Estimated cost",
                "value": _truncate_str(" · ".join(cost_parts), EMBED_MAX_FIELD_VALUE_CHARS),
                "inline": True,
            }
        )

    # CRITICAL M4: Prominent external-source warning field BEFORE the action buttons when tainted.
    if tainted:
        fields.append(
            {
                "name": "⚠ Aviso de segurança" if norm_locale == "pt-BR" else "⚠ Security warning",
                "value": _truncate_str(
                    translate("discord.pulse.card.tainted_warning", locale=norm_locale),
                    EMBED_MAX_FIELD_VALUE_CHARS,
                ),
                "inline": False,
            }
        )

    color = (
        COLOR_WAITING_USER
        if tainted or state == "awaiting_approval" or urgency == "immediate"
        else COLOR_RUNNING
    )

    embed: dict[str, Any] = {
        "author": {"name": _truncate_str(f"Pulse · {pulse_name}", EMBED_MAX_TITLE_CHARS)},
        "title": _truncate_str(title, EMBED_MAX_TITLE_CHARS),
        "color": color,
        "footer": {
            "text": _truncate_str(
                translate(
                    "discord.pulse.card.footer",
                    locale=norm_locale,
                    pulse_name=pulse_name,
                    initiative_id=init_id or "-",
                ),
                EMBED_MAX_FOOTER_CHARS,
            )
        },
    }
    if description:
        embed["description"] = description
    if fields:
        embed["fields"] = fields[:EMBED_MAX_FIELDS]

    components: list[dict[str, Any]] = []
    if isinstance(binding_ids, Mapping) and binding_ids:
        button_specs = (
            ("approve", 3, "discord.pulse.button.approve"),
            ("discuss_thread", 1, "discord.pulse.button.discuss_thread"),
            ("snooze", 2, "discord.pulse.button.snooze"),
            ("reject", 4, "discord.pulse.button.reject"),
        )
        buttons: list[dict[str, Any]] = []
        for action_key, style, i18n_key in button_specs:
            raw_bid = binding_ids.get(action_key)
            if not raw_bid or not str(raw_bid).strip():
                continue
            buttons.append(
                {
                    "type": 2,
                    "style": style,
                    "label": _truncate_str(
                        translate(i18n_key, locale=norm_locale),
                        BUTTON_MAX_LABEL_CHARS,
                    ),
                    "custom_id": _pulse_action_custom_id("pulse_init", str(raw_bid), action_key),
                }
            )
        if buttons:
            components.append({"type": 1, "components": buttons[:5]})

    return [embed], components


def build_pulse_initiative_resolved_components(
    decision: str,
    *,
    resolved_via: str,
    resolved_at: datetime | str | None = None,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Build disabled Discord components showing localized outcome + trusted resolution surface."""
    norm_locale = normalize_ui_locale(locale)
    outcome_key = _INITIATIVE_OUTCOME_KEYS.get(
        str(decision or "").strip().lower(),
        "discord.pulse.outcome.resolved",
    )
    safe_via = _normalize_resolved_via(resolved_via)
    outcome_label = translate(outcome_key, locale=norm_locale)
    surface_label = translate(f"pulse.resolved_via.{safe_via}", locale=norm_locale)
    ts_str = _format_resolved_timestamp(resolved_at)
    banner = translate(
        "discord.resolved_banner",
        locale=norm_locale,
        outcome=outcome_label,
        surface=surface_label,
        timestamp=ts_str,
    )
    return [
        {
            "type": 1,
            "components": [
                {
                    "type": 2,
                    "style": 2,
                    "label": _truncate_str(f"✔ {banner}", BUTTON_MAX_LABEL_CHARS),
                    "custom_id": "orin:pulse_init:resolved",
                    "disabled": True,
                }
            ],
        }
    ]


def build_pulse_objective_card(
    pulse: Any,
    objective: Any,
    *,
    locale: str = "en",
    binding_ids: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build a localized Discord Embed + Confirm/Dismiss buttons for an inferred Pulse objective."""
    norm_locale = normalize_ui_locale(locale)
    pulse_name = str(_obj_field(pulse, "display_name") or _obj_field(pulse, "slug") or "Pulse").strip() or "Pulse"
    obj_id = str(_obj_field(objective, "objective_id") or "").strip()
    obj_title = str(_obj_field(objective, "title") or "").strip() or pulse_name
    obj_desc = str(_obj_field(objective, "description") or "").strip()
    tainted = bool(_obj_field(objective, "tainted", False))

    fields: list[dict[str, Any]] = []
    if tainted:
        fields.append(
            {
                "name": "⚠ Aviso de segurança" if norm_locale == "pt-BR" else "⚠ Security warning",
                "value": _truncate_str(
                    translate("discord.pulse.card.tainted_warning", locale=norm_locale),
                    EMBED_MAX_FIELD_VALUE_CHARS,
                ),
                "inline": False,
            }
        )

    embed: dict[str, Any] = {
        "author": {"name": _truncate_str(f"Pulse · {pulse_name}", EMBED_MAX_TITLE_CHARS)},
        "title": _truncate_str(
            translate("discord.pulse.objective.title", locale=norm_locale, title=obj_title),
            EMBED_MAX_TITLE_CHARS,
        ),
        "color": COLOR_WAITING_USER,
        "footer": {
            "text": _truncate_str(
                translate(
                    "discord.pulse.objective.footer",
                    locale=norm_locale,
                    pulse_name=pulse_name,
                    objective_id=obj_id or "-",
                ),
                EMBED_MAX_FOOTER_CHARS,
            )
        },
    }
    if obj_desc:
        embed["description"] = _concise_pulse_summary(obj_desc)
    if fields:
        embed["fields"] = fields[:EMBED_MAX_FIELDS]

    components: list[dict[str, Any]] = []
    if isinstance(binding_ids, Mapping) and binding_ids:
        button_specs = (
            ("confirm", 3, "discord.pulse.objective.confirm"),
            ("dismiss", 4, "discord.pulse.objective.dismiss"),
        )
        buttons: list[dict[str, Any]] = []
        for action_key, style, i18n_key in button_specs:
            raw_bid = binding_ids.get(action_key)
            if not raw_bid or not str(raw_bid).strip():
                continue
            buttons.append(
                {
                    "type": 2,
                    "style": style,
                    "label": _truncate_str(
                        translate(i18n_key, locale=norm_locale),
                        BUTTON_MAX_LABEL_CHARS,
                    ),
                    "custom_id": _pulse_action_custom_id("pulse_obj", str(raw_bid), action_key),
                }
            )
        if buttons:
            components.append({"type": 1, "components": buttons[:5]})

    return [embed], components


def build_pulse_objective_resolved_components(
    decision: str,
    *,
    resolved_via: str,
    resolved_at: datetime | str | None = None,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Build disabled Discord components after confirming or dismissing a Pulse objective."""
    norm_locale = normalize_ui_locale(locale)
    clean_decision = str(decision or "").strip().lower()
    key = (
        "discord.pulse.objective.confirmed"
        if clean_decision in {"confirm", "confirmed", "approve", "approved", "active"}
        else "discord.pulse.objective.dismissed"
    )
    safe_via = _normalize_resolved_via(resolved_via)
    surface_label = translate(f"pulse.resolved_via.{safe_via}", locale=norm_locale)
    ts_str = _format_resolved_timestamp(resolved_at)
    banner = translate(
        key,
        locale=norm_locale,
        surface=surface_label,
        timestamp=ts_str,
    )
    return [
        {
            "type": 1,
            "components": [
                {
                    "type": 2,
                    "style": 2,
                    "label": _truncate_str(f"✔ {banner}", BUTTON_MAX_LABEL_CHARS),
                    "custom_id": "orin:pulse_obj:resolved",
                    "disabled": True,
                }
            ],
        }
    ]


def build_pulse_daily_digest_embed(
    pulse: Any,
    items: Sequence[Any],
    *,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Consolidate non-urgent Pulse items into one compact Discord embed within Discord limits."""
    norm_locale = normalize_ui_locale(locale)
    pulse_name = str(_obj_field(pulse, "display_name") or _obj_field(pulse, "slug") or "Pulse").strip() or "Pulse"
    item_list = list(items or [])

    embed: dict[str, Any] = {
        "author": {"name": _truncate_str(f"Pulse · {pulse_name}", EMBED_MAX_TITLE_CHARS)},
        "title": _truncate_str(
            translate("discord.pulse.digest.header", locale=norm_locale, count=len(item_list)),
            EMBED_MAX_TITLE_CHARS,
        ),
        "color": COLOR_RUNNING,
        "footer": {
            "text": _truncate_str(
                translate("discord.pulse.digest.footer", locale=norm_locale, pulse_name=pulse_name),
                EMBED_MAX_FOOTER_CHARS,
            )
        },
    }

    if not item_list:
        embed["description"] = translate("discord.pulse.digest.empty", locale=norm_locale)
        return [embed]

    # Respect Discord's 25-field limit, 1024-char field value limit, and 6000-char total embed budget.
    max_rendered_fields = EMBED_MAX_FIELDS
    budget_remaining = 5200 - len(embed["title"]) - len(embed["author"]["name"]) - len(embed["footer"]["text"])
    fields: list[dict[str, Any]] = []
    tainted_notice = translate("discord.pulse.card.tainted_warning", locale=norm_locale)

    for idx, item in enumerate(item_list):
        if len(fields) >= max_rendered_fields or budget_remaining < 80:
            overflow = len(item_list) - idx
            if overflow > 0 and fields:
                suffix = f"\n… (+{overflow})"
                last_val = fields[-1]["value"]
                fields[-1]["value"] = _truncate_str(f"{last_val}{suffix}", EMBED_MAX_FIELD_VALUE_CHARS)
            break

        if isinstance(item, str):
            item_title = f"{idx + 1}. {_truncate_str(item.strip(), 120)}"
            item_body = _truncate_str(strip_residual_speak_tags(item), 240) or "—"
            is_tainted = False
        else:
            raw_title = str(_obj_field(item, "title") or f"Item {idx + 1}").strip()
            item_title = f"{idx + 1}. {raw_title}"
            raw_summary = str(
                _obj_field(item, "summary_markdown")
                or _obj_field(item, "summary")
                or _obj_field(item, "why_now")
                or ""
            ).strip()
            item_body = _concise_pulse_summary(raw_summary, max_lines=2, max_chars=260) or "—"
            is_tainted = bool(_obj_field(item, "tainted", False))

        if is_tainted:
            item_body = f"⚠ {tainted_notice}\n{item_body}"

        field_name = _truncate_str(item_title, EMBED_MAX_FIELD_NAME_CHARS)
        max_val_len = min(EMBED_MAX_FIELD_VALUE_CHARS, max(64, budget_remaining - len(field_name)))
        field_value = _truncate_str(item_body, max_val_len)
        fields.append(
            {
                "name": field_name,
                "value": field_value,
                "inline": False,
            }
        )
        budget_remaining -= len(field_name) + len(field_value)

    if fields:
        embed["fields"] = fields
    return [embed]


__all__ = [
    "AGENT_ANSWERS_HEADER",
    "BUTTON_MAX_LABEL_CHARS",
    "COLOR_CANCELLED",
    "COLOR_COMPLETED",
    "COLOR_FAILED",
    "COLOR_RUNNING",
    "COLOR_WAITING_USER",
    "CUSTOM_ID_MAX_CHARS",
    "DEFAULT_SPLIT_LIMIT",
    "DISCORD_MESSAGE_MAX_CHARS",
    "EMBED_MAX_DESCRIPTION_CHARS",
    "EMBED_MAX_FIELDS",
    "EMBED_MAX_FIELD_NAME_CHARS",
    "EMBED_MAX_FIELD_VALUE_CHARS",
    "EMBED_MAX_TITLE_CHARS",
    "SELECT_MAX_OPTIONS",
    "SELECT_OPTION_MAX_CHARS",
    "build_decision_card",
    "build_decision_components",
    "build_live_progress_embed",
    "build_progress_components",
    "build_pulse_daily_digest_embed",
    "build_pulse_initiative_card",
    "build_pulse_initiative_resolved_components",
    "build_pulse_objective_card",
    "build_pulse_objective_resolved_components",
    "build_resolved_decision_components",
    "compute_progress_digest_hash",
    "format_agent_question_answers",
    "iter_markdown_target_spans",
    "sanitize_custom_id",
    "split_discord_markdown",
    "strip_Residual_speak_tags",
    "strip_attached_workspace_links",
    "strip_residual_speak_tags",
]
