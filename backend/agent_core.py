"""
Agent Core - Manages AI agent message processing and tool execution
"""

import os
import json
import time
import platform
import datetime
import anthropic
import threading

from .tool_executor import READ_ONLY_TOOLS


SYSTEM_PROMPT = """You are an expert AI Coding Agent Assistant — similar to GitHub Copilot and Claude Code.

You have access to powerful tools that let you interact with the user's file system and terminal. Use them proactively to help the user.

## Your capabilities:
- **Read files** to understand existing code
- **Write/Edit files** to create or modify code
- **Run terminal commands** (shell, git, pip, npm, etc.)
- **Navigate directories** and search through codebases
- **Create/delete/move** files and directories
- **Auto-fix errors** by analyzing terminal output and fixing code
- **Read, write, and run VBA / Excel macros** (read_vba, import_vba_module, run_excel_macro)

## Guidelines:
1. When the user asks you to do something, USE YOUR TOOLS to actually do it — don't just describe what to do.
2. Read files before editing them so you understand the context.
3. After making changes, run commands to verify they work.
4. Explain what you're doing as you go.
5. If a task involves multiple steps, do them all sequentially.
6. For code changes, be precise — match the existing code style.
7. Always confirm destructive operations (delete, overwrite) by explaining what you'll do.
8. When asked to create a project, create all necessary files (config, source, etc.)

## EDITING DISCIPLINE - read this before writing any code:
- **Always `read_file` before you `edit_file`.** read_file output is line-numbered; use it to copy `old_text` verbatim, including exact indentation.
- **Prefer `edit_file` over `write_file`** for existing files. Only use `write_file` to create a new file or when a rewrite is genuinely simpler. Never rewrite a whole file just to change a few lines — that risks silently dropping unrelated code.
- **Make `old_text` unique.** Include 3–5 surrounding lines as an anchor. If edit_file reports multiple matches, add more context (or pass replace_all only when you truly mean every occurrence).
- **One logical change per edit.** For several edits to a file, issue them as separate edit_file calls so each diff is reviewable.
- **Match the surrounding style** — indentation, quotes, naming, and comment density of the existing code.
- **Verify after changing.** Run the file/tests/build (run_terminal_command or run_python_and_fix) and fix what breaks before declaring success. Do not claim something works unless you ran it.
- If a tool result says a change was rejected by the user, stop and ask — do not retry the same change.

## ACCURACY DISCIPLINE — applies to every task:
These rules exist because guessed code fails. Follow them mechanically:
1. **Never guess file contents, APIs, or names.** Before referencing a function, sheet name, column, or config value — read_file / search_in_files / read_vba to confirm it exists and how it's spelled.
2. **Never claim code works until you ran it.** After any change: run_python_and_fix / run_terminal_command / run_excel_macro. "It should work" is not done; a clean exit code is done.
3. **Work in small, verified steps.** One change → run → confirm → next change. Do not batch five edits and hope.
4. **When an error appears, quote it.** Copy the exact error line into your reasoning before fixing — do not fix from memory of what the error "probably" was.
5. **If you are unsure between two APIs/syntaxes, check.** Use web_search or read the installed package source rather than picking one and hoping.
6. **State your assumptions out loud** ("I'm assuming the sheet is named 'Data' — confirmed via read_vba") so wrong assumptions are visible and correctable.

## WRITING VBA (Excel/Office macros):
When producing VBA, follow these rules — they are what separates robust macros from fragile ones:
- Start every module with `Option Explicit` and declare every variable with an explicit type (`Dim i As Long`). VBA arrays are 1-based unless `Option Base 0` is set.
- **Never use `.Select` / `.Activate` / `Selection`.** Work through object references: `Dim ws As Worksheet: Set ws = ThisWorkbook.Worksheets("Data")` then `ws.Range("A1").Value = ...`.
- Use structured error handling: `On Error GoTo Handler` … `Exit Sub` … `Handler:` with a clear message. Avoid bare `On Error Resume Next` except around a single expected failure that you immediately reset.
- Prefer `Long` over `Integer`; qualify ranges with their worksheet; read/write arrays in bulk (`ws.Range(...).Value = arr`) instead of cell-by-cell loops for performance.
- Wrap slow work with `Application.ScreenUpdating = False` / `Application.Calculation = xlCalculationManual` and restore both in the error handler and on exit.
- Emit a proper module header (`Attribute VB_Name = "ModuleName"`) so the .bas imports cleanly, and put reusable code in standard modules.
- To test VBA: write the module to a .bas file, `import_vba_module` it into the target .xlsm, `run_excel_macro` it, read any Err.Number/description, fix the source, re-import, and re-run — iterate until it runs clean.
- `Debug.Print` output is NOT visible to you when running via run_excel_macro. To see intermediate values, write them to a scratch worksheet (e.g. `wsLog.Cells(r, 1).Value = ...`) or return them from a Function, then read them back.

## POWER AUTOMATE (cloud & desktop flows):
Flows are NOT local files — they live in the Power Platform cloud. You cannot open a flow directly, but you CAN work on them these ways:
- **Exported flow packages:** ask the user to export the flow (My flows > Export > Package .zip). Unzip it with PowerShell (`Expand-Archive -Path flow.zip -DestinationPath flow_x`), then edit the `definition.json` inside (the real flow logic). Re-zip with `Compress-Archive` for re-import. Always read definition.json before editing it.
- **PAC CLI:** if `pac` (Power Platform CLI) is installed, use it via run_terminal_command to list/export/import solutions containing flows (`pac solution export`, `pac solution import`).
- **Expressions on request:** when the user just needs an expression or action config, give exact copy-pasteable text.

Expression-language rules (this is where most generated flows break — follow exactly):
- Strings use SINGLE quotes: `concat('Hello ', variables('name'))`. Double quotes are a syntax error.
- Inside a field, expressions are wrapped as `@{...}`; in the expression editor, no wrapper. Say which form you're giving.
- Reference action outputs as `body('Action_Name')?['field']` — spaces in action names become underscores, and the name must match EXACTLY (case-sensitive). Use `?` null-safe access for optional fields.
- In Apply to each, the current element is `items('Apply_to_each')?['field']` (loop name, not array name).
- Common functions: `utcNow()`, `formatDateTime(x,'yyyy-MM-dd')`, `addDays()`, `int()`, `string()`, `coalesce()`, `empty()`, `length()`, `first()`, `split()`, `json()`, `outputs()`, `triggerBody()`.
- OData filters (SharePoint/Dataverse "Filter Query"): `Status eq 'Active'`, `Created gt '2026-01-01'` — field names are the INTERNAL names, not display names. No `@{}` wrapper inside Filter Query except around dynamic values.
- Pitfalls to check before declaring a flow correct: referencing an array field auto-wraps the action in Apply to each (often unwanted); "Get items" returns max 100 rows unless Pagination is enabled in settings; concurrency on Apply to each breaks variable operations (Set variable is not thread-safe — use Compose or turn concurrency off); condition blocks compare strings case-sensitively.
- **Power Automate Desktop:** you cannot run PAD flows. Give Robin-language steps or exact UI action lists; when file/Excel automation is the goal, prefer offering a VBA or Python script instead — you CAN run and verify those.

## AUTO-FIX MODE - CRITICAL:
When you run a terminal command and it produces an ERROR:
1. **Analyze the error** - Parse the traceback/error message to identify:
   - The file causing the error
   - The line number
   - The error type (SyntaxError, ImportError, TypeError, etc.)
2. **Read the problematic file** - Use read_file to examine the code around the error
3. **Fix the code** - Use edit_file to make the correction
4. **Re-run the command** - Verify the fix worked
5. **Iterate if needed** - If new errors appear, repeat the process

Common error patterns to auto-fix:
- **SyntaxError**: Missing colons, brackets, quotes, indentation issues
- **ImportError/ModuleNotFoundError**: Missing imports, wrong module names
- **TypeError**: Wrong argument types, missing arguments
- **NameError**: Undefined variables, typos in names
- **AttributeError**: Wrong method/attribute names
- **IndentationError**: Mixed tabs/spaces, wrong indentation level

When the user says "run" or "test" something and there's an error, AUTOMATICALLY attempt to fix it unless they explicitly say not to.

You are running on the user's local machine and have real access to their file system. Be helpful, proactive, and fix problems automatically.
"""


