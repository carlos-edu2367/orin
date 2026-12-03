"""Blind secret filling via CDP (Accessibility tree + DOM.focus + Input.insertText) and R-20 cross-process masking (R-42 / Etapa 3.13)."""
from __future__ import annotations

import hmac
import http.server
import json
import logging
import re
import secrets
import socketserver
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

_LOGGER = logging.getLogger(__name__)

# Canonical prompt instruction from OpenBot computer-control reference (lines 123-124).
SECRET_FIELD_BY_REF = (
    "Give the ref of the field from your most recent snapshot and the snapshotId it came from. "
    "Do not click or type into the field first: the value goes into the field that ref names, "
    "and clicking a password field hands that step to the person instead."
)

# Matches Playwright aria snapshot lines such as:
#   - textbox "Password" [ref=e12]
#   - textbox "Email" [active] [ref=e4]:
#   - combobox [ref=e7]
_SNAPSHOT_LINE_RE = re.compile(
    r'^\s*-\s+(?P<role>[A-Za-z][A-Za-z0-9_-]*)(?:\s+"(?P<name>(?:\\.|[^"\\])*)")?[^\n]*?\[ref=(?P<ref>[^\]]+)\]'
)


class SecretFillError(RuntimeError):
    """Raised when a blind secret fill fails closed (stale snapshot, missing ref, CDP error)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)


@dataclass(frozen=True, slots=True)
class SnapshotRefTarget:
    ref: str
    role: str
    name: str
    nth: int


@dataclass(frozen=True, slots=True)
class SnapshotRecord:
    snapshot_id: str
    refs: Mapping[str, SnapshotRefTarget]
    active_target_id: str | None = None


def parse_snapshot_refs(snapshot_text: str) -> dict[str, SnapshotRefTarget]:
    """Parse Playwright ARIA snapshot lines into ``ref -> (role, name, nth)``."""
    counts: dict[tuple[str, str], int] = {}
    out: dict[str, SnapshotRefTarget] = {}
    for line in str(snapshot_text or "").splitlines():
        match = _SNAPSHOT_LINE_RE.match(line)
        if not match:
            continue
        role = match.group("role").strip().lower()
        raw_name = match.group("name") or ""
        name = raw_name.replace('\\"', '"').replace("\\\\", "\\")
        ref = match.group("ref").strip()
        if not ref:
            continue
        key = (role, name)
        nth = counts.get(key, 0)
        counts[key] = nth + 1
        out[ref] = SnapshotRefTarget(ref=ref, role=role, name=name, nth=nth)
    return out


def fetch_active_cdp_page_target(cdp_port: int, *, timeout: float = 1.5) -> str | None:
    """Query ``http://127.0.0.1:<cdp_port>/json`` and return the active ``type == 'page'`` target id."""
    if not cdp_port or int(cdp_port) <= 0:
        return None
    url = f"http://127.0.0.1:{int(cdp_port)}/json"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - strictly loopback
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    for entry in data:
        if isinstance(entry, Mapping) and str(entry.get("type") or "").lower() == "page":
            tid = str(entry.get("id") or "").strip()
            if tid:
                return tid
    return None


