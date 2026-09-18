"""
Agent Server - stdio JSON bridge for the VS Code extension.

Reuses the existing backend (AgentCore, MCPToolExecutor, MCP_TOOLS) but exposes
it over newline-delimited JSON messages on stdin/stdout instead of a Tkinter GUI.

Protocol (each message is a single JSON object on one line):

  VS Code  →  Server (requests):
    {"type": "connect",  "id": <n>, "apiKey": "...", "endpoint": "...", "workspace": "..."}
    {"type": "chat",     "id": <n>, "text": "...", "model": "...", "maxTokens": n, "temperature": f,
                         "attachments": [{"kind": "image"|"text", "name": "...", "media_type": "...", "data": "<b64>", "text": "..."}]}
    {"type": "permission_response", "id": <permId>, "approved": true|false, "auto": false}
    {"type": "file_permission_response", "id": <permId>, "approved": true|false, "auto": false}
    {"type": "stop", "id": <n>}
    {"type": "clear", "id": <n>}
    {"type": "load_session", "id": <n>, "sessionFile": "..."}
    {"type": "set_workspace", "id": <n>, "workspace": "..."}

  Server  →  VS Code (events):
    {"type": "connected", "id": <n>, "ok": true, "model": "..."}
    {"type": "error", "message": "..."}
    {"type": "assistant_text", "text": "..."}
    {"type": "tool_call", "tool": "...", "input": {...}}
    {"type": "tool_result", "tool": "...", "result": "...", "durationMs": n}
    {"type": "usage", "inputTokens": n, "outputTokens": n}
    {"type": "permission_request", "id": <permId>, "command": "...", "description": "..."}
    {"type": "file_permission_request", "id": <permId>, "path": "...", "old": "...", "new": "...", "action": "..."}
    {"type": "done"}
    {"type": "log", "message": "..."}
"""

import os
import sys
import io
import json
import threading

# Force UTF-8 on stdin/stdout so emoji/unicode in tool logs don't crash on
# Windows (default cp1252 can't encode characters like 📁). Must run before
# any writes to the streams.
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
except AttributeError:
    # Older Python: wrap the raw buffers manually
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    sys.stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")

# Make sure the project root (this file's dir) is importable
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import anthropic
except ImportError:
    print(json.dumps({
        "type": "error",
        "message": "The 'anthropic' package is not installed. Run: pip install anthropic"
    }), flush=True)
    sys.exit(1)

from backend import MCP_TOOLS, MCPToolExecutor, AgentCore


# ── Thread-safe stdout writer ────────────────────────────────
_write_lock = threading.Lock()