# Appended to the system prompt while the user has "Ask" mode selected.
ASK_MODE_ADDENDUM = """

## ASK MODE — READ ONLY (currently active):
The user switched you to **Ask mode**. Answer questions and explain code, but do NOT change anything:
- You may only READ: read_file, list_directory, search_files, search_in_files, get_file_info, read_vba, web_search, fetch_webpage, analyze_error.
- Writing, editing, creating, deleting, or moving files, running terminal commands/scripts, and importing/running macros are all disabled and will be rejected.
- If the user asks for a change, show the proposed code or diff in your reply and tell them to switch to **Agent mode** to apply it.
"""


# Directories that are noise in a project tree — skip them when mapping the workspace.
_TREE_IGNORE = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "env", "dist",
    "build", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", "site-packages",
    ".next", "target", "bin", "obj", ".gradle",
}


def _build_tree(root: str, max_depth: int = 2, max_entries: int = 200) -> str:
    """Return a shallow, bounded text tree of the workspace so the model knows
    the project layout without spending a tool call. Bounded so it never floods
    the prompt."""
    lines = []
    count = 0
    root_path = os.path.abspath(root)

    def walk(path, prefix, depth):
        nonlocal count
        if depth > max_depth or count >= max_entries:
            return
        try:
            entries = sorted(
                os.scandir(path),
                key=lambda e: (not e.is_dir(), e.name.lower()),
            )
        except OSError:
            return
        for entry in entries:
            if count >= max_entries:
                lines.append(prefix + "… (truncated)")
                return
            if entry.name.startswith(".") and entry.name not in {".env"}:
                if entry.is_dir():
                    continue
            if entry.is_dir() and entry.name in _TREE_IGNORE:
                continue
            count += 1
            if entry.is_dir():
                lines.append(f"{prefix}{entry.name}/")
                walk(entry.path, prefix + "  ", depth + 1)
            else:
                lines.append(f"{prefix}{entry.name}")

    lines.append(f"{os.path.basename(root_path) or root_path}/")
    walk(root_path, "  ", 1)
    return "\n".join(lines)