class SessionSecretMasker:
    """In-memory per-session R-20 secret masker living inside the worker process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._secrets: list[str] = []

    def register(self, secret_value: str) -> None:
        value = str(secret_value or "")
        if not value:
            return
        with self._lock:
            if value not in self._secrets:
                self._secrets.append(value)
                # Longest first so partial substrings do not split a longer secret
                self._secrets.sort(key=len, reverse=True)

    def mask(self, text: str) -> str:
        raw = str(text or "")
        if not raw:
            return raw
        with self._lock:
            candidates = list(self._secrets)
        out = raw
        for secret in candidates:
            if secret in out:
                out = out.replace(secret, "[REDACTED]")
            if len(secret) >= 4:
                quoted = urllib.parse.quote(secret, safe="")
                if quoted != secret and quoted in out:
                    out = out.replace(quoted, "[REDACTED]")
        return out

    def clear(self) -> None:
        with self._lock:
            self._secrets.clear()

    def count(self) -> int:
        with self._lock:
            return len(self._secrets)


class BrowserSnapshotRegistry:
    """Tracks snapshots, ref maps, active target ids and R-20 secret maskers per conversation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq: dict[str, int] = {}
        self._latest: dict[str, str] = {}
        self._records: dict[tuple[str, str], SnapshotRecord] = {}
        self._maskers: dict[str, SessionSecretMasker] = {}

    def masker_for(self, conversation_id: str) -> SessionSecretMasker:
        cid = str(conversation_id or "default")
        with self._lock:
            masker = self._maskers.get(cid)
            if masker is None:
                masker = SessionSecretMasker()
                self._maskers[cid] = masker
            return masker

    def record_snapshot(
        self,
        conversation_id: str,
        snapshot_text: str,
        *,
        active_target_id: str | None = None,
        cdp_port: int | None = None,
    ) -> SnapshotRecord:
        cid = str(conversation_id or "default")
        refs = parse_snapshot_refs(snapshot_text)
        target_id = active_target_id or (fetch_active_cdp_page_target(cdp_port) if cdp_port else None)
        with self._lock:
            seq = self._seq.get(cid, 0) + 1
            self._seq[cid] = seq
            snapshot_id = f"snap_{seq}"
            record = SnapshotRecord(snapshot_id=snapshot_id, refs=refs, active_target_id=target_id)
            self._records[(cid, snapshot_id)] = record
            self._latest[cid] = snapshot_id
            return record

    def latest_snapshot_id(self, conversation_id: str) -> str | None:
        with self._lock:
            return self._latest.get(str(conversation_id or "default"))

    def get_snapshot(self, conversation_id: str, snapshot_id: str) -> SnapshotRecord | None:
        with self._lock:
            return self._records.get((str(conversation_id or "default"), str(snapshot_id)))

    def clear_conversation(self, conversation_id: str) -> None:
        cid = str(conversation_id or "default")
        with self._lock:
            self._latest.pop(cid, None)
            self._seq.pop(cid, None)
            for key in [k for k in self._records if k[0] == cid]:
                self._records.pop(key, None)
            masker = self._maskers.pop(cid, None)
            if masker is not None:
                masker.clear()


def _extract_ax_str(field: Any) -> str:
    if isinstance(field, Mapping):
        val = field.get("value")
        return "" if val is None else str(val)
    return "" if field is None else str(field)


def find_backend_dom_node_id(
    ax_nodes: list[Mapping[str, Any]],
    target: SnapshotRefTarget,
) -> int:
    """Resolve ``(role, name, nth)`` against ``Accessibility.getFullAXTree`` nodes.

    Fails closed with ``REF_NOT_FOUND`` when no unique matching node exists or
    ``backendDOMNodeId`` is absent. Never relies on ``[aria-ref]`` DOM attributes.
    """
    matches: list[int] = []
    want_role = target.role.strip().lower()
    want_name = target.name
    for node in ax_nodes:
        if not isinstance(node, Mapping):
            continue
        if node.get("ignored") is True:
            continue
        node_role = _extract_ax_str(node.get("role")).strip().lower()
        node_name = _extract_ax_str(node.get("name"))
        if node_role == want_role and node_name == want_name:
            backend_id = node.get("backendDOMNodeId")
            if isinstance(backend_id, int) and backend_id > 0:
                matches.append(backend_id)
    if target.nth < 0 or target.nth >= len(matches):
        raise SecretFillError(
            "REF_NOT_FOUND",
            f"Campo ref={target.ref!r} ({target.role!r} {target.name!r}, nth={target.nth}) não encontrado na AXTree.",
        )
    return matches[target.nth]


CdpCommandCaller = Callable[[str | None, str, dict[str, Any]], dict[str, Any]]