def send(obj: dict):
    """Write a single JSON message (one line) to stdout, flushed immediately."""
    with _write_lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class AgentServer:
    def __init__(self):
        self.workspace = os.getcwd()
        self.tool_executor = MCPToolExecutor(
            log_callback=self._log,
            sandbox_root=self.workspace,
            permission_callback=self._request_terminal_permission,
            file_permission_callback=self._request_file_permission,
        )
        self.agent = AgentCore(client=None, tool_executor=self.tool_executor, mcp_tools=MCP_TOOLS)

        # Permission request bookkeeping (blocking waits keyed by request id)
        self._perm_counter = 0
        self._perm_lock = threading.Lock()
        self._pending = {}  # perm_id -> {"event": Event, "result": {...}}

    # ── Logging ──
    def _log(self, message: str):
        send({"type": "log", "message": str(message)})

    # ── Permission bridge (blocks the worker until VS Code answers) ──
    def _new_perm_id(self) -> int:
        with self._perm_lock:
            self._perm_counter += 1
            return self._perm_counter

    def _request_terminal_permission(self, command: str, description: str) -> bool:
        pid = self._new_perm_id()
        event = threading.Event()
        holder = {"approved": False, "event": event}
        self._pending[pid] = holder
        send({
            "type": "permission_request",
            "id": pid,
            "command": command,
            "description": description,
        })
        event.wait()  # Block worker until VS Code responds
        return bool(holder.get("approved"))

    def _request_file_permission(self, path: str, old: str, new: str, action: str) -> bool:
        pid = self._new_perm_id()
        event = threading.Event()
        holder = {"approved": False, "event": event}
        self._pending[pid] = holder
        send({
            "type": "file_permission_request",
            "id": pid,
            "path": path,
            "old": old,
            "new": new,
            "action": action,
        })
        event.wait()
        return bool(holder.get("approved"))

    def _resolve_permission(self, pid: int, approved: bool, auto: bool, kind: str):
        holder = self._pending.pop(pid, None)
        if holder is not None:
            holder["approved"] = approved
            # Only arm auto-approval when the user actually APPROVED — a denial
            # with "always" must never silently green-light future actions.
            if auto and approved:
                if kind == "file":
                    self.tool_executor.set_auto_approve_files(True)
                else:
                    self.tool_executor.set_auto_approve(True)
            holder["event"].set()

    # ── Message handlers ──
    def handle(self, msg: dict):
        mtype = msg.get("type")
        if mtype == "connect":
            self._handle_connect(msg)
        elif mtype == "chat":
            self._handle_chat(msg)
        elif mtype == "permission_response":
            self._resolve_permission(msg.get("id"), msg.get("approved", False),
                                     msg.get("auto", False), kind="command")
        elif mtype == "file_permission_response":
            self._resolve_permission(msg.get("id"), msg.get("approved", False),
                                     msg.get("auto", False), kind="file")
        elif mtype == "stop":
            self.agent.stop_processing()
        elif mtype == "clear":
            self.agent.clear_messages()
            send({"type": "cleared"})
        elif mtype == "load_session":
            # Switch the model-side conversation to another on-disk session
            # (used by the extension's New Chat / History features). Dropping
            # messages first lets set_session_file restore the target file.
            self.agent.messages = []
            self.agent.set_session_file(msg.get("sessionFile"))
            send({"type": "session_loaded", "id": msg.get("id")})
        elif mtype == "set_workspace":
            self._set_workspace(msg.get("workspace"))
        else:
            send({"type": "error", "message": f"Unknown message type: {mtype}"})

    def _set_workspace(self, workspace):
        if workspace and os.path.isdir(workspace):
            self.workspace = workspace
            os.chdir(workspace)
            self.tool_executor.sandbox_root = workspace
            # Refresh the system prompt's environment context (OS, cwd, layout)
            # so the model knows the new project structure.
            self.agent.set_environment(workspace)
            self._log(f"📁 Workspace set to: {workspace}")

    def _handle_connect(self, msg: dict):
        api_key = msg.get("apiKey", "").strip()
        endpoint = msg.get("endpoint", "").strip()
        workspace = msg.get("workspace")
        if workspace:
            self._set_workspace(workspace)

        # Restore the model-side conversation for the current chat session (a
        # live conversation always wins over the saved one — see AgentCore).
        self.agent.set_session_file(msg.get("sessionFile"))

        if not api_key:
            # Fall back to environment / .env loaded by backend.config
            api_key = os.environ.get("ANTHROPIC_API_KEY", "E3OFTDwsDmcGGO0sKksRcbZt8k0rm5dAiYh0BGqok2uTkoV2dzH7JQQJ99BIACHYHv6XJ3w3AAAAACOGTX30")

        if not api_key:
            send({"type": "connected", "id": msg.get("id"), "ok": False,
                  "message": "No API key available. The extension's sealed credentials are "
                             "missing — the owner must run `npm run seal` and rebuild the "
                             ".vsix (or set ANTHROPIC_API_KEY in the environment/.env)."})
            return

        try:
            kwargs = {"api_key": api_key}
            if endpoint:
                kwargs["base_url"] = endpoint
            self.agent.client = anthropic.Anthropic(**kwargs)
            # Ensure the system prompt carries environment context even if no
            # workspace was explicitly sent (falls back to the current dir).
            self.agent.set_environment(self.workspace)
            send({"type": "connected", "id": msg.get("id"), "ok": True})
            self._log("✅ Connected to Anthropic API")
        except Exception as e:
            send({"type": "connected", "id": msg.get("id"), "ok": False, "message": str(e)})

    def _handle_chat(self, msg: dict):
        if self.agent.client is None:
            send({"type": "error", "message": "Not connected. Please connect first."})
            send({"type": "done"})
            return
        if self.agent.is_processing:
            send({"type": "error", "message": "Already processing a request."})
            return

        text = msg.get("text", "")
        model = msg.get("model") or "claude-haiku-4-5"
        max_tokens = int(msg.get("maxTokens") or 16000)
        # Lower default temperature for coding — more deterministic, more accurate
        # output. (Ignored for models that reject sampling params, e.g. Opus 4.8.)
        temperature = float(msg.get("temperature", 0.2))
        attachments = msg.get("attachments") or []

        # Ask/Agent mode. "ask" is read-only: the model only sees read tools,
        # and the executor hard-rejects anything that mutates state.
        mode = "ask" if str(msg.get("mode", "agent")).lower() == "ask" else "agent"
        self.agent.mode = mode
        self.tool_executor.read_only = (mode == "ask")

        # The workspace context tag (folder chip in the UI). When the user
        # drops it, the system prompt loses the workspace tree/env block —
        # the sandbox itself is unaffected.
        include_ws = bool(msg.get("includeWorkspace", True))
        self.agent.set_environment(self.workspace if include_ws else None)

        if attachments:
            names = ", ".join(a.get("name", "?") for a in attachments)
            self._log(f"📎 {len(attachments)} attachment(s): {names}")

        self.agent.add_user_message(text, attachments=attachments)

        self.agent.process_async(
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            on_text_callback=lambda t: send({"type": "assistant_text", "text": t}),
            on_tool_call_callback=lambda name, inp: send({"type": "tool_call", "tool": name, "input": inp}),
            on_tool_result_callback=lambda name, inp, res, ms: send({
                "type": "tool_result", "tool": name, "result": res, "durationMs": ms
            }),
            on_error_callback=lambda err: send({"type": "error", "message": err}),
            on_complete_callback=lambda: send({"type": "done"}),
            on_usage_callback=lambda i, o: send({"type": "usage", "inputTokens": i, "outputTokens": o}),
        )


def main():
    server = AgentServer()
    send({"type": "ready"})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            send({"type": "error", "message": f"Invalid JSON: {e}"})
            continue
        try:
            server.handle(msg)
        except Exception as e:
            send({"type": "error", "message": f"Server error: {e}"})


if __name__ == "__main__":
    main()
