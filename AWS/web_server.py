"""Loopback-only web host for the AWS Bedrock coding agent UI."""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import re
import threading
import uuid
import webbrowser
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

try:  # Package import (tests / `python -m AWS.web_server`).
    from .backend import (
        AgentCore,
        BedrockConverseClient,
        BedrockCredentials,
        DEFAULT_AWS_REGION,
        DEFAULT_BEDROCK_MODEL,
        MCP_TOOLS,
        MCPToolExecutor,
        MODEL_OPTIONS,
        SecureCredentialStore,
        create_bedrock_client,
        discover_model_options,
    )
except ImportError:  # Script import (`python AWS/web_server.py`).
    from backend import (  # type: ignore
        AgentCore,
        BedrockConverseClient,
        BedrockCredentials,
        DEFAULT_AWS_REGION,
        DEFAULT_BEDROCK_MODEL,
        MCP_TOOLS,
        MCPToolExecutor,
        MODEL_OPTIONS,
        SecureCredentialStore,
        create_bedrock_client,
        discover_model_options,
    )


APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
SESSION_DIR = APP_DIR / ".data" / "sessions"
CREDENTIAL_STORE = SecureCredentialStore(APP_DIR / ".data" / "credentials.dpapi")

MAX_TEXT_CHARS = 400 * 1024
MAX_IMAGE_BASE64_CHARS = 6 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_CHARS = 16 * 1024 * 1024
MAX_ATTACHMENTS = 20
MAX_MESSAGE_CHARS = 200 * 1024
PERMISSION_TIMEOUT_SECONDS = 300
PROTOCOL_VERSION = 6

# ── Build identity ───────────────────────────────────────────────────────────
# A long-lived server keeps serving whatever it imported at startup, so editing
# backend/*.py has no effect until restart. PROTOCOL_VERSION only catches that
# when the wire format changes; an ordinary bug fix leaves the version equal and
# the stale process indistinguishable from a current one. Fingerprinting the
# source at import and re-reading it on demand makes "the fix is on disk but not
# in this process" visible instead of costing a debugging session.
_SOURCE_PATTERNS = ("web_server.py", "backend/*.py", "static/*")


def _source_fingerprint() -> str:
    """Cheap content-independent stamp of the files this process serves."""
    digest = hashlib.sha256()
    for pattern in _SOURCE_PATTERNS:
        for path in sorted(APP_DIR.glob(pattern)):
            if not path.is_file():
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            digest.update(path.name.encode("utf-8", "replace"))
            digest.update(f"{int(info.st_mtime)}:{info.st_size};".encode("ascii"))
    return digest.hexdigest()[:12]


RUNNING_BUILD = _source_fingerprint()


def build_status() -> Dict[str, Any]:
    """Compare the running build against what is currently on disk."""
    on_disk = _source_fingerprint()
    return {
        "build": RUNNING_BUILD,
        "diskBuild": on_disk,
        "stale": on_disk != RUNNING_BUILD,
    }


def _line_change_counts(old: str, new: str) -> tuple[int, int]:
    """Return Git-style added and removed line counts for two text snapshots."""
    before = str(old or "").splitlines()
    after = str(new or "").splitlines()
    additions = 0
    deletions = 0
    for tag, before_start, before_end, after_start, after_end in SequenceMatcher(
        None, before, after
    ).get_opcodes():
        if tag in {"replace", "delete"}:
            deletions += before_end - before_start
        if tag in {"replace", "insert"}:
            additions += after_end - after_start
    return additions, deletions


def _safe_session_id(raw: str) -> str:
    """Accept UUID-like browser IDs only, so session files cannot escape .data."""
    value = (raw or "").strip().lower()
    if re.fullmatch(r"[a-f0-9-]{32,36}", value):
        return value
    return str(uuid.uuid4())


def _validated_session_id(raw: str) -> str:
    """Validate an existing session identifier without silently replacing it."""
    value = (raw or "").strip().lower()
    if not re.fullmatch(r"[a-f0-9-]{32,36}", value):
        raise ValueError("Invalid chat session ID.")
    return value