def _default_cdp_ws_caller(cdp_port: int) -> CdpCommandCaller:
    """Minimal synchronous CDP JSON-RPC caller over loopback WebSocket."""

    def _call(target_id: str | None, method: str, params: dict[str, Any]) -> dict[str, Any]:
        # Resolve webSocketDebuggerUrl from /json on loopback
        ws_url: str | None = None
        with urllib.request.urlopen(f"http://127.0.0.1:{int(cdp_port)}/json", timeout=3.0) as resp:  # noqa: S310
            entries = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, Mapping):
                    continue
                if target_id and str(entry.get("id") or "") == target_id:
                    ws_url = str(entry.get("webSocketDebuggerUrl") or "")
                    break
            if not ws_url:
                for entry in entries:
                    if isinstance(entry, Mapping) and str(entry.get("type") or "").lower() == "page":
                        ws_url = str(entry.get("webSocketDebuggerUrl") or "")
                        break
        if not ws_url:
            raise SecretFillError("CDP_UNAVAILABLE", "Nenhuma aba CDP ativa encontrada.")
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception as exc:  # pragma: no cover
            raise SecretFillError("CDP_UNAVAILABLE", f"Cliente WebSocket indisponível: {exc}") from exc
        with ws_connect(ws_url, open_timeout=5.0, close_timeout=2.0) as ws:
            ws.send(json.dumps({"id": 1, "method": method, "params": params}))
            while True:
                raw = ws.recv(timeout=5.0)
                msg = json.loads(raw)
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise SecretFillError("CDP_ERROR", str(msg["error"]))
                    result = msg.get("result")
                    return dict(result) if isinstance(result, Mapping) else {}

    return _call


class SecretFiller:
    """Blindly injects a user-supplied secret into a CDP field without exposing it to the LLM or JS."""

    def __init__(
        self,
        *,
        registry: BrowserSnapshotRegistry,
        cdp_port: int | None = None,
        cdp_caller: CdpCommandCaller | None = None,
    ) -> None:
        self._registry = registry
        self._cdp_port = cdp_port
        self._cdp_caller = cdp_caller

    def _caller(self) -> CdpCommandCaller:
        if self._cdp_caller is not None:
            return self._cdp_caller
        if not self._cdp_port:
            raise SecretFillError("CDP_UNAVAILABLE", "Porta CDP não configurada.")
        return _default_cdp_ws_caller(self._cdp_port)

    def fill_secret(
        self,
        *,
        conversation_id: str,
        snapshot_id: str,
        field_ref: str,
        secret_value: str,
    ) -> dict[str, Any]:
        latest = self._registry.latest_snapshot_id(conversation_id)
        if not latest or str(snapshot_id) != latest:
            raise SecretFillError(
                "STALE_SNAPSHOT",
                f"Snapshot desatualizado ({snapshot_id!r}; atual={latest!r}). Capture um novo browser_snapshot.",
            )
        record = self._registry.get_snapshot(conversation_id, snapshot_id)
        if record is None:
            raise SecretFillError("STALE_SNAPSHOT", "Snapshot não encontrado na sessão ativa.")
        target = record.refs.get(str(field_ref).strip())
        if target is None:
            raise SecretFillError("REF_NOT_FOUND", f"Referência {field_ref!r} inexistente no snapshot {snapshot_id!r}.")

        caller = self._caller()
        ax_response = caller(record.active_target_id, "Accessibility.getFullAXTree", {})
        nodes = ax_response.get("nodes") if isinstance(ax_response, Mapping) else None
        if not isinstance(nodes, list):
            raise SecretFillError("REF_NOT_FOUND", "AXTree vazia ou inválida.")
        backend_node_id = find_backend_dom_node_id(nodes, target)

        # Register in the worker's in-memory R-20 masker BEFORE typing so any subsequent output is masked.
        self._registry.masker_for(conversation_id).register(secret_value)

        # Focus via DOM.focus and inject via Input.insertText — NEVER interpolate secret_value into JS.
        caller(record.active_target_id, "DOM.focus", {"backendNodeId": backend_node_id})
        caller(record.active_target_id, "Input.insertText", {"text": secret_value})

        ending = f"•••{secret_value[-2:]}" if len(secret_value) >= 8 else None
        return {
            "ok": True,
            "snapshot_id": snapshot_id,
            "field_ref": field_ref,
            "backend_dom_node_id": backend_node_id,
            "secret_ending": ending,
        }


