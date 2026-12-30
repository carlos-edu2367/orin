"""Discord Bridge Service and SessionWatchCoordinator for Orin Friend orchestration."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from sqlalchemy import select, update

from agentos.agentic.workspace import ConversationWorkspace, resolve_workspace
from agentos.api.contracts import ApplicationNotFoundError
from agentos.code_mode.models import public_permission_mode
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.installation import orin_paths
from agentos.persistence.postgres.query_hints import owner_eq
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_input_queue,
    conversation_turns,
    conversations,
    discord_interaction_bindings,
    projects,
    provider_api_keys,
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
)
from agentos.provider_catalog.models import (
    PROVIDERS_WITH_OPTIONAL_KEY,
    SUBSCRIPTION_CLI_PROVIDERS,
)
from agentos.providers.cli_registry import cli_adapter_for
from agentos.uploads.media import MAX_MEDIA_UPLOAD_BYTES, MAX_UPLOAD_BYTES, UploadRejected
from agentos.uploads.promotion import promote_uploads
from agentos.uploads.staging import UploadStaging
import inspect
import mimetypes

from agentos.channels.adapter import ChannelDecisionCard, ChannelProgressUpdate
from agentos.channels.routing import ChannelConversationRouter
from .adapter import DiscordChannelAdapter
from .slash_commands import (
    SLASH_COMMAND_DEFINITIONS,
    handle_slash_command,
    slash_commands_schema_hash,
)
from .audio_transcriber import (
    DiscordAudioTranscriber,
    DiscordAudioTranscriptionError,
    is_discord_audio_attachment,
    is_discord_media_attachment_hint,
    is_discord_voice_message,
    normalize_discord_attachment_filename,
)

from agentos.i18n.language import normalize_ui_locale
from agentos.i18n.messages import translate
from agentos.i18n.store import UserLanguageStore

from .formatter import (
    AGENT_ANSWERS_HEADER,
    build_decision_card,
    build_decision_components,
    build_live_progress_embed,
    build_progress_components,
    build_resolved_decision_components,
    compute_progress_digest_hash,
    format_agent_question_answers,
    iter_markdown_target_spans,
    split_discord_markdown,
    strip_attached_workspace_links,
    strip_residual_speak_tags,
)
from .gateway_client import DEFAULT_GATEWAY_URL, DiscordGatewayClient, DiscordRuntimeStatus
from .pulse_handlers import handle_pulse_interaction
from .rest_client import DiscordApiError, DiscordAttachmentError, DiscordFileAttachment, DiscordRestClient
from .store import (
    DiscordBotConfig,
    DiscordInteractionBinding,
    DiscordPulseRoute,
    FriendSessionWatch,
    PostgresDiscordStore,
)
from .voice_reply import synthesize_discord_voice_reply

_LOGGER = logging.getLogger("agentos.discord.bridge")

DEFAULT_ATTACHMENT_ONLY_PROMPT = "Analyze the attached file(s)."
MAX_ATTACHMENTS_PER_MESSAGE = 10
MAX_TOTAL_ATTACHMENT_BYTES_PER_MESSAGE = MAX_UPLOAD_BYTES * 2
MAX_TOTAL_MEDIA_BYTES_PER_MESSAGE = MAX_MEDIA_UPLOAD_BYTES
_WORKSPACE_URI_RE = re.compile(r"workspace://([^\s)\]>\"'`]+)")
_FILE_URI_RE = re.compile(r"file://([^\s)\]>\"'`]+)")
_BACKTICK_MEDIA_PATH_RE = re.compile(
    r"`([^`\n]{1,512}\.(?:png|jpe?g|webp|gif|mp3|wav|ogg|opus|m4a|flac|mp4|webm|pdf))`",
    re.IGNORECASE,
)
_PLAIN_MEDIA_TOKEN_SPLIT_RE = re.compile(r"[\s<>\"'`)\]]+")
_PLAIN_MEDIA_PREFIX_RE = re.compile(
    r"(?:^|(?<![A-Za-z0-9_:/\\.-]))"
    r"((?:[A-Za-z]:[\\/]|/(?!/)|(?:\.orin|\.playwright-mcp|generated|screenshots|uploads)[\\/]).+)$",
    re.IGNORECASE,
)


def _iter_markdown_targets(text: str) -> Iterator[tuple[bool, str, str]]:
    for _s, _e, is_img, label, target in iter_markdown_target_spans(text, include_nested=True):
        yield (is_img, label, target)


def _iter_plain_media_paths(text: str) -> Iterator[str]:
    for raw_tok in _PLAIN_MEDIA_TOKEN_SPLIT_RE.split(text):
        if not raw_tok:
            continue
        cand = raw_tok.rstrip(".,;:")
        if len(cand) > 1024 or not cand.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
            continue
        m = _PLAIN_MEDIA_PREFIX_RE.search(cand)
        if m is not None:
            yield m.group(1).strip()
_DISCORD_OUTGOING_MIME_MAP: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".pdf": "application/pdf",
}
_SAFE_DOTDIR_MEDIA_EXTS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".mp3",
        ".wav",
        ".ogg",
        ".opus",
        ".m4a",
        ".flac",
        ".mp4",
        ".webm",
        ".pdf",
    }
)
_SAFE_DOTDIR_PREFIXES: tuple[tuple[str, ...], ...] = (
    (".orin", "playwright"),
    (".orin", "tool-media"),
    (".orin", "uploads"),
    (".orin", "screenshots"),
    (".orin", "generated"),
    (".playwright-mcp",),
)
_ARTIFACT_FALLBACK_SUBDIRS: tuple[str, ...] = (
    "generated",
    ".orin/playwright",
    ".orin/tool-media",
    ".playwright-mcp",
    ".orin/uploads",
    "screenshots",
)
_REMOTE_URI_SCHEMES: tuple[str, ...] = (
    "http://",
    "https://",
    "mailto:",
    "discord:",
    "data:",
    "javascript:",
)


def _detect_outgoing_image_magic(data: bytes) -> tuple[str, str] | None:
    if len(data) >= 8 and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if len(data) >= 3 and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if len(data) >= 6 and data[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif", ".gif"
    return None


def _resolve_outgoing_filename_and_mime(resolved: Path, data: bytes) -> tuple[str, str]:
    filename = resolved.name
    suffix = resolved.suffix.lower()
    magic = _detect_outgoing_image_magic(data)
    if magic is not None:
        magic_mime, magic_ext = magic
        if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            filename = f"{filename}{magic_ext}"
        return filename, magic_mime
    mime = (
        _DISCORD_OUTGOING_MIME_MAP.get(suffix)
        or mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )
    return filename, mime


def _is_safe_relative_parts_under_root(rel_parts: tuple[str, ...]) -> bool:
    if not rel_parts or any(not p or p in {".", ".."} for p in rel_parts):
        return False
    has_dot = any(p.startswith(".") for p in rel_parts)
    if not has_dot:
        return True
    leaf_name = rel_parts[-1]
    if leaf_name.startswith("."):
        return False
    leaf_ext = Path(leaf_name).suffix.lower()
    if leaf_ext not in _SAFE_DOTDIR_MEDIA_EXTS:
        return False
    for allowed_prefix in _SAFE_DOTDIR_PREFIXES:
        if len(rel_parts) > len(allowed_prefix) and rel_parts[: len(allowed_prefix)] == allowed_prefix:
            rest = rel_parts[len(allowed_prefix) :]
            if not any(seg.startswith(".") for seg in rest):
                return True
    return False


def _has_symlink_between(target: Path, root: Path) -> bool:
    cursor = target
    while True:
        try:
            if cursor.is_symlink():
                return True
        except OSError:
            return True
        if cursor == root or cursor.parent == cursor:
            break
        cursor = cursor.parent
    return False
_ACTIVE_TURN_STATES = frozenset({"queued", "starting", "running", "cancelling"})
_TERMINAL_TURN_STATES = frozenset({"completed", "completed_with_caveats", "failed", "cancelled"})
_SUCCESS_TURN_STATES = frozenset({"completed", "succeeded", "completed_with_caveats"})
_FAILED_TURN_STATES = frozenset({"failed", "error"})
_MAX_DELIVERED_TURN_IDS = 2000
_DEFAULT_DEFERRED_TURN_WAIT_TIMEOUT_SECONDS = 24.0 * 3600.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC)
    return value.replace(tzinfo=UTC)


def _strip_custom_id_prefix(raw_id: str) -> str:
    cleaned = str(raw_id or "").strip()
    if cleaned.startswith("orin:v1:"):
        return cleaned[len("orin:v1:") :].strip()
    if cleaned.startswith("orin:pulse_init:") or cleaned.startswith("orin:pulse_obj:"):
        parts = cleaned.split(":")
        if len(parts) >= 3:
            return parts[2].strip()
    if cleaned.startswith("orin:"):
        parts = cleaned.split(":", 2)
        return parts[-1].strip()
    return cleaned


@dataclass
class _PendingTurnDelivery:
    user_id: str
    friend_conversation_id: str
    turn_id: str
    channel_id: str
    rest_client: DiscordRestClient
    reply_to_message_id: str | None = None
    extra_conversation_ids: tuple[str, ...] = ()
    voice_reply_enabled: bool = False
    route_pulse_id: str | None = None
    registered_at: float = 0.0
    watcher_task: asyncio.Task[Any] | None = None


@dataclass
class _UserDiscordRunner:
    user_id: str
    config: DiscordBotConfig
    rest_client: DiscordRestClient
    gateway_client: DiscordGatewayClient
    status: DiscordRuntimeStatus = field(default_factory=lambda: DiscordRuntimeStatus(status="connecting"))
    active_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    stop_bindings_by_watch: dict[str, str] = field(default_factory=dict)
    pulse_id: str | None = None
    bot_user_id: str | None = None


class SessionWatchCoordinator:
    """Polls `friend_session_watches` and `conversation_activity_events` to update Live Progress Cards,
    publish interactive Decision Cards on `waiting_user`, and trigger compact Orin Friend wakeups.
    """

    def __init__(
        self,
        bridge: DiscordBridgeService,
        *,
        poll_interval_seconds: float = 2.0,
        debounce_seconds: float = 5.0,
        purge_every_n_ticks: int = 100,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._bridge = bridge
        self._poll_interval = max(0.05, float(poll_interval_seconds))
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._purge_every_n_ticks = max(1, int(purge_every_n_ticks))
        self._clock = clock
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._tick_lock = asyncio.Lock()
        self._tick_count = 0
        self._activity_seq_cursors: dict[str, int] = {}
        self._seen_conversation_timestamps: dict[str, tuple[Any, str | None]] = {}
        self._patch_backoff_until: dict[str, float] = {}
        self._patch_failures: dict[str, int] = {}
        self._prompt_backoff_until: dict[str, float] = {}
        self._prompt_failures: dict[str, int] = {}

    def forget_watch(self, watch_id: str) -> None:
        clean_wid = str(watch_id or "").strip()
        if not clean_wid:
            return
        self._activity_seq_cursors.pop(clean_wid, None)
        self._patch_backoff_until.pop(clean_wid, None)
        self._patch_failures.pop(clean_wid, None)
        self._prompt_backoff_until.pop(clean_wid, None)
        self._prompt_failures.pop(clean_wid, None)
        self._bridge._user_stopped_watches.discard(clean_wid)
        for runner in self._bridge._runners.values():
            runner.stop_bindings_by_watch.pop(clean_wid, None)

    @staticmethod
    def _bounded_retry_hint(err: Exception, default: float = 15.0) -> float:
        raw_hint = getattr(err, "retry_after", None)
        try:
            val = float(raw_hint) if raw_hint is not None else default
        except (TypeError, ValueError):
            val = default
        if not math.isfinite(val) or val <= 0.0:
            val = default
        return min(val, 300.0)

    def _record_progress_api_error(
        self,
        watch: FriendSessionWatch,
        err: Exception,
        now: datetime,
        progress_msg_id: str | None,
        watch_updates: dict[str, Any],
    ) -> None:
        now_ts = now.timestamp()
        if isinstance(err, DiscordApiError) and err.status_code == 404 and err.error_code != 10003:
            watch_updates["discord_progress_message_id"] = None
            watch_updates["last_patched_at"] = now
            self._patch_backoff_until[watch.watch_id] = now_ts + 15.0
            return
        if isinstance(err, DiscordApiError) and (err.status_code == 403 or err.error_code == 10003):
            self._patch_backoff_until[watch.watch_id] = now_ts + 300.0
            self._prompt_backoff_until[watch.watch_id] = max(
                self._prompt_backoff_until.get(watch.watch_id, 0.0),
                now_ts + 300.0,
            )
            watch_updates["last_patched_at"] = now
            return

        failures = self._patch_failures.get(watch.watch_id, 0) + 1
        self._patch_failures[watch.watch_id] = failures
        retry_hint = self._bounded_retry_hint(err, 15.0)
        cooldown = max(retry_hint, min(300.0, 15.0 * (2 ** (failures - 1))))

        card_age = 0.0
        if progress_msg_id and str(progress_msg_id).isdigit():
            snowflake_ts = ((int(progress_msg_id) >> 22) + 1420070400000) / 1000.0
            if now_ts >= snowflake_ts:
                card_age = now_ts - snowflake_ts
        if card_age <= 0.0:
            created_utc = _as_utc(watch.created_at)
            if created_utc is not None:
                card_age = max(0.0, (now - created_utc).total_seconds())

        if isinstance(err, DiscordApiError) and err.status_code == 429 and card_age > 2700.0:
            cooldown = max(cooldown, 120.0)

        self._patch_backoff_until[watch.watch_id] = now_ts + cooldown
        self._prompt_backoff_until[watch.watch_id] = max(
            self._prompt_backoff_until.get(watch.watch_id, 0.0),
            now_ts + cooldown,
        )
        watch_updates["last_patched_at"] = now

    def _record_prompt_api_error(
        self,
        watch: FriendSessionWatch,
        err: Exception,
        now: datetime,
    ) -> None:
        now_ts = now.timestamp()
        if isinstance(err, DiscordApiError) and (err.status_code == 403 or err.error_code == 10003):
            self._prompt_backoff_until[watch.watch_id] = now_ts + 300.0
            return
        failures = self._prompt_failures.get(watch.watch_id, 0) + 1
        self._prompt_failures[watch.watch_id] = failures
        retry_hint = self._bounded_retry_hint(err, 15.0)
        cooldown = max(retry_hint, min(300.0, 15.0 * (2 ** (failures - 1))))
        self._prompt_backoff_until[watch.watch_id] = now_ts + cooldown

    async def wait_background_tasks(self, *, user_id: str | None = None, timeout: float = 10.0) -> None:
        await self._bridge.wait_background_tasks(user_id=user_id, timeout=timeout)

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> asyncio.Task[None]:
        if self._task is not None and not self._task.done():
            return self._task
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="discord-session-watch-coordinator")
        return self._task

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.exception("SessionWatchCoordinator tick failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval)
            except TimeoutError:
                pass

    async def tick(self, *, user_id: str | None = None) -> int:
        """Run one full inspection pass over open session watches. Returns number of watches processed."""
        before_tasks = set(self._bridge._background_tasks)
        async with self._tick_lock:
            self._tick_count += 1
            if self._tick_count % self._purge_every_n_ticks == 0:
                try:
                    await asyncio.to_thread(
                        self._bridge.discord_store.purge_expired_bindings,
                        self._clock(),
                    )
                except Exception:
                    _LOGGER.debug("Could not purge expired Discord bindings", exc_info=True)

            watches = await asyncio.to_thread(
                self._bridge.discord_store.list_open_watches,
                user_id=user_id,
            )
            discovered = await asyncio.to_thread(
                self._discover_blocked_code_sessions_sync,
                user_id=user_id,
                existing_watches=watches,
            )
            if discovered:
                existing_ids = {w.watch_id for w in watches}
                for item in discovered:
                    if item.watch_id not in existing_ids:
                        watches.append(item)
                        existing_ids.add(item.watch_id)

            open_ids = {w.watch_id for w in watches}
            tracked_ids = (
                set(self._activity_seq_cursors)
                | set(self._patch_backoff_until)
                | set(self._patch_failures)
                | set(self._prompt_backoff_until)
                | set(self._prompt_failures)
                | set(self._bridge._user_stopped_watches)
                | {
                    wid
                    for r in self._bridge._runners.values()
                    for wid in r.stop_bindings_by_watch
                }
            )
            candidate_stale = tracked_ids - open_ids
            if candidate_stale:
                if user_id is not None:
                    try:
                        all_open = await asyncio.to_thread(
                            self._bridge.discord_store.list_open_watches,
                            user_id=None,
                        )
                        open_ids = {w.watch_id for w in all_open}
                        candidate_stale = tracked_ids - open_ids
                    except Exception:
                        pass
                for stale_wid in candidate_stale:
                    self.forget_watch(stale_wid)

            processed = 0
            for watch in watches:
                if self._stop_event.is_set():
                    break
                try:
                    await self._process_watch(watch)
                    processed += 1
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _LOGGER.exception("Failed processing session watch %s", watch.watch_id)

            if not self._stop_event.is_set():
                try:
                    await self._bridge._poll_pending_turn_deliveries(user_id=user_id)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _LOGGER.exception("Failed polling pending deferred Discord turn deliveries")

        # Outside _tick_lock: give newly spawned background wakeup tasks a brief slice (up to 1.5s)
        # so fast in-memory test turns complete deterministically while slow LLM turns never block tick().
        new_tasks = [t for t in (self._bridge._background_tasks - before_tasks) if not t.done()]
        if new_tasks:
            await asyncio.wait(new_tasks, timeout=1.5)
        return processed

    def _discover_blocked_code_sessions_sync(
        self,
        *,
        user_id: str | None,
        existing_watches: Sequence[FriendSessionWatch],
    ) -> list[FriendSessionWatch]:
        """Auto-attach `code_auto` watches for active local Code sessions blocked on `AskUserQuestion` or permissions."""
        candidate_users: list[str] = []
        if user_id is not None:
            candidate_users = [user_id]
        elif self._bridge._runners:
            candidate_users = list(self._bridge._runners.keys())
        else:
            try:
                candidate_users = [cfg.user_id for cfg in self._bridge.discord_store.list_enabled_configs()]
            except Exception:
                return []

        created_watches: list[FriendSessionWatch] = []
        engine = getattr(self._bridge.chat_store, "_engine", None)

        for uid in candidate_users:
            try:
                cfg = self._bridge.discord_store.get_config(uid)
            except Exception:
                continue
            if cfg is None or not cfg.enabled:
                continue

            notify_channel = cfg.default_notify_channel_id or (
                cfg.allowed_channel_ids[0] if len(cfg.allowed_channel_ids) == 1 else None
            )
            watched_cids = {w.target_conversation_id for w in existing_watches if w.user_id == uid}

            candidate_cids: list[str] = []
            if engine is not None:
                try:
                    with engine.connect() as conn:
                        rows = (
                            conn.execute(
                                select(
                                    conversations.c.conversation_id,
                                    conversations.c.state,
                                    conversations.c.updated_at,
                                )
                                .where(
                                    conversations.c.user_id == uid,
                                    conversations.c.mode == "code",
                                    conversations.c.state.in_(("running", "waiting_user", "starting", "queued")),
                                )
                                .order_by(conversations.c.updated_at.desc())
                                .limit(20)
                            )
                            .all()
                        )
                        for raw_cid, raw_state, raw_updated_at in rows:
                            cid = str(raw_cid or "")
                            if not cid or cid in watched_cids:
                                continue
                            stamp = (raw_updated_at, str(raw_state or ""))
                            if self._seen_conversation_timestamps.get(cid) == stamp:
                                continue
                            self._seen_conversation_timestamps[cid] = stamp
                            candidate_cids.append(cid)
                except Exception:
                    candidate_cids = []
            else:
                raw_convs = getattr(self._bridge.chat_store, "_conversations", None)
                if isinstance(raw_convs, Mapping):
                    for cid, c_obj in raw_convs.items():
                        if (
                            isinstance(c_obj, Mapping)
                            and str(c_obj.get("user_id") or "") == uid
                            and str(c_obj.get("mode") or "").lower() == "code"
                            and str(c_obj.get("state") or "").lower()
                            in {"running", "waiting_user", "starting", "queued"}
                        ):
                            candidate_cids.append(str(cid))

            for cid in candidate_cids:
                if cid in watched_cids:
                    continue
                try:
                    snap = self._bridge._inspect_conversation_by_id(uid, cid)
                except Exception:
                    continue
                pending_block = snap.get("pending_block") if isinstance(snap, Mapping) else None
                turn_id = str(snap.get("turn_id") or "").strip() if isinstance(snap, Mapping) else ""
                if isinstance(pending_block, Mapping) and turn_id:
                    try:
                        watch = self._bridge.discord_store.upsert_watch(
                            uid,
                            cid,
                            turn_id,
                            origin="code_auto",
                            discord_channel_id=notify_channel,
                        )
                        created_watches.append(watch)
                        watched_cids.add(cid)
                    except Exception:
                        _LOGGER.debug("Could not auto-watch blocked Code session %s", cid, exc_info=True)
        return created_watches

    async def _process_watch(self, watch: FriendSessionWatch) -> None:
        inspection = await asyncio.to_thread(self._bridge._inspect_watched_session, watch)
        if inspection is None:
            return
        if inspection.get("missing_conversation"):
            self.forget_watch(watch.watch_id)
            await asyncio.to_thread(
                self._bridge.discord_store.update_watch,
                watch.watch_id,
                status="cancelled",
                notified_terminal=True,
            )
            return

        now = _as_utc(self._clock()) or _utc_now()
        snapshot = inspection["snapshot"]
        max_seq = int(inspection["max_activity_seq"])
        raw_turn_state = str(inspection["turn_state"] or "running").strip().lower()
        effective_state = str(snapshot.get("state") or raw_turn_state).strip().lower()
        pending_block = snapshot.get("pending_block")
        current_turn_id = str(inspection.get("current_turn_id") or watch.target_turn_id)
        target_turn_missing = bool(watch.target_turn_id) and not inspection.get("target_turn_found", True)

        config = await asyncio.to_thread(self._bridge.discord_store.get_config, watch.user_id)
        fallback_channel = (
            (config.default_notify_channel_id or (config.allowed_channel_ids[0] if len(config.allowed_channel_ids) == 1 else None))
            if config
            else None
        )
        channel_id = watch.discord_channel_id or fallback_channel
        if current_turn_id and current_turn_id != watch.target_turn_id and raw_turn_state not in _TERMINAL_TURN_STATES:
            self.forget_watch(watch.watch_id)
            await asyncio.to_thread(
                self._bridge._advance_watch_to_new_turn,
                user_id=watch.user_id,
                target_conversation_id=watch.target_conversation_id,
                new_turn_id=current_turn_id,
                channel_id=channel_id,
            )
            return
        if target_turn_missing:
            raw_turn_state = "cancelled"
            pending_block = None
        rest_client = self._bridge._get_rest_client(watch.user_id)
        is_auto_watch = watch.origin == "code_auto"

        is_terminal = raw_turn_state in _TERMINAL_TURN_STATES and pending_block is None
        terminal_status = (
            "completed"
            if raw_turn_state in {"completed", "completed_with_caveats"}
            else ("cancelled" if raw_turn_state == "cancelled" else "failed")
        )
        if is_terminal:
            snapshot = {**snapshot, "state": terminal_status, "pending_block": None}
            effective_state = terminal_status

        digest_hash = compute_progress_digest_hash(snapshot)
        prev_seq = max(watch.last_activity_seq, self._activity_seq_cursors.get(watch.watch_id, 0))
        effective_max_seq = max(max_seq, prev_seq)
        if effective_max_seq > 0:
            self._activity_seq_cursors[watch.watch_id] = effective_max_seq

        watch_updates: dict[str, Any] = {}
        if channel_id and not watch.discord_channel_id:
            watch_updates["discord_channel_id"] = channel_id

        progress_msg_id = watch.discord_progress_message_id

        # 1. Live Progress Card creation or debounced PATCH (skipped for unsolicited `code_auto` unless card already exists)
        ui_locale = self._bridge._ui_locale_for(watch.user_id)
        if rest_client is not None and channel_id and (not is_auto_watch or progress_msg_id):
            adapter = self._bridge._channel_adapter_for(rest_client)
            embed = build_live_progress_embed(snapshot, locale=ui_locale)
            if is_terminal:
                if progress_msg_id:
                    try:
                        await adapter.upsert_progress(
                            channel_id,
                            ChannelProgressUpdate(
                                message_id=progress_msg_id,
                                embed=embed,
                                components=build_progress_components(None, active=False, locale=ui_locale),
                            ),
                        )
                        watch_updates["last_digest_hash"] = digest_hash
                        watch_updates["last_patched_at"] = now
                    except Exception:
                        _LOGGER.warning(
                            "Could not patch terminal progress card %s for watch %s",
                            progress_msg_id,
                            watch.watch_id,
                            exc_info=True,
                        )
                elif not target_turn_missing:
                    try:
                        created_id = await adapter.upsert_progress(
                            channel_id,
                            ChannelProgressUpdate(
                                message_id=None,
                                embed=embed,
                                components=[],
                            ),
                        )
                        if created_id:
                            progress_msg_id = created_id
                            watch_updates["discord_progress_message_id"] = progress_msg_id
                            watch_updates["last_digest_hash"] = digest_hash
                            watch_updates["last_patched_at"] = now
                    except Exception:
                        _LOGGER.warning("Could not send terminal progress card for watch %s", watch.watch_id, exc_info=True)
            else:
                now_ts = now.timestamp()
                in_backoff = now_ts < self._patch_backoff_until.get(watch.watch_id, 0.0)
                last_patched = _as_utc(watch.last_patched_at)
                elapsed = (
                    (now - last_patched).total_seconds()
                    if last_patched is not None
                    else self._debounce_seconds + 1.0
                )
                entering_waiting = effective_state == "waiting_user" and watch.status != "waiting_user"
                will_send = not progress_msg_id and not in_backoff
                will_edit = (
                    bool(progress_msg_id)
                    and not in_backoff
                    and digest_hash != watch.last_digest_hash
                    and (elapsed >= self._debounce_seconds or entering_waiting)
                )
                if will_send or will_edit:
                    stop_binding_id = await self._bridge._ensure_stop_binding(
                        watch=watch,
                        current_turn_id=current_turn_id,
                        channel_id=channel_id,
                    )
                    components = build_progress_components(stop_binding_id, active=True, locale=ui_locale)
                    if will_send:
                        try:
                            created_id = await adapter.upsert_progress(
                                channel_id,
                                ChannelProgressUpdate(
                                    message_id=None,
                                    embed=embed,
                                    components=components,
                                ),
                            )
                            self._patch_backoff_until.pop(watch.watch_id, None)
                            self._patch_failures.pop(watch.watch_id, None)
                            if created_id:
                                progress_msg_id = created_id
                                watch_updates["discord_progress_message_id"] = progress_msg_id
                                watch_updates["last_digest_hash"] = digest_hash
                                watch_updates["last_patched_at"] = now
                                if stop_binding_id:
                                    await asyncio.to_thread(
                                        self._bridge.discord_store.attach_binding_message,
                                        [stop_binding_id],
                                        discord_channel_id=channel_id,
                                        discord_message_id=progress_msg_id,
                                    )
                        except Exception as err:
                            self._record_progress_api_error(watch, err, now, progress_msg_id, watch_updates)
                            _LOGGER.warning("Could not create progress card for watch %s", watch.watch_id, exc_info=True)
                    elif will_edit and progress_msg_id:
                        try:
                            await adapter.upsert_progress(
                                channel_id,
                                ChannelProgressUpdate(
                                    message_id=progress_msg_id,
                                    embed=embed,
                                    components=components,
                                ),
                            )
                            self._patch_backoff_until.pop(watch.watch_id, None)
                            self._patch_failures.pop(watch.watch_id, None)
                            watch_updates["last_digest_hash"] = digest_hash
                            watch_updates["last_patched_at"] = now
                        except Exception as err:
                            self._record_progress_api_error(watch, err, now, progress_msg_id, watch_updates)
                            _LOGGER.warning(
                                "Could not edit progress card %s for watch %s",
                                progress_msg_id,
                                watch.watch_id,
                                exc_info=True,
                            )

        # 2. Blocking Decision Card (`waiting_user` / `tool_permission` / `plan_approval` / `ask_user`)
        if not is_terminal and isinstance(pending_block, Mapping):
            fingerprint_payload = json.dumps(
                {"turn_id": current_turn_id, "block": dict(pending_block)},
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            prompt_fingerprint = hashlib.sha256(fingerprint_payload.encode("utf-8")).hexdigest()
            if watch.status != "waiting_user":
                watch_updates["status"] = "waiting_user"

            prompt_in_backoff = now.timestamp() < self._prompt_backoff_until.get(watch.watch_id, 0.0)
            if (
                prompt_fingerprint != watch.last_prompt_fingerprint
                and rest_client is not None
                and channel_id
                and not prompt_in_backoff
            ):
                try:
                    prompt_msg_id = await self._bridge._publish_decision_card(
                        user_id=watch.user_id,
                        target_conversation_id=watch.target_conversation_id,
                        target_turn_id=current_turn_id,
                        session_title=str(snapshot.get("title") or translate("discord.session", locale=ui_locale)),
                        pending_block=pending_block,
                        channel_id=channel_id,
                        rest_client=rest_client,
                        raise_on_error=True,
                    )
                    self._prompt_backoff_until.pop(watch.watch_id, None)
                    self._prompt_failures.pop(watch.watch_id, None)
                except Exception as err:
                    self._record_prompt_api_error(watch, err, now)
                    prompt_msg_id = None
                if prompt_msg_id:
                    watch_updates["discord_prompt_message_id"] = prompt_msg_id
                    watch_updates["last_prompt_fingerprint"] = prompt_fingerprint
            elif prompt_fingerprint != watch.last_prompt_fingerprint and (rest_client is None or not channel_id):
                # Record status transition without marking the prompt sent so it can be sent if channel connects
                pass
        elif not is_terminal and watch.status == "waiting_user" and pending_block is None:
            self._prompt_backoff_until.pop(watch.watch_id, None)
            self._prompt_failures.pop(watch.watch_id, None)
            watch_updates["status"] = "watching"
            watch_updates["last_prompt_fingerprint"] = None

        # 3. Terminal State & Idempotent Orin Friend Wakeup
        if is_terminal and not watch.notified_terminal:
            watch_updates["status"] = terminal_status
            watch_updates["notified_terminal"] = True
            if effective_max_seq > watch.last_activity_seq:
                watch_updates["last_activity_seq"] = effective_max_seq
            stopped_by_discord = watch.watch_id in self._bridge._user_stopped_watches
            self.forget_watch(watch.watch_id)

            updated_watch = await asyncio.to_thread(
                self._bridge.discord_store.update_watch,
                watch.watch_id,
                **watch_updates,
            )
            watch_updates.clear()
            effective_watch = updated_watch or watch
            if not stopped_by_discord and not is_auto_watch and not target_turn_missing:
                self._bridge._spawn_user_task(
                    watch.user_id,
                    self._bridge._trigger_friend_wakeup(
                        watch=effective_watch,
                        snapshot=snapshot,
                        terminal_status=terminal_status,
                        channel_id=channel_id,
                    ),
                )

        if watch_updates:
            if effective_max_seq > watch.last_activity_seq:
                watch_updates["last_activity_seq"] = effective_max_seq
            await asyncio.to_thread(
                self._bridge.discord_store.update_watch,
                watch.watch_id,
                **watch_updates,
            )


class DiscordBridgeService:
    """Supervises per-user Discord Gateway connections, routes DMs/attachments to Orin Friend,
    processes interactive button/select callbacks, and coordinates Live Progress Cards.
    """

    def __init__(
        self,
        *,
        discord_store: PostgresDiscordStore,
        chat_application: Any,
        uploads: UploadStaging | None = None,
        workspace_root: Path | str | None = None,
        local_workspaces: Any | None = None,
        project_store: Any | None = None,
        provider_catalog: Any | None = None,
        rest_client_factory: Callable[[str], DiscordRestClient] | None = None,
        gateway_client_factory: Callable[..., DiscordGatewayClient] | None = None,
        turn_executor: Callable[[str, str], Awaitable[None] | None] | None = None,
        audio_transcriber: Callable[..., Awaitable[str] | str] | DiscordAudioTranscriber | None = None,
        pulse_store: Any | None = None,
        notification_router: Any | None = None,
        pulse_engine: Any | None = None,
        voice_tts_fn: Callable[..., Any] | None = None,
        watch_poll_interval_seconds: float = 2.0,
        typing_interval_seconds: float = 8.0,
        progress_debounce_seconds: float = 5.0,
        turn_poll_interval_seconds: float = 0.45,
        turn_wait_timeout_seconds: float = 600.0,
        deferred_turn_wait_timeout_seconds: float = _DEFAULT_DEFERRED_TURN_WAIT_TIMEOUT_SECONDS,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.discord_store = discord_store
        self.chat_application = chat_application
        mock_children = getattr(chat_application, "_mock_children", None)
        if isinstance(mock_children, Mapping) and "get" in mock_children and "store" not in mock_children:
            self.chat_store = chat_application
        else:
            self.chat_store = getattr(chat_application, "store", chat_application)
        self.uploads = uploads or UploadStaging(orin_paths().data / "uploads" / "staging")
        self._workspace_root = Path(workspace_root) if workspace_root is not None else None
        self.local_workspaces = local_workspaces
        self.project_store = project_store
        self.provider_catalog = provider_catalog
        self._rest_client_factory = rest_client_factory or (lambda token: DiscordRestClient(token))
        self._gateway_client_factory = gateway_client_factory or DiscordGatewayClient
        self._turn_executor = turn_executor
        self._audio_transcriber = audio_transcriber
        self._default_audio_transcriber: DiscordAudioTranscriber | None = None
        self.pulse_store = pulse_store
        self.notification_router = notification_router
        self.pulse_engine = pulse_engine
        self._voice_tts_fn = voice_tts_fn
        self._typing_interval = max(0.05, float(typing_interval_seconds))
        self._turn_poll_interval = max(0.02, float(turn_poll_interval_seconds))
        self._turn_wait_timeout = max(1.0, float(turn_wait_timeout_seconds))
        self._deferred_turn_wait_timeout = max(0.05, float(deferred_turn_wait_timeout_seconds))
        self._clock = clock

        self._loop: asyncio.AbstractEventLoop | None = None
        self._runners: dict[str, _UserDiscordRunner] = {}
        self._pulse_runners: dict[tuple[str, str], _UserDiscordRunner] = {}
        self._disconnected_statuses: dict[str, DiscordRuntimeStatus] = {}
        self._friend_locks: dict[str, asyncio.Lock] = {}
        self._registered_command_hashes: set[tuple[str, str, str]] = set()
        self.channel_router = ChannelConversationRouter(
            discord_store=self.discord_store,
            chat_store=self.chat_store,
        )
        self._lifecycle_lock = asyncio.Lock()
        self._started = False
        self._user_stopped_watches: set[str] = set()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._pending_turn_deliveries: dict[str, _PendingTurnDelivery] = {}
        self._delivered_turn_ids: OrderedDict[str, None] = OrderedDict()
        self._delivering_turn_ids: set[str] = set()

        self.watch_coordinator = SessionWatchCoordinator(
            self,
            poll_interval_seconds=watch_poll_interval_seconds,
            debounce_seconds=progress_debounce_seconds,
            clock=clock,
        )

    def _friend_lock_for(self, user_id: str) -> asyncio.Lock:
        lock = self._friend_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._friend_locks[user_id] = lock
        return lock

    def _get_rest_client(self, user_id: str, *, pulse_id: str | None = None) -> DiscordRestClient | None:
        if pulse_id:
            pulse_runner = self._pulse_runners.get((user_id, pulse_id))
            if pulse_runner is not None:
                return pulse_runner.rest_client
        runner = self._runners.get(user_id)
        return runner.rest_client if runner is not None else None

    def _get_pulse_store(self) -> Any | None:
        if self.pulse_store is not None:
            return self.pulse_store
        engine = (
            getattr(self.discord_store, "_engine", None)
            or getattr(self.discord_store, "engine", None)
            or getattr(self.chat_store, "_engine", None)
            or getattr(self.chat_store, "engine", None)
        )
        if engine is None:
            return None
        from agentos.pulse.store import PulseStore

        self.pulse_store = PulseStore(engine)
        return self.pulse_store

    def _is_channel_authorized(
        self,
        user_id: str,
        config: DiscordBotConfig,
        channel_id: str,
        parent_channel_id: str = "",
    ) -> bool:
        """B-15: authorize a guild channel/thread if listed in allowed_channel_ids OR enabled discord_pulse_routes."""
        if channel_id and channel_id in config.allowed_channel_ids:
            return True
        if parent_channel_id and parent_channel_id in config.allowed_channel_ids:
            return True
        list_routes = getattr(self.discord_store, "list_pulse_routes", None)
        if callable(list_routes):
            try:
                routes = list_routes(user_id)
            except Exception:
                routes = ()
            for route in routes:
                if not getattr(route, "enabled", False):
                    continue
                route_ch = str(getattr(route, "channel_id", "") or "").strip()
                route_th = str(getattr(route, "thread_id", "") or "").strip()
                if route_ch and (channel_id == route_ch or (parent_channel_id and parent_channel_id == route_ch)):
                    return True
                if route_th and (channel_id == route_th or (parent_channel_id and parent_channel_id == route_th)):
                    return True
        return False

    def _find_matching_pulse_route(
        self,
        user_id: str,
        *,
        channel_id: str,
        parent_channel_id: str = "",
        is_dm: bool = False,
        route_pulse_id: str | None = None,
    ) -> DiscordPulseRoute | None:
        if route_pulse_id:
            getter = getattr(self.discord_store, "get_pulse_route", None)
            if callable(getter):
                try:
                    route = getter(user_id, route_pulse_id)
                    if route is not None and route.enabled:
                        return route
                except Exception:
                    return None
        list_routes = getattr(self.discord_store, "list_pulse_routes", None)
        if not callable(list_routes):
            return None
        try:
            routes = list_routes(user_id)
        except Exception:
            return None
        for route in routes:
            if not getattr(route, "enabled", False):
                continue
            if not is_dm:
                route_th = str(getattr(route, "thread_id", "") or "").strip()
                route_ch = str(getattr(route, "channel_id", "") or "").strip()
                if route_th and (channel_id == route_th or (parent_channel_id and parent_channel_id == route_th)):
                    return route
                if route_ch and (channel_id == route_ch or (parent_channel_id and parent_channel_id == route_ch)):
                    return route
            elif getattr(route, "delivery_mode", "") == "dm":
                return route
        return None

    def _channel_adapter_for(self, rest_client: DiscordRestClient) -> DiscordChannelAdapter:
        return DiscordChannelAdapter(rest_client)

    def _managed_root_for(self, user_id: str) -> Path:
        if self._workspace_root is not None:
            return self._workspace_root
        return orin_paths().user_workspaces(user_id)

    def _ui_locale_for(self, user_id: str | None) -> str:
        uid = str(user_id or "").strip()
        if not uid:
            return "en"
        engine = (
            getattr(self.discord_store, "_engine", None)
            or getattr(self.discord_store, "engine", None)
            or getattr(self.chat_store, "_engine", None)
            or getattr(self.chat_store, "engine", None)
        )
        if engine is None:
            return "en"
        try:
            return UserLanguageStore(engine).get(uid).ui_locale
        except Exception:
            return "en"

    # ------------------------------------------------------------------
    # Multi-user lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start Gateway connections for all users with `enabled=True` in the database.

        If no user has Discord enabled, returns immediately without opening any
        network connections or starting polling loops.
        """
        self._started = True
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        try:
            enabled_configs = await asyncio.to_thread(self.discord_store.list_enabled_configs)
        except Exception:
            _LOGGER.warning("Could not query enabled Discord configs on startup", exc_info=True)
            enabled_configs = []

        for cfg in enabled_configs:
            try:
                await self.reload_user(cfg.user_id)
            except Exception:
                _LOGGER.exception("Failed to start Discord runner for user %s", cfg.user_id)

        # Start enabled dedicated Pulse bot runners (strictly fail-closed when allowed_discord_user_ids is empty).
        list_dedicated = getattr(self.discord_store, "list_enabled_dedicated_routes", None)
        if callable(list_dedicated):
            try:
                dedicated_routes = await asyncio.to_thread(list_dedicated)
            except Exception:
                _LOGGER.warning("Could not query dedicated Discord pulse routes on startup", exc_info=True)
                dedicated_routes = []
            for route in dedicated_routes:
                try:
                    await self.reload_pulse_runner(route.user_id, route.pulse_id)
                except Exception:
                    _LOGGER.exception(
                        "Failed to start dedicated Discord pulse runner for user=%s pulse=%s",
                        route.user_id,
                        route.pulse_id,
                    )

        if self._runners:
            self.watch_coordinator.start()

    def start_in_background(self) -> asyncio.Task[None] | None:
        """Schedule `start()` on the running event loop without blocking `/healthz`."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        return loop.create_task(self.start(), name="discord-bridge-startup")

    async def stop(self) -> None:
        """Gracefully stop the watch coordinator and all active user/pulse Gateway connections."""
        self._started = False
        await self.watch_coordinator.stop()
        for uid, pid in list(self._pulse_runners.keys()):
            try:
                await self.stop_pulse_runner(uid, pid)
            except Exception:
                _LOGGER.warning("Error stopping dedicated Discord runner for user=%s pulse=%s", uid, pid, exc_info=True)
        user_ids = list(self._runners.keys())
        for uid in user_ids:
            try:
                await self.stop_user(uid)
            except Exception:
                _LOGGER.warning("Error stopping Discord runner for user %s", uid, exc_info=True)
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)
        self._background_tasks.clear()
        self._loop = None

    async def stop_pulse_runner(self, user_id: str, pulse_id: str) -> None:
        """Stop and clean up a dedicated Pulse Discord bot runner if running."""
        clean_uid = str(user_id or "").strip()
        clean_pid = str(pulse_id or "").strip()
        if not clean_uid or not clean_pid:
            return
        async with self._lifecycle_lock:
            runner = self._pulse_runners.pop((clean_uid, clean_pid), None)
        if runner is None:
            return

        for task in list(runner.active_tasks):
            if not task.done():
                task.cancel()
        if runner.active_tasks:
            await asyncio.gather(*runner.active_tasks, return_exceptions=True)
        runner.active_tasks.clear()

        try:
            await runner.gateway_client.stop()
        except Exception:
            _LOGGER.debug("Error stopping dedicated pulse gateway for %s/%s", clean_uid, clean_pid, exc_info=True)
        try:
            await runner.rest_client.aclose()
        except Exception:
            _LOGGER.debug("Error closing dedicated pulse rest client for %s/%s", clean_uid, clean_pid, exc_info=True)

    async def reload_pulse_runner(self, user_id: str, pulse_id: str) -> DiscordRuntimeStatus | None:
        """Reload and (re)start or stop a dedicated Pulse bot runner (B6 fail-closed)."""
        clean_uid = str(user_id or "").strip()
        clean_pid = str(pulse_id or "").strip()
        if not clean_uid or not clean_pid:
            return None

        await self.stop_pulse_runner(clean_uid, clean_pid)

        config = await asyncio.to_thread(self.discord_store.get_config, clean_uid)
        route = await asyncio.to_thread(self.discord_store.get_pulse_route, clean_uid, clean_pid)
        if (
            config is None
            or not config.enabled
            or not config.allowed_discord_user_ids
            or route is None
            or not route.enabled
            or not route.has_dedicated_bot_token
        ):
            return None

        global_bot_uid = str(config.bot_user_id or "").strip()
        ded_bot_uid = str(route.dedicated_bot_user_id or "").strip()
        if global_bot_uid and ded_bot_uid and global_bot_uid == ded_bot_uid:
            _LOGGER.warning(
                "Refusing to start dedicated Pulse runner for user=%s pulse=%s: "
                "dedicated_bot_user_id=%s matches global bot_user_id",
                clean_uid,
                clean_pid,
                ded_bot_uid,
            )
            return None

        token = await asyncio.to_thread(
            self.discord_store.get_decrypted_dedicated_bot_token,
            clean_uid,
            clean_pid,
        )
        if not token:
            return None

        rest_client = self._rest_client_factory(token)
        gateway_url = DEFAULT_GATEWAY_URL

        async def _on_ready(payload: dict[str, Any]) -> None:
            runner_ref = self._pulse_runners.get((clean_uid, clean_pid))
            user_obj = payload.get("user") if isinstance(payload.get("user"), Mapping) else {}
            bot_uid = str(user_obj.get("id") or "").strip() or None
            if runner_ref is not None and bot_uid:
                runner_ref.bot_user_id = bot_uid
            if bot_uid:
                global_runner = self._runners.get(clean_uid)
                global_uid = (
                    str(global_runner.config.bot_user_id or "").strip()
                    if global_runner is not None
                    else str(config.bot_user_id or "").strip()
                )
                if global_uid and bot_uid == global_uid:
                    _LOGGER.warning(
                        "Stopping dedicated Pulse runner for user=%s pulse=%s after READY: "
                        "bot_user_id=%s matches global bot_user_id",
                        clean_uid,
                        clean_pid,
                        bot_uid,
                    )
                    await self.stop_pulse_runner(clean_uid, clean_pid)

        async def _on_status(new_status: DiscordRuntimeStatus) -> None:
            runner_ref = self._pulse_runners.get((clean_uid, clean_pid))
            if runner_ref is not None:
                runner_ref.status = new_status

        async def _on_message(payload: dict[str, Any]) -> None:
            self._spawn_pulse_task(
                clean_uid,
                clean_pid,
                self.handle_message_create(
                    clean_uid,
                    payload,
                    rest_client=rest_client,
                    route_pulse_id=clean_pid,
                ),
            )

        async def _on_interaction(payload: dict[str, Any]) -> None:
            self._spawn_pulse_task(
                clean_uid,
                clean_pid,
                self.handle_interaction_create(
                    clean_uid,
                    payload,
                    rest_client=rest_client,
                    route_pulse_id=clean_pid,
                ),
            )

        try:
            gateway_client = self._gateway_client_factory(
                token,
                on_message=_on_message,
                on_interaction=_on_interaction,
                on_ready=_on_ready,
                on_status_change=_on_status,
                gateway_url=gateway_url,
            )
            runner = _UserDiscordRunner(
                user_id=clean_uid,
                config=config,
                rest_client=rest_client,
                gateway_client=gateway_client,
                pulse_id=clean_pid,
                bot_user_id=route.dedicated_bot_user_id,
            )
            async with self._lifecycle_lock:
                self._pulse_runners[(clean_uid, clean_pid)] = runner

            start_result = gateway_client.start()
            if asyncio.iscoroutine(start_result):
                await start_result
        except BaseException:
            async with self._lifecycle_lock:
                self._pulse_runners.pop((clean_uid, clean_pid), None)
            try:
                await rest_client.aclose()
            except Exception:
                _LOGGER.debug("Error closing dedicated rest client after failed start", exc_info=True)
            raise

        return gateway_client.status_snapshot

    def _spawn_pulse_task(
        self,
        user_id: str,
        pulse_id: str,
        coro: Awaitable[Any],
    ) -> asyncio.Task[Any]:
        runner = self._pulse_runners.get((user_id, pulse_id))
        task = asyncio.create_task(self._run_guarded(coro))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        if runner is not None:
            runner.active_tasks.add(task)
            task.add_done_callback(runner.active_tasks.discard)
        return task

    async def stop_user(self, user_id: str) -> None:
        clean_uid = str(user_id or "").strip()
        if not clean_uid:
            return
        # Stop all dedicated Pulse runners belonging to this user as well.
        pulse_keys = [key for key in list(self._pulse_runners.keys()) if key[0] == clean_uid]
        for _, pid in pulse_keys:
            await self.stop_pulse_runner(clean_uid, pid)

        async with self._lifecycle_lock:
            runner = self._runners.pop(clean_uid, None)
        if runner is None:
            return

        for task in list(runner.active_tasks):
            if not task.done():
                task.cancel()
        if runner.active_tasks:
            await asyncio.gather(*runner.active_tasks, return_exceptions=True)
        runner.active_tasks.clear()

        try:
            await runner.gateway_client.stop()
        except Exception:
            _LOGGER.debug("Error stopping gateway client for %s", clean_uid, exc_info=True)
        try:
            await runner.rest_client.aclose()
        except Exception:
            _LOGGER.debug("Error closing rest client for %s", clean_uid, exc_info=True)

        last_snap = runner.gateway_client.status_snapshot
        self._disconnected_statuses[clean_uid] = DiscordRuntimeStatus(
            status="disconnected" if last_snap.status != "error" else "error",
            last_connected_at=last_snap.last_connected_at,
            last_error=last_snap.last_error,
            bot_user_id=last_snap.bot_user_id or runner.config.bot_user_id,
            bot_username=last_snap.bot_username or runner.config.bot_username,
            latency_ms=None,
            bot_application_id=last_snap.bot_application_id or runner.config.bot_application_id,
        )

    async def _reload_dedicated_pulse_runners(
        self,
        clean_uid: str,
        config: DiscordBotConfig | None,
    ) -> None:
        if config is None or not config.enabled or not config.allowed_discord_user_ids:
            return
        routes = await asyncio.to_thread(self.discord_store.list_pulse_routes, clean_uid)
        for route in routes:
            if route.enabled and route.has_dedicated_bot_token:
                try:
                    await self.reload_pulse_runner(clean_uid, route.pulse_id)
                except Exception:
                    _LOGGER.warning(
                        "Could not reload dedicated Pulse runner for user=%s pulse=%s",
                        clean_uid,
                        route.pulse_id,
                        exc_info=True,
                    )

    async def reload_user(self, user_id: str) -> DiscordRuntimeStatus:
        """Reload configuration from DB and (re)start or stop the user's Discord Gateway runner."""
        clean_uid = str(user_id or "").strip()
        if not clean_uid:
            raise ValueError("user_id must be a non-empty string")

        await self.stop_user(clean_uid)

        config = await asyncio.to_thread(self.discord_store.get_config, clean_uid)
        token = await asyncio.to_thread(self.discord_store.get_decrypted_bot_token, clean_uid)

        if (
            config is None
            or not config.enabled
            or not token
            or not config.allowed_discord_user_ids
        ):
            status = DiscordRuntimeStatus(
                status="disconnected",
                bot_user_id=config.bot_user_id if config else None,
                bot_username=config.bot_username if config else None,
                bot_application_id=config.bot_application_id if config else None,
            )
            self._disconnected_statuses[clean_uid] = status
            await self._reload_dedicated_pulse_runners(clean_uid, config)
            return status

        rest_client = self._rest_client_factory(token)
        gateway_url = DEFAULT_GATEWAY_URL

        async def _on_ready(payload: dict[str, Any]) -> None:
            await self._handle_ready(clean_uid, payload)

        async def _on_status(new_status: DiscordRuntimeStatus) -> None:
            runner_ref = self._runners.get(clean_uid)
            if runner_ref is not None:
                runner_ref.status = new_status
            self._disconnected_statuses[clean_uid] = new_status

        async def _on_message(payload: dict[str, Any]) -> None:
            self._spawn_user_task(clean_uid, self.handle_message_create(clean_uid, payload))

        async def _on_interaction(payload: dict[str, Any]) -> None:
            self._spawn_user_task(clean_uid, self.handle_interaction_create(clean_uid, payload))

        try:
            gateway_client = self._gateway_client_factory(
                token,
                on_message=_on_message,
                on_interaction=_on_interaction,
                on_ready=_on_ready,
                on_status_change=_on_status,
                gateway_url=gateway_url,
            )

            runner = _UserDiscordRunner(
                user_id=clean_uid,
                config=config,
                rest_client=rest_client,
                gateway_client=gateway_client,
            )
            async with self._lifecycle_lock:
                self._runners[clean_uid] = runner

            start_result = gateway_client.start()
            if asyncio.iscoroutine(start_result):
                await start_result
        except BaseException:
            async with self._lifecycle_lock:
                self._runners.pop(clean_uid, None)
            try:
                await rest_client.aclose()
            except Exception:
                _LOGGER.debug("Error closing rest client after failed reload for %s", clean_uid, exc_info=True)
            raise

        if self._started and not self.watch_coordinator.is_running:
            self.watch_coordinator.start()

        await self._reload_dedicated_pulse_runners(clean_uid, config)

        return gateway_client.status_snapshot

    def _spawn_user_task(self, user_id: str, coro: Awaitable[Any]) -> asyncio.Task[Any] | None:
        runner = self._runners.get(user_id)
        task = asyncio.create_task(self._run_guarded(coro))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        if runner is not None:
            runner.active_tasks.add(task)
            task.add_done_callback(runner.active_tasks.discard)
        return task

    async def wait_background_tasks(self, *, user_id: str | None = None, timeout: float = 10.0) -> None:
        """Wait for spawned background tasks (such as terminal friend wakeups) to complete."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.1, float(timeout))
        while True:
            pending: list[asyncio.Task[Any]] = []
            if user_id:
                runner = self._runners.get(str(user_id).strip())
                if runner is not None:
                    pending.extend(t for t in runner.active_tasks if not t.done())
            pending.extend(t for t in self._background_tasks if not t.done() and t not in pending)
            if not pending:
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.wait(pending, timeout=remaining)

    @staticmethod
    async def _run_guarded(coro: Awaitable[Any]) -> Any:
        try:
            return await coro
        except asyncio.CancelledError:
            if hasattr(coro, "close"):
                try:
                    coro.close()  # type: ignore[attr-defined]
                except Exception:
                    pass
            raise
        except Exception:
            _LOGGER.exception("Unhandled error in Discord bridge task")
            return None

    def get_user_status(self, user_id: str) -> DiscordRuntimeStatus:
        clean_uid = str(user_id or "").strip()
        runner = self._runners.get(clean_uid)
        if runner is not None:
            snap = runner.gateway_client.status_snapshot
            return DiscordRuntimeStatus(
                status=snap.status,
                last_connected_at=snap.last_connected_at,
                last_error=snap.last_error,
                bot_user_id=snap.bot_user_id or runner.config.bot_user_id,
                bot_username=snap.bot_username or runner.config.bot_username,
                latency_ms=snap.latency_ms,
                bot_application_id=snap.bot_application_id or runner.config.bot_application_id,
            )
        cached = self._disconnected_statuses.get(clean_uid)
        if cached is not None:
            return cached
        try:
            cfg = self.discord_store.get_config(clean_uid)
        except Exception:
            cfg = None
        return DiscordRuntimeStatus(
            status="disconnected",
            bot_user_id=cfg.bot_user_id if cfg else None,
            bot_username=cfg.bot_username if cfg else None,
            bot_application_id=cfg.bot_application_id if cfg else None,
        )

    async def _handle_ready(self, user_id: str, data: Mapping[str, Any]) -> None:
        user_obj = data.get("user") if isinstance(data.get("user"), Mapping) else {}
        app_obj = data.get("application") if isinstance(data.get("application"), Mapping) else {}
        bot_uid = str(user_obj.get("id") or "").strip() or None
        bot_uname = str(user_obj.get("username") or "").strip() or None
        app_id = str(app_obj.get("id") or "").strip() or None
        updated_cfg = await asyncio.to_thread(
            self.discord_store.update_bot_identity,
            user_id,
            application_id=app_id,
            bot_user_id=bot_uid,
            bot_username=bot_uname,
        )
        runner = self._runners.get(user_id)
        if runner is not None and updated_cfg is not None:
            runner.config = updated_cfg
        if bot_uid:
            for key, pulse_runner in list(self._pulse_runners.items()):
                if key[0] == user_id and pulse_runner.bot_user_id == bot_uid:
                    _LOGGER.warning(
                        "Stopping dedicated Pulse runner for user=%s pulse=%s because "
                        "its bot_user_id=%s collides with global bot_user_id",
                        user_id,
                        key[1],
                        bot_uid,
                    )
                    await self.stop_pulse_runner(user_id, key[1])
        if app_id and runner is not None and hasattr(runner.rest_client, "register_application_commands"):
            schema_hash = slash_commands_schema_hash(SLASH_COMMAND_DEFINITIONS)
            reg_key = (app_id, "", schema_hash)
            if reg_key not in self._registered_command_hashes:
                try:
                    await runner.rest_client.register_application_commands(
                        app_id,
                        SLASH_COMMAND_DEFINITIONS,
                    )
                    self._registered_command_hashes.add(reg_key)
                except Exception:
                    _LOGGER.warning("Could not register Discord slash commands for app_id=%s", app_id, exc_info=True)

    # ------------------------------------------------------------------
    # Inbound MESSAGE_CREATE -> Orin Friend
    # ------------------------------------------------------------------

    async def handle_message_create(
        self,
        user_id: str,
        data: Mapping[str, Any],
        *,
        rest_client: DiscordRestClient | None = None,
        route_pulse_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Process an inbound Discord `MESSAGE_CREATE` event for `user_id`."""
        if not isinstance(data, Mapping):
            return None

        # 1. Ignore bots and webhooks
        author = data.get("author")
        if not isinstance(author, Mapping):
            return None
        if bool(author.get("bot")) or data.get("webhook_id") is not None:
            return None

        config = await asyncio.to_thread(self.discord_store.get_config, user_id)
        if config is None or not config.enabled or not config.allowed_discord_user_ids:
            return None

        author_id = str(author.get("id") or "").strip()
        if not author_id:
            return None
        if config.bot_user_id and author_id == config.bot_user_id:
            return None
        if route_pulse_id:
            pulse_runner = self._pulse_runners.get((user_id, route_pulse_id))
            if pulse_runner is not None and pulse_runner.bot_user_id and author_id == pulse_runner.bot_user_id:
                return None

        # 2. Strict fail-closed allowlist check
        if author_id not in config.allowed_discord_user_ids:
            _LOGGER.warning(
                "Ignored Discord message from unauthorized user_id=%s for Orin profile=%s",
                author_id,
                user_id,
            )
            return None

        # 3. Validate DM (guild_id is None) or allowed channel (or thread under allowed channel / Pulse route)
        channel_id = str(data.get("channel_id") or "").strip()
        if not channel_id:
            return None
        guild_id = data.get("guild_id")
        is_dm = guild_id is None or str(guild_id).strip() == ""
        thread_obj = data.get("thread") if isinstance(data.get("thread"), Mapping) else {}
        channel_obj = data.get("channel") if isinstance(data.get("channel"), Mapping) else {}
        parent_channel_id = str(
            data.get("parent_id")
            or channel_obj.get("parent_id")
            or thread_obj.get("parent_id")
            or ""
        ).strip()
        if not is_dm:
            channel_allowed = await asyncio.to_thread(
                self._is_channel_authorized,
                user_id,
                config,
                channel_id,
                parent_channel_id,
            )
            if not channel_allowed:
                return None
        route_channel_id = parent_channel_id or channel_id
        route_thread_id = channel_id if parent_channel_id else ""

        # 4. Update default_notify_channel_id if changed (only for global runner)
        if route_pulse_id is None and channel_id != config.default_notify_channel_id:
            try:
                updated_cfg = await asyncio.to_thread(
                    self.discord_store.update_default_notify_channel,
                    user_id,
                    channel_id,
                )
                runner = self._runners.get(user_id)
                if runner is not None and updated_cfg is not None:
                    runner.config = updated_cfg
            except Exception:
                _LOGGER.debug("Could not update default_notify_channel_id for %s", user_id, exc_info=True)

        effective_rest_client = rest_client or self._get_rest_client(user_id, pulse_id=route_pulse_id)
        if effective_rest_client is None:
            return None
        rest_client = effective_rest_client

        message_id = str(data.get("id") or uuid4().hex).strip()
        raw_content = str(data.get("content") or "").strip()
        raw_flags = data.get("flags")
        message_flags = int(raw_flags) if isinstance(raw_flags, int) and not isinstance(raw_flags, bool) else 0
        raw_attachments = data.get("attachments")
        attachments_list = (
            [item for item in raw_attachments if isinstance(item, Mapping)]
            if isinstance(raw_attachments, Sequence) and not isinstance(raw_attachments, (str, bytes))
            else []
        )

        if not raw_content and not attachments_list:
            return None

        # 5. Resolve routed conversation (DM -> Friend; channel/thread -> persisted route) and lock per conversation
        routed_conv = await asyncio.to_thread(
            self._resolve_channel_conversation,
            user_id=user_id,
            channel_id=route_channel_id,
            thread_id=route_thread_id,
            is_dm=is_dm,
        )
        routed_cid = str(routed_conv["conversation_id"])
        friend_lock = self.channel_router.lock_for(routed_cid)
        async with friend_lock:
            staged_upload_ids: list[str] = []
            non_audio_staged_count = 0
            audio_transcripts: list[tuple[str, str, bool]] = []
            audio_errors: list[tuple[str, str]] = []
            ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)

            if len(attachments_list) > MAX_ATTACHMENTS_PER_MESSAGE:
                try:
                    await rest_client.send_message(
                        channel_id,
                        content=f"⚠️ {translate('discord.attachment_limit', locale=ui_locale, limit=MAX_ATTACHMENTS_PER_MESSAGE)}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                attachments_list = attachments_list[:MAX_ATTACHMENTS_PER_MESSAGE]

            if attachments_list and any(
                is_discord_audio_attachment(att, message_flags=message_flags) for att in attachments_list
            ):
                try:
                    await rest_client.trigger_typing(channel_id)
                except Exception:
                    pass

            total_downloaded_bytes = 0
            for att in attachments_list:
                raw_filename = str(att.get("filename") or "attachment").strip() or "attachment"
                content_type = str(att.get("content_type") or "").strip() or None
                voice_msg = is_discord_voice_message(att, message_flags=message_flags)
                audio_hint = is_discord_audio_attachment(att, message_flags=message_flags)
                media_hint = is_discord_media_attachment_hint(att, message_flags=message_flags)
                filename = normalize_discord_attachment_filename(
                    raw_filename,
                    content_type,
                    is_voice_message=voice_msg,
                )
                att_url = str(att.get("url") or att.get("proxy_url") or "").strip()
                declared_size = att.get("size")
                per_file_limit = MAX_MEDIA_UPLOAD_BYTES if media_hint else MAX_UPLOAD_BYTES
                total_limit = (
                    MAX_TOTAL_MEDIA_BYTES_PER_MESSAGE
                    if media_hint
                    else MAX_TOTAL_ATTACHMENT_BYTES_PER_MESSAGE
                )
                per_file_mb = max(1, round(per_file_limit / (1024 * 1024)))
                total_mb = max(1, round(total_limit / (1024 * 1024)))
                try:
                    if isinstance(declared_size, int) and declared_size > per_file_limit:
                        raise DiscordAttachmentError(
                            translate(
                                "discord.attachment_too_large",
                                locale=ui_locale,
                                filename=filename,
                                max_mb=per_file_mb,
                            )
                        )
                    remaining_budget = min(
                        per_file_limit,
                        total_limit - total_downloaded_bytes,
                    )
                    if remaining_budget <= 0 or (
                        isinstance(declared_size, int) and declared_size > remaining_budget
                    ):
                        raise DiscordAttachmentError(
                            translate("discord.attachment_budget", locale=ui_locale, max_mb=total_mb)
                        )
                    file_bytes = await self._channel_adapter_for(rest_client).fetch_audio(att_url, max_bytes=remaining_budget)
                    total_downloaded_bytes += len(file_bytes)

                    classified_kind: str | None = None
                    staged_path: Path | None = None
                    try:
                        staged = await asyncio.to_thread(self.uploads.store, user_id, filename, file_bytes)
                        staged_upload_ids.append(staged.upload_id)
                        classified_kind = staged.kind
                        staged_path = staged.path
                    except UploadRejected:
                        if not audio_hint:
                            raise

                    is_audio = is_discord_audio_attachment(
                        att,
                        message_flags=message_flags,
                        classified_kind=classified_kind,
                    )
                    if is_audio:
                        try:
                            transcript = await self._transcribe_discord_audio(
                                user_id=user_id,
                                audio_bytes=file_bytes,
                                filename=filename,
                                content_type=content_type,
                                audio_path=staged_path,
                            )
                            if transcript.strip():
                                audio_transcripts.append((filename, transcript.strip(), voice_msg))
                            else:
                                audio_errors.append((filename, translate("discord.voice_inaudible", locale=ui_locale)))
                        except Exception as trans_exc:
                            _LOGGER.warning("Failed transcribing Discord audio %r: %s", filename, trans_exc)
                            audio_errors.append((filename, str(trans_exc)))
                    elif classified_kind is not None:
                        non_audio_staged_count += 1
                except (DiscordAttachmentError, UploadRejected, Exception) as exc:
                    _LOGGER.warning("Failed staging Discord attachment %r: %s", filename, exc)
                    try:
                        await rest_client.send_message(
                            channel_id,
                            content=f"⚠️ {translate('discord.could_not_complete', locale=ui_locale)} (`{filename}`: {exc})",
                            reply_to_message_id=message_id,
                        )
                    except Exception:
                        pass

            if audio_errors and not audio_transcripts and not raw_content and non_audio_staged_count == 0:
                err_lines = [
                    f"⚠️ {translate('discord.voice_inaudible', locale=ui_locale)} (`{fname}`: {reason})"
                    for fname, reason in audio_errors
                ]
                try:
                    await rest_client.send_message(
                        channel_id,
                        content="\n".join(err_lines),
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return None

            if not raw_content and not staged_upload_ids and not audio_transcripts:
                return None

            prompt_text = self._compose_friend_prompt_with_audio(
                raw_content=raw_content,
                audio_transcripts=audio_transcripts,
                audio_errors=audio_errors,
                locale=ui_locale,
            )

            friend_conv = routed_conv
            friend_cid = str(friend_conv["conversation_id"])
            provider = str(friend_conv.get("provider") or "")
            model_id = str(friend_conv.get("model_id") or "")
            if not provider or not model_id:
                provider, model_id = await asyncio.to_thread(self._resolve_configured_friend_model, user_id)

            # Wait if there is already a turn running/queued on the PC for Orin Friend
            await self._wait_for_active_friend_turns(
                user_id=user_id,
                friend_conversation_id=friend_cid,
                channel_id=channel_id,
                rest_client=rest_client,
            )

            # Promote staged attachments into the Friend conversation workspace
            promoted_attachments: list[dict[str, Any]] = []
            if staged_upload_ids:
                try:
                    friend_ws = resolve_workspace(
                        friend_cid,
                        managed_root=self._managed_root_for(user_id),
                        local_root=None,
                    )
                    promoted_attachments = await asyncio.to_thread(
                        promote_uploads,
                        self.uploads,
                        friend_ws,
                        user_id,
                        staged_upload_ids,
                    )
                except Exception as exc:
                    _LOGGER.warning("Failed promoting uploads for Friend conversation %s: %s", friend_cid, exc)
                    try:
                        await rest_client.send_message(
                            channel_id,
                            content=f"⚠️ {translate('discord.could_not_complete', locale=ui_locale)} ({exc})",
                            reply_to_message_id=message_id,
                        )
                    except Exception:
                        pass
                    if not raw_content and not audio_transcripts:
                        return None

            idempotency_key = f"discord:msg:{message_id}"
            receipt = await asyncio.to_thread(
                self._send_turn_to_conversation,
                user_id=user_id,
                conversation_id=friend_cid,
                message=prompt_text,
                idempotency_key=idempotency_key,
                attachments=promoted_attachments,
                provider=provider,
                model_id=model_id,
                code_mode="friend",
                live_mode=False,
            )

            turn_id = str(receipt.turn_id)
            completed_conv = await self._await_turn_with_typing(
                user_id=user_id,
                conversation_id=friend_cid,
                turn_id=turn_id,
                channel_id=channel_id,
                rest_client=rest_client,
            )

            has_voice_input = any(is_voice for _, _, is_voice in audio_transcripts)
            matched_pulse_route = await asyncio.to_thread(
                self._find_matching_pulse_route,
                user_id,
                channel_id=channel_id,
                parent_channel_id=parent_channel_id,
                is_dm=is_dm,
                route_pulse_id=route_pulse_id,
            )
            should_voice_reply = bool(
                has_voice_input
                and matched_pulse_route is not None
                and matched_pulse_route.voice_reply_enabled
            )

            await self._deliver_friend_turn_response(
                user_id=user_id,
                friend_conversation_id=friend_cid,
                turn_id=turn_id,
                conversation_snapshot=completed_conv,
                channel_id=channel_id,
                rest_client=rest_client,
                reply_to_message_id=message_id,
                voice_reply_enabled=should_voice_reply,
                route_pulse_id=route_pulse_id,
            )
            return {
                "conversation_id": friend_cid,
                "turn_id": turn_id,
                "channel_id": channel_id,
            }

    def _get_default_audio_transcriber(self) -> DiscordAudioTranscriber:
        if self._default_audio_transcriber is None:
            self._default_audio_transcriber = DiscordAudioTranscriber(
                engine=getattr(self.chat_store, "_engine", None),
                secret_cipher=getattr(self.discord_store, "_cipher", None),
            )
        return self._default_audio_transcriber

    async def _transcribe_discord_audio(
        self,
        *,
        user_id: str,
        audio_bytes: bytes,
        filename: str,
        content_type: str | None = None,
        audio_path: Path | None = None,
    ) -> str:
        custom = self._audio_transcriber
        if custom is not None:
            if hasattr(custom, "transcribe_audio") and callable(getattr(custom, "transcribe_audio")):
                res = await asyncio.to_thread(
                    custom.transcribe_audio,  # type: ignore[union-attr]
                    user_id=user_id,
                    audio_bytes=audio_bytes,
                    filename=filename,
                    content_type=content_type,
                    audio_path=audio_path,
                )
                return str(res or "").strip()
            if callable(custom):
                kwargs = {
                    "user_id": user_id,
                    "audio_bytes": audio_bytes,
                    "filename": filename,
                    "content_type": content_type,
                    "audio_path": audio_path,
                }
                if inspect.iscoroutinefunction(custom):
                    out = await custom(**kwargs)
                else:
                    maybe_coro = custom(**kwargs)
                    if asyncio.iscoroutine(maybe_coro) or isinstance(maybe_coro, Awaitable):
                        out = await maybe_coro  # type: ignore[misc]
                    else:
                        out = maybe_coro
                return str(out or "").strip()

        transcriber = self._get_default_audio_transcriber()
        return await asyncio.to_thread(
            transcriber.transcribe_audio,
            user_id=user_id,
            audio_bytes=audio_bytes,
            filename=filename,
            content_type=content_type,
            audio_path=audio_path,
        )

    @staticmethod
    def _compose_friend_prompt_with_audio(
        *,
        raw_content: str,
        audio_transcripts: Sequence[tuple[str, str, bool]],
        audio_errors: Sequence[tuple[str, str]] = (),
        locale: str = "en",
    ) -> str:
        if not audio_transcripts and not audio_errors:
            return raw_content or DEFAULT_ATTACHMENT_ONLY_PROMPT

        norm_locale = normalize_ui_locale(locale)
        voice_header = translate("discord.voice_header", locale=norm_locale)
        parts: list[str] = []
        if raw_content:
            parts.append(raw_content)

        if audio_transcripts:
            if not raw_content and len(audio_transcripts) == 1:
                fname, text, is_voice = audio_transcripts[0]
                header = f"[{voice_header}]" if is_voice else f"[{voice_header} `{fname}`]"
                parts.append(f"{header}\n{text}")
            elif not raw_content:
                lines = [f"[{voice_header}]"]
                for idx, (fname, text, is_voice) in enumerate(audio_transcripts, start=1):
                    kind_lbl = voice_header.rstrip(":") if is_voice else f"`{fname}`"
                    lines.append(f"{idx}. {kind_lbl}:\n{text}")
                parts.append("\n\n".join(lines))
            else:
                for fname, text, is_voice in audio_transcripts:
                    label = f"[{voice_header}]" if is_voice else f"[{voice_header} `{fname}`]"
                    parts.append(f"{label}\n{text}")

        for fname, err_msg in audio_errors:
            parts.append(f"[{translate('discord.voice_inaudible', locale=norm_locale)} `{fname}`: {err_msg}]")

        composed = "\n\n".join(p for p in parts if p.strip()).strip()
        return composed or DEFAULT_ATTACHMENT_ONLY_PROMPT

    def _resolve_channel_conversation(
        self,
        *,
        user_id: str,
        channel_id: str,
        thread_id: str = "",
        is_dm: bool = True,
    ) -> dict[str, Any]:
        def _create_channel_conv(uid: str, ch: str, th: str) -> dict[str, Any]:
            provider, model_id = self._resolve_configured_friend_model(uid)
            title = f"Discord #{ch}" + (f" ({th})" if th else "")
            if hasattr(self.chat_store, "create_conversation"):
                created = self.chat_store.create_conversation(
                    user_id=uid,
                    title=title,
                    provider=provider,
                    model_id=model_id,
                    mode="chat",
                )
                return dict(created)
            receipt = self.chat_store.create(
                user_id=uid,
                message=f"Conversa iniciada para {title}",
                provider=provider,
                model_id=model_id,
                idempotency_key=f"discord:channel:init:{uid}:{ch}:{th}:{uuid4().hex}",
                code_mode="chat",
            )
            conv = dict(self.chat_store.get(receipt.conversation_id, uid))
            conv.setdefault("provider", provider)
            conv.setdefault("model_id", model_id)
            return conv

        return self.channel_router.resolve_conversation(
            user_id=user_id,
            channel_id=channel_id,
            thread_id=thread_id,
            is_dm=is_dm,
            ensure_friend_fn=self._ensure_friend_conversation_with_model,
            create_channel_conversation_fn=_create_channel_conv,
        )

    def _ensure_friend_conversation_with_model(self, user_id: str) -> dict[str, Any]:
        """Ensure the singleton Orin Friend conversation and verify its `(provider, model_id)` is configured."""
        if hasattr(self.chat_application, "ensure_friend_conversation"):
            friend_conv = dict(self.chat_application.ensure_friend_conversation(user_id))
        else:
            friend_conv = dict(self.chat_store.ensure_friend_conversation(user_id))

        current_provider = str(friend_conv.get("provider") or "").strip().lower()
        current_model = str(friend_conv.get("model_id") or "").strip()

        resolved_provider, resolved_model = self._resolve_configured_friend_model(
            user_id,
            preferred_provider=current_provider,
            preferred_model_id=current_model,
        )
        if (
            resolved_provider
            and resolved_model
            and (resolved_provider != current_provider or resolved_model != current_model)
        ):
            engine = getattr(self.chat_store, "_engine", None)
            if engine is not None:
                try:
                    with engine.begin() as conn:
                        conn.execute(
                            update(conversations)
                            .where(
                                conversations.c.conversation_id == friend_conv["conversation_id"],
                                conversations.c.user_id == user_id,
                            )
                            .values(
                                provider=resolved_provider,
                                model_id=resolved_model,
                                updated_at=_utc_now(),
                            )
                        )
                except Exception:
                    pass
            friend_conv["provider"] = resolved_provider
            friend_conv["model_id"] = resolved_model

        return friend_conv

    def _resolve_configured_friend_model(
        self,
        user_id: str,
        *,
        preferred_provider: str = "",
        preferred_model_id: str = "",
    ) -> tuple[str, str]:
        """Check if `(preferred_provider, preferred_model_id)` is enabled for `user_id`;
        if not, fall back to the user's first favorite or first catalog model on an enabled provider.
        """
        engine = getattr(self.chat_store, "_engine", None)
        if engine is None:
            return preferred_provider, preferred_model_id

        try:
            with engine.connect() as conn:
                enabled_rows = (
                    conn.execute(
                        select(
                            provider_configurations.c.provider,
                            provider_configurations.c.model,
                            provider_configurations.c.base_url,
                            provider_configurations.c.secret_ref,
                            provider_configurations.c.risk_acknowledged_at,
                        ).where(
                            provider_configurations.c.user_id == user_id,
                            provider_configurations.c.enabled.is_(True),
                        )
                    )
                    .mappings()
                    .all()
                )
                if not enabled_rows:
                    # No provider_configurations rows (e.g. unit test environment) -> keep current
                    return preferred_provider, preferred_model_id

                active_key_providers = {
                    str(r["provider"]).strip().lower()
                    for r in conn.execute(
                        select(provider_api_keys.c.provider).where(
                            provider_api_keys.c.user_id == user_id,
                            provider_api_keys.c.status == "active",
                            provider_api_keys.c.api_key_ciphertext.is_not(None),
                        )
                    )
                    .mappings()
                    .all()
                    if r.get("provider")
                }
                catalog_providers = {
                    str(r["provider"]).strip().lower()
                    for r in conn.execute(
                        select(provider_model_catalog.c.provider)
                        .where(provider_model_catalog.c.user_id == user_id)
                        .distinct()
                    )
                    .mappings()
                    .all()
                    if r.get("provider")
                }

                enabled_configs: dict[str, dict[str, Any]] = {}
                for row in enabled_rows:
                    prov = str(row.get("provider") or "").strip().lower()
                    if not prov:
                        continue
                    if prov == "google-antigravity" and row.get("risk_acknowledged_at") is None:
                        continue
                    requires_key = (
                        prov not in PROVIDERS_WITH_OPTIONAL_KEY
                        and prov not in SUBSCRIPTION_CLI_PROVIDERS
                    )
                    has_secret = bool(str(row.get("secret_ref") or "").strip()) or (
                        prov in active_key_providers
                    )
                    if requires_key and not has_secret and prov not in catalog_providers:
                        continue
                    enabled_configs[prov] = dict(row)

                enabled_providers = set(enabled_configs.keys())
                if not enabled_providers:
                    return preferred_provider, preferred_model_id

                if preferred_provider in enabled_providers and preferred_model_id:
                    return preferred_provider, preferred_model_id

                # Prefer a favorite model from an enabled provider (including CLI providers without catalog rows)
                fav_row = (
                    conn.execute(
                        select(
                            provider_model_favorites.c.provider,
                            provider_model_favorites.c.model_id,
                        )
                        .where(
                            provider_model_favorites.c.user_id == user_id,
                            provider_model_favorites.c.provider.in_(sorted(enabled_providers)),
                        )
                        .order_by(
                            provider_model_favorites.c.provider.asc(),
                            provider_model_favorites.c.model_id.asc(),
                        )
                    )
                    .mappings()
                    .first()
                )
                if fav_row is not None:
                    return str(fav_row["provider"]), str(fav_row["model_id"])

                # Otherwise pick the first model in provider_model_catalog from an enabled provider
                cat_row = (
                    conn.execute(
                        select(
                            provider_model_catalog.c.provider,
                            provider_model_catalog.c.model_id,
                        )
                        .where(
                            provider_model_catalog.c.user_id == user_id,
                            provider_model_catalog.c.provider.in_(sorted(enabled_providers)),
                        )
                        .order_by(
                            provider_model_catalog.c.display_name.asc(),
                            provider_model_catalog.c.model_id.asc(),
                        )
                    )
                    .mappings()
                    .first()
                )
                if cat_row is not None:
                    return str(cat_row["provider"]), str(cat_row["model_id"])

                # Fallback to CLI adapter models (e.g. google-antigravity, openai-codex, claude)
                for prov in sorted(enabled_providers):
                    cfg = enabled_configs[prov]
                    configured_model = str(cfg.get("model") or "").strip()
                    if configured_model:
                        return prov, configured_model
                    adapter = cli_adapter_for(
                        prov,
                        cfg.get("base_url"),
                        risk_acknowledged_at=cfg.get("risk_acknowledged_at"),
                    )
                    if adapter is None:
                        continue
                    try:
                        cli_models = list(adapter.models())
                    except Exception:
                        cli_models = []
                    if cli_models:
                        first_id = str(getattr(cli_models[0], "id", "") or "").strip()
                        if first_id:
                            return prov, first_id
        except Exception:
            pass

        return preferred_provider, preferred_model_id

    def _send_turn_to_conversation(
        self,
        *,
        user_id: str,
        conversation_id: str,
        message: str,
        idempotency_key: str,
        attachments: Sequence[Mapping[str, Any]] = (),
        provider: str = "",
        model_id: str = "",
        code_mode: str = "chat",
        permission_mode: str | None = None,
        live_mode: bool | None = False,
    ) -> Any:
        if hasattr(self.chat_application, "send"):
            return self.chat_application.send(
                user_id,
                conversation_id,
                message,
                idempotency_key,
                attachments=attachments,
                provider=provider,
                model_id=model_id,
                code_mode=code_mode,
                permission_mode=permission_mode,
                live_mode=live_mode,
            )
        return self.chat_store.create(
            user_id=user_id,
            conversation_id=conversation_id,
            message=message,
            provider=provider,
            model_id=model_id,
            idempotency_key=idempotency_key,
            attachments=attachments,
            code_mode=code_mode,
            permission_mode=permission_mode,
            live_mode=live_mode,
        )

    async def _wait_for_active_friend_turns(
        self,
        *,
        user_id: str,
        friend_conversation_id: str,
        channel_id: str | None,
        rest_client: DiscordRestClient | None,
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._turn_wait_timeout
        last_typing_at = 0.0

        while loop.time() < deadline:
            has_active = await asyncio.to_thread(
                self._conversation_has_active_turn,
                friend_conversation_id,
                user_id,
            )
            if not has_active:
                return
            now_mono = loop.time()
            if rest_client is not None and channel_id and (now_mono - last_typing_at) >= self._typing_interval:
                last_typing_at = now_mono
                try:
                    await rest_client.trigger_typing(channel_id)
                except Exception:
                    pass
            await asyncio.sleep(self._turn_poll_interval)

    def _conversation_has_active_turn(self, conversation_id: str, user_id: str) -> bool:
        try:
            conv = self.chat_store.get(conversation_id, user_id)
        except Exception:
            return False
        if not isinstance(conv, Mapping):
            return False
        if str(conv.get("state") or "") in _ACTIVE_TURN_STATES:
            return True
        turns = conv.get("turns")
        if isinstance(turns, Sequence):
            return any(
                isinstance(t, Mapping) and str(t.get("state") or "") in _ACTIVE_TURN_STATES
                for t in turns
            )
        return False

    async def _await_turn_with_typing(
        self,
        *,
        user_id: str,
        conversation_id: str,
        turn_id: str,
        channel_id: str | None,
        rest_client: DiscordRestClient | None,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._turn_wait_timeout
        last_typing_at = 0.0

        if rest_client is not None and channel_id:
            last_typing_at = loop.time()
            try:
                await rest_client.trigger_typing(channel_id)
            except Exception:
                pass

        executor_task: asyncio.Task[Any] | None = None
        if callable(self._turn_executor):
            res = self._turn_executor(conversation_id, turn_id)
            if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                executor_task = asyncio.create_task(res)  # type: ignore[arg-type]
                await asyncio.wait([executor_task], timeout=0.05)

        try:
            published_in_turn_fps: set[str] = set()
            while loop.time() < deadline:
                if executor_task is not None and executor_task.done():
                    executor_task.result()
                conv = await asyncio.to_thread(self.chat_store.get, conversation_id, user_id)
                turns = list(conv.get("turns") or ()) if isinstance(conv, Mapping) else []
                target_turn = next(
                    (t for t in reversed(turns) if isinstance(t, Mapping) and str(t.get("turn_id")) == turn_id),
                    None,
                )
                turn_state = str(
                    (target_turn.get("state") if target_turn else conv.get("state")) or ""
                ).strip().lower()
                if turn_state and turn_state not in _ACTIVE_TURN_STATES:
                    return dict(conv) if isinstance(conv, Mapping) else {}

                if rest_client is not None and channel_id and turn_state == "running":
                    try:
                        inspection = await asyncio.to_thread(
                            self._inspect_conversation_by_id,
                            user_id,
                            conversation_id,
                            conv=conv,
                        )
                        pending_block = inspection.get("pending_block") if isinstance(inspection, Mapping) else None
                        if isinstance(pending_block, Mapping) and pending_block.get("in_turn"):
                            fp = hashlib.sha256(
                                json.dumps(
                                    {"turn_id": turn_id, "block": dict(pending_block)},
                                    ensure_ascii=False,
                                    sort_keys=True,
                                    default=str,
                                ).encode("utf-8")
                            ).hexdigest()
                            if fp not in published_in_turn_fps:
                                published_in_turn_fps.add(fp)
                                await self._publish_decision_card(
                                    user_id=user_id,
                                    target_conversation_id=conversation_id,
                                    target_turn_id=turn_id,
                                    session_title=str(inspection.get("title") or "Orin Friend"),
                                    pending_block=pending_block,
                                    channel_id=channel_id,
                                    rest_client=rest_client,
                                )
                    except Exception:
                        _LOGGER.debug("Could not inspect in-turn prompt for %s", conversation_id, exc_info=True)

                now_mono = loop.time()
                if rest_client is not None and channel_id and (now_mono - last_typing_at) >= self._typing_interval:
                    last_typing_at = now_mono
                    try:
                        await rest_client.trigger_typing(channel_id)
                    except Exception:
                        pass
                await asyncio.sleep(self._turn_poll_interval)
        finally:
            if executor_task is not None and not executor_task.done():
                try:
                    await asyncio.wait_for(executor_task, timeout=1.0)
                except Exception:
                    pass

        conv = await asyncio.to_thread(self.chat_store.get, conversation_id, user_id)
        return dict(conv) if isinstance(conv, Mapping) else {}

    def _mark_turn_delivered(self, turn_id: str) -> None:
        clean_tid = str(turn_id or "").strip()
        if not clean_tid:
            return
        self._delivered_turn_ids[clean_tid] = None
        self._delivered_turn_ids.move_to_end(clean_tid)
        while len(self._delivered_turn_ids) > _MAX_DELIVERED_TURN_IDS:
            self._delivered_turn_ids.popitem(last=False)

    def _is_turn_delivered(self, turn_id: str) -> bool:
        clean_tid = str(turn_id or "").strip()
        return bool(clean_tid and clean_tid in self._delivered_turn_ids)

    @staticmethod
    def _extract_turn_failure_detail(
        target_turn: Mapping[str, Any],
        conversation_snapshot: Mapping[str, Any],
        turn_id: str,
        *,
        ui_locale: str,
    ) -> str:
        clean_tid = str(turn_id or "").strip()
        direct_error = str(target_turn.get("error") or "").strip()
        direct_code = str(target_turn.get("error_code") or "").strip()

        act_code = ""
        act_error = ""
        act_summary = ""
        activities = conversation_snapshot.get("activities")
        if isinstance(activities, Sequence) and not isinstance(activities, (str, bytes)):
            matched_activity: Mapping[str, Any] | None = None
            fallback_activity: Mapping[str, Any] | None = None
            for act in reversed(activities):
                if not isinstance(act, Mapping):
                    continue
                evt_type = str(act.get("event_type") or "").strip().lower()
                if evt_type != "turn.failed":
                    continue
                act_tid = str(act.get("turn_id") or "").strip()
                if clean_tid and act_tid == clean_tid:
                    matched_activity = act
                    break
                if not act_tid and fallback_activity is None:
                    fallback_activity = act
            chosen_act = matched_activity or fallback_activity
            if chosen_act is not None:
                raw_payload = chosen_act.get("payload")
                if isinstance(raw_payload, str):
                    try:
                        raw_payload = json.loads(raw_payload)
                    except Exception:
                        raw_payload = {}
                payload = raw_payload if isinstance(raw_payload, Mapping) else {}
                act_code = str(payload.get("error_code") or "").strip()
                act_error = str(payload.get("error") or "").strip()
                act_summary = str(chosen_act.get("summary") or "").strip()

        error_code = direct_code or act_code
        error_msg = direct_error or act_error or act_summary

        if error_code and error_msg:
            detail = error_msg if error_code in error_msg else f"{error_code}: {error_msg}"
        elif error_code:
            detail = error_code
        elif error_msg:
            detail = error_msg
        else:
            detail = translate("discord.execution_failed", locale=ui_locale)

        return detail[:400].strip()

    def _deferred_turn_poll_interval(self) -> float:
        if self._turn_poll_interval < 0.4:
            return self._turn_poll_interval
        return max(1.0, min(2.0, self._turn_poll_interval * 3.0))

    def _spawn_deferred_turn_watcher(self, pending: _PendingTurnDelivery) -> asyncio.Task[Any] | None:
        coro = self._watch_pending_turn_delivery(pending.turn_id)
        if pending.route_pulse_id:
            task = self._spawn_pulse_task(pending.user_id, pending.route_pulse_id, coro)
        else:
            task = self._spawn_user_task(pending.user_id, coro)
        pending.watcher_task = task
        return task

    def _register_pending_turn_delivery(
        self,
        *,
        user_id: str,
        friend_conversation_id: str,
        turn_id: str,
        channel_id: str,
        rest_client: DiscordRestClient,
        reply_to_message_id: str | None = None,
        extra_conversation_ids: Sequence[str] = (),
        voice_reply_enabled: bool = False,
        route_pulse_id: str | None = None,
    ) -> _PendingTurnDelivery | None:
        clean_tid = str(turn_id or "").strip()
        if not clean_tid or self._is_turn_delivered(clean_tid):
            return None

        existing = self._pending_turn_deliveries.get(clean_tid)
        if existing is not None:
            if existing.watcher_task is None or existing.watcher_task.done():
                self._spawn_deferred_turn_watcher(existing)
            return existing

        pending = _PendingTurnDelivery(
            user_id=user_id,
            friend_conversation_id=friend_conversation_id,
            turn_id=clean_tid,
            channel_id=channel_id,
            rest_client=rest_client,
            reply_to_message_id=reply_to_message_id,
            extra_conversation_ids=tuple(extra_conversation_ids),
            voice_reply_enabled=voice_reply_enabled,
            route_pulse_id=route_pulse_id,
            registered_at=time.monotonic(),
        )
        self._pending_turn_deliveries[clean_tid] = pending
        self._spawn_deferred_turn_watcher(pending)
        return pending

    async def _try_dispatch_pending_turn_delivery(self, turn_id: str) -> bool:
        clean_tid = str(turn_id or "").strip()
        pending = self._pending_turn_deliveries.get(clean_tid)
        if pending is None:
            return True
        if self._is_turn_delivered(clean_tid):
            self._pending_turn_deliveries.pop(clean_tid, None)
            return True
        if clean_tid in self._delivering_turn_ids:
            return False

        try:
            conv = await asyncio.to_thread(
                self.chat_store.get,
                pending.friend_conversation_id,
                pending.user_id,
            )
        except ApplicationNotFoundError:
            self._pending_turn_deliveries.pop(clean_tid, None)
            return True
        except Exception:
            _LOGGER.debug(
                "Deferred delivery poll failed reading conversation %s for turn %s",
                pending.friend_conversation_id,
                clean_tid,
                exc_info=True,
            )
            return False

        if not isinstance(conv, Mapping):
            return False

        turns = list(conv.get("turns") or ())
        matched_turn = next(
            (t for t in reversed(turns) if isinstance(t, Mapping) and str(t.get("turn_id") or "").strip() == clean_tid),
            None,
        )
        turn_state = str(
            (matched_turn.get("state") if matched_turn is not None else conv.get("state")) or ""
        ).strip().lower()
        if not turn_state or turn_state in _ACTIVE_TURN_STATES:
            return False

        effective_rest_client = (
            self._get_rest_client(pending.user_id, pulse_id=pending.route_pulse_id)
            or pending.rest_client
        )
        try:
            await self._deliver_friend_turn_response(
                user_id=pending.user_id,
                friend_conversation_id=pending.friend_conversation_id,
                turn_id=clean_tid,
                conversation_snapshot=conv,
                channel_id=pending.channel_id,
                rest_client=effective_rest_client,
                reply_to_message_id=pending.reply_to_message_id,
                extra_conversation_ids=pending.extra_conversation_ids,
                voice_reply_enabled=pending.voice_reply_enabled,
                route_pulse_id=pending.route_pulse_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.warning(
                "Deferred Discord delivery failed for turn %s in conversation %s; will retry",
                clean_tid,
                pending.friend_conversation_id,
                exc_info=True,
            )
            return False

        self._pending_turn_deliveries.pop(clean_tid, None)
        return True

    async def _watch_pending_turn_delivery(self, turn_id: str) -> None:
        clean_tid = str(turn_id or "").strip()
        if not clean_tid:
            return
        poll_interval = self._deferred_turn_poll_interval()
        pending = self._pending_turn_deliveries.get(clean_tid)
        started_at = pending.registered_at if pending is not None and pending.registered_at > 0 else time.monotonic()
        deadline = started_at + self._deferred_turn_wait_timeout

        while True:
            if self._is_turn_delivered(clean_tid) or clean_tid not in self._pending_turn_deliveries:
                return
            delivered = await self._try_dispatch_pending_turn_delivery(clean_tid)
            if delivered:
                return
            if time.monotonic() >= deadline:
                _LOGGER.warning(
                    "Deferred Discord delivery safety timeout (%.1fs) expired for turn %s",
                    self._deferred_turn_wait_timeout,
                    clean_tid,
                )
                self._pending_turn_deliveries.pop(clean_tid, None)
                return
            await asyncio.sleep(poll_interval)

    async def _poll_pending_turn_deliveries(self, *, user_id: str | None = None) -> int:
        dispatched = 0
        now_mono = time.monotonic()
        for clean_tid, pending in list(self._pending_turn_deliveries.items()):
            if user_id is not None and pending.user_id != user_id:
                continue
            if await self._try_dispatch_pending_turn_delivery(clean_tid):
                dispatched += 1
                continue
            still_pending = self._pending_turn_deliveries.get(clean_tid)
            if still_pending is None:
                continue
            if still_pending.registered_at > 0 and (now_mono - still_pending.registered_at) >= self._deferred_turn_wait_timeout:
                self._pending_turn_deliveries.pop(clean_tid, None)
                continue
            if still_pending.watcher_task is None or still_pending.watcher_task.done():
                self._spawn_deferred_turn_watcher(still_pending)
        return dispatched

    async def _deliver_friend_turn_response(
        self,
        *,
        user_id: str,
        friend_conversation_id: str,
        turn_id: str,
        conversation_snapshot: Mapping[str, Any],
        channel_id: str,
        rest_client: DiscordRestClient,
        reply_to_message_id: str | None = None,
        extra_conversation_ids: Sequence[str] = (),
        voice_reply_enabled: bool = False,
        route_pulse_id: str | None = None,
    ) -> None:
        clean_turn_id = str(turn_id or "").strip()
        turns = list(conversation_snapshot.get("turns") or ())
        turns_with_id = [
            t for t in turns if isinstance(t, Mapping) and str(t.get("turn_id") or "").strip()
        ]
        matched_turn = (
            next(
                (
                    t
                    for t in reversed(turns)
                    if isinstance(t, Mapping) and str(t.get("turn_id") or "").strip() == clean_turn_id
                ),
                None,
            )
            if clean_turn_id
            else None
        )
        if matched_turn is not None:
            target_turn: Mapping[str, Any] = matched_turn
        elif not turns_with_id and turns and isinstance(turns[-1], Mapping):
            target_turn = turns[-1]
        else:
            target_turn = {}

        snap_state = str(conversation_snapshot.get("state") or "").strip().lower()
        if matched_turn is not None:
            turn_state = str(matched_turn.get("state") or snap_state).strip().lower()
        elif turns_with_id and clean_turn_id:
            turn_state = snap_state if snap_state in _ACTIVE_TURN_STATES else ""
        else:
            turn_state = str(target_turn.get("state") or snap_state).strip().lower()

        if turn_state in _ACTIVE_TURN_STATES:
            _LOGGER.warning(
                "Turn %s in conversation %s is still %s after await; deferring Discord delivery",
                clean_turn_id or "<unknown>",
                friend_conversation_id,
                turn_state,
            )
            self._register_pending_turn_delivery(
                user_id=user_id,
                friend_conversation_id=friend_conversation_id,
                turn_id=clean_turn_id,
                channel_id=channel_id,
                rest_client=rest_client,
                reply_to_message_id=reply_to_message_id,
                extra_conversation_ids=extra_conversation_ids,
                voice_reply_enabled=voice_reply_enabled,
                route_pulse_id=route_pulse_id,
            )
            return

        if clean_turn_id:
            if self._is_turn_delivered(clean_turn_id):
                self._pending_turn_deliveries.pop(clean_turn_id, None)
                return
            if clean_turn_id in self._delivering_turn_ids:
                return
            self._delivering_turn_ids.add(clean_turn_id)

        try:
            assistant_msg_id = str(target_turn.get("assistant_message_id") or "").strip()
            messages = list(conversation_snapshot.get("messages") or ())
            assistant_msg = next(
                (
                    m
                    for m in reversed(messages)
                    if isinstance(m, Mapping)
                    and (
                        (assistant_msg_id and str(m.get("message_id") or "") == assistant_msg_id)
                        or (
                            clean_turn_id
                            and str(m.get("turn_id") or "").strip() == clean_turn_id
                            and str(m.get("role") or "") == "assistant"
                        )
                    )
                ),
                None,
            )
            if assistant_msg is None:
                has_turn_tagged_messages = any(
                    isinstance(m, Mapping) and str(m.get("turn_id") or "").strip()
                    for m in messages
                )
                if matched_turn is None and not has_turn_tagged_messages and not turns_with_id:
                    assistant_msg = next(
                        (
                            m
                            for m in reversed(messages)
                            if isinstance(m, Mapping) and str(m.get("role") or "") == "assistant"
                        ),
                        {},
                    )
                else:
                    assistant_msg = {}

            raw_text = str((assistant_msg or {}).get("content") or "").strip()
            cleaned_text = strip_residual_speak_tags(raw_text)

            outgoing_files, attached_tokens = await asyncio.to_thread(
                self._collect_outgoing_files_with_tokens,
                user_id=user_id,
                conversation_id=friend_conversation_id,
                assistant_message=assistant_msg or {},
                text=cleaned_text,
                extra_conversation_ids=extra_conversation_ids,
            )
            if outgoing_files and attached_tokens:
                cleaned_text = strip_attached_workspace_links(cleaned_text, attached_tokens)

            has_active_turns = any(
                isinstance(t, Mapping) and str(t.get("state") or "").strip().lower() in _ACTIVE_TURN_STATES
                for t in turns
            )
            delivery_text = cleaned_text
            if turn_state in _FAILED_TURN_STATES:
                ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)
                err_detail = self._extract_turn_failure_detail(
                    target_turn,
                    conversation_snapshot,
                    clean_turn_id,
                    ui_locale=ui_locale,
                )
                failure_notice = f"⚠️ {translate('discord.could_not_complete', locale=ui_locale)} ({err_detail})"
                if split_discord_markdown(cleaned_text):
                    delivery_text = f"{cleaned_text}\n\n{failure_notice}"
                else:
                    delivery_text = failure_notice
            elif not split_discord_markdown(delivery_text) and not outgoing_files:
                ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)
                if turn_state == "cancelled":
                    delivery_text = f"🛑 {translate('discord.status.cancelled', locale=ui_locale)}."
                elif turn_state in _SUCCESS_TURN_STATES or (
                    turn_state == "" and not has_active_turns and not turns_with_id
                ):
                    delivery_text = f"✅ {translate('discord.execution_done', locale=ui_locale)}"

            if voice_reply_enabled and delivery_text.strip():
                engine = (
                    getattr(self.discord_store, "_engine", None)
                    or getattr(self.chat_store, "_engine", None)
                )
                try:
                    voice_attachment = await synthesize_discord_voice_reply(
                        engine,
                        user_id,
                        delivery_text,
                        tts_fn=self._voice_tts_fn,
                    )
                    if voice_attachment is not None:
                        outgoing_files = [*outgoing_files, voice_attachment]
                except Exception:
                    _LOGGER.debug("Voice reply synthesis skipped due to error", exc_info=True)

            adapter = self._channel_adapter_for(rest_client)
            if delivery_text.strip():
                await adapter.send_text(
                    channel_id,
                    delivery_text,
                    reply_to_message_id=reply_to_message_id,
                    attachments=outgoing_files,
                )
            elif outgoing_files:
                await adapter.send_attachments(
                    channel_id,
                    outgoing_files,
                    caption="",
                    reply_to_message_id=reply_to_message_id,
                )

            # If Orin Friend itself entered waiting_user (AskUserQuestion), publish interactive buttons
            if turn_state == "waiting_user":
                inspection = await asyncio.to_thread(
                    self._inspect_conversation_by_id,
                    user_id,
                    friend_conversation_id,
                )
                pending_block = inspection.get("pending_block") if isinstance(inspection, Mapping) else None
                if isinstance(pending_block, Mapping):
                    await self._publish_decision_card(
                        user_id=user_id,
                        target_conversation_id=friend_conversation_id,
                        target_turn_id=turn_id,
                        session_title="Orin Friend",
                        pending_block=pending_block,
                        channel_id=channel_id,
                        rest_client=rest_client,
                    )

            if clean_turn_id:
                self._pending_turn_deliveries.pop(clean_turn_id, None)
                if turn_state != "waiting_user":
                    self._mark_turn_delivered(clean_turn_id)
        finally:
            if clean_turn_id:
                self._delivering_turn_ids.discard(clean_turn_id)

    def _collect_authorized_file_roots(
        self,
        *,
        user_id: str,
        conversation_id: str,
        extra_conversation_ids: Sequence[str] = (),
    ) -> list[Path]:
        roots: list[Path] = []
        seen: set[Path] = set()

        def _push(raw: Path | str | None) -> None:
            if not raw:
                return
            try:
                p = Path(raw)
                if p.is_symlink() or not p.exists() or not p.is_dir():
                    return
                rp = p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    roots.append(rp)
            except Exception:
                return

        def _push_conversation_roots(cid: str) -> None:
            clean_cid = str(cid or "").strip()
            if not clean_cid:
                return
            conv_map: Mapping[str, Any] = {}
            try:
                loaded = self.chat_store.get(clean_cid, user_id)
                if isinstance(loaded, Mapping):
                    conv_map = loaded
            except Exception:
                conv_map = {}
            for cand in self._candidate_workspace_roots(user_id, clean_cid, conv_map):
                _push(cand)
            try:
                ws = resolve_workspace(
                    clean_cid,
                    managed_root=self._managed_root_for(user_id),
                    local_root=None,
                )
                _push(ws.root)
            except Exception:
                pass

        _push_conversation_roots(conversation_id)
        for extra_cid in extra_conversation_ids or ():
            _push_conversation_roots(extra_cid)

        try:
            for w in self.discord_store.list_open_watches(user_id=user_id):
                _push_conversation_roots(w.target_conversation_id)
        except Exception:
            pass

        engine = getattr(self.chat_store, "_engine", None)
        if engine is not None:
            try:
                with engine.connect() as conn:
                    recent_cids = (
                        conn.execute(
                            select(conversations.c.conversation_id)
                            .where(conversations.c.user_id == user_id)
                            .order_by(conversations.c.updated_at.desc())
                            .limit(15)
                        )
                        .scalars()
                        .all()
                    )
                    proj_ws_ids = (
                        conn.execute(
                            select(projects.c.workspace_id, projects.c.project_id)
                            .where(projects.c.user_id == user_id)
                        )
                        .all()
                    )
                for r_cid in recent_cids:
                    if self.local_workspaces is not None:
                        for key in (f"workspace:{r_cid}", str(r_cid)):
                            try:
                                _push(self.local_workspaces.root_for(key, user_id))
                            except Exception:
                                pass
                    try:
                        _push(self._managed_root_for(user_id) / str(r_cid))
                    except Exception:
                        pass
                if self.local_workspaces is not None:
                    for ws_id, proj_id in proj_ws_ids:
                        for key in (str(ws_id or ""), f"workspace:{proj_id}"):
                            if key:
                                try:
                                    _push(self.local_workspaces.root_for(key, user_id))
                                except Exception:
                                    pass
            except Exception:
                pass

        return roots

    @staticmethod
    def _extract_outgoing_file_candidates(
        assistant_message: Mapping[str, Any],
        text: str,
    ) -> list[tuple[str, str]]:
        """Return ordered `(raw_token_in_text, candidate_ref)` pairs from attachments and Markdown/text."""
        entries: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()

        def _add(raw_tok: str, cand: str) -> None:
            clean_cand = str(cand or "").strip()
            if not clean_cand:
                return
            lower_cand = clean_cand.lower()
            if lower_cand.startswith(_REMOTE_URI_SCHEMES) or lower_cand.startswith("#"):
                return
            pair = (str(raw_tok or "").strip(), clean_cand)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                entries.append(pair)

        raw_atts = assistant_message.get("attachments")
        if isinstance(raw_atts, Sequence) and not isinstance(raw_atts, (str, bytes)):
            for item in raw_atts:
                if isinstance(item, Mapping):
                    p = item.get("path") or item.get("uri")
                    if p:
                        _add("", str(p))

        body = text or ""
        if not body:
            return entries

        # Strip fenced code blocks before scanning Markdown/text file links
        non_code_body = re.sub(r"```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)", "\n", body)

        for is_img, _label, target in _iter_markdown_targets(non_code_body):
            target = target.strip()
            if not target:
                continue
            lower_t = target.lower()
            if lower_t.startswith(("workspace://", "file://")) or is_img or Path(target).suffix.lower() in _SAFE_DOTDIR_MEDIA_EXTS:
                _add(target, target)

        for m_ws in _WORKSPACE_URI_RE.finditer(non_code_body):
            full_uri = m_ws.group(0).strip()
            _add(full_uri, full_uri)

        for m_file in _FILE_URI_RE.finditer(non_code_body):
            full_file_uri = m_file.group(0).strip()
            _add(full_file_uri, full_file_uri)

        for m_bt in _BACKTICK_MEDIA_PATH_RE.finditer(non_code_body):
            bt_path = m_bt.group(1).strip()
            _add("", bt_path)

        for pl_path in _iter_plain_media_paths(non_code_body):
            _add("", pl_path)

        return entries

    @staticmethod
    def _resolve_candidate_in_authorized_roots(
        raw_candidate: str,
        authorized_roots: Sequence[Path],
    ) -> Path | None:
        cand = str(raw_candidate or "").strip()
        if not cand or not authorized_roots:
            return None

        if cand.lower().startswith("workspace://"):
            cand = unquote(cand[len("workspace://") :]).strip()
            is_workspace_uri = True
        elif cand.lower().startswith("file://"):
            parsed = urlsplit(cand)
            raw_url_path = unquote(parsed.path or "")
            if re.match(r"^/[A-Za-z]:[\\/]", raw_url_path):
                raw_url_path = raw_url_path[1:]
            cand = raw_url_path.strip()
            is_workspace_uri = False
        else:
            cand = unquote(cand).strip()
            is_workspace_uri = False

        if not cand:
            return None

        norm = cand.replace("\\", "/")
        is_abs_drive = bool(re.match(r"^[A-Za-z]:/", norm))
        is_abs_posix = norm.startswith("/") and not is_workspace_uri

        if is_abs_drive or is_abs_posix:
            abs_path = Path(norm)
            for auth_root in authorized_roots:
                try:
                    if not abs_path.exists() or abs_path.is_symlink():
                        continue
                    resolved = abs_path.resolve()
                    rel_to_root = resolved.relative_to(auth_root)
                except (OSError, ValueError):
                    continue
                if _has_symlink_between(abs_path, auth_root):
                    continue
                if not resolved.is_file():
                    continue
                if not _is_safe_relative_parts_under_root(rel_to_root.parts):
                    continue
                return resolved
            return None

        rel_norm = norm.lstrip("/")
        if not rel_norm:
            return None

        rel_variants: list[str] = [rel_norm]
        if "/" not in rel_norm and Path(rel_norm).suffix.lower() in _SAFE_DOTDIR_MEDIA_EXTS:
            for sub in _ARTIFACT_FALLBACK_SUBDIRS:
                rel_variants.append(f"{sub}/{rel_norm}")

        for variant in rel_variants:
            parts = tuple(p for p in variant.split("/") if p)
            if not _is_safe_relative_parts_under_root(parts):
                continue
            for auth_root in authorized_roots:
                try:
                    raw_target = auth_root.joinpath(*parts)
                    if _has_symlink_between(raw_target, auth_root):
                        continue
                    if not raw_target.exists():
                        continue
                    resolved = raw_target.resolve()
                    if resolved.is_symlink() or not resolved.is_file():
                        continue
                    rel_from_root = resolved.relative_to(auth_root)
                    if not _is_safe_relative_parts_under_root(rel_from_root.parts):
                        continue
                    return resolved
                except (OSError, ValueError):
                    continue
        return None

    def _collect_outgoing_files_with_tokens(
        self,
        *,
        user_id: str,
        conversation_id: str,
        assistant_message: Mapping[str, Any],
        text: str,
        extra_conversation_ids: Sequence[str] = (),
    ) -> tuple[list[DiscordFileAttachment], list[str]]:
        candidates = self._extract_outgoing_file_candidates(assistant_message, text)
        if not candidates:
            return [], []

        authorized_roots = self._collect_authorized_file_roots(
            user_id=user_id,
            conversation_id=conversation_id,
            extra_conversation_ids=extra_conversation_ids,
        )
        if not authorized_roots:
            return [], []

        files: list[DiscordFileAttachment] = []
        attached_tokens: list[str] = []
        seen_resolved: set[Path] = set()
        total_bytes = 0

        for raw_token, cand in candidates:
            if len(files) >= MAX_ATTACHMENTS_PER_MESSAGE:
                break
            try:
                resolved = self._resolve_candidate_in_authorized_roots(cand, authorized_roots)
                if resolved is None:
                    continue
                if resolved in seen_resolved:
                    if raw_token and raw_token not in attached_tokens:
                        attached_tokens.append(raw_token)
                    continue
                size = resolved.stat().st_size
                if size <= 0 or size > MAX_UPLOAD_BYTES or (total_bytes + size) > MAX_TOTAL_ATTACHMENT_BYTES_PER_MESSAGE:
                    continue
                data = resolved.read_bytes()
                if len(data) <= 0 or len(data) > MAX_UPLOAD_BYTES or (total_bytes + len(data)) > MAX_TOTAL_ATTACHMENT_BYTES_PER_MESSAGE:
                    continue
                total_bytes += len(data)
                seen_resolved.add(resolved)
                filename, content_type = _resolve_outgoing_filename_and_mime(resolved, data)
                files.append(
                    DiscordFileAttachment(
                        filename=filename,
                        content=data,
                        content_type=content_type,
                    )
                )
                if raw_token and raw_token not in attached_tokens:
                    attached_tokens.append(raw_token)
            except Exception:
                continue
        return files, attached_tokens

    def _collect_outgoing_files(
        self,
        *,
        user_id: str,
        conversation_id: str,
        assistant_message: Mapping[str, Any],
        text: str,
        extra_conversation_ids: Sequence[str] = (),
    ) -> list[DiscordFileAttachment]:
        files, _ = self._collect_outgoing_files_with_tokens(
            user_id=user_id,
            conversation_id=conversation_id,
            assistant_message=assistant_message,
            text=text,
            extra_conversation_ids=extra_conversation_ids,
        )
        return files

    # ------------------------------------------------------------------
    # INTERACTION_CREATE -> Buttons & StringSelect
    # ------------------------------------------------------------------

    async def handle_interaction_create(
        self,
        user_id: str,
        data: Mapping[str, Any],
        *,
        rest_client: DiscordRestClient | None = None,
        route_pulse_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Handle a Discord `INTERACTION_CREATE` event (`component_type` 2 Button or 3 StringSelect)."""
        if not isinstance(data, Mapping):
            return None

        interaction_id = str(data.get("id") or "").strip()
        interaction_token = str(data.get("token") or "").strip()
        if not interaction_id or not interaction_token:
            return None

        effective_rest_client = rest_client or self._get_rest_client(user_id, pulse_id=route_pulse_id)
        if effective_rest_client is None:
            return None
        rest_client = effective_rest_client

        # Extract Discord user ID from DM (`user.id`) or guild (`member.user.id`)
        discord_user_id = ""
        member = data.get("member")
        if isinstance(member, Mapping) and isinstance(member.get("user"), Mapping):
            discord_user_id = str(member["user"].get("id") or "").strip()
        elif isinstance(data.get("user"), Mapping):
            discord_user_id = str(data["user"].get("id") or "").strip()

        config = await asyncio.to_thread(self.discord_store.get_config, user_id)
        if (
            config is None
            or not config.enabled
            or not config.allowed_discord_user_ids
            or not discord_user_id
            or discord_user_id not in config.allowed_discord_user_ids
        ):
            try:
                await rest_client.ack_interaction(
                    interaction_id,
                    interaction_token,
                    response_type=4,
                    data={"content": "Acesso não autorizado.", "flags": 64},
                )
            except Exception:
                _LOGGER.debug("Could not send unauthorized interaction ACK", exc_info=True)
            return {"status": "unauthorized"}

        guild_id = data.get("guild_id")
        is_dm_interaction = guild_id is None or str(guild_id).strip() == ""
        # B-15: fail-closed on guild channels unless listed in allowed_channel_ids or an enabled Pulse route.
        if not is_dm_interaction:
            inter_channel_id = str(data.get("channel_id") or "").strip()
            inter_channel_obj = data.get("channel") if isinstance(data.get("channel"), Mapping) else {}
            inter_parent_id = str(inter_channel_obj.get("parent_id") or "").strip()
            inter_allowed = await asyncio.to_thread(
                self._is_channel_authorized,
                user_id,
                config,
                inter_channel_id,
                inter_parent_id,
            )
            if not inter_allowed:
                try:
                    await rest_client.ack_interaction(
                        interaction_id,
                        interaction_token,
                        response_type=4,
                        data={"content": "Canal não autorizado.", "flags": 64},
                    )
                except Exception:
                    _LOGGER.debug("Could not send unauthorized channel interaction ACK", exc_info=True)
                return {"status": "unauthorized_channel"}

        if int(data.get("type") or 0) == 2:
            return await handle_slash_command(
                self,
                user_id=user_id,
                data=data,
                config=config,
                rest_client=rest_client,
            )

        interaction_data = data.get("data") if isinstance(data.get("data"), Mapping) else {}
        component_type = int(interaction_data.get("component_type") or 2)
        raw_custom_id = str(interaction_data.get("custom_id") or "").strip()
        if not raw_custom_id:
            return None

        selected_values: list[str] = []
        selected_value: str | None = None
        if component_type == 3:
            raw_values = interaction_data.get("values")
            if isinstance(raw_values, Sequence) and not isinstance(raw_values, (str, bytes)) and raw_values:
                selected_values = [str(v or "").strip() for v in raw_values if str(v or "").strip()]
                if selected_values:
                    selected_value = selected_values[0]

        binding_id = _strip_custom_id_prefix(raw_custom_id)
        # In StringSelect with 6..25 bindings, each option's value may be the option's own binding_id
        if component_type == 3 and len(selected_values) == 1 and selected_value:
            candidate_val_id = _strip_custom_id_prefix(selected_value)
            if candidate_val_id.startswith("dbnd_"):
                existing_val_binding = await asyncio.to_thread(
                    self.discord_store.get_binding,
                    candidate_val_id,
                )
                if existing_val_binding is not None:
                    binding_id = candidate_val_id
                    selected_value = None
                    selected_values = []

        binding = await asyncio.to_thread(
            self.discord_store.consume_binding,
            binding_id,
            user_id=user_id,
        )
        if binding is None:
            try:
                await rest_client.ack_interaction(
                    interaction_id,
                    interaction_token,
                    response_type=4,
                    data={"content": "Esta ação já foi processada ou expirou.", "flags": 64},
                )
            except Exception:
                _LOGGER.debug("Could not send expired interaction ACK", exc_info=True)
            return {"status": "already_consumed_or_expired"}

        if binding.action_kind in {"pulse_initiative_decision", "pulse_objective_confirm"}:
            return await handle_pulse_interaction(
                self,
                user_id=user_id,
                data=data,
                config=config,
                rest_client=rest_client,
                binding=binding,
            )

        msg_obj = data.get("message") if isinstance(data.get("message"), Mapping) else {}
        message_id = str(msg_obj.get("id") or binding.discord_message_id or "").strip()
        channel_id = str(data.get("channel_id") or msg_obj.get("channel_id") or binding.discord_channel_id or "").strip()
        existing_embeds = msg_obj.get("embeds") if isinstance(msg_obj.get("embeds"), Sequence) else None

        question_count = (
            int(binding.payload.get("question_count") or 1)
            if binding.action_kind == "ask_user" and isinstance(binding.payload, Mapping)
            else 1
        )
        qa_pairs_override: list[tuple[str, str]] | None = None

        if binding.action_kind == "ask_user" and question_count >= 2 and message_id:
            ans_val, disp_val = self._resolve_binding_selection_texts(binding.payload, selected_values)
            updated_payload = {
                **dict(binding.payload),
                "selected_values": list(selected_values),
                "selected_answer": ans_val,
                "selected_display": disp_val,
            }
            await asyncio.to_thread(
                self.discord_store.update_binding_payload,
                binding.binding_id,
                user_id=user_id,
                payload=updated_payload,
            )
            msg_bindings = await asyncio.to_thread(
                self.discord_store.list_bindings_for_message,
                user_id,
                message_id,
            )
            ask_bindings = [b for b in msg_bindings if b.action_kind == "ask_user"]
            unanswered = [b for b in ask_bindings if not b.is_consumed]

            if unanswered:
                await rest_client.ack_interaction(
                    interaction_id,
                    interaction_token,
                    response_type=6,
                )
                prompt_meta = (
                    updated_payload.get("prompt_meta")
                    if isinstance(updated_payload.get("prompt_meta"), Mapping)
                    else {"kind": "ask_user"}
                )
                partial_components = build_decision_components(prompt_meta, ask_bindings)
                partial_edited = False
                if channel_id and message_id:
                    try:
                        await rest_client.edit_message(
                            channel_id,
                            message_id,
                            embeds=existing_embeds if existing_embeds else None,
                            components=partial_components,
                        )
                        partial_edited = True
                    except Exception:
                        _LOGGER.debug("Could not edit multi-question message %s", message_id, exc_info=True)
                if not partial_edited:
                    app_id = str(data.get("application_id") or (config.bot_application_id if config else "") or "").strip()
                    if app_id:
                        try:
                            await rest_client.edit_interaction_original(
                                app_id,
                                interaction_token,
                                embeds=existing_embeds if existing_embeds else None,
                                components=partial_components,
                            )
                        except Exception:
                            _LOGGER.debug("Could not edit multi-question original interaction", exc_info=True)
                return {
                    "status": "partial",
                    "binding_id": binding.binding_id,
                    "action_kind": binding.action_kind,
                    "target_conversation_id": binding.target_conversation_id,
                    "remaining_questions": len(unanswered),
                    "label": disp_val,
                }

            ordered_ask = sorted(
                ask_bindings,
                key=lambda item: int(item.payload.get("question_index") or 0),
            )
            qa_pairs_override = [
                (
                    str(b.payload.get("question") or b.payload.get("header") or f"Pergunta {idx + 1}").strip(),
                    str(b.payload.get("selected_display") or b.payload.get("selected_answer") or "").strip(),
                )
                for idx, b in enumerate(ordered_ask)
            ]

        # Consume any sibling bindings attached to the same Discord message so other buttons cannot be clicked
        if message_id and binding.action_kind != "stop_session":
            await asyncio.to_thread(self._consume_sibling_bindings, user_id, message_id)

        # Immediate ACK (response_type=6: DEFERRED_UPDATE_MESSAGE)
        await rest_client.ack_interaction(
            interaction_id,
            interaction_token,
            response_type=6,
        )

        chosen_label = await self._execute_interaction_binding(
            user_id=user_id,
            binding=binding,
            selected_value=selected_value,
            selected_values=selected_values,
            qa_pairs_override=qa_pairs_override,
            channel_id=channel_id,
            rest_client=rest_client,
        )

        # Disable components on the original card message and mark answered
        ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)
        resolved_components = build_resolved_decision_components(chosen_label, locale=ui_locale)
        if binding.action_kind == "stop_session":
            watch_id = str(binding.payload.get("watch_id") or "").strip()
            watch_obj = (
                await asyncio.to_thread(self.discord_store.get_watch, watch_id)
                if watch_id
                else None
            )
            if watch_obj is not None:
                inspection = await asyncio.to_thread(self._inspect_watched_session, watch_obj)
                if inspection is not None and isinstance(inspection.get("snapshot"), Mapping):
                    cancelled_snap = {
                        **inspection["snapshot"],
                        "state": "cancelled",
                        "pending_block": None,
                    }
                    existing_embeds = [build_live_progress_embed(cancelled_snap, locale=ui_locale)]

        edited = False
        if channel_id and message_id:
            try:
                await rest_client.edit_message(
                    channel_id,
                    message_id,
                    embeds=existing_embeds if existing_embeds else None,
                    components=resolved_components,
                )
                edited = True
            except Exception:
                _LOGGER.debug("Could not edit message %s after interaction", message_id, exc_info=True)

        if not edited:
            app_id = str(data.get("application_id") or (config.bot_application_id if config else "") or "").strip()
            if app_id:
                try:
                    await rest_client.edit_interaction_original(
                        app_id,
                        interaction_token,
                        embeds=existing_embeds if existing_embeds else None,
                        components=resolved_components,
                    )
                except Exception:
                    _LOGGER.debug("Could not edit interaction original after interaction", exc_info=True)

        return {
            "status": "executed",
            "binding_id": binding.binding_id,
            "action_kind": binding.action_kind,
            "target_conversation_id": binding.target_conversation_id,
            "label": chosen_label,
        }

    def _consume_sibling_bindings(self, user_id: str, discord_message_id: str) -> None:
        now = _as_utc(self._clock()) or _utc_now()
        try:
            with self.discord_store._engine.begin() as conn:
                conn.execute(
                    update(discord_interaction_bindings)
                    .where(
                        discord_interaction_bindings.c.user_id == user_id,
                        discord_interaction_bindings.c.discord_message_id == discord_message_id,
                        discord_interaction_bindings.c.consumed_at.is_(None),
                    )
                    .values(consumed_at=now)
                )
        except Exception:
            pass

    @staticmethod
    def _resolve_binding_selection_texts(
        payload: Mapping[str, Any],
        selected_values: Sequence[str],
    ) -> tuple[str, str]:
        options = payload.get("options")
        clean_selected = [str(v or "").strip() for v in selected_values if str(v or "").strip()]
        if clean_selected:
            resolved_vals: list[str] = []
            resolved_labels: list[str] = []
            for sel in clean_selected:
                matched_val = sel
                matched_lbl = sel
                if isinstance(options, Sequence) and not isinstance(options, (str, bytes)):
                    for idx, opt in enumerate(options):
                        if isinstance(opt, Mapping):
                            opt_val = str(opt.get("value") or opt.get("id") or opt.get("label") or "").strip()
                            opt_id = str(opt.get("id") or "").strip()
                            opt_lbl = str(opt.get("label") or opt_val or sel).strip()
                            if sel in {opt_val, opt_id, opt_lbl, f"opt_{idx}"}:
                                matched_val = str(opt.get("value") or opt_lbl or sel).strip()
                                matched_lbl = opt_lbl
                                break
                resolved_vals.append(matched_val)
                resolved_labels.append(matched_lbl)
            return (", ".join(resolved_vals), ", ".join(resolved_labels))

        fallback_ans = str(
            payload.get("answer")
            or payload.get("value")
            or payload.get("label")
            or "Confirmado"
        ).strip()
        fallback_lbl = str(payload.get("label") or fallback_ans).strip()
        return (fallback_ans, fallback_lbl)

    async def _execute_interaction_binding(
        self,
        *,
        user_id: str,
        binding: DiscordInteractionBinding,
        selected_value: str | None,
        selected_values: Sequence[str] = (),
        qa_pairs_override: Sequence[tuple[str, str]] | None = None,
        channel_id: str,
        rest_client: DiscordRestClient,
    ) -> str:
        payload = binding.payload
        action_kind = binding.action_kind
        target_cid = binding.target_conversation_id

        if action_kind == "stop_session":
            watch_id = str(payload.get("watch_id") or "").strip()
            if watch_id:
                self._user_stopped_watches.add(watch_id)
            await asyncio.to_thread(self._cancel_conversation, user_id, target_cid)
            if watch_id:
                try:
                    await asyncio.to_thread(
                        self.discord_store.update_watch,
                        watch_id,
                        status="cancelled",
                        notified_terminal=True,
                        last_patched_at=_as_utc(self._clock()) or _utc_now(),
                    )
                except Exception:
                    pass
                self.watch_coordinator.forget_watch(watch_id)
            ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)
            return translate("discord.session_stopped", locale=ui_locale)

        if action_kind == "tool_permission":
            decision = str(payload.get("decision") or "allow_once").strip().lower()
            request_id = str(payload.get("request_id") or "").strip()
            ws_hint = str(payload.get("workspace_root") or "").strip() or None
            await asyncio.to_thread(
                self._resolve_tool_permission,
                user_id,
                target_cid,
                request_id=request_id,
                decision=decision,
                workspace_root_hint=ws_hint,
            )
            label_map = {
                "allow_once": "Permitir 1x",
                "allow_always": "Sempre permitir",
                "deny": "Negado",
            }
            return str(payload.get("label") or label_map.get(decision, f"Respondido ({decision})"))

        if action_kind == "plan_decision":
            decision = str(payload.get("decision") or "approve").strip().lower()
            feedback = str(payload.get("feedback") or "").strip()
            new_turn_id = await asyncio.to_thread(
                self._submit_plan_decision,
                user_id=user_id,
                target_conversation_id=target_cid,
                decision=decision,
                feedback=feedback,
                binding_id=binding.binding_id,
                channel_id=channel_id,
            )
            if callable(self._turn_executor) and new_turn_id:
                self._spawn_user_task(user_id, self._maybe_run_turn_executor(target_cid, new_turn_id))
            label_map = {
                "approve": "Plano aprovado",
                "revise": "Ajustes solicitados",
                "reject": "Plano rejeitado",
            }
            return str(payload.get("label") or label_map.get(decision, "Respondido"))

        # action_kind == "ask_user"
        ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)
        answered_word = translate("discord.answered", locale=ui_locale)
        question_word = translate("discord.question", locale=ui_locale)
        eff_selected = list(selected_values) if selected_values else ([selected_value] if selected_value else [])
        if qa_pairs_override:
            qa_pairs = [(q, a) for q, a in qa_pairs_override if str(a).strip()]
            chosen_display = " · ".join(a for _, a in qa_pairs) or answered_word
            answer_text = "\n".join(f"{q}: {a}" for q, a in qa_pairs) if len(qa_pairs) > 1 else (qa_pairs[0][1] if qa_pairs else answered_word)
            formatted_in_turn = format_agent_question_answers(qa_pairs, locale=ui_locale)
        else:
            answer_text, chosen_display = self._resolve_binding_selection_texts(payload, eff_selected)
            question_prompt = str(
                payload.get("question")
                or payload.get("header")
                or question_word
            ).strip()
            in_turn_selection = chosen_display if chosen_display else answer_text
            formatted_in_turn = format_agent_question_answers([(question_prompt, in_turn_selection)], locale=ui_locale)

        conv = await asyncio.to_thread(self.chat_store.get, target_cid, user_id)
        conv_mode = str(conv.get("mode") or "chat").strip().lower() if isinstance(conv, Mapping) else "chat"
        is_live_turn = self._is_conversation_turn_live(conv, user_id=user_id, conversation_id=target_cid)

        if conv_mode == "friend" and not is_live_turn:
            async def _continue_friend() -> None:
                async with self._friend_lock_for(user_id):
                    receipt = await asyncio.to_thread(
                        self._send_turn_to_conversation,
                        user_id=user_id,
                        conversation_id=target_cid,
                        message=answer_text,
                        idempotency_key=f"discord:bind:{binding.binding_id}",
                        provider=str(conv.get("provider") or ""),
                        model_id=str(conv.get("model_id") or ""),
                        code_mode="friend",
                        live_mode=False,
                    )
                    done_conv = await self._await_turn_with_typing(
                        user_id=user_id,
                        conversation_id=target_cid,
                        turn_id=str(receipt.turn_id),
                        channel_id=channel_id,
                        rest_client=rest_client,
                    )
                    await self._deliver_friend_turn_response(
                        user_id=user_id,
                        friend_conversation_id=target_cid,
                        turn_id=str(receipt.turn_id),
                        conversation_snapshot=done_conv,
                        channel_id=channel_id,
                        rest_client=rest_client,
                    )

            self._spawn_user_task(user_id, _continue_friend())
        else:
            new_turn_id = await asyncio.to_thread(
                self._submit_session_answer,
                user_id=user_id,
                target_conversation_id=target_cid,
                answer_text=answer_text,
                formatted_in_turn_answer=formatted_in_turn,
                binding_id=binding.binding_id,
                channel_id=channel_id,
            )
            if callable(self._turn_executor) and new_turn_id:
                self._spawn_user_task(user_id, self._maybe_run_turn_executor(target_cid, new_turn_id))

        return f"Respondido: {chosen_display}"

    async def _maybe_run_turn_executor(self, conversation_id: str, turn_id: str) -> None:
        if not callable(self._turn_executor):
            return
        res = self._turn_executor(conversation_id, turn_id)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res  # type: ignore[misc]

    def _cancel_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        if hasattr(self.chat_application, "cancel"):
            try:
                return dict(self.chat_application.cancel(conversation_id, user_id))
            except Exception:
                pass
        return dict(self.chat_store.request_cancel(conversation_id, user_id))

    def _resolve_tool_permission(
        self,
        user_id: str,
        conversation_id: str,
        *,
        request_id: str,
        decision: str,
        workspace_root_hint: str | None = None,
    ) -> dict[str, Any]:
        from agentos.code_mode.permissions import PermissionDecisionNotAllowedError

        eff_decision = decision if decision in {"allow_once", "allow_conversation", "allow_always", "deny"} else "deny"
        conv = self.chat_store.get(conversation_id, user_id)
        candidate_roots = self._candidate_workspace_roots(user_id, conversation_id, conv, workspace_root_hint)

        resolved: dict[str, Any] | None = None
        # Find the request file across candidate roots
        try:
            for root in candidate_roots:
                broker = ToolPermissionBroker(root)
                if request_id:
                    req = broker.get_request(request_id)
                    if req is not None:
                        req_turn_id = str(req.get("turn_id") or "").strip()
                        resolved = broker.resolve_request(
                            request_id,
                            decision=eff_decision,  # type: ignore[arg-type]
                            expected_conversation_id=conversation_id,
                            expected_turn_id=req_turn_id,
                        )
                        break
                else:
                    pending = self._scan_pending_permissions_in_root(root, conversation_id)
                    if pending:
                        target_id = str(pending[-1].get("request_id") or "")
                        target_turn_id = str(pending[-1].get("turn_id") or "").strip()
                        if target_id:
                            resolved = broker.resolve_request(
                                target_id,
                                decision=eff_decision,  # type: ignore[arg-type]
                                expected_conversation_id=conversation_id,
                                expected_turn_id=target_turn_id,
                            )
                            break

            # Fallback: if request_id was given and the first candidate root exists, try resolving directly
            if resolved is None and candidate_roots and request_id:
                broker = ToolPermissionBroker(candidate_roots[0])
                req = broker.get_request(request_id) or {}
                resolved = broker.resolve_request(
                    request_id,
                    decision=eff_decision,  # type: ignore[arg-type]
                    expected_conversation_id=conversation_id,
                    expected_turn_id=str(req.get("turn_id") or "").strip(),
                )
        except PermissionDecisionNotAllowedError:
            return {
                "status": "rejected",
                "decision": eff_decision,
                "allowed": False,
                "error_code": "STANDING_RULE_NOT_ALLOWED",
                "message": "Esta ação aceita apenas permitir uma vez (allow_once) ou negar (deny).",
            }

        if resolved is None:
            raise LookupError(f"Permission request '{request_id}' not found for conversation '{conversation_id}'")

        if hasattr(self.chat_store, "record_permission_resolved"):
            try:
                self.chat_store.record_permission_resolved(
                    conversation_id=conversation_id,
                    turn_id=str(resolved.get("turn_id") or "") or None,
                    request_id=str(resolved.get("request_id") or request_id),
                    tool_name=str(resolved.get("tool_name") or ""),
                    decision=str(resolved.get("decision") or eff_decision),
                    channel="discord",
                    actor_id=user_id,
                    actor_kind="user",
                    rule=resolved.get("persisted_rule") or resolved.get("rule"),
                    layer="human_approval",
                    attempt_id=resolved.get("attempt_id"),
                    initiator_kind=str(resolved.get("initiator_kind") or "person"),
                    reason=resolved.get("reason"),
                    user_id=user_id,
                )
            except Exception:
                pass
        return resolved

    def _submit_plan_decision(
        self,
        *,
        user_id: str,
        target_conversation_id: str,
        decision: str,
        feedback: str,
        binding_id: str,
        channel_id: str | None,
    ) -> str:
        conv = self.chat_store.get(target_conversation_id, user_id)
        conv_mode = str(conv.get("mode") or "code").strip().lower()
        effective_perm = str(
            conv.get("permission_mode") or ("accept_edits" if conv_mode == "code" else "ask_permissions")
        )
        if decision == "approve" and effective_perm == "plan_mode":
            if hasattr(self.chat_store, "set_permission_mode"):
                try:
                    updated = self.chat_store.set_permission_mode(
                        target_conversation_id,
                        user_id,
                        "accept_edits",
                    )
                    effective_perm = str(updated.get("permission_mode") or "accept_edits")
                except Exception:
                    effective_perm = "accept_edits"
            else:
                effective_perm = "accept_edits"

        if decision == "approve":
            reply_text = feedback or "Plano aprovado. Pode prosseguir com a implementação."
        elif decision == "revise":
            reply_text = (
                f"Ajuste solicitado no plano: {feedback}"
                if feedback
                else "Por favor, revise o plano antes de prosseguir."
            )
        else:
            reply_text = (
                f"Plano rejeitado: {feedback}"
                if feedback
                else "Plano rejeitado. Aguarde novas instruções."
            )

        receipt = self._send_turn_to_conversation(
            user_id=user_id,
            conversation_id=target_conversation_id,
            message=reply_text,
            idempotency_key=f"discord:plan:{binding_id}",
            provider=str(conv.get("provider") or ""),
            model_id=str(conv.get("model_id") or ""),
            code_mode=conv_mode,
            permission_mode=effective_perm,
            live_mode=False,
        )
        self._advance_watch_to_new_turn(
            user_id=user_id,
            target_conversation_id=target_conversation_id,
            new_turn_id=str(receipt.turn_id),
            channel_id=channel_id,
        )
        return str(receipt.turn_id)

    def _is_conversation_turn_live(
        self,
        conv: Mapping[str, Any] | None,
        *,
        user_id: str,
        conversation_id: str,
    ) -> bool:
        if hasattr(self.chat_application, "_has_live_turn"):
            try:
                if bool(self.chat_application._has_live_turn(conversation_id, user_id)):
                    return True
            except Exception:
                pass
        if not isinstance(conv, Mapping):
            return False
        turns = [t for t in (conv.get("turns") or ()) if isinstance(t, Mapping)]
        if turns:
            last_state = str(turns[-1].get("state") or "").strip().lower()
            if last_state in {"running", "starting", "queued"}:
                return True
        conv_state = str(conv.get("state") or "").strip().lower()
        return conv_state in {"running", "starting", "queued"}

    def _submit_session_answer(
        self,
        *,
        user_id: str,
        target_conversation_id: str,
        answer_text: str,
        formatted_in_turn_answer: str | None = None,
        binding_id: str,
        channel_id: str | None,
    ) -> str:
        conv = self.chat_store.get(target_conversation_id, user_id)
        conv_mode = str(conv.get("mode") or "chat").strip().lower()
        effective_perm = str(
            conv.get("permission_mode") or ("accept_edits" if conv_mode == "code" else "ask_permissions")
        )
        idemp_key = f"discord:ans:{binding_id}"

        if self._is_conversation_turn_live(conv, user_id=user_id, conversation_id=target_conversation_id):
            ui_locale = self._ui_locale_for(user_id)
            live_payload = (
                formatted_in_turn_answer
                if formatted_in_turn_answer and formatted_in_turn_answer.strip()
                else format_agent_question_answers(
                    [(translate("discord.question", locale=ui_locale), answer_text)],
                    locale=ui_locale,
                )
            )
            queued_new_turn_id = ""
            if hasattr(self.chat_application, "enqueue"):
                enq_res = self.chat_application.enqueue(
                    user_id,
                    target_conversation_id,
                    live_payload,
                    idemp_key,
                )
                if isinstance(enq_res, Mapping) and not enq_res.get("queued") and enq_res.get("turn_id"):
                    queued_new_turn_id = str(enq_res["turn_id"])
            elif hasattr(self.chat_store, "enqueue_input"):
                self.chat_store.enqueue_input(
                    user_id=user_id,
                    conversation_id=target_conversation_id,
                    content=live_payload,
                    idempotency_key=idemp_key,
                )
            else:
                receipt = self._send_turn_to_conversation(
                    user_id=user_id,
                    conversation_id=target_conversation_id,
                    message=answer_text,
                    idempotency_key=idemp_key,
                    provider=str(conv.get("provider") or ""),
                    model_id=str(conv.get("model_id") or ""),
                    code_mode=conv_mode,
                    permission_mode=effective_perm,
                    live_mode=False,
                )
                queued_new_turn_id = str(receipt.turn_id)

            if queued_new_turn_id:
                self._advance_watch_to_new_turn(
                    user_id=user_id,
                    target_conversation_id=target_conversation_id,
                    new_turn_id=queued_new_turn_id,
                    channel_id=channel_id,
                )
                return queued_new_turn_id

            for w in self.discord_store.list_open_watches(user_id=user_id):
                if w.target_conversation_id == target_conversation_id and w.status == "waiting_user":
                    try:
                        self.discord_store.update_watch(
                            w.watch_id,
                            status="watching",
                        )
                    except Exception:
                        pass
            return ""

        receipt = self._send_turn_to_conversation(
            user_id=user_id,
            conversation_id=target_conversation_id,
            message=answer_text,
            idempotency_key=idemp_key,
            provider=str(conv.get("provider") or ""),
            model_id=str(conv.get("model_id") or ""),
            code_mode=conv_mode,
            permission_mode=effective_perm,
            live_mode=False,
        )
        self._advance_watch_to_new_turn(
            user_id=user_id,
            target_conversation_id=target_conversation_id,
            new_turn_id=str(receipt.turn_id),
            channel_id=channel_id,
        )
        return str(receipt.turn_id)

    def _advance_watch_to_new_turn(
        self,
        *,
        user_id: str,
        target_conversation_id: str,
        new_turn_id: str,
        channel_id: str | None,
    ) -> None:
        open_watches = self.discord_store.list_open_watches(user_id=user_id)
        matching = [w for w in open_watches if w.target_conversation_id == target_conversation_id]
        progress_msg_id: str | None = None
        friend_cid: str | None = None
        eff_channel = channel_id
        preserved_origin = (
            next((w.origin for w in matching if w.origin != "code_auto"), matching[0].origin)
            if matching
            else "discord"
        )
        for old_watch in matching:
            if old_watch.discord_progress_message_id:
                progress_msg_id = old_watch.discord_progress_message_id
            if old_watch.friend_conversation_id:
                friend_cid = old_watch.friend_conversation_id
            if not eff_channel and old_watch.discord_channel_id:
                eff_channel = old_watch.discord_channel_id
            if old_watch.target_turn_id != new_turn_id:
                self.watch_coordinator.forget_watch(old_watch.watch_id)
                try:
                    self.discord_store.update_watch(
                        old_watch.watch_id,
                        status="completed",
                        notified_terminal=True,
                    )
                except Exception:
                    pass

        new_watch = self.discord_store.upsert_watch(
            user_id,
            target_conversation_id,
            new_turn_id,
            friend_conversation_id=friend_cid,
            origin=preserved_origin,
            discord_channel_id=eff_channel,
        )
        if progress_msg_id and not new_watch.discord_progress_message_id:
            try:
                self.discord_store.update_watch(
                    new_watch.watch_id,
                    discord_progress_message_id=progress_msg_id,
                )
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Session Watch inspection, Decision Cards & Wakeup
    # ------------------------------------------------------------------

    def _candidate_workspace_roots(
        self,
        user_id: str,
        conversation_id: str,
        conv: Mapping[str, Any],
        workspace_root_hint: str | None = None,
    ) -> list[Path]:
        candidates: list[Path] = []

        def _add(raw: Path | str | None) -> None:
            if not raw:
                return
            try:
                p = Path(raw)
                if p not in candidates:
                    candidates.append(p)
            except Exception:
                pass

        if workspace_root_hint:
            _add(workspace_root_hint)

        proj_id = str(conv.get("project_id") or "").strip()
        engine = getattr(self.chat_store, "_engine", None)
        if proj_id and self.project_store is not None:
            try:
                proj = self.project_store.get(proj_id, user_id)
                if proj is not None and self.local_workspaces is not None:
                    ws_id = getattr(proj, "workspace_id", "") or f"workspace:{proj_id}"
                    root = self.local_workspaces.root_for(ws_id, user_id)
                    if root:
                        _add(root)
            except Exception:
                pass
        elif proj_id and engine is not None and self.local_workspaces is not None:
            try:
                with engine.connect() as conn:
                    ws_id = conn.execute(
                        select(projects.c.workspace_id).where(
                            projects.c.project_id == proj_id,
                            projects.c.user_id == user_id,
                        )
                    ).scalar_one_or_none()
                if ws_id:
                    root = self.local_workspaces.root_for(str(ws_id), user_id)
                    if root:
                        _add(root)
            except Exception:
                pass

        if self.local_workspaces is not None:
            for key in (f"workspace:{conversation_id}", conversation_id):
                try:
                    root = self.local_workspaces.root_for(key, user_id)
                    if root:
                        _add(root)
                except Exception:
                    pass

        try:
            _add(self._managed_root_for(user_id) / conversation_id)
        except Exception:
            pass
        if self._workspace_root is not None:
            _add(self._workspace_root)

        existing = [p for p in candidates if p.exists() and p.is_dir()]
        return existing or candidates

    @staticmethod
    def _scan_pending_permissions_in_root(root: Path, conversation_id: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        perm_dirs: list[Path] = []
        try:
            perm_dirs.append(ToolPermissionBroker(root).permissions_dir)
        except Exception:
            pass
        perm_dirs.append(root / ".orin" / "permissions")

        seen_ids: set[str] = set()
        for perm_dir in perm_dirs:
            if not perm_dir.is_dir():
                continue
            for json_file in sorted(perm_dir.glob("*.json")):
                try:
                    data = json.loads(json_file.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(data, dict) or data.get("status") != "pending":
                    continue
                req_cid = str(data.get("conversation_id") or "").strip()
                if req_cid and req_cid != conversation_id:
                    continue
                req_id = str(data.get("request_id") or json_file.stem).strip()
                if req_id and req_id not in seen_ids:
                    seen_ids.add(req_id)
                    found.append({**data, "request_id": req_id, "_workspace_root": str(root)})
        return found

    def _load_lightweight_session_state(
        self,
        user_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        """Load conversation header + interactive state without calling full ``chat_store.get()`` (R-27)."""
        engine = getattr(self.chat_store, "_engine", None)
        get_header = getattr(self.chat_store, "get_header", None)
        if engine is None or not callable(get_header):
            return None
        from agentos.conversations.snapshot_queries import query_pending_interactive_state

        header = get_header(conversation_id, user_id)
        if not isinstance(header, Mapping):
            return None
        interactive = query_pending_interactive_state(engine, conversation_id, user_id)
        last_msg = interactive.get("last_assistant_message")
        pending_q = interactive.get("pending_queue_contents") or ()
        return {
            **header,
            "turns": interactive.get("turns") or (),
            "messages": [last_msg] if isinstance(last_msg, Mapping) else [],
            "activities": interactive.get("activities") or (),
            "_lightweight_loaded": True,
            "_has_pending_answer_in_queue": any(
                str(item or "").lstrip().startswith(AGENT_ANSWERS_HEADER) for item in pending_q
            ),
        }

    def _inspect_conversation_by_id(
        self,
        user_id: str,
        conversation_id: str,
        *,
        conv: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if conv is None:
            light = self._load_lightweight_session_state(user_id, conversation_id)
            if light is not None:
                conv = light
            else:
                conv = self.chat_store.get(conversation_id, user_id)
        if not isinstance(conv, Mapping):
            return {}
        watch_stub = FriendSessionWatch(
            watch_id="inspect_tmp",
            user_id=user_id,
            friend_conversation_id=None,
            target_conversation_id=conversation_id,
            target_turn_id="",
            origin="friend",
            discord_channel_id=None,
            discord_progress_message_id=None,
            discord_prompt_message_id=None,
            status="watching",
            last_activity_seq=0,
            last_digest_hash=None,
            last_prompt_fingerprint=None,
            last_patched_at=None,
            notified_terminal=False,
            created_at=_utc_now(),
            updated_at=_utc_now(),
        )
        res = self._inspect_watched_session(watch_stub, conv=conv)
        return res["snapshot"] if res is not None and "snapshot" in res else {}

    def _inspect_watched_session(
        self,
        watch: FriendSessionWatch,
        *,
        conv: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if conv is None:
            try:
                light = self._load_lightweight_session_state(watch.user_id, watch.target_conversation_id)
                conv = light if light is not None else self.chat_store.get(watch.target_conversation_id, watch.user_id)
            except ApplicationNotFoundError:
                return {"missing_conversation": True}
            except Exception:
                return None
        if not isinstance(conv, Mapping):
            return None

        turns = [t for t in (conv.get("turns") or ()) if isinstance(t, Mapping)]
        matched_turn = (
            next(
                (t for t in reversed(turns) if str(t.get("turn_id") or "") == watch.target_turn_id),
                None,
            )
            if watch.target_turn_id
            else None
        )
        target_turn = matched_turn if matched_turn is not None else (turns[-1] if turns else None)
        if (
            target_turn is not None
            and turns
            and target_turn is not turns[-1]
            and str(target_turn.get("state") or "").strip().lower() in _TERMINAL_TURN_STATES
            and str(turns[-1].get("state") or "").strip().lower() in (_ACTIVE_TURN_STATES | {"waiting_user"})
        ):
            target_turn = turns[-1]
        target_turn_found = not bool(watch.target_turn_id) or matched_turn is not None or (
            target_turn is not None
            and str(target_turn.get("state") or "").strip().lower() not in _TERMINAL_TURN_STATES
        )
        current_turn_id = str(target_turn.get("turn_id") if target_turn else watch.target_turn_id)
        turn_state = str(
            (target_turn.get("state") if target_turn else ("cancelled" if watch.target_turn_id else conv.get("state")))
            or "running"
        ).strip().lower()
        conv_state = str(conv.get("state") or turn_state).strip().lower()

        activities: list[dict[str, Any]] = []
        has_pending_answer_in_queue = bool(conv.get("_has_pending_answer_in_queue", False))
        engine = getattr(self.chat_store, "_engine", None)
        if conv.get("_lightweight_loaded"):
            if isinstance(conv.get("activities"), Sequence):
                activities = [dict(a) for a in conv.get("activities") if isinstance(a, Mapping)]
        elif engine is not None:
            try:
                with engine.connect() as conn:
                    rows = (
                        conn.execute(
                            select(conversation_activity_events)
                            .where(
                                conversation_activity_events.c.conversation_id == watch.target_conversation_id,
                                owner_eq(conversation_activity_events.c.user_id, watch.user_id),
                            )
                            .order_by(conversation_activity_events.c.id.desc())
                            .limit(400)
                        )
                        .mappings()
                        .all()
                    )
                    activities = [dict(r) for r in reversed(rows)]

                    pending_q_rows = (
                        conn.execute(
                            select(conversation_input_queue.c.content).where(
                                conversation_input_queue.c.conversation_id == watch.target_conversation_id,
                                conversation_input_queue.c.user_id == watch.user_id,
                                conversation_input_queue.c.state == "pending",
                            )
                        )
                        .scalars()
                        .all()
                    )
                    has_pending_answer_in_queue = any(
                        str(item or "").lstrip().startswith(AGENT_ANSWERS_HEADER)
                        for item in pending_q_rows
                    )
            except Exception:
                pass
        if not activities and isinstance(conv.get("activities"), Sequence):
            activities = [dict(a) for a in conv.get("activities") if isinstance(a, Mapping)]

        max_seq = watch.last_activity_seq
        todos: list[dict[str, Any]] = []
        files_modified: list[str] = []
        verifications: list[str] = []
        recent_activities: list[dict[str, Any]] = []
        latest_questions: list[dict[str, Any]] | None = None
        open_in_turn_questions: list[dict[str, Any]] | None = None
        open_in_turn_seq = 0
        in_turn_waiting = False
        in_turn_answered = False
        latest_plan_approval: dict[str, Any] | None = None

        for act in activities:
            seq_int = 0
            seq_val = act.get("sequence") or act.get("id") or 0
            try:
                seq_int = int(seq_val)
                if seq_int > max_seq:
                    max_seq = seq_int
            except (TypeError, ValueError):
                seq_int = 0

            evt_type = str(act.get("event_type") or "")
            summary = str(act.get("summary") or "")
            raw_payload = act.get("payload")
            if isinstance(raw_payload, str):
                try:
                    raw_payload = json.loads(raw_payload)
                except Exception:
                    raw_payload = {}
            payload = raw_payload if isinstance(raw_payload, Mapping) else {}
            tool_name = str(payload.get("tool_name") or payload.get("name") or "")
            is_subagent = bool(act.get("parent_agent_id") or payload.get("parent_agent_id"))

            raw_todos = payload.get("todos")
            if isinstance(raw_todos, list):
                todos = [dict(t) for t in raw_todos if isinstance(t, Mapping)]
            elif isinstance(payload.get("tool_output"), Mapping) and isinstance(
                payload["tool_output"].get("todos"), list
            ):
                todos = [dict(t) for t in payload["tool_output"]["todos"] if isinstance(t, Mapping)]

            for path_key in ("path", "file_path", "filePath"):
                p_val = payload.get(path_key)
                if not p_val and isinstance(payload.get("tool_output"), Mapping):
                    p_val = payload["tool_output"].get(path_key)
                if isinstance(p_val, str) and p_val.strip():
                    if (
                        tool_name in {"write_file", "edit_file", "Write", "Edit", "notebook_edit", "NotebookEdit"}
                        or payload.get("tool_kind") in {"write", "edit"}
                        or "structured_patch" in payload
                    ):
                        clean_p = p_val.strip()
                        if clean_p not in files_modified:
                            files_modified.append(clean_p)

            if tool_name in {"verify_project", "VerifyProject", "report_verification"} or evt_type == "verification.completed":
                if summary and summary not in verifications:
                    verifications.append(summary[:200])

            act_turn_id = str(act.get("turn_id") or "").strip()
            matches_current_turn = not current_turn_id or not act_turn_id or act_turn_id == current_turn_id

            if matches_current_turn and not is_subagent:
                payload_state = str(payload.get("state") or "").strip().lower()
                has_questions = isinstance(payload.get("questions"), list) and bool(payload.get("questions"))
                if has_questions:
                    qs = [dict(q) for q in payload["questions"] if isinstance(q, Mapping)]
                    if qs:
                        latest_questions = qs
                        if (
                            bool(payload.get("wait_for_user"))
                            or tool_name in {"ask_user", "AskUserQuestion"}
                            or str(payload.get("tool_kind") or "") == "user_input"
                        ):
                            open_in_turn_questions = qs
                            open_in_turn_seq = seq_int
                            in_turn_answered = False

                if evt_type == "turn.waiting_user" and (
                    bool(payload.get("in_turn")) or payload_state == "waiting_user_in_turn"
                ):
                    if not in_turn_answered:
                        in_turn_waiting = True
                        if open_in_turn_questions is None and latest_questions:
                            open_in_turn_questions = latest_questions
                            if not open_in_turn_seq:
                                open_in_turn_seq = seq_int
                elif payload_state == "queued_input" or evt_type == "turn.queued_input":
                    in_turn_answered = True
                    in_turn_waiting = False
                    open_in_turn_questions = None
                elif evt_type in {"turn.completed", "turn.failed", "turn.cancelled"} or (
                    in_turn_waiting
                    and not has_questions
                    and (
                        evt_type == "tool.started"
                        or (
                            evt_type == "tool.finished"
                            and tool_name not in {"ask_user", "AskUserQuestion"}
                        )
                        or payload_state in {"running", "completed", "failed", "cancelled"}
                    )
                ):
                    in_turn_waiting = False
                    open_in_turn_questions = None
                elif (
                    open_in_turn_questions is not None
                    and not in_turn_waiting
                    and not has_questions
                    and (
                        evt_type in {"turn.completed", "turn.failed", "turn.cancelled"}
                        or payload_state in {"completed", "failed", "cancelled"}
                    )
                ):
                    open_in_turn_questions = None

                if payload.get("plan_approval") or payload.get("code_approval") or payload.get("plan_ready"):
                    latest_plan_approval = {
                        "plan_path": payload.get("plan_path"),
                        "plan_summary": payload.get("plan_summary"),
                        "plan_content": payload.get("plan_content"),
                        "questions": payload.get("questions"),
                    }

            if evt_type and evt_type not in {"agent.thought.delta", "context.updated"}:
                recent_activities.append(
                    {
                        "event_type": evt_type,
                        "summary": summary[:240],
                        "tool_name": tool_name or None,
                        "turn_id": act.get("turn_id"),
                    }
                )

        # Check pending ToolPermissionBroker requests on disk or in activities
        pending_permissions: list[dict[str, Any]] = []
        for root in self._candidate_workspace_roots(watch.user_id, watch.target_conversation_id, conv):
            for req in self._scan_pending_permissions_in_root(root, watch.target_conversation_id):
                if not any(r.get("request_id") == req.get("request_id") for r in pending_permissions):
                    pending_permissions.append(req)

        is_turn_live = turn_state in {"running", "starting", "queued"}
        is_waiting = conv_state == "waiting_user" or turn_state == "waiting_user"
        is_in_turn_ask = (
            is_turn_live
            and (in_turn_waiting or open_in_turn_questions is not None)
            and not has_pending_answer_in_queue
        )
        pending_block: dict[str, Any] | None = None
        if pending_permissions:
            pending_block = {
                "kind": "tool_permission",
                "request": pending_permissions[-1],
                "all_requests": pending_permissions,
            }
        elif is_waiting and latest_plan_approval is not None:
            pending_block = {
                "kind": "plan_approval",
                **latest_plan_approval,
            }
        elif is_in_turn_ask and (open_in_turn_questions or latest_questions):
            pending_block = {
                "kind": "ask_user",
                "questions": open_in_turn_questions or latest_questions,
                "in_turn": True,
            }
            if open_in_turn_seq:
                pending_block["question_seq"] = open_in_turn_seq
        elif is_in_turn_ask:
            pending_block = {
                "kind": "ask_user",
                "question": "A sessão aguarda sua resposta para prosseguir.",
                "in_turn": True,
            }
            if open_in_turn_seq:
                pending_block["question_seq"] = open_in_turn_seq
        elif is_waiting and latest_questions:
            pending_block = {
                "kind": "ask_user",
                "questions": latest_questions,
            }
        elif is_waiting and str(conv.get("permission_mode") or "") == "plan_mode":
            pending_block = {
                "kind": "plan_approval",
                "plan_path": latest_plan_approval.get("plan_path") if latest_plan_approval else None,
                "plan_summary": latest_plan_approval.get("plan_summary") if latest_plan_approval else None,
            }
        elif is_waiting:
            # Generic waiting_user prompt from assistant message
            messages = [m for m in (conv.get("messages") or ()) if isinstance(m, Mapping)]
            last_assistant = next(
                (m for m in reversed(messages) if str(m.get("role") or "") == "assistant"),
                None,
            )
            q_text = str(last_assistant.get("content") if last_assistant else "").strip()
            if q_text:
                pending_block = {
                    "kind": "ask_user",
                    "question": q_text[:1000],
                }

        if turn_state in _TERMINAL_TURN_STATES:
            pending_block = None
        effective_state = (
            "waiting_user"
            if (pending_block is not None and turn_state in {"running", "starting", "queued", "waiting_user"})
            else turn_state
        )

        conv_mode = str(conv.get("mode") or "code").strip().lower()
        perm_mode = str(
            conv.get("permission_mode") or ("accept_edits" if conv_mode == "code" else "ask_permissions")
        )
        candidate_roots = self._candidate_workspace_roots(watch.user_id, watch.target_conversation_id, conv)
        ws_path = str(candidate_roots[0]) if candidate_roots else None

        messages = [m for m in (conv.get("messages") or ()) if isinstance(m, Mapping)]
        last_assistant = next(
            (m for m in reversed(messages) if str(m.get("role") or "") == "assistant"),
            None,
        )
        raw_last_assistant_content = str(last_assistant.get("content") if last_assistant else "")
        final_excerpt = strip_residual_speak_tags(raw_last_assistant_content)[:1200]
        session_artifacts = (
            [
                cand
                for _, cand in self._extract_outgoing_file_candidates(
                    last_assistant or {},
                    raw_last_assistant_content,
                )
            ][:10]
            if effective_state in {"completed", "completed_with_caveats", "failed", "cancelled", "waiting_user"}
            else []
        )
        error_text = str((target_turn or {}).get("error") or (target_turn or {}).get("error_code") or "").strip() or None

        ui_locale = self._ui_locale_for(watch.user_id)
        snapshot: dict[str, Any] = {
            "conversation_id": watch.target_conversation_id,
            "target_conversation_id": watch.target_conversation_id,
            "turn_id": current_turn_id,
            "title": str(conv.get("title") or translate("discord.session", locale=ui_locale)),
            "mode": conv_mode,
            "state": effective_state,
            "project_id": conv.get("project_id"),
            "project_name": conv.get("project_name"),
            "workspace_path": ws_path,
            "provider": conv.get("provider"),
            "model_id": conv.get("model_id"),
            "permission_mode": perm_mode,
            "public_permission_mode": public_permission_mode(perm_mode),
            "todos": todos,
            "files_modified": files_modified,
            "verifications": verifications,
            "artifacts": session_artifacts,
            "recent_activities": recent_activities[-15:],
            "pending_block": pending_block,
            "error": error_text,
            "final_excerpt": final_excerpt,
        }

        return {
            "snapshot": snapshot,
            "turn_state": turn_state,
            "current_turn_id": current_turn_id,
            "max_activity_seq": max_seq,
            "target_turn_found": target_turn_found,
        }

    async def _ensure_stop_binding(
        self,
        *,
        watch: FriendSessionWatch,
        current_turn_id: str,
        channel_id: str,
    ) -> str | None:
        runner = self._runners.get(watch.user_id)
        if runner is not None and watch.watch_id in runner.stop_bindings_by_watch:
            existing_id = runner.stop_bindings_by_watch[watch.watch_id]
            existing = await asyncio.to_thread(self.discord_store.get_binding, existing_id)
            if existing is not None and not existing.is_consumed and not existing.is_expired(self._clock()):
                return existing.binding_id
            runner.stop_bindings_by_watch.pop(watch.watch_id, None)

        ui_locale = await asyncio.to_thread(self._ui_locale_for, watch.user_id)
        stop_label = "Parar sessão" if normalize_ui_locale(ui_locale) == "pt-BR" else "Stop session"
        binding = await asyncio.to_thread(
            self.discord_store.create_binding,
            watch.user_id,
            target_conversation_id=watch.target_conversation_id,
            target_turn_id=current_turn_id,
            action_kind="stop_session",
            payload={
                "label": stop_label,
                "watch_id": watch.watch_id,
            },
            discord_channel_id=channel_id,
            discord_message_id=watch.discord_progress_message_id,
        )
        if runner is not None:
            runner.stop_bindings_by_watch[watch.watch_id] = binding.binding_id
        return binding.binding_id

    async def _publish_decision_card(
        self,
        *,
        user_id: str,
        target_conversation_id: str,
        target_turn_id: str,
        session_title: str,
        pending_block: Mapping[str, Any],
        channel_id: str,
        rest_client: DiscordRestClient,
        raise_on_error: bool = False,
    ) -> str | None:
        ui_locale = await asyncio.to_thread(self._ui_locale_for, user_id)
        is_pt = normalize_ui_locale(ui_locale) == "pt-BR"
        block_kind = str(pending_block.get("kind") or "ask_user").strip().lower()
        bindings: list[DiscordInteractionBinding] = []

        if block_kind == "tool_permission":
            req = pending_block.get("request") if isinstance(pending_block.get("request"), Mapping) else {}
            req_id = str(req.get("request_id") or "").strip()
            ws_root = str(req.get("_workspace_root") or "").strip() or None
            for decision, label, style in (
                ("allow_once", translate("discord.button.allow_once", locale=ui_locale), 1),
                ("allow_always", "Sempre permitir" if is_pt else "Always allow", 3),
                ("deny", translate("discord.button.deny", locale=ui_locale), 4),
            ):
                b = await asyncio.to_thread(
                    self.discord_store.create_binding,
                    user_id,
                    target_conversation_id=target_conversation_id,
                    target_turn_id=target_turn_id,
                    action_kind="tool_permission",
                    payload={
                        "decision": decision,
                        "label": label,
                        "style": style,
                        "request_id": req_id,
                        "workspace_root": ws_root,
                    },
                    discord_channel_id=channel_id,
                )
                bindings.append(b)

        elif block_kind in {"plan_approval", "plan_decision"}:
            for decision, label, style in (
                ("approve", translate("discord.button.approve", locale=ui_locale), 3),
                ("revise", "Pedir ajustes" if is_pt else "Request changes", 2),
                ("reject", translate("discord.button.reject", locale=ui_locale), 4),
            ):
                b = await asyncio.to_thread(
                    self.discord_store.create_binding,
                    user_id,
                    target_conversation_id=target_conversation_id,
                    target_turn_id=target_turn_id,
                    action_kind="plan_decision",
                    payload={
                        "decision": decision,
                        "label": label,
                        "style": style,
                    },
                    discord_channel_id=channel_id,
                )
                bindings.append(b)

        else:
            # ask_user
            is_in_turn = bool(pending_block.get("in_turn"))
            questions = pending_block.get("questions")
            valid_questions: list[dict[str, Any]] = (
                [dict(q) for q in questions if isinstance(q, Mapping)]
                if isinstance(questions, Sequence) and not isinstance(questions, (str, bytes))
                else []
            )

            def _normalize_opts(raw_opts: Any) -> list[dict[str, str]]:
                if not isinstance(raw_opts, Sequence) or isinstance(raw_opts, (str, bytes)):
                    return []
                out: list[dict[str, str]] = []
                seen_vals: set[str] = set()
                for idx, opt in enumerate(raw_opts[:25]):
                    if isinstance(opt, Mapping):
                        lbl = str(opt.get("label") or opt.get("value") or opt.get("id") or f"Opção {idx + 1}").strip()
                        val = str(opt.get("value") or lbl).strip()
                        fallback_id = str(opt.get("id") or f"opt_{idx + 1}").strip()
                        desc = str(opt.get("description") or "").strip()
                    else:
                        lbl = str(opt).strip() or f"Opção {idx + 1}"
                        val = lbl
                        fallback_id = f"opt_{idx + 1}"
                        desc = ""
                    clean_val = val[:100] if val else fallback_id[:100]
                    if clean_val in seen_vals or not clean_val:
                        clean_val = fallback_id[:100] if fallback_id[:100] not in seen_vals else f"opt_{idx + 1}"
                    seen_vals.add(clean_val)
                    entry: dict[str, str] = {"label": lbl, "value": clean_val, "description": desc}
                    if isinstance(opt, Mapping) and opt.get("id"):
                        entry["id"] = str(opt["id"]).strip()
                    out.append(entry)
                return out

            if len(valid_questions) >= 2:
                capped_questions = valid_questions[:5]
                prompt_meta = {
                    "kind": "ask_user",
                    "title": session_title,
                    "conversation_id": target_conversation_id,
                    "questions": capped_questions,
                }
                for q_idx, q_item in enumerate(capped_questions):
                    q_header = str(q_item.get("header") or f"Pergunta {q_idx + 1}").strip()
                    q_prompt = str(q_item.get("question") or q_header).strip()
                    q_multi = (
                        str(q_item.get("mode") or "").strip().lower() == "checkbox"
                        or bool(q_item.get("multiSelect") or q_item.get("multi_select"))
                    )
                    q_opts = _normalize_opts(q_item.get("options"))
                    if not q_opts:
                        q_opts = [
                            {"label": "Sim / Prosseguir", "value": "Sim, pode prosseguir.", "description": ""},
                            {"label": "Não / Pausar", "value": "Não, aguarde novas instruções.", "description": ""},
                        ]
                    b = await asyncio.to_thread(
                        self.discord_store.create_binding,
                        user_id,
                        target_conversation_id=target_conversation_id,
                        target_turn_id=target_turn_id,
                        action_kind="ask_user",
                        payload={
                            "question_select": True,
                            "question_index": q_idx,
                            "question_count": len(capped_questions),
                            "header": q_header,
                            "question": q_prompt,
                            "label": q_header,
                            "multi_select": q_multi,
                            "options": q_opts,
                            "in_turn": is_in_turn,
                            "prompt_meta": prompt_meta,
                        },
                        discord_channel_id=channel_id,
                    )
                    bindings.append(b)
            else:
                first_q: Mapping[str, Any] = valid_questions[0] if valid_questions else pending_block
                q_header = str(first_q.get("header") or pending_block.get("header") or "Pergunta").strip()
                q_prompt = str(
                    first_q.get("question")
                    or pending_block.get("question")
                    or pending_block.get("summary")
                    or q_header
                ).strip()
                q_multi = (
                    str(first_q.get("mode") or "").strip().lower() == "checkbox"
                    or bool(first_q.get("multiSelect") or first_q.get("multi_select"))
                    or bool(pending_block.get("multiSelect") or pending_block.get("multi_select"))
                )
                raw_options = first_q.get("options") if isinstance(first_q, Mapping) else None
                if raw_options is None and isinstance(pending_block.get("options"), Sequence):
                    raw_options = pending_block.get("options")
                normalized_opts = _normalize_opts(raw_options)

                if len(normalized_opts) >= 6 or (q_multi and normalized_opts):
                    b = await asyncio.to_thread(
                        self.discord_store.create_binding,
                        user_id,
                        target_conversation_id=target_conversation_id,
                        target_turn_id=target_turn_id,
                        action_kind="ask_user",
                        payload={
                            "label": "Selecionar opção",
                            "header": q_header,
                            "question": q_prompt,
                            "multi_select": q_multi,
                            "question_select": True,
                            "options": normalized_opts,
                            "in_turn": is_in_turn,
                        },
                        discord_channel_id=channel_id,
                    )
                    bindings.append(b)
                elif normalized_opts:
                    for idx, opt in enumerate(normalized_opts[:5]):
                        lbl = opt["label"]
                        val = opt["value"]
                        desc = opt["description"]
                        b = await asyncio.to_thread(
                            self.discord_store.create_binding,
                            user_id,
                            target_conversation_id=target_conversation_id,
                            target_turn_id=target_turn_id,
                            action_kind="ask_user",
                            payload={
                                "label": lbl,
                                "answer": val,
                                "value": val,
                                "description": desc,
                                "header": q_header,
                                "question": q_prompt,
                                "in_turn": is_in_turn,
                                "style": 1 if idx == 0 else 2,
                            },
                            discord_channel_id=channel_id,
                        )
                        bindings.append(b)
                else:
                    for lbl, ans, style in (
                        ("Sim / Prosseguir", "Sim, pode prosseguir.", 3),
                        ("Não / Pausar", "Não, aguarde novas instruções.", 2),
                    ):
                        b = await asyncio.to_thread(
                            self.discord_store.create_binding,
                            user_id,
                            target_conversation_id=target_conversation_id,
                            target_turn_id=target_turn_id,
                            action_kind="ask_user",
                            payload={
                                "label": lbl,
                                "answer": ans,
                                "value": ans,
                                "header": q_header,
                                "question": q_prompt,
                                "in_turn": is_in_turn,
                                "style": style,
                            },
                            discord_channel_id=channel_id,
                        )
                        bindings.append(b)

        prompt_data = {
            **dict(pending_block),
            "title": session_title,
            "conversation_id": target_conversation_id,
        }
        embed, components = build_decision_card(prompt_data, bindings, locale=ui_locale)
        adapter = self._channel_adapter_for(rest_client)
        try:
            msg_id = (
                await adapter.publish_decision_card(
                    channel_id,
                    ChannelDecisionCard(embed=embed, components=components),
                )
                or ""
            )
        except Exception:
            _LOGGER.warning("Could not send decision card to Discord channel %s", channel_id, exc_info=True)
            if raise_on_error:
                raise
            return None
        if msg_id and bindings:
            await asyncio.to_thread(
                self.discord_store.attach_binding_message,
                [b.binding_id for b in bindings],
                discord_channel_id=channel_id,
                discord_message_id=msg_id,
            )
        return msg_id or None

    async def _trigger_friend_wakeup(
        self,
        *,
        watch: FriendSessionWatch,
        snapshot: Mapping[str, Any],
        terminal_status: str,
        channel_id: str | None,
    ) -> None:
        user_id = watch.user_id
        rest_client = self._get_rest_client(user_id)
        digest = {
            "event": "session_terminal_wakeup",
            "watch_id": watch.watch_id,
            "conversation_id": watch.target_conversation_id,
            "turn_id": snapshot.get("turn_id") or watch.target_turn_id,
            "project": snapshot.get("project_name") or snapshot.get("project_id") or snapshot.get("workspace_path"),
            "title": snapshot.get("title"),
            "mode": snapshot.get("mode"),
            "provider": snapshot.get("provider"),
            "model_id": snapshot.get("model_id"),
            "permission_mode": snapshot.get("public_permission_mode") or snapshot.get("permission_mode"),
            "status": terminal_status,
            "files_modified": list(snapshot.get("files_modified") or ())[:20],
            "verifications": list(snapshot.get("verifications") or ())[:10],
            "artifacts": list(snapshot.get("artifacts") or ())[:10],
            "error": snapshot.get("error"),
            "final_excerpt": snapshot.get("final_excerpt"),
        }
        wakeup_prompt = (
            "[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\n"
            "A sessão que você estava acompanhando atingiu um estado final. "
            "Envie um resumo direto e objetivo para o usuário sobre o resultado "
            "(se houver imagens/arquivos em `artifacts`, mantenha a referência `![nome](workspace://...)` para entrega anexada):\n"
            f"```json\n{json.dumps(digest, ensure_ascii=False, indent=2)}\n```"
        )

        friend_lock = self._friend_lock_for(user_id)
        async with friend_lock:
            friend_conv = await asyncio.to_thread(self._ensure_friend_conversation_with_model, user_id)
            friend_cid = str(watch.friend_conversation_id or friend_conv["conversation_id"])
            provider = str(friend_conv["provider"])
            model_id = str(friend_conv["model_id"])

            await self._wait_for_active_friend_turns(
                user_id=user_id,
                friend_conversation_id=friend_cid,
                channel_id=channel_id,
                rest_client=rest_client,
            )

            receipt = await asyncio.to_thread(
                self._send_turn_to_conversation,
                user_id=user_id,
                conversation_id=friend_cid,
                message=wakeup_prompt,
                idempotency_key=f"discord:wakeup:{watch.watch_id}",
                provider=provider,
                model_id=model_id,
                code_mode="friend",
                live_mode=False,
            )

            done_conv = await self._await_turn_with_typing(
                user_id=user_id,
                conversation_id=friend_cid,
                turn_id=str(receipt.turn_id),
                channel_id=channel_id,
                rest_client=rest_client,
            )

            if rest_client is not None and channel_id:
                await self._deliver_friend_turn_response(
                    user_id=user_id,
                    friend_conversation_id=friend_cid,
                    turn_id=str(receipt.turn_id),
                    conversation_snapshot=done_conv,
                    channel_id=channel_id,
                    rest_client=rest_client,
                    extra_conversation_ids=(watch.target_conversation_id,),
                )


__all__ = [
    "DEFAULT_ATTACHMENT_ONLY_PROMPT",
    "DiscordBridgeService",
    "SessionWatchCoordinator",
]