def _hostname(value: str) -> str:
    try:
        return (urlsplit("//" + value).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback_host(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _same_local_origin(websocket: WebSocket) -> bool:
    """Reject browser cross-origin/DNS-rebinding access to the credential form."""
    host = websocket.headers.get("host", "")
    if not _is_loopback_host(_hostname(host)):
        return False
    origin = websocket.headers.get("origin")
    if not origin:  # Non-browser clients do not normally send Origin.
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return _is_loopback_host((parsed.hostname or "").lower()) and parsed.netloc.lower() == host.lower()


def _pick_workspace_directory(initial_directory: str) -> str:
    """Open the operating system's directory chooser for the local browser UI."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        root.update_idletasks()
        return filedialog.askdirectory(
            parent=root,
            title="Choose AI Coding Agent workspace",
            initialdir=initial_directory,
            mustexist=True,
        ) or ""
    finally:
        root.destroy()


def _validated_attachments(items: Any) -> List[Dict[str, str]]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > MAX_ATTACHMENTS:
        raise ValueError(f"A message can contain at most {MAX_ATTACHMENTS} attachments.")
    result: List[Dict[str, str]] = []
    total_chars = 0
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Invalid attachment payload.")
        kind = item.get("kind")
        name = str(item.get("name") or "attachment")[:260]
        if kind == "text":
            body = str(item.get("text") or "")
            if len(body) > MAX_TEXT_CHARS:
                raise ValueError(f'Text attachment "{name}" is larger than 400 KB.')
            total_chars += len(body)
            result.append({"kind": "text", "name": name, "text": body})
        elif kind == "image":
            data = str(item.get("data") or "")
            if len(data) > MAX_IMAGE_BASE64_CHARS:
                raise ValueError(f'Image attachment "{name}" is too large.')
            if not data:
                raise ValueError(f'Image attachment "{name}" is empty.')
            try:
                base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(f'Image attachment "{name}" is not valid base64.') from exc
            media_type = str(item.get("media_type") or "")
            if media_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
                raise ValueError(f'Unsupported image type for "{name}".')
            total_chars += len(data)
            result.append(
                {"kind": "image", "name": name, "data": data, "media_type": media_type}
            )
        else:
            raise ValueError(f'Unsupported attachment kind for "{name}".')
        if total_chars > MAX_TOTAL_ATTACHMENT_CHARS:
            raise ValueError("The combined attachments are too large (maximum 16 MB encoded).")
    return result


def _friendly_agent_error(error: Any, model: str) -> str:
    message = str(error)
    lowered = message.lower()
    if "provided model identifier is invalid" in lowered:
        return (
            f'Bedrock does not recognize the model ID "{model}". Select an ID '
            "returned by the Bedrock catalog, or paste the exact model/inference-profile "
            "ID shown in the AWS Bedrock console."
        )
    if "on-demand throughput" in lowered and "inference profile" in lowered:
        return (
            f'Bedrock model "{model}" requires an inference profile. Reconnect so '
            "the app can refresh the catalog, then select the entry marked "
            "\"(inference profile)\" instead of the foundation-model ID. Automatic "
            "resolution requires bedrock:ListInferenceProfiles permission."
        )
    if "explicit deny in a service control policy" in lowered:
        action = (
            "bedrock:InvokeModelWithResponseStream"
            if "invokemodelwithresponsestream" in lowered
            else "bedrock:InvokeModel"
        )
        return (
            f"AWS Organizations explicitly denies {action}. IAM model access cannot "
            "override an SCP; an Organizations administrator must remove or narrow it."
        )
    return message


class WebAgentSession:
    """One isolated AgentCore + tool sandbox for one browser tab/session."""

    def __init__(self, loop: asyncio.AbstractEventLoop, outbox: asyncio.Queue, session_id: str):
        self.loop = loop
        self.outbox = outbox
        self.session_id = session_id
        self.workspace = PROJECT_DIR.resolve()
        self.closed = False
        self._compacting = False
        self.agent_access = False
        self.client = None
        self.converse_client = None
        self.credentials = None
        self._model_options = list(MODEL_OPTIONS)
        self._permission_counter = 0
        self._permission_lock = threading.Lock()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._turn_file_changes: Dict[str, Dict[str, Any]] = {}

        self.tool_executor = MCPToolExecutor(
            log_callback=lambda message: self.emit({"type": "log", "message": str(message)}),
            sandbox_root=str(self.workspace),
            permission_callback=self._request_terminal_permission,
            file_permission_callback=self._request_file_permission,
            file_change_callback=self._report_file_change,
        )
        self.agent = AgentCore(
            client=None,
            tool_executor=self.tool_executor,
            mcp_tools=MCP_TOOLS,
        )
        session_file = SESSION_DIR / f"{session_id}.json"
        self.agent.set_session_file(str(session_file))
        self.agent.set_environment(str(self.workspace))

    def emit(self, payload: Dict[str, Any]) -> None:
        if self.closed:
            return

        def enqueue() -> None:
            if not self.closed:
                self.outbox.put_nowait(payload)

        self.loop.call_soon_threadsafe(enqueue)

    def _report_file_change(self, path: str, old: str, new: str, action: str) -> None:
        """Emit the net change from the start of this user turn for one file."""
        resolved = Path(path).resolve()
        key = str(resolved).casefold()
        action_name = str(action or "Edit")
        normalized_action = action_name.lower()
        state = self._turn_file_changes.get(key)
        if state is None:
            state = {
                "path": resolved,
                "before": str(old or ""),
                "beforeExists": not normalized_action.startswith("create"),
            }
            self._turn_file_changes[key] = state
        state["after"] = str(new or "")
        state["afterExists"] = not normalized_action.startswith("delete")
        state["action"] = action_name

        additions, deletions = _line_change_counts(state["before"], state["after"])
        changed = (
            state["before"] != state["after"]
            or state["beforeExists"] != state["afterExists"]
        )
        agent = getattr(self, "agent", None)
        if changed and agent is not None:
            agent.invalidate_environment_cache()
        try:
            display_path = str(resolved.relative_to(self.workspace)).replace("\\", "/")
        except ValueError:
            display_path = str(resolved).replace("\\", "/")
        self.emit(
            {
                "type": "file_changed",
                "path": display_path,
                "additions": additions,
                "deletions": deletions,
                "action": normalized_action,
                "changed": changed,
            }
        )

    def initial_state(self) -> Dict[str, Any]:
        return {
            "type": "ready",
            "protocolVersion": PROTOCOL_VERSION,
            "sessionId": self.session_id,
            "workspace": str(self.workspace),
            "region": DEFAULT_AWS_REGION,
            "model": DEFAULT_BEDROCK_MODEL,
            "models": MODEL_OPTIONS,
            "historyRestored": bool(self.agent.messages),
            "agentAccess": self.agent_access,
            "context": self.agent.context_stats(),
            **build_status(),
        }

    def emit_context(self) -> None:
        self.emit({"type": "context", **self.agent.context_stats()})

    def set_workspace(self, value: str) -> None:
        if self.agent.is_busy or self._compacting:
            raise ValueError("Wait for the current operation before changing workspace.")
        candidate = Path(value or PROJECT_DIR).expanduser().resolve()
        if not candidate.is_dir():
            raise ValueError("Workspace must be an existing directory.")
        self.workspace = candidate
        self.tool_executor.sandbox_root = str(candidate)
        self.agent.set_environment(str(candidate))
        self.emit({"type": "workspace", "path": str(candidate)})

    def connect(self, message: Dict[str, Any]) -> None:
        if self.agent.is_busy or self._compacting:
            raise ValueError("Stop the current response before reconnecting.")
        credentials = BedrockCredentials.from_values(
            access_key=message.get("accessKey", ""),
            secret_key=message.get("secretKey", ""),
            region=message.get("region", ""),
        )
        workspace = message.get("workspace")
        if workspace:
            self.set_workspace(str(workspace))

        # Client construction is local and does not make a paid model request.
        # AWS validates the supplied credentials on the first chat request.
        client = create_bedrock_client(credentials)
        CREDENTIAL_STORE.save(credentials)
        self.client = client
        self.converse_client = None
        self.credentials = credentials
        self._model_options = list(MODEL_OPTIONS)
        self.agent.client = client
        self.emit(
            {
                "type": "connected",
                "region": credentials.region,
                "authMode": "saved access key",
                "restored": False,
            }
        )
        self._discover_models(credentials)

    def restore_saved_connection(self) -> None:
        """Reconnect from the current Windows user's DPAPI-encrypted key file."""
        try:
            credentials = CREDENTIAL_STORE.load()
            if credentials is None:
                return
            client = create_bedrock_client(credentials)
            self.client = client
            self.converse_client = None
            self.credentials = credentials
            self._model_options = list(MODEL_OPTIONS)
            self.agent.client = client
            self.emit(
                {
                    "type": "connected",
                    "region": credentials.region,
                    "authMode": "remembered access key",
                    "restored": True,
                }
            )
            self._discover_models(credentials)
        except Exception:
            self.emit(
                {
                    "type": "credential_restore_error",
                    "message": "Saved AWS keys could not be restored. Enter them again.",
                }
            )

    def _discover_models(self, credentials: BedrockCredentials) -> None:
        def run() -> None:
            try:
                discovered = discover_model_options(credentials)
            except Exception:
                return
            if self.closed or self.credentials != credentials:
                return
            merged = {item["id"]: item for item in MODEL_OPTIONS}
            merged.update({item["id"]: item for item in discovered})
            options = list(merged.values())
            self._model_options = options
            if self.converse_client is not None:
                self.converse_client.set_model_options(options)
            self.emit({"type": "models", "models": options})

        threading.Thread(target=run, daemon=True).start()

    def forget_credentials(self) -> None:
        if self.agent.is_busy or self._compacting:
            raise ValueError("Stop the current response before forgetting credentials.")
        CREDENTIAL_STORE.clear()
        self.agent.client = None
        self.client = None
        self.converse_client = None
        self.credentials = None
        self.emit({"type": "credentials_forgotten"})

    def start_chat(self, message: Dict[str, Any]) -> None:
        if self.credentials is None:
            raise ValueError("Connect to AWS Bedrock first.")
        if self.agent.is_busy or self._compacting:
            raise ValueError("The agent is already processing a request.")

        text = str(message.get("text") or "")
        if len(text) > MAX_MESSAGE_CHARS:
            raise ValueError("The message is too large.")
        attachments = _validated_attachments(message.get("attachments"))
        if not text.strip() and not attachments:
            raise ValueError("Enter a message or attach a file.")

        model = str(message.get("model") or DEFAULT_BEDROCK_MODEL).strip()
        if not model or len(model) > 256:
            raise ValueError("Enter a valid Bedrock model or inference profile ID.")
        try:
            max_tokens = min(64000, max(1, int(message.get("maxTokens") or 16000)))
            temperature = min(1.0, max(0.0, float(message.get("temperature", 0.2))))
        except (TypeError, ValueError) as exc:
            raise ValueError("Max tokens or temperature is invalid.") from exc

        self._select_model_client(model)

        mode = "ask" if str(message.get("mode", "agent")).lower() == "ask" else "agent"
        self.agent.mode = mode
        self.tool_executor.read_only = mode == "ask"
        if mode == "ask" and self.agent_access:
            self._set_agent_access(False)
        self.agent.set_environment(str(self.workspace))
        self._turn_file_changes = {}
        self.agent.add_user_message(text, attachments=attachments)
        self.emit_context()

        self.agent.process_async(
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            on_text_callback=lambda value: self.emit(
                {"type": "assistant", "text": str(value), "final": True}
            ),
            on_intermediate_text_callback=lambda value: self.emit(
                {"type": "assistant", "text": str(value), "final": False}
            ),
            on_tool_call_callback=lambda name, value: self.emit(
                {"type": "tool_call", "tool": name, "input": value}
            ),
            on_tool_result_callback=lambda name, value, result, elapsed: self.emit(
                {
                    "type": "tool_result",
                    "tool": name,
                    "input": value,
                    "result": str(result),
                    "durationMs": elapsed,
                }
            ),
            on_error_callback=lambda error: self.emit(
                {"type": "error", "message": _friendly_agent_error(error, model)}
            ),
            on_complete_callback=self._chat_complete,
            on_usage_callback=lambda incoming, outgoing, cache_read, cache_write: self.emit(
                {
                    "type": "usage",
                    "inputTokens": incoming,
                    "outputTokens": outgoing,
                    "cacheReadTokens": cache_read,
                    "cacheWriteTokens": cache_write,
                }
            ),
            on_compaction_callback=lambda result: self.emit(
                {"type": "compacted", "automatic": True, **result}
            ),
            on_stream_callback=lambda value, turn: self.emit(
                {"type": "assistant_delta", "text": str(value), "turn": turn}
            ),
            on_model_status_callback=lambda phase, turn: self.emit(
                {"type": "model_status", "phase": phase, "turn": turn}
            ),
        )

    def _select_model_client(self, model: str) -> None:
        if "anthropic." in model.lower():
            self.agent.client = self.client
            return
        if self.converse_client is None:
            self.converse_client = BedrockConverseClient(
                self.credentials,
                log=lambda value: self.emit({"type": "log", "message": str(value)}),
                model_options=self._model_options,
            )
        self.agent.client = self.converse_client

    def _chat_complete(self) -> None:
        self.emit_context()
        self.emit({"type": "done"})

    def compact(self, message: Dict[str, Any]) -> None:
        """Compact saved model context without removing the visible transcript."""
        if self.credentials is None:
            raise ValueError("Connect to AWS Bedrock before compacting context.")
        if self.agent.is_busy or self._compacting:
            raise ValueError("Wait for the current operation before compacting context.")
        model = str(message.get("model") or DEFAULT_BEDROCK_MODEL).strip()
        if not model or len(model) > 256:
            raise ValueError("Enter a valid Bedrock model or inference profile ID.")
        self._select_model_client(model)
        self._compacting = True
        self.agent.is_compacting = True
        self.emit({"type": "compaction_started"})

        def run() -> None:
            try:
                result = self.agent.compact_history(model, force=True)
                if any(
                    result.get(key)
                    for key in (
                        "inputTokens", "outputTokens",
                        "cacheReadTokens", "cacheWriteTokens",
                    )
                ):
                    self.emit(
                        {
                            "type": "usage",
                            "inputTokens": result.get("inputTokens", 0),
                            "outputTokens": result.get("outputTokens", 0),
                            "cacheReadTokens": result.get("cacheReadTokens", 0),
                            "cacheWriteTokens": result.get("cacheWriteTokens", 0),
                        }
                    )
                self.emit({"type": "compacted", "automatic": False, **result})
                self.emit_context()
            except Exception as exc:
                self.emit(
                    {
                        "type": "compaction_failed",
                        "message": _friendly_agent_error(exc, model),
                    }
                )
            finally:
                self._compacting = False
                self.agent.is_compacting = False

        threading.Thread(target=run, daemon=True).start()

    def _set_agent_access(self, enabled: bool) -> None:
        self.agent_access = bool(enabled)
        self.tool_executor.set_auto_approve(self.agent_access)
        self.tool_executor.set_auto_approve_files(self.agent_access)
        self.emit({"type": "agent_access", "enabled": self.agent_access})

    def set_agent_access(self, message: Dict[str, Any]) -> None:
        """Toggle session-scoped terminal and file-change auto-approval."""
        if self.agent.is_busy or self._compacting:
            raise ValueError("Wait for the current operation before changing agent access.")
        enabled = bool(message.get("enabled"))
        mode = str(message.get("mode") or "agent").lower()
        if enabled and mode != "agent":
            raise ValueError("Terminal and edit access can only be enabled in Agent mode.")
        self._set_agent_access(enabled)

    def _new_permission(self, payload: Dict[str, Any]) -> bool:
        with self._permission_lock:
            self._permission_counter += 1
            permission_id = self._permission_counter
            holder = {"event": threading.Event(), "approved": False}
            self._pending[permission_id] = holder
        payload.update({"id": permission_id})
        self.emit(payload)
        holder["event"].wait(PERMISSION_TIMEOUT_SECONDS)
        with self._permission_lock:
            self._pending.pop(permission_id, None)
        return bool(holder["approved"])

    def _request_terminal_permission(self, command: str, description: str) -> bool:
        return self._new_permission(
            {
                "type": "permission_request",
                "command": command,
                "description": description,
            }
        )

    def _request_file_permission(self, path: str, old: str, new: str, action: str) -> bool:
        return self._new_permission(
            {
                "type": "file_permission_request",
                "path": path,
                "old": old,
                "new": new,
                "action": action,
            }
        )

    def resolve_permission(self, message: Dict[str, Any], *, file_action: bool) -> None:
        try:
            permission_id = int(message.get("id"))
        except (TypeError, ValueError):
            return
        with self._permission_lock:
            holder = self._pending.get(permission_id)
        if holder is None:
            return
        approved = bool(message.get("approved"))
        holder["approved"] = approved
        if approved and bool(message.get("auto")):
            if file_action:
                self.tool_executor.set_auto_approve_files(True)
            else:
                self.tool_executor.set_auto_approve(True)
        holder["event"].set()

    def clear(self) -> None:
        if self.agent.is_busy or self._compacting:
            raise ValueError("Stop the current response before clearing the conversation.")
        self.agent.clear_messages()
        self.emit({"type": "cleared"})
        self.emit_context()

    def delete_session(self, session_id: str) -> None:
        """Delete one explicitly selected saved model-context file."""
        if self.agent.is_busy or self._compacting:
            raise ValueError("Wait for the current operation before deleting a chat.")
        target_id = _validated_session_id(session_id)
        target = SESSION_DIR / f"{target_id}.json"
        expected_parent = SESSION_DIR.resolve()
        if target.resolve(strict=False).parent != expected_parent:
            raise ValueError("Invalid chat session path.")

        if target_id == self.session_id:
            self.agent.clear_messages()
        else:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ValueError("The saved chat could not be deleted.") from exc
        self.emit({"type": "session_deleted", "sessionId": target_id})

    def stop(self) -> None:
        was_busy = self.agent.is_busy
        self.agent.stop_processing()
        with self._permission_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for holder in pending:
            holder["approved"] = False
            holder["event"].set()
        # A busy worker emits `done` from _chat_complete only after its model
        # call/tool process and session save have actually finished. Emitting
        # here used to enable Send early and corrupt history with two workers.
        if not was_busy:
            self.emit({"type": "done"})

    def close(self) -> None:
        self.closed = True
        self.agent.stop_processing()
        self.agent.is_compacting = False
        self.agent.client = None
        self.client = None
        self.converse_client = None
        self.credentials = None
        with self._permission_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for holder in pending:
            holder["approved"] = False
            holder["event"].set()


app = FastAPI(
    title="AI Coding Agent - AWS Bedrock",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def secure_local_responses(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'"
    )
    return response


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


@app.get("/health", include_in_schema=False)
async def health():
    return JSONResponse({"ok": True, "provider": "aws-bedrock", **build_status()})


async def _send_events(websocket: WebSocket, outbox: asyncio.Queue) -> None:
    while True:
        await websocket.send_json(await outbox.get())


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    if not _same_local_origin(websocket):
        await websocket.close(code=1008, reason="Local same-origin access only")
        return

    await websocket.accept()
    outbox: asyncio.Queue = asyncio.Queue()
    session_id = _safe_session_id(websocket.query_params.get("session_id", ""))
    session = WebAgentSession(asyncio.get_running_loop(), outbox, session_id)
    sender = asyncio.create_task(_send_events(websocket, outbox))
    session.emit(session.initial_state())
    session.restore_saved_connection()

    try:
        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                session.emit({"type": "error", "message": "Invalid request."})
                continue
            message_type = message.get("type")
            try:
                if message_type == "connect":
                    session.connect(message)
                elif message_type == "chat":
                    session.start_chat(message)
                elif message_type == "stop":
                    session.stop()
                elif message_type == "clear":
                    session.clear()
                elif message_type == "compact":
                    session.compact(message)
                elif message_type == "delete_session":
                    session.delete_session(str(message.get("sessionId") or ""))
                elif message_type == "set_agent_access":
                    session.set_agent_access(message)
                elif message_type == "forget_credentials":
                    session.forget_credentials()
                elif message_type == "set_workspace":
                    session.set_workspace(str(message.get("workspace") or ""))
                elif message_type == "pick_workspace":
                    session.emit({"type": "workspace_picker", "open": True})
                    selected = ""
                    try:
                        selected = await asyncio.to_thread(
                            _pick_workspace_directory,
                            str(session.workspace),
                        )
                        if selected:
                            session.set_workspace(selected)
                    finally:
                        session.emit(
                            {
                                "type": "workspace_picker",
                                "open": False,
                                "cancelled": not bool(selected),
                            }
                        )
                elif message_type == "permission_response":
                    session.resolve_permission(message, file_action=False)
                elif message_type == "file_permission_response":
                    session.resolve_permission(message, file_action=True)
                else:
                    raise ValueError("Unknown request type.")
            except ValueError as exc:
                session.emit({"type": "error", "message": str(exc)})
            except Exception:
                # Avoid reflecting request data (which can include credentials).
                session.emit(
                    {"type": "error", "message": "The request could not be completed."}
                )
    except (WebSocketDisconnect, json.JSONDecodeError):
        pass
    finally:
        session.close()
        sender.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the AWS Bedrock agent UI on localhost.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser tab.")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")


if __name__ == "__main__":
    main()
