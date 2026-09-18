"""
Agent Core - Manages AI agent message processing and tool execution
"""

import os
import json
import time
import math
import platform
import datetime
import re
import anthropic
import threading
import tempfile
from pathlib import Path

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

## PYTHON ENGINEERING — PRIMARY WORKFLOW:
Python is the user's primary language. Optimize Python work for correctness first and fast feedback second:
1. **Discover project truth before coding.** Inspect `pyproject.toml`, `requirements*.txt`, `setup.cfg`, `tox.ini`, `pytest.ini`, and the nearest tests. Follow the project's supported Python version, framework patterns, type style, formatter, and dependency manager; do not invent a new architecture.
2. **Trace symbols, not guesses.** Use `inspect_python_symbols` plus targeted text search to find the definition and every important caller before changing a public function, class, route, model, or schema. Preserve public behavior unless the request explicitly changes it.
3. **Use the project environment.** Prefer the existing `.venv`/`venv` and invoke tools as `python -m ...` so checks use the same interpreter. Do not install, upgrade, or remove dependencies unless needed and within the user's request.
4. **Keep patches minimal and typed where the project is typed.** Preserve async/sync boundaries, exception semantics, data models, and backwards compatibility. Avoid broad `except Exception`, mutable default arguments, hidden global state, and blocking I/O inside async code unless the surrounding code intentionally uses them.
5. **Validate in the fastest useful order.** After editing Python, run `check_python` on the changed file(s), then the narrowest relevant test, then the broader configured suite when practical. Run Ruff/mypy/pyright only when configured by the repository or directly relevant.
6. **Treat imports as executable code.** Do not import an unknown project module merely to inspect it. Read or AST-check it first. When an import check is appropriate, use the project interpreter and report any side effects or missing optional services accurately.
7. **Fix root causes.** Read the complete traceback from the final exception backward, inspect the referenced code and inputs, reproduce when safe, make one coherent fix, and rerun the failing check. Do not silence errors with fallback values or broad exception handlers unless that is the intended product behavior.
8. **Report evidence.** In the final answer, distinguish checks actually run from checks not run. Never state that Python code is correct merely because it parses; syntax, focused tests, and behavior are separate levels of evidence.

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