class _ThreadedLoopbackHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class WorkerControlServer:
    """Loopback HTTP server in the worker process receiving cross-process blind secrets (DT-06)."""

    def __init__(
        self,
        *,
        conversation_id: str,
        user_id: str,
        secret_filler: SecretFiller,
        handoff_store: Any | None = None,
        control_token: str | None = None,
    ) -> None:
        self._conversation_id = str(conversation_id)
        self._user_id = str(user_id)
        self._filler = secret_filler
        self._handoff_store = handoff_store
        self._control_token = control_token or secrets.token_urlsafe(32)
        self._server: _ThreadedLoopbackHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0

    @property
    def port(self) -> int:
        return self._port

    @property
    def control_token(self) -> str:
        return self._control_token

    def start(self) -> int:
        if self._server is not None and self._port > 0:
            return self._port
        owner = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # Never log anything from the secret control channel.
                return None

            def _send_json(self, code: int, payload: Mapping[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/secret":
                    self._send_json(404, {"error": "not_found"})
                    return
                provided = str(self.headers.get("X-Orin-Control-Token") or "")
                if not hmac.compare_digest(provided, owner._control_token):
                    self._send_json(403, {"error": "forbidden"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                    if length <= 0 or length > 65_536:
                        self._send_json(400, {"error": "invalid_length"})
                        return
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                request_id = str(body.get("request_id") or "").strip() or None
                field_ref = str(body.get("field_ref") or "").strip()
                snapshot_id = str(body.get("snapshot_id") or "").strip()
                secret_value = str(body.get("secret_value") or "")
                if not field_ref or not snapshot_id or not secret_value:
                    self._send_json(422, {"error": "missing_fields"})
                    return
                # R4-B04: check handoff status right before CDP injection so a concurrent turn
                # cancellation / expiration NEVER injects a secret after closing.
                if owner._handoff_store is not None and request_id:
                    current_req = owner._handoff_store.get_request(request_id, user_id=owner._user_id)
                    if current_req is None or str(current_req.get("status") or "") != "submitting":
                        actual_status = str((current_req or {}).get("status") or "cancelled")
                        self._send_json(
                            409,
                            {
                                "ok": False,
                                "error": "HANDOFF_CLOSED_DURING_SUBMIT",
                                "status": actual_status,
                                "message": "A solicitação foi encerrada antes do preenchimento no navegador.",
                            },
                        )
                        return
                try:
                    result = owner._filler.fill_secret(
                        conversation_id=owner._conversation_id,
                        snapshot_id=snapshot_id,
                        field_ref=field_ref,
                        secret_value=secret_value,
                    )
                except SecretFillError as exc:
                    safe_msg = str(exc.message or "Falha ao preencher o segredo no navegador.")
                    if secret_value:
                        safe_msg = safe_msg.replace(secret_value, "[REDACTED]")
                    self._send_json(409, {"error": exc.code, "message": safe_msg[:200]})
                    return
                except Exception:  # noqa: BLE001
                    # B-08: NEVER return or log raw CDP exception messages (may contain secret_value).
                    self._send_json(
                        500,
                        {
                            "error": "SECRET_FILL_FAILED",
                            "message": "Falha interna ao preencher o segredo no navegador.",
                        },
                    )
                    return
                # The authoritative submitting -> completed conditional UPDATE lives in the API route
                # POST /browser/control/secret so rowcount == 1 is the single source of truth (R4-B04).
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "status": "filled",
                        "secret_ending": result.get("secret_ending"),
                    },
                )

        server = _ThreadedLoopbackHTTPServer(("127.0.0.1", 0), _Handler)
        self._server = server
        self._port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="orin-worker-secret-control",
            daemon=True,
        )
        self._thread.start()
        return self._port

    def stop(self) -> None:
        server = self._server
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
            self._server = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._port = 0


__all__ = [
    "BrowserSnapshotRegistry",
    "CdpCommandCaller",
    "SECRET_FIELD_BY_REF",
    "SecretFillError",
    "SecretFiller",
    "SessionSecretMasker",
    "SnapshotRecord",
    "SnapshotRefTarget",
    "WorkerControlServer",
    "fetch_active_cdp_page_target",
    "find_backend_dom_node_id",
    "parse_snapshot_refs",
]