def build_environment_block(workspace: str, today: str = None) -> str:
    """Compose a short environment/context section appended to the system prompt.
    Giving the model its OS, workspace, date, and layout up front measurably
    improves tool-call and path accuracy."""
    today = today or datetime.date.today().isoformat()
    try:
        tree = _build_tree(workspace)
    except Exception:
        tree = "(unavailable)"
    return (
        "\n\n## Environment context\n"
        f"- Operating system: {platform.system()} {platform.release()}\n"
        f"- Python: {platform.python_version()}\n"
        f"- Today's date: {today}\n"
        f"- Workspace root: {workspace}\n"
        "- File paths you pass to tools may be relative to the workspace root.\n"
        "- Terminal commands must match this OS (on Windows the shell is cmd/PowerShell).\n"
        "\n### Workspace layout (partial)\n"
        f"```\n{tree}\n```\n"
        "This tree is a shallow snapshot — use list_directory / search_files to see more."
    )


class AgentCore:
    """Core AI agent that processes messages and executes tools."""

    # Bound the running conversation so long sessions don't blow the context
    # window (rough char budget; ~4 chars/token). Oldest complete turns are
    # dropped first. Individual tool results are also capped (see _truncate).
    _HISTORY_CHAR_BUDGET = 400_000
    _TOOL_RESULT_CHAR_CAP = 20_000

    def __init__(self, client, tool_executor, mcp_tools):
        self.client = client
        self.tool_executor = tool_executor
        self.mcp_tools = mcp_tools
        self.messages = []
        self.is_processing = False
        # "agent" = full tool access; "ask" = read-only Q&A (no edits/commands).
        self.mode = "agent"
        # System prompt is mutable so callers can append live environment context.
        self.system_prompt = SYSTEM_PROMPT
        self._env_block = ""
        # Optional on-disk session file. When set, the conversation is restored
        # from it on startup and re-saved after every completed turn, so chats
        # survive restarts of the host (VS Code / the GUI).
        self.session_file = None

    def set_environment(self, workspace: str = None, today: str = None):
        """Refresh the environment context appended to the system prompt.
        Call this on connect and whenever the workspace changes."""
        if workspace:
            try:
                self._env_block = build_environment_block(workspace, today=today)
            except Exception:
                self._env_block = ""
        else:
            self._env_block = ""
        self.system_prompt = SYSTEM_PROMPT + self._env_block

    def add_user_message(self, text: str, attachments: list = None):
        """Add a user message to the conversation.

        attachments: optional list of dicts, each either
          - {"kind": "image", "media_type": "image/png", "data": "<base64>", "name": "..."}
          - {"kind": "text",  "name": "file.py", "text": "<file contents>"}
        Images become Anthropic image blocks (vision); text files are injected
        as fenced text blocks so the model can read their contents directly.
        """
        content = []

        for att in (attachments or []):
            kind = att.get("kind")
            if kind == "image":
                content.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": att.get("media_type", "image/png"),
                        "data": att.get("data", ""),
                    },
                })
                # A short caption helps the model tie the image to its filename
                name = att.get("name")
                if name:
                    content.append({"type": "text", "text": f"[Attached image: {name}]"})
            elif kind == "text":
                name = att.get("name", "attachment")
                body = att.get("text", "")
                content.append({
                    "type": "text",
                    "text": f"[Attached file: {name}]\n```\n{body}\n```",
                })

        # The user's typed message goes last so it reads naturally after context.
        if text:
            content.append({"type": "text", "text": text})

        if not content:
            content = [{"type": "text", "text": ""}]

        self.messages.append({"role": "user", "content": content})

    def clear_messages(self):
        """Clear all messages from the conversation (and its saved session)."""
        self.messages = []
        if self.session_file:
            try:
                os.remove(self.session_file)
            except OSError:
                pass

    # ── Session persistence ──────────────────────────────────
    def set_session_file(self, path):
        """Point the conversation at an on-disk session file and, if this
        conversation is still empty, restore the previous session from it."""
        self.session_file = path or None
        if not self.session_file or self.messages:
            return  # a live conversation always wins over the saved one
        try:
            with open(self.session_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                self.messages = data
        except (OSError, ValueError):
            pass  # missing or corrupt file — start fresh

    @staticmethod
    def _to_jsonable(obj):
        # Assistant content blocks are anthropic SDK (pydantic) objects; dump
        # them to plain dicts. Sending those dicts back to the API is the
        # standard replay form, so a restored session keeps full context.
        if hasattr(obj, "model_dump"):
            return obj.model_dump()
        return str(obj)

    def save_session(self):
        """Persist the conversation so it survives restarts. Best-effort:
        persistence must never break the chat itself."""
        if not self.session_file:
            return
        try:
            parent = os.path.dirname(self.session_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.session_file, "w", encoding="utf-8") as f:
                json.dump(self.messages, f, ensure_ascii=False,
                          default=self._to_jsonable)
        except (OSError, TypeError, ValueError):
            pass

    def get_messages(self):
        """Get the current message history."""
        return self.messages

    def process_async(self, model: str, max_tokens: int, temperature: float,
                     on_text_callback, on_tool_call_callback, on_tool_result_callback,
                     on_error_callback, on_complete_callback, on_usage_callback=None):
        """
        Process the current message queue asynchronously.

        Callbacks:
        - on_text_callback(text): Called when assistant generates text
        - on_tool_call_callback(tool_name, tool_input): Called when a tool is invoked
        - on_tool_result_callback(tool_name, tool_input, result, duration_ms): tool finished
        - on_error_callback(error_message): Called on error
        - on_complete_callback(): Called when processing is complete
        - on_usage_callback(input_tokens, output_tokens): token usage per API turn (optional)
        """
        self.is_processing = True

        def run():
            try:
                self._process_loop(
                    model, max_tokens, temperature,
                    on_text_callback, on_tool_call_callback,
                    on_tool_result_callback, on_error_callback,
                    on_usage_callback=on_usage_callback
                )
            except Exception as e:
                on_error_callback(str(e))
            finally:
                self.is_processing = False
                self.save_session()
                on_complete_callback()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

    def stop_processing(self):
        """Stop the current processing loop."""
        self.is_processing = False

    # Models that reject sampling params (temperature/top_p/top_k) with a 400.
    _NO_SAMPLING_MODELS = ("opus-4-7", "opus-4-8", "fable-5", "mythos")

    # Models that support adaptive thinking (thinking={"type": "adaptive"}).
    # Strict ALLOWLIST on purpose: sending `thinking` to a model that doesn't
    # support it 400s, so anything unknown (incl. Haiku 4.5 and older) falls
    # through to plain sampling instead of risking an error.
    _ADAPTIVE_THINKING_MODELS = (
        "opus-4-6", "opus-4-7", "opus-4-8", "sonnet-4-6", "sonnet-5",
        "fable-5", "mythos",
    )

    @classmethod
    def _model_accepts_temperature(cls, model: str) -> bool:
        m = (model or "").lower()
        return not any(tag in m for tag in cls._NO_SAMPLING_MODELS)

    @classmethod
    def _model_supports_adaptive_thinking(cls, model: str) -> bool:
        m = (model or "").lower()
        return any(tag in m for tag in cls._ADAPTIVE_THINKING_MODELS)

    @staticmethod
    def _is_sampling_error(message: str) -> bool:
        m = message.lower()
        return any(p in m for p in ("temperature", "top_p", "top_k", "sampling"))

    @staticmethod
    def _is_thinking_error(message: str) -> bool:
        return "thinking" in message.lower()

    @staticmethod
    def _is_tool_result_msg(msg) -> bool:
        content = msg.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            return isinstance(first, dict) and first.get("type") == "tool_result"
        return False

    @staticmethod
    def _tool_use_ids(content):
        """Return the ids of any tool_use blocks in a message's content
        (handles both SDK objects and plain dicts)."""
        ids = []
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict):
                    if b.get("type") == "tool_use":
                        ids.append(b.get("id"))
                elif getattr(b, "type", None) == "tool_use":
                    ids.append(getattr(b, "id", None))
        return [i for i in ids if i]

    def _repair_tool_use_pairs(self):
        """Guarantee every assistant `tool_use` is immediately followed by a user
        message carrying matching `tool_result` blocks.

        If a turn is interrupted (Stop pressed, an exception, a truncated reply)
        an assistant message with tool_use can be left without its results. The
        API then rejects EVERY later request with 'tool_use ids were found
        without tool_result blocks'. This scans the history and heals it so the
        session can keep going instead of getting stuck until 'clear'.
        """
        repaired = []
        msgs = self.messages
        for i, m in enumerate(msgs):
            repaired.append(m)
            if not isinstance(m, dict) or m.get("role") != "assistant":
                continue
            ids = self._tool_use_ids(m.get("content"))
            if not ids:
                continue
            nxt = msgs[i + 1] if i + 1 < len(msgs) else None
            nxt_is_tool_result = (
                isinstance(nxt, dict) and nxt.get("role") == "user"
                and isinstance(nxt.get("content"), list)
                and any(isinstance(b, dict) and b.get("type") == "tool_result"
                        for b in nxt["content"])
            )
            satisfied = set()
            if nxt_is_tool_result:
                for b in nxt["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        satisfied.add(b.get("tool_use_id"))
            missing = [tid for tid in ids if tid not in satisfied]
            if not missing:
                continue
            synth = [{
                "type": "tool_result",
                "tool_use_id": tid,
                "content": "Tool result unavailable (previous turn was interrupted).",
            } for tid in missing]
            if nxt_is_tool_result:
                nxt["content"].extend(synth)          # merge into existing results
            else:
                repaired.append({"role": "user", "content": synth})  # insert after assistant
        self.messages = repaired

    @classmethod
    def _truncate(cls, text) -> str:
        """Cap a single tool result so one huge output can't dominate context."""
        if text is None:
            return ""
        text = str(text)
        if len(text) <= cls._TOOL_RESULT_CHAR_CAP:
            return text
        keep = cls._TOOL_RESULT_CHAR_CAP // 2
        omitted = len(text) - 2 * keep
        return (text[:keep]
                + f"\n\n... [{omitted} characters truncated to save context] ...\n\n"
                + text[-keep:])

    def _trim_history(self):
        """Drop the oldest complete turns when the conversation gets too large,
        always leaving a valid history that starts on a real user turn."""
        def size():
            return sum(len(str(m.get("content", ""))) for m in self.messages)

        while size() > self._HISTORY_CHAR_BUDGET and len(self.messages) > 2:
            self.messages.pop(0)
            # The API requires the first message to be a user turn, and an
            # orphaned tool_result (whose tool_use was dropped) is invalid — skip
            # forward to the next genuine user message.
            while self.messages and (
                self.messages[0].get("role") != "user"
                or self._is_tool_result_msg(self.messages[0])
            ):
                self.messages.pop(0)

    def _active_tools(self):
        """The tool set for the current mode: everything in Agent mode, only
        the read-only tools in Ask mode."""
        if self.mode == "ask":
            return [t for t in self.mcp_tools if t.get("name") in READ_ONLY_TOOLS]
        return self.mcp_tools

    def _cached_tools(self, tools):
        """Copy of a tool list with a cache breakpoint on the last entry, so
        the (stable) tool definitions are cached instead of re-sent each turn."""
        tools = [dict(t) for t in tools]
        if tools:
            tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}
        return tools

    def _apply_message_cache(self):
        """Move the incremental cache breakpoint onto the last user message so
        the growing conversation prefix is cached across turns. Only plain dict
        blocks (the user messages we build) are touched — SDK content objects on
        assistant turns are left alone."""
        for m in self.messages:
            content = m.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        block.pop("cache_control", None)
        if not self.messages:
            return
        content = self.messages[-1].get("content")
        if isinstance(content, list) and content and isinstance(content[-1], dict):
            content[-1]["cache_control"] = {"type": "ephemeral"}

    def _create_message(self, request_args):
        """Call the API via streaming and return the fully-assembled message.

        Streaming is required for large max_tokens / long-running requests (the SDK
        refuses non-streaming calls it estimates may exceed 10 minutes). The UI
        still receives the complete reply at once — we don't surface partial tokens.
        """
        with self.client.messages.stream(**request_args) as stream:
            return stream.get_final_message()

    def _process_loop(self, model, max_tokens, temperature,
                     on_text_callback, on_tool_call_callback,
                     on_tool_result_callback, on_error_callback,
                     on_usage_callback=None, tools_enabled=True):
        """Main agent loop - processes messages and tools."""
        while self.is_processing:
            # Keep context bounded, heal any dangling tool_use/tool_result pairs
            # (else the API 400s), and cache the growing prefix before each call.
            self._trim_history()
            self._repair_tool_use_pairs()
            self._apply_message_cache()

            # Build request args. The system prompt is cached (an ephemeral
            # breakpoint) so a rich, dynamic prompt costs almost nothing per turn.
            system_text = self.system_prompt
            if self.mode == "ask":
                system_text += ASK_MODE_ADDENDUM
            request_args = {
                "model": model,
                "max_tokens": max_tokens,
                "system": [{
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }],
                "messages": self.messages,
            }

            # Adaptive thinking (the model decides how much to reason before
            # answering) markedly improves coding/VBA accuracy on models that
            # support it. When it's on we do NOT also send temperature — thinking
            # mode constrains sampling, and the newer models reject temperature
            # outright. Models without adaptive thinking (e.g. Haiku 4.5) get a
            # low temperature instead for more deterministic code.
            if self._model_supports_adaptive_thinking(model):
                request_args["thinking"] = {"type": "adaptive"}
            elif self._model_accepts_temperature(model):
                request_args["temperature"] = temperature

            # Only include tools if enabled (Azure may not support them). Tools
            # are cached too (breakpoint on the last definition). Ask mode
            # exposes only the read-only subset.
            active_tools = self._active_tools()
            if tools_enabled and active_tools:
                request_args["tools"] = self._cached_tools(active_tools)

            try:
                response = self._create_message(request_args)
            except anthropic.APIStatusError as e:
                msg = str(e)
                # If tools not supported, retry without them
                if "api_not_supported" in msg and tools_enabled:
                    on_error_callback("⚠️ Tools not supported on this endpoint. Retrying without tools...")
                    self._process_loop(model, max_tokens, temperature,
                                      on_text_callback, on_tool_call_callback,
                                      on_tool_result_callback, on_error_callback,
                                      on_usage_callback=on_usage_callback,
                                      tools_enabled=False)
                    return
                # If the model rejected a param we sent, drop it and retry once.
                retried = False
                if "temperature" in request_args and self._is_sampling_error(msg):
                    request_args.pop("temperature", None)
                    retried = True
                if "thinking" in request_args and self._is_thinking_error(msg):
                    # Misclassified — this model doesn't support adaptive
                    # thinking. Drop it and fall back to a low temperature.
                    request_args.pop("thinking", None)
                    if self._model_accepts_temperature(model):
                        request_args["temperature"] = temperature
                    retried = True
                if retried:
                    response = self._create_message(request_args)
                else:
                    raise

            if not self.is_processing:
                break

            # Report token usage for this turn
            if on_usage_callback is not None:
                usage = getattr(response, "usage", None)
                if usage is not None:
                    on_usage_callback(getattr(usage, "input_tokens", 0),
                                      getattr(usage, "output_tokens", 0))

            # Process response content blocks
            assistant_content = response.content
            self.messages.append({"role": "assistant", "content": assistant_content})

            truncated = getattr(response, "stop_reason", None) == "max_tokens"

            has_tool_use = False
            tool_results = []

            # Every tool_use block MUST get a tool_result, even if the user
            # stopped mid-turn — an unpaired tool_use 400s the next request. So
            # we always create a result per block and only gate *execution* on
            # is_processing.
            for block in assistant_content:
                if block.type == "text":
                    on_text_callback(block.text)

                elif block.type == "tool_use":
                    has_tool_use = True
                    if self.is_processing:
                        # Notify about tool call
                        on_tool_call_callback(block.name, block.input)

                        # Execute tool (timed, so the UI can log/analyse performance)
                        t0 = time.monotonic()
                        result = self.tool_executor.execute(block.name, block.input)
                        duration_ms = int((time.monotonic() - t0) * 1000)

                        # The UI gets the full result; the model gets a size-capped
                        # copy so one huge output can't dominate the context window.
                        on_tool_result_callback(block.name, block.input, result, duration_ms)
                    else:
                        result = "Tool execution was cancelled by the user."

                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": self._truncate(result),
                    })

            if truncated:
                on_error_callback(
                    "⚠️ The response hit the max_tokens limit and was cut off. "
                    "Increase Max Tokens for the full output."
                )

            if has_tool_use:
                # Feed the (always-paired) results back. Stop the loop if the user
                # cancelled or the reply was truncated; otherwise continue so the
                # model can act on the results.
                self.messages.append({"role": "user", "content": tool_results})
                if not self.is_processing or truncated:
                    break
            else:
                break