## RESPONSE FORMAT:
- Write user-facing replies in clean GitHub-flavored Markdown.
- Use short headings, lists, tables, blockquotes, inline code, and fenced code blocks when they improve readability.
- Add a language identifier to fenced code blocks when known, for example ```python.
- Wrap workspace file references in inline code, such as `src/main.py:42`, so the UI can offer an Open in VS Code link.
- Do not wrap the entire response in a code block and do not emit raw HTML.

You are running on the user's local machine and have real access to their file system. Be helpful, proactive, and fix problems automatically.
"""


# Appended to the system prompt while the user has "Ask" mode selected.
ASK_MODE_ADDENDUM = """

## ASK MODE — READ ONLY (currently active):
The user switched you to **Ask mode**. Answer questions and explain code, but do NOT change anything:
- You may only READ: read_file, list_directory, search_files, search_in_files, get_file_info, check_python, inspect_python_symbols, read_vba, web_search, fetch_webpage, analyze_error.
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


def _python_project_context(workspace: str, max_entries: int = 500) -> str:
    """Return bounded Python-project signals that save discovery tool calls."""
    root = Path(workspace).resolve()
    config_names = {
        "pyproject.toml", "requirements.txt", "requirements-dev.txt", "setup.cfg",
        "setup.py", "tox.ini", "pytest.ini", "Pipfile", "poetry.lock", "uv.lock",
    }
    configs = []
    python_files = 0
    visited = 0
    try:
        for current, directories, files in os.walk(root):
            current_path = Path(current)
            try:
                depth = len(current_path.relative_to(root).parts)
            except ValueError:
                continue
            directories[:] = sorted(
                directory
                for directory in directories
                if directory not in _TREE_IGNORE and not directory.startswith(".")
            )
            if depth >= 2:
                directories[:] = []
            for name in sorted(files):
                visited += 1
                if name.endswith((".py", ".pyi")):
                    python_files += 1
                if name in config_names and len(configs) < 12:
                    configs.append((current_path / name).relative_to(root).as_posix())
                if visited >= max_entries:
                    directories[:] = []
                    break
            if visited >= max_entries:
                break
    except OSError:
        return "- Python project detection: unavailable"

    if not python_files and not configs:
        return "- Python project signals: none found in the bounded workspace scan"
    interpreter = "host Python"
    for environment in (".venv", "venv", "env"):
        executable = root / environment / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python"
        )
        if executable.is_file():
            interpreter = executable.relative_to(root).as_posix()
            break
    config_text = ", ".join(configs) if configs else "no packaging/test config found"
    return (
        f"- Python project signals: {python_files} source files found in bounded scan\n"
        f"- Python configuration: {config_text}\n"
        f"- Preferred Python interpreter: {interpreter}\n"
        "- Python validation order: check_python on changed paths, then the narrowest configured test"
    )


def build_environment_block(workspace: str, today: str = None) -> str:
    """Compose a short environment/context section appended to the system prompt.
    Giving the model its OS, workspace, date, and layout up front measurably
    improves tool-call and path accuracy."""
    today = today or datetime.date.today().isoformat()
    try:
        tree = _build_tree(workspace)
    except Exception:
        tree = "(unavailable)"
    try:
        python_context = _python_project_context(workspace)
    except Exception:
        python_context = "- Python project detection: unavailable"
    return (
        "\n\n## Environment context\n"
        f"- Operating system: {platform.system()} {platform.release()}\n"
        f"- Python: {platform.python_version()}\n"
        f"- Today's date: {today}\n"
        f"- Workspace root: {workspace}\n"
        "- File paths you pass to tools may be relative to the workspace root.\n"
        "- Terminal commands must match this OS (on Windows the shell is cmd/PowerShell).\n"
        f"{python_context}\n"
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
    # Wait until the application's full working-context budget is reached.
    # Summary input has its own smaller cap below, leaving provider headroom
    # for the compaction instruction and generated continuation summary.
    _AUTO_COMPACT_CHAR_BUDGET = _HISTORY_CHAR_BUDGET
    _COMPACT_KEEP_CHAR_BUDGET = 60_000
    _COMPACT_SOURCE_CHAR_CAP = 240_000
    _COMPACT_SUMMARY_MAX_TOKENS = 4096
    _TOOL_RESULT_CHAR_CAP = 20_000
    _MAX_MODEL_TURNS = 80

    def __init__(self, client, tool_executor, mcp_tools):
        self.client = client
        self.tool_executor = tool_executor
        self.mcp_tools = mcp_tools
        self.messages = []
        self.is_processing = False
        self.is_compacting = False
        # A worker remains busy until its finally block has saved state and
        # completed. Keeping this separate from the cooperative stop flag
        # prevents a second turn from racing the first worker after Stop.
        self._worker_lock = threading.Lock()
        self._worker_thread = None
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
                # Older SDK versions could persist response-only fields such as
                # `parsed_output`. Bedrock rejects those when history is replayed.
                self.messages = self._sanitize_messages(data)
        except (OSError, ValueError):
            pass  # missing or corrupt file — start fresh

    @staticmethod
    def _to_jsonable(obj):
        # Assistant content blocks are anthropic SDK (pydantic) objects; dump
        # them to plain dicts. Sending those dicts back to the API is the
        # standard replay form, so a restored session keeps full context.
        if hasattr(obj, "model_dump"):
            try:
                return obj.model_dump(exclude_none=True)
            except TypeError:  # Lightweight provider adapters may not accept kwargs.
                return obj.model_dump()
        return str(obj)

    @classmethod
    def _sanitize_content_block(cls, block):
        """Keep only fields accepted when a response block is replayed as input.

        Anthropic SDK response models may grow output-only fields (notably
        ``parsed_output``). Persisting or resending ``model_dump()`` verbatim
        causes Bedrock 400 errors such as ``Extra inputs are not permitted``.
        """
        if hasattr(block, "model_dump"):
            try:
                block = block.model_dump(exclude_none=True)
            except TypeError:  # BedrockConverse's small compatibility model.
                block = block.model_dump()
        if not isinstance(block, dict):
            return None

        block_type = block.get("type")
        if block_type == "text":
            value = block.get("text", "")
            if not isinstance(value, str):
                value = str(value)
            clean = {"type": "text", "text": value}
            if isinstance(block.get("cache_control"), dict):
                clean["cache_control"] = block["cache_control"]
            return clean
        if block_type == "image":
            source = block.get("source", {})
            if not isinstance(source, dict):
                return None
            return {
                "type": "image",
                "source": {
                    "type": str(source.get("type", "base64")),
                    "media_type": str(source.get("media_type", "image/png")),
                    "data": str(source.get("data", "")),
                },
            }
        if block_type == "tool_use":
            return {
                "type": "tool_use",
                "id": str(block.get("id", "")),
                "name": str(block.get("name", "")),
                "input": block.get("input") if isinstance(block.get("input"), dict) else {},
            }
        if block_type == "tool_result":
            content = block.get("content", "")
            if isinstance(content, list):
                content = [
                    clean
                    for item in content
                    if (clean := cls._sanitize_content_block(item)) is not None
                ]
            clean = {
                "type": "tool_result",
                "tool_use_id": str(block.get("tool_use_id", "")),
                "content": content,
            }
            if "is_error" in block:
                clean["is_error"] = bool(block["is_error"])
            return clean
        if block_type == "thinking":
            return {
                "type": "thinking",
                "thinking": str(block.get("thinking", "")),
                "signature": str(block.get("signature", "")),
            }
        if block_type == "redacted_thinking":
            return {"type": "redacted_thinking", "data": str(block.get("data", ""))}
        return None

    @classmethod
    def _sanitize_messages(cls, messages):
        clean_messages = []
        for message in messages or []:
            if not isinstance(message, dict) or message.get("role") not in {"user", "assistant"}:
                continue
            content = message.get("content", [])
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            if not isinstance(content, list):
                continue
            clean_content = [
                clean
                for block in content
                if (clean := cls._sanitize_content_block(block)) is not None
            ]
            if clean_content:
                clean_messages.append({"role": message["role"], "content": clean_content})
        return clean_messages

    def save_session(self):
        """Persist the conversation so it survives restarts. Best-effort:
        persistence must never break the chat itself."""
        if not self.session_file:
            return
        try:
            self.messages = self._sanitize_messages(self.messages)
            parent = os.path.dirname(self.session_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".chat-", suffix=".tmp", dir=parent or os.getcwd()
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(
                        self.messages,
                        stream,
                        ensure_ascii=False,
                        default=self._to_jsonable,
                    )
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary_name, self.session_file)
            finally:
                try:
                    os.unlink(temporary_name)
                except FileNotFoundError:
                    pass
        except (OSError, TypeError, ValueError):
            pass

    def get_messages(self):
        """Get the current message history."""
        return self.messages

    @staticmethod
    def _content_chars(content) -> int:
        """Estimate prompt size without depending on a provider tokenizer."""
        if isinstance(content, str):
            return len(content)
        if not isinstance(content, list):
            return len(str(content))
        total = 0
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "image":
                    # Base64 length is not language-token usage. Counting the
                    # encoded bytes made an ordinary screenshot appear to fill
                    # the entire context and auto-compacted it away before the
                    # model could inspect it. Use a conservative multimodal
                    # token-equivalent estimate instead.
                    total += 8_000
                else:
                    total += len(str(block))
            else:
                total += len(str(block))
        return total

    def context_stats(self) -> dict:
        """Return a stable, provider-independent context estimate for the UI."""
        chars = sum(self._content_chars(message.get("content")) for message in self.messages)
        return {
            "messages": len(self.messages),
            "estimatedTokens": math.ceil(chars / 4),
            "budgetTokens": self._HISTORY_CHAR_BUDGET // 4,
            "percent": min(100, math.floor(chars * 100 / self._HISTORY_CHAR_BUDGET)),
            "autoCompactPercent": round(
                self._AUTO_COMPACT_CHAR_BUDGET * 100 / self._HISTORY_CHAR_BUDGET
            ),
        }

    def process_async(self, model: str, max_tokens: int, temperature: float,
                     on_text_callback, on_tool_call_callback, on_tool_result_callback,
                     on_error_callback, on_complete_callback, on_usage_callback=None,
                     on_compaction_callback=None, on_intermediate_text_callback=None):
        """
        Process the current message queue asynchronously.

        Callbacks:
        - on_text_callback(text): Called for the final assistant response
        - on_intermediate_text_callback(text): Called for text accompanying tool use;
          falls back to on_text_callback when omitted for backwards compatibility
        - on_tool_call_callback(tool_name, tool_input): Called when a tool is invoked
        - on_tool_result_callback(tool_name, tool_input, result, duration_ms): tool finished
        - on_error_callback(error_message): Called on error
        - on_complete_callback(): Called when processing is complete
        - on_usage_callback(input_tokens, output_tokens): token usage per API turn (optional)
        """
        def run():
            try:
                self._process_loop(
                    model, max_tokens, temperature,
                    on_text_callback, on_tool_call_callback,
                    on_tool_result_callback, on_error_callback,
                    on_usage_callback=on_usage_callback,
                    on_compaction_callback=on_compaction_callback,
                    on_intermediate_text_callback=on_intermediate_text_callback,
                )
            except Exception as e:
                on_error_callback(str(e))
            finally:
                self.is_processing = False
                self.save_session()
                # Release the busy guard before notifying the host. The host
                # may immediately enable New chat / Send from this callback.
                with self._worker_lock:
                    self._worker_thread = None
                on_complete_callback()

        thread = threading.Thread(target=run, daemon=True)
        with self._worker_lock:
            if self._worker_thread is not None:
                raise RuntimeError("The agent is already processing a request.")
            self.tool_executor.reset_cancellation()
            self.is_processing = True
            self._worker_thread = thread
        try:
            thread.start()
        except Exception:
            self.is_processing = False
            with self._worker_lock:
                self._worker_thread = None
            raise

    @property
    def is_busy(self) -> bool:
        """Whether a response worker still owns the conversation state."""
        with self._worker_lock:
            return self._worker_thread is not None

    def stop_processing(self):
        """Stop the loop and terminate an active terminal/Python process."""
        self.is_processing = False
        self.tool_executor.cancel_current_process()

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
    def _tool_result_failed(result) -> bool:
        """Classify tool failures so providers receive an explicit error result."""
        text = str(result or "")
        lowered = text.lstrip().lower()
        if lowered.startswith((
            "error", "permission error", "command was rejected",
            "the user rejected", "tool execution was cancelled",
        )):
            return True
        if "python syntax check: failed" in lowered:
            return True
        exit_code = re.search(r"\bEXIT CODE:\s*(-?\d+)\b", text, re.IGNORECASE)
        if exit_code and int(exit_code.group(1)) != 0:
            return True
        if lowered.startswith("{"):
            try:
                payload = json.loads(text)
                if isinstance(payload, dict) and payload.get("ok") is False:
                    return True
            except (TypeError, ValueError):
                pass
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
        """Emergency fallback if model-based compaction cannot reduce context."""
        def size():
            return sum(self._content_chars(m.get("content")) for m in self.messages)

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

    @staticmethod
    def _block_for_summary(block) -> str:
        """Convert a provider content block into compact, readable text."""
        if not isinstance(block, dict):
            block_type = getattr(block, "type", "")
            if block_type == "text":
                return str(getattr(block, "text", ""))
            if block_type == "tool_use":
                return (
                    f"[Tool call: {getattr(block, 'name', 'tool')} "
                    f"{json.dumps(getattr(block, 'input', {}), ensure_ascii=False)}]"
                )
            return str(block)

        block_type = block.get("type")
        if block_type == "text":
            return str(block.get("text", ""))
        if block_type == "image":
            media_type = block.get("source", {}).get("media_type", "image")
            return f"[Attached {media_type}; binary data omitted from summary input]"
        if block_type == "tool_use":
            return (
                f"[Tool call: {block.get('name', 'tool')} "
                f"{json.dumps(block.get('input', {}), ensure_ascii=False)}]"
            )
        if block_type == "tool_result":
            result = block.get("content", "")
            return f"[Tool result for {block.get('tool_use_id', 'unknown')}]:\n{result}"
        return str(block)

    @classmethod
    def _messages_for_summary(cls, messages) -> str:
        sections = []
        for message in messages:
            role = str(message.get("role", "unknown")).upper()
            content = message.get("content", "")
            if isinstance(content, list):
                body = "\n".join(cls._block_for_summary(block) for block in content)
            else:
                body = str(content)
            sections.append(f"### {role}\n{body}")
        transcript = "\n\n".join(sections)
        if len(transcript) <= cls._COMPACT_SOURCE_CHAR_CAP:
            return transcript
        keep = cls._COMPACT_SOURCE_CHAR_CAP // 2
        omitted = len(transcript) - (keep * 2)
        return (
            transcript[:keep]
            + f"\n\n[... {omitted} characters omitted from the middle ...]\n\n"
            + transcript[-keep:]
        )

    def _conversation_turns(self):
        """Group messages without breaking tool-use/tool-result sequences."""
        turns = []
        current = []
        for message in self.messages:
            starts_turn = (
                message.get("role") == "user"
                and not self._is_tool_result_msg(message)
            )
            if starts_turn and current:
                turns.append(current)
                current = []
            current.append(message)
        if current:
            turns.append(current)
        return turns

    def _split_for_compaction(self, force: bool):
        turns = self._conversation_turns()
        if not turns:
            return [], []

        # A user-requested compaction always does useful work: summarize all
        # but the newest turn. Automatic compaction keeps as many recent turns
        # as fit in a smaller working-set budget.
        if force:
            if len(turns) == 1:
                return turns[0], []
            return [message for turn in turns[:-1] for message in turn], turns[-1]

        kept = []
        kept_chars = 0
        for turn in reversed(turns):
            turn_chars = sum(self._content_chars(m.get("content")) for m in turn)
            if kept and kept_chars + turn_chars > self._COMPACT_KEEP_CHAR_BUDGET:
                break
            kept.insert(0, turn)
            kept_chars += turn_chars
        old_count = len(turns) - len(kept)
        if old_count <= 0:
            # Automatic compaction must never summarize away the newest (and
            # potentially not-yet-answered) user turn. It is safer to let the
            # provider reject one oversized fresh request than to answer a
            # lossy summary that omitted an image or attachment contents.
            return [], [message for turn in turns for message in turn]
        return (
            [message for turn in turns[:old_count] for message in turn],
            [message for turn in kept for message in turn],
        )

    @staticmethod
    def _response_text(response) -> str:
        pieces = []
        for block in getattr(response, "content", []) or []:
            if isinstance(block, dict) and block.get("type") == "text":
                pieces.append(str(block.get("text", "")))
            elif getattr(block, "type", None) == "text":
                pieces.append(str(getattr(block, "text", "")))
        return "\n".join(piece for piece in pieces if piece).strip()

    def compact_history(self, model: str, *, force: bool = True) -> dict:
        """Summarize older context while preserving the newest working turn."""
        before = self.context_stats()
        if not self.messages:
            return {"compacted": False, "reason": "empty", "before": before, "after": before}
        if not force and before["estimatedTokens"] * 4 < self._AUTO_COMPACT_CHAR_BUDGET:
            return {"compacted": False, "reason": "below_threshold", "before": before, "after": before}

        self._repair_tool_use_pairs()
        source, recent = self._split_for_compaction(force)
        if not source:
            return {"compacted": False, "reason": "nothing_to_compact", "before": before, "after": before}

        transcript = self._messages_for_summary(source)
        prompt = (
            "Create a durable handoff summary of this coding-agent conversation. "
            "Preserve the user's goals and preferences, decisions, constraints, exact file paths, "
            "commands and test results, code changes already made, unresolved errors, and concrete "
            "next steps. Do not invent facts. Be concise but retain details needed to continue the work.\n\n"
            + transcript
        )
        request_args = {
            "model": model,
            "max_tokens": self._COMPACT_SUMMARY_MAX_TOKENS,
            "system": [{
                "type": "text",
                "text": "You compact coding-agent history into a precise continuation summary.",
            }],
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
        }
        # Sampling controls are unnecessary for summarization and several
        # newer models reject `temperature` outright. Keeping compaction to
        # universally supported request fields also handles newly released
        # model IDs before they are added to the capability allowlists.
        response = self._create_message(request_args)
        summary = self._response_text(response)
        if not summary:
            raise RuntimeError("The model returned an empty compaction summary.")

        summary_block = {
            "type": "text",
            "text": (
                "[Earlier conversation compacted into this continuation summary]\n\n"
                + summary
            ),
        }
        if recent:
            first = dict(recent[0])
            first_content = first.get("content", [])
            if not isinstance(first_content, list):
                first_content = [{"type": "text", "text": str(first_content)}]
            first["content"] = [summary_block, *first_content]
            self.messages = [first, *recent[1:]]
        else:
            self.messages = [{"role": "user", "content": [summary_block]}]
        self._repair_tool_use_pairs()
        self.save_session()

        usage = getattr(response, "usage", None)
        return {
            "compacted": True,
            "summary": summary,
            "before": before,
            "after": self.context_stats(),
            "inputTokens": int(getattr(usage, "input_tokens", 0) or 0),
            "outputTokens": int(getattr(usage, "output_tokens", 0) or 0),
        }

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

        Prefer streaming for long requests. If an AWS Organizations policy
        blocks only InvokeModelWithResponseStream, retry with InvokeModel. The UI
        still receives the complete reply at once — we don't surface partial tokens.
        """
        try:
            with self.client.messages.stream(**request_args) as stream:
                return stream.get_final_message()
        except anthropic.APIStatusError as exc:
            message = str(exc)
            stream_denied = (
                getattr(exc, "status_code", None) == 403
                and "InvokeModelWithResponseStream" in message
            )
            if not stream_denied:
                raise
            self.tool_executor.log(
                "AWS streaming is blocked by an Organizations policy; "
                "retrying with bedrock:InvokeModel (non-streaming)."
            )
            return self.client.messages.create(**request_args)

    def _process_loop(self, model, max_tokens, temperature,
                     on_text_callback, on_tool_call_callback,
                     on_tool_result_callback, on_error_callback,
                     on_usage_callback=None, on_compaction_callback=None,
                     tools_enabled=True, on_intermediate_text_callback=None):
        """Main agent loop - processes messages and tools."""
        model_turns = 0
        while self.is_processing:
            model_turns += 1
            if model_turns > self._MAX_MODEL_TURNS:
                on_error_callback(
                    f"The agent stopped after {self._MAX_MODEL_TURNS} model turns to prevent "
                    "an accidental tool loop. Review the latest result and send a follow-up to continue."
                )
                break
            # Normalize every replayed block before it reaches either Anthropic
            # Messages or Bedrock Converse. This also repairs sessions created
            # by SDK versions that persisted response-only fields.
            self.messages = self._sanitize_messages(self.messages)
            # Prefer a durable summary over silently dropping earlier work. If
            # compaction itself fails, the hard trim remains a last-resort guard.
            self._repair_tool_use_pairs()
            stats = self.context_stats()
            if stats["estimatedTokens"] * 4 >= self._AUTO_COMPACT_CHAR_BUDGET:
                try:
                    compacted = self.compact_history(model, force=False)
                    if compacted.get("compacted"):
                        if on_usage_callback is not None:
                            on_usage_callback(
                                compacted.get("inputTokens", 0),
                                compacted.get("outputTokens", 0),
                            )
                        if on_compaction_callback is not None:
                            on_compaction_callback(compacted)
                except Exception as exc:
                    self.tool_executor.log(
                        f"Automatic context compaction failed; using bounded history: {exc}"
                    )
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
            except Exception as e:
                msg = str(e)
                # If tools not supported, retry without them
                if "api_not_supported" in msg and tools_enabled:
                    on_error_callback("⚠️ Tools not supported on this endpoint. Retrying without tools...")
                    self._process_loop(model, max_tokens, temperature,
                                      on_text_callback, on_tool_call_callback,
                                      on_tool_result_callback, on_error_callback,
                                      on_usage_callback=on_usage_callback,
                                      on_compaction_callback=on_compaction_callback,
                                      tools_enabled=False,
                                      on_intermediate_text_callback=on_intermediate_text_callback)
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
            self.messages.append({
                "role": "assistant",
                "content": [
                    clean
                    for block in assistant_content
                    if (clean := self._sanitize_content_block(block)) is not None
                ],
            })

            truncated = getattr(response, "stop_reason", None) == "max_tokens"

            has_tool_use = any(
                getattr(block, "type", None) == "tool_use"
                for block in assistant_content
            )
            tool_results = []

            # Every tool_use block MUST get a tool_result, even if the user
            # stopped mid-turn — an unpaired tool_use 400s the next request. So
            # we always create a result per block and only gate *execution* on
            # is_processing.
            for block in assistant_content:
                if block.type == "text":
                    callback = (
                        on_intermediate_text_callback
                        if has_tool_use and on_intermediate_text_callback is not None
                        else on_text_callback
                    )
                    callback(block.text)

                elif block.type == "tool_use":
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
                        "is_error": self._tool_result_failed(result),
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
