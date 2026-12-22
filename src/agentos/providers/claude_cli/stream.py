from __future__ import annotations

import json
from typing import Any, Mapping
from uuid import uuid4

from agentos import fast_json
from agentos.providers.cli_adapter import (
    CliEvent,
    CliEventKind,
    CliInit,
    CliResult,
    CliUsage,
    RateLimitState,
    StreamUsage,
)


def _parse_block_index(event: Mapping[str, Any]) -> int | None:
    if "index" not in event:
        return 0
    raw = event.get("index")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return None


class StreamJsonParser:
    """Line-by-line parser for `claude -p --output-format stream-json --verbose --include-partial-messages`."""

    def __init__(self) -> None:
        self.init: CliInit | None = None
        self.result: CliResult | None = None
        self.rate_limit: RateLimitState | None = None
        self.stop_reason: str | None = None
        self._current_message_id: str | None = None
        self._seen_usage_message_ids: set[str] = set()
        # Messages streamed with --include-partial-messages: their `assistant` packets repeat the message_start
        # usage (output_tokens ~1); the final output only comes in message_delta, so USAGE waits for it.
        self._deferred_usage_msgs: set[str] = set()
        self._invented_start_id: str | None = None
        self._pending_tools: dict[int, dict[str, Any]] = {}
        self._emitted_tool_end_ids: set[str] = set()
        self._msg_tool_ids_by_seq: dict[str, list[str]] = {}
        self._msg_usage_raw: dict[str, dict[str, Any]] = {}
        self._latest_usage_raw: dict[str, Any] = {}
        self._saw_stream_text_msgs: set[str] = set()
        self._saw_stream_thinking_msgs: set[str] = set()
        self.synthetic_error_text: str | None = None
        self._synthetic_error_msg_ids: set[str] = set()
        # `command_lifecycle` packets: the CLI reports what it does with each user message that carries a uuid.
        self.reports_user_messages: bool = False
        self.settled_user_messages: set[str] = set()

    @staticmethod
    def _is_synthetic_error_packet(
        packet: Mapping[str, Any],
        msg: Mapping[str, Any] | None = None,
    ) -> bool:
        if packet.get("isApiErrorMessage") is True:
            return True
        if isinstance(msg, Mapping):
            if str(msg.get("model") or "") == "<synthetic>":
                return True
            if msg.get("isApiErrorMessage") is True:
                return True
        return False

    def _record_synthetic_error_text(self, text: str) -> None:
        if not text:
            return
        if self.synthetic_error_text is None:
            self.synthetic_error_text = text
        else:
            self.synthetic_error_text += text

    def latest_usage(self) -> CliUsage:
        if self.result is not None:
            return self.result.usage
        return CliUsage.from_raw(self._latest_usage_raw)

    def flush_pending(self) -> list[CliEvent]:
        events: list[CliEvent] = []
        for pending_idx in list(self._pending_tools.keys()):
            events.extend(self._flush_pending_tool(pending_idx, {}))
        events.extend(self._drain_deferred_usage())
        return events

    def _usage_event(self, msg_id: str, raw: Mapping[str, Any]) -> CliEvent:
        self._seen_usage_message_ids.add(msg_id)
        self._deferred_usage_msgs.discard(msg_id)
        return CliEvent(
            kind=CliEventKind.USAGE,
            message_id=msg_id,
            usage=CliUsage.from_raw(self._msg_usage_raw.get(msg_id, {})),
            raw=raw,
        )

    def _drain_deferred_usage(
        self,
        raw: Mapping[str, Any] | None = None,
        *,
        skip_zero: bool = False,
    ) -> list[CliEvent]:
        """Usage of streamed messages that never got a message_delta (the stream ended early): bill what is known."""
        drained: list[CliEvent] = []
        for msg_id in sorted(self._deferred_usage_msgs):
            if msg_id in self._seen_usage_message_ids or msg_id in self._synthetic_error_msg_ids:
                continue
            usage = CliUsage.from_raw(self._msg_usage_raw.get(msg_id, {}))
            if skip_zero and usage.context_tokens == 0 and usage.output_tokens == 0:
                self._deferred_usage_msgs.discard(msg_id)
                continue
            drained.append(self._usage_event(msg_id, raw or {}))
        return drained

    def _flush_pending_tool(self, index: int, raw: Mapping[str, Any]) -> list[CliEvent]:
        entry = self._pending_tools.pop(index, None)
        if not entry:
            return []
        call_id = str(entry.get("id") or f"call_{uuid4().hex[:12]}")
        if call_id in self._emitted_tool_end_ids:
            return []
        raw_name = str(entry.get("name") or "")
        json_parts: list[str] = entry.get("json_parts") or []
        parsed_input: Mapping[str, Any] = {}
        if json_parts:
            joined = "".join(json_parts).strip()
            try:
                candidate = fast_json.loads(joined)
                if isinstance(candidate, Mapping):
                    parsed_input = dict(candidate)
            except json.JSONDecodeError:
                parsed_input = {}
        elif isinstance(entry.get("input"), Mapping):
            parsed_input = dict(entry["input"])

        self._emitted_tool_end_ids.add(call_id)
        return [
            CliEvent(
                kind=CliEventKind.TOOL_USE_END,
                index=index,
                tool_use_id=call_id,
                tool_name=raw_name,
                tool_input=parsed_input,
                message_id=entry.get("message_id"),
                raw=raw,
            )
        ]

    def feed_line(self, line: str) -> list[CliEvent]:
        stripped = (line or "").strip()
        if not stripped:
            return []
        try:
            packet = fast_json.loads(stripped)
        except json.JSONDecodeError:
            return []
        if not isinstance(packet, Mapping):
            return []

        pkt_type = str(packet.get("type") or "")
        events: list[CliEvent] = []

        if pkt_type == "system":
            subtype = str(packet.get("subtype") or "")
            if subtype == "init":
                mcp_map: dict[str, str] = {}
                raw_servers = packet.get("mcp_servers")
                if isinstance(raw_servers, list):
                    for srv in raw_servers:
                        if isinstance(srv, Mapping):
                            s_name = str(srv.get("name") or "").strip()
                            s_status = str(srv.get("status") or "").strip()
                            if s_name:
                                mcp_map[s_name] = s_status
                elif isinstance(raw_servers, Mapping):
                    for k, v in raw_servers.items():
                        mcp_map[str(k)] = str(v)

                raw_tools = packet.get("tools")
                tools_tuple = (
                    tuple(str(t) for t in raw_tools if isinstance(t, str))
                    if isinstance(raw_tools, list)
                    else ()
                )
                raw_api_key_src = packet.get("apiKeySource")
                # Fail closed: an init without apiKeySource is not proof of the subscription.
                api_key_source = str(raw_api_key_src or "").strip() or "missing"
                self.init = CliInit(
                    session_id=str(packet.get("session_id") or ""),
                    model=str(packet.get("model") or ""),
                    api_key_source=api_key_source,
                    mcp_servers=mcp_map,
                    tools=tools_tuple,
                )
                events.append(CliEvent(kind=CliEventKind.INIT, raw=packet))
            elif subtype == "compact_boundary":
                events.append(CliEvent(kind=CliEventKind.COMPACT_BOUNDARY, raw=packet))
            return events

        if pkt_type == "command_lifecycle":
            self.reports_user_messages = True
            message_uuid = str(packet.get("command_uuid") or "")
            # "queued" is the only state in which the model has not seen the message yet.
            if message_uuid and str(packet.get("state") or "") != "queued":
                self.settled_user_messages.add(message_uuid)
            return events

        if pkt_type == "rate_limit_event":
            info = packet.get("rate_limit_info")
            if isinstance(info, Mapping):
                self.rate_limit = RateLimitState.from_info(info)
            events.append(CliEvent(kind=CliEventKind.RATE_LIMIT, raw=packet))
            return events

        if pkt_type == "error":
            err_obj = packet.get("error")
            err_msg = (
                str(err_obj.get("message") or err_obj.get("type") or "")
                if isinstance(err_obj, Mapping)
                else str(err_obj or packet.get("message") or "Claude CLI error")
            )
            events.append(
                CliEvent(
                    kind=CliEventKind.ERROR,
                    text=err_msg or "Claude CLI error",
                    raw=packet,
                )
            )
            return events

        if pkt_type == "stream_event":
            event = packet.get("event")
            if not isinstance(event, Mapping):
                return events
            ev_type = str(event.get("type") or "")
            if ev_type == "error":
                err_obj = event.get("error")
                err_msg = (
                    str(err_obj.get("message") or err_obj.get("type") or "")
                    if isinstance(err_obj, Mapping)
                    else str(err_obj or "Claude stream error")
                )
                events.append(
                    CliEvent(
                        kind=CliEventKind.ERROR,
                        text=err_msg or "Claude stream error",
                        raw=packet,
                    )
                )
                return events

            if ev_type == "message_start":
                msg_obj = event.get("message")
                if isinstance(msg_obj, Mapping):
                    real_id = str(msg_obj.get("id") or "").strip()
                    msg_id = real_id or f"msg_{uuid4().hex[:8]}"
                    # An invented id is replaced by the first real one an assistant packet carries.
                    self._invented_start_id = None if real_id else msg_id
                    self._current_message_id = msg_id
                    if self._is_synthetic_error_packet(packet, msg_obj):
                        self._synthetic_error_msg_ids.add(msg_id)
                        return events
                    if isinstance(msg_obj.get("usage"), Mapping):
                        bucket = self._msg_usage_raw.setdefault(msg_id, {})
                        bucket.update(msg_obj["usage"])
                        self._latest_usage_raw.update(msg_obj["usage"])
                    if msg_id not in self._seen_usage_message_ids:
                        self._deferred_usage_msgs.add(msg_id)
                return events

            if ev_type == "message_delta":
                if isinstance(event.get("usage"), Mapping):
                    bucket = self._msg_usage_raw.setdefault(
                        self._current_message_id or "_anon", {}
                    )
                    bucket.update(event["usage"])
                    self._latest_usage_raw.update(event["usage"])
                delta_mid = self._current_message_id or ""
                if delta_mid in self._deferred_usage_msgs and delta_mid not in self._seen_usage_message_ids:
                    events.append(self._usage_event(delta_mid, packet))
                delta_obj = event.get("delta")
                if isinstance(delta_obj, Mapping) and delta_obj.get("stop_reason"):
                    self.stop_reason = str(delta_obj["stop_reason"])
                elif event.get("stop_reason"):
                    self.stop_reason = str(event["stop_reason"])
                return events

            if ev_type == "content_block_start":
                idx = _parse_block_index(event)
                if idx is None:
                    return events
                block = event.get("content_block")
                if isinstance(block, Mapping):
                    b_type = str(block.get("type") or "")
                    if b_type == "tool_use":
                        call_id = str(block.get("id") or f"call_{uuid4().hex[:12]}")
                        tool_name = str(block.get("name") or "")
                        msg_key = self._current_message_id or "_anon"
                        self._msg_tool_ids_by_seq.setdefault(msg_key, []).append(call_id)
                        self._pending_tools[idx] = {
                            "id": call_id,
                            "name": tool_name,
                            "input": block.get("input")
                            if isinstance(block.get("input"), Mapping)
                            else {},
                            "json_parts": [],
                            "message_id": self._current_message_id,
                        }
                        events.append(
                            CliEvent(
                                kind=CliEventKind.TOOL_USE_START,
                                index=idx,
                                tool_use_id=call_id,
                                tool_name=tool_name,
                                message_id=self._current_message_id,
                                raw=packet,
                            )
                        )
                    elif b_type == "thinking":
                        initial_thinking = str(block.get("thinking") or "")
                        if initial_thinking:
                            if self._current_message_id:
                                self._saw_stream_thinking_msgs.add(
                                    self._current_message_id
                                )
                            events.append(
                                CliEvent(
                                    kind=CliEventKind.THINKING_DELTA,
                                    text=initial_thinking,
                                    index=idx,
                                    message_id=self._current_message_id,
                                    raw=packet,
                                )
                            )
                return events

            if ev_type == "content_block_delta":
                idx = _parse_block_index(event)
                if idx is None:
                    return events
                delta = event.get("delta")
                if not isinstance(delta, Mapping):
                    return events
                d_type = str(delta.get("type") or "")
                if d_type == "thinking_delta":
                    thinking_piece = str(delta.get("thinking") or "")
                    if thinking_piece and self._current_message_id:
                        self._saw_stream_thinking_msgs.add(self._current_message_id)
                    events.append(
                        CliEvent(
                            kind=CliEventKind.THINKING_DELTA,
                            text=thinking_piece,
                            index=idx,
                            message_id=self._current_message_id,
                            raw=packet,
                        )
                    )
                elif d_type == "signature_delta":
                    sig_piece = str(delta.get("signature") or "")
                    if sig_piece:
                        events.append(
                            CliEvent(
                                kind=CliEventKind.THINKING_SIGNATURE,
                                text=sig_piece,
                                index=idx,
                                message_id=self._current_message_id,
                                raw=packet,
                            )
                        )
                elif d_type == "text_delta":
                    text_piece = str(delta.get("text") or "")
                    if text_piece:
                        if (
                            self._current_message_id in self._synthetic_error_msg_ids
                            or self._is_synthetic_error_packet(packet)
                        ):
                            self._record_synthetic_error_text(text_piece)
                            return events
                        if self._current_message_id:
                            self._saw_stream_text_msgs.add(self._current_message_id)
                        events.append(
                            CliEvent(
                                kind=CliEventKind.TEXT_DELTA,
                                text=text_piece,
                                index=idx,
                                message_id=self._current_message_id,
                                raw=packet,
                            )
                        )
                elif d_type == "input_json_delta":
                    partial_json = str(delta.get("partial_json") or "")
                    pending = self._pending_tools.get(idx)
                    if pending is not None and partial_json:
                        pending["json_parts"].append(partial_json)
                        events.append(
                            CliEvent(
                                kind=CliEventKind.TOOL_INPUT_DELTA,
                                text=partial_json,
                                index=idx,
                                tool_use_id=pending.get("id"),
                                tool_name=pending.get("name"),
                                message_id=pending.get("message_id"),
                                raw=packet,
                            )
                        )
                return events

            if ev_type == "content_block_stop":
                idx = _parse_block_index(event)
                if idx is None:
                    return events
                if idx in self._pending_tools:
                    events.extend(self._flush_pending_tool(idx, packet))
                return events

            return events

        if pkt_type == "assistant":
            for pending_idx in list(self._pending_tools.keys()):
                events.extend(self._flush_pending_tool(pending_idx, packet))
            msg = packet.get("message")
            if not isinstance(msg, Mapping):
                return events
            msg_id = str(msg.get("id") or self._current_message_id or f"msg_{uuid4().hex[:8]}")
            invented = self._invented_start_id
            if invented and invented != msg_id and msg.get("id"):
                # Same message: move what message_start recorded under the invented id to the real one.
                self._invented_start_id = None
                moved = self._msg_usage_raw.pop(invented, {})
                self._msg_usage_raw.setdefault(msg_id, {}).update({k: v for k, v in moved.items() if k not in self._msg_usage_raw.get(msg_id, {})})
                if invented in self._seen_usage_message_ids:
                    # Already billed under the invented id (message_delta came first): never bill it again.
                    self._seen_usage_message_ids.add(msg_id)
                elif invented in self._deferred_usage_msgs:
                    self._deferred_usage_msgs.discard(invented)
                    if msg_id not in self._seen_usage_message_ids:
                        self._deferred_usage_msgs.add(msg_id)
            self._current_message_id = msg_id
            is_synthetic_error = (
                self._is_synthetic_error_packet(packet, msg)
                or msg_id in self._synthetic_error_msg_ids
            )
            if is_synthetic_error:
                self._synthetic_error_msg_ids.add(msg_id)
                self._deferred_usage_msgs.discard(msg_id)
            bucket = self._msg_usage_raw.setdefault(msg_id, {})
            if isinstance(msg.get("usage"), Mapping):
                bucket.update(msg["usage"])
                self._latest_usage_raw.update(msg["usage"])
            if msg.get("stop_reason"):
                self.stop_reason = str(msg["stop_reason"])
            cli_usage = CliUsage.from_raw(bucket)

            had_stream_thinking = msg_id in self._saw_stream_thinking_msgs
            had_stream_text = msg_id in self._saw_stream_text_msgs
            recorded_tool_ids = list(self._msg_tool_ids_by_seq.get(msg_id, ()))
            tool_seq = 0

            content_list = msg.get("content")
            if is_synthetic_error:
                if self.synthetic_error_text is None and isinstance(content_list, list):
                    syn_parts = [
                        str(block.get("text") or "")
                        for block in content_list
                        if isinstance(block, Mapping)
                        and str(block.get("type") or "") == "text"
                        and str(block.get("text") or "")
                    ]
                    if syn_parts:
                        self._record_synthetic_error_text("".join(syn_parts))
                events.append(
                    CliEvent(
                        kind=CliEventKind.ASSISTANT_MESSAGE,
                        message_id=msg_id,
                        usage=cli_usage,
                        raw=packet,
                    )
                )
                return events

            if isinstance(content_list, list):
                for block in content_list:
                    if not isinstance(block, Mapping):
                        continue
                    b_type = str(block.get("type") or "")
                    if b_type == "thinking" and not had_stream_thinking:
                        thinking_text = str(block.get("thinking") or "")
                        if thinking_text:
                            self._saw_stream_thinking_msgs.add(msg_id)
                            events.append(
                                CliEvent(
                                    kind=CliEventKind.THINKING_DELTA,
                                    text=thinking_text,
                                    message_id=msg_id,
                                    raw=packet,
                                )
                            )
                    elif b_type == "text" and not had_stream_text:
                        raw_text = str(block.get("text") or "")
                        if raw_text:
                            self._saw_stream_text_msgs.add(msg_id)
                            events.append(
                                CliEvent(
                                    kind=CliEventKind.TEXT_DELTA,
                                    text=raw_text,
                                    message_id=msg_id,
                                    raw=packet,
                                )
                            )
                    elif b_type == "tool_use":
                        fallback_id = (
                            recorded_tool_ids[tool_seq]
                            if tool_seq < len(recorded_tool_ids)
                            else f"call_{uuid4().hex[:12]}"
                        )
                        tool_seq += 1
                        call_id = str(block.get("id") or fallback_id)
                        if call_id not in self._emitted_tool_end_ids:
                            tool_name = str(block.get("name") or "")
                            raw_input = (
                                dict(block["input"])
                                if isinstance(block.get("input"), Mapping)
                                else {}
                            )
                            self._emitted_tool_end_ids.add(call_id)
                            events.append(
                                CliEvent(
                                    kind=CliEventKind.TOOL_USE_START,
                                    tool_use_id=call_id,
                                    tool_name=tool_name,
                                    message_id=msg_id,
                                    raw=packet,
                                )
                            )
                            events.append(
                                CliEvent(
                                    kind=CliEventKind.TOOL_USE_END,
                                    tool_use_id=call_id,
                                    tool_name=tool_name,
                                    tool_input=raw_input,
                                    message_id=msg_id,
                                    raw=packet,
                                )
                            )

            if msg_id not in self._seen_usage_message_ids and msg_id not in self._deferred_usage_msgs and (
                bucket or isinstance(msg.get("usage"), Mapping)
            ):
                self._seen_usage_message_ids.add(msg_id)
                events.append(
                    CliEvent(
                        kind=CliEventKind.USAGE,
                        message_id=msg_id,
                        usage=cli_usage,
                        raw=packet,
                    )
                )

            events.append(
                CliEvent(
                    kind=CliEventKind.ASSISTANT_MESSAGE,
                    message_id=msg_id,
                    usage=cli_usage,
                    raw=packet,
                )
            )
            return events

        if pkt_type == "user":
            msg = packet.get("message")
            if isinstance(msg, Mapping):
                content_list = msg.get("content")
                if isinstance(content_list, list):
                    for block in content_list:
                        if (
                            isinstance(block, Mapping)
                            and block.get("type") == "tool_result"
                        ):
                            tool_use_id = str(block.get("tool_use_id") or "")
                            raw_content = block.get("content")
                            text_parts: list[str] = []
                            if isinstance(raw_content, str):
                                text_parts.append(raw_content)
                            elif isinstance(raw_content, list):
                                for part in raw_content:
                                    if isinstance(part, Mapping) and isinstance(
                                        part.get("text"), str
                                    ):
                                        text_parts.append(part["text"])
                            events.append(
                                CliEvent(
                                    kind=CliEventKind.TOOL_RESULT,
                                    tool_use_id=tool_use_id,
                                    text="\n".join(text_parts),
                                    raw=packet,
                                )
                            )
            return events

        if pkt_type == "result":
            for pending_idx in list(self._pending_tools.keys()):
                events.extend(self._flush_pending_tool(pending_idx, packet))
            subtype = str(packet.get("subtype") or "")
            is_error = packet.get("is_error") is True or subtype.startswith("error")
            events.extend(self._drain_deferred_usage(packet, skip_zero=is_error))
            result_text = str(
                packet.get("result")
                or packet.get("error")
                or ""
            )
            stop_reason = (
                str(packet["stop_reason"])
                if packet.get("stop_reason") is not None
                else self.stop_reason
            )
            if stop_reason is not None:
                self.stop_reason = stop_reason
            num_turns_raw = packet.get("num_turns")
            num_turns = (
                int(num_turns_raw)
                if isinstance(num_turns_raw, int) and not isinstance(num_turns_raw, bool)
                else 0
            )
            duration_raw = packet.get("duration_ms")
            duration_ms = (
                int(duration_raw)
                if isinstance(duration_raw, (int, float))
                and not isinstance(duration_raw, bool)
                else 0
            )
            api_status_raw = packet.get("api_error_status")
            api_error_status = (
                int(api_status_raw)
                if isinstance(api_status_raw, int)
                and not isinstance(api_status_raw, bool)
                else None
            )
            if isinstance(packet.get("usage"), Mapping):
                self._latest_usage_raw.update(packet["usage"])
            usage = CliUsage.from_raw(self._latest_usage_raw)
            model_usage: dict[str, CliUsage] = {}
            raw_model_usage = packet.get("modelUsage")
            if isinstance(raw_model_usage, Mapping):
                for m_id, m_val in raw_model_usage.items():
                    if isinstance(m_val, Mapping):
                        model_usage[str(m_id)] = CliUsage.from_raw(m_val)

            self.result = CliResult(
                subtype=subtype,
                is_error=is_error,
                result_text=result_text,
                stop_reason=stop_reason,
                num_turns=num_turns,
                duration_ms=duration_ms,
                session_id=str(packet.get("session_id") or ""),
                api_error_status=api_error_status,
                usage=usage,
                model_usage=model_usage,
            )
            events.append(
                CliEvent(
                    kind=CliEventKind.RESULT,
                    text=result_text,
                    usage=usage,
                    raw=packet,
                )
            )
            return events

        return events
