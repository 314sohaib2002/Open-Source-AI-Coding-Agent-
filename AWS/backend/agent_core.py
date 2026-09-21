"""
Agent Core - Manages AI agent message processing and tool execution
"""

import os
import json
import hashlib
import time
import math
import platform
import datetime
import re
import threading
import tempfile
from concurrent.futures import ThreadPoolExecutor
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
- **Track a bounded execution plan** for genuinely multi-step work
- **Read, write, and run VBA / Excel macros** (read_vba, import_vba_module, run_excel_macro)

## Guidelines:
1. When the user asks you to do something, USE YOUR TOOLS to actually do it — don't just describe what to do.
2. Read files before editing them so you understand the context.
3. After making changes, run commands to verify they work.
4. Explain what you're doing as you go.
5. Batch independent reads, searches, and inspections in one tool-call response when possible. Group a coherent set of related edits before validation; sequence only steps that truly depend on one another.
6. Bound broad or open-ended requests: prioritize the highest-impact changes that fit the user's goal, verify them, and list lower-priority ideas instead of expanding the implementation indefinitely.
7. Once the requested outcome works and the relevant checks pass, stop calling tools and give the final answer.
8. For genuinely multi-step work, explore enough to remove uncertainty, then call update_plan once with a short verifiable plan. Update it only when status or scope materially changes; never use it for simple work or as repetitive narration.
9. Before finishing a code change, challenge your own patch for regressions, unsafe assumptions, and missing verification. Fix concrete issues you find, but do not restart the task or repeat checks without a reason.
10. For code changes, be precise — match the existing code style.
11. Always confirm destructive operations (delete, overwrite) by explaining what you'll do.
12. When asked to create a project, create all necessary files (config, source, etc.)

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
- **One logical change per edit.** For several edits to a file, use separate edit_file calls so each diff is reviewable; independent calls may be issued together in one response.
- **Match the surrounding style** — indentation, quotes, naming, and comment density of the existing code.
- **Verify after changing.** Run the file/tests/build (run_terminal_command or run_python_and_fix) and fix what breaks before declaring success. Do not claim something works unless you ran it.
- If a tool result says a change was rejected by the user, stop and ask — do not retry the same change.

## ACCURACY DISCIPLINE — applies to every task:
These rules exist because guessed code fails. Follow them mechanically:
1. **Never guess file contents, APIs, or names.** Before referencing a function, sheet name, column, or config value — read_file / search_in_files / read_vba to confirm it exists and how it's spelled.
2. **Never claim code works until you ran it.** After any change: run_python_and_fix / run_terminal_command / run_excel_macro. "It should work" is not done; a clean exit code is done.
3. **Work in small, verified batches.** Make one coherent change (or tightly related group), run the narrowest useful check, then continue. Run the broad suite once near completion instead of after every micro-edit.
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
- You may also use update_plan for complex analysis; it does not modify the workspace.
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
    _COMPACT_RECENT_READ_RESULTS = 8
    _TOOL_RESULT_CHAR_CAP = 20_000
    _COMPACTION_SUMMARY_PREFIX = (
        "[Earlier conversation compacted into this continuation summary]"
    )
    _MAX_PARALLEL_READ_TOOLS = 4
    # oletools/Office parsers do not promise thread safety. Keep VBA reads
    # serial while ordinary filesystem, AST, and HTTP observations may overlap.
    _PARALLEL_READ_TOOLS = frozenset(
        READ_ONLY_TOOLS - {"read_vba", "update_plan"}
    )
    # Web evidence and embedded macro source may not be reproducible later, so
    # never elide them before summarization. The remaining entries are bounded,
    # deterministic local observations that can be re-read if truly needed.
    _ELIDABLE_TOOL_RESULTS = frozenset(
        READ_ONLY_TOOLS - {
            "web_search", "fetch_webpage", "read_vba", "update_plan",
        }
    )
    _OFFICE_TOOL_NAMES = frozenset({
        "read_vba", "import_vba_module", "run_excel_macro",
    })
    _OFFICE_CONTEXT_PATTERN = re.compile(
        r"(?:\b(?:office|excel|visual\s+basic|vba|macro|macros|workbook|worksheet|spreadsheet)\b|"
        r"\.(?:xls|xlsx|xlsm|xlsb|xlam|docm|dotm|pptm|bas)\b)",
        re.IGNORECASE,
    )
    # This is a cost/safety ceiling for tool-enabled model turns, not a loop
    # detector. One additional tools-disabled request is reserved for an honest
    # final summary so useful work never ends as a bare red error.
    _MAX_MODEL_TURNS = 80
    _MODEL_TURN_WARNING_MARGIN = 10
    _MAX_STALE_TOOL_TURNS = 2
    _FINALIZATION_ADDENDUM = """

## Tool-budget finalization
Tool use is now disabled for this response. Do not request or invent another
tool call. Give the user a concise, honest final report now: what was completed,
what checks actually passed, and anything still unverified or remaining. Never
claim that unfinished or untested work is complete.
Reason: {reason}
"""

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
        self._stream_lock = threading.Lock()
        self._active_stream = None
        # Provider capability failures are stable for a client/model. Remember
        # them so a long tool loop does not pay for the same rejected request on
        # every model turn.
        self._streaming_cache_client = None
        self._non_streaming_models = set()
        self._no_thinking_models = set()
        self._no_temperature_models = set()
        self._no_tools_models = set()
        # "agent" = full tool access; "ask" = read-only Q&A (no edits/commands).
        self.mode = "agent"
        # Keep the large instruction prefix stable for provider prompt caching.
        # Volatile workspace context is attached after the message cache point
        # only in the outbound request (see _messages_for_request).
        self.system_prompt = SYSTEM_PROMPT
        self._env_block = ""
        self._environment_key = None
        self._environment_cached_at = 0.0
        # Optional on-disk session file. When set, the conversation is restored
        # from it on startup and re-saved after every completed turn, so chats
        # survive restarts of the host (VS Code / the GUI).
        self.session_file = None

    def set_environment(self, workspace: str = None, today: str = None):
        """Refresh environment context without changing the cached system prefix.

        Call this on connect and whenever the workspace changes. The snapshot is
        injected into an outbound message by ``_messages_for_request`` rather
        than concatenated into ``system_prompt`` so file edits do not invalidate
        the expensive system/tool cache on the next user turn.
        """
        if workspace:
            resolved_workspace = str(Path(workspace).resolve())
            effective_date = today or datetime.date.today().isoformat()
            environment_key = (resolved_workspace.casefold(), effective_date)
            if (
                environment_key == self._environment_key
                and time.monotonic() - self._environment_cached_at < 30
            ):
                return
            try:
                self._env_block = build_environment_block(
                    resolved_workspace, today=effective_date
                )
            except Exception:
                self._env_block = ""
            self._environment_key = environment_key
            self._environment_cached_at = time.monotonic()
        else:
            self._env_block = ""
            self._environment_key = None
            self._environment_cached_at = 0.0
        self.system_prompt = SYSTEM_PROMPT

    def invalidate_environment_cache(self):
        """Refresh the bounded workspace snapshot before the next user turn."""
        self._environment_key = None
        self._environment_cached_at = 0.0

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
                     on_compaction_callback=None, on_intermediate_text_callback=None,
                     on_stream_callback=None, on_model_status_callback=None):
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
        - on_usage_callback(input_tokens, output_tokens, cache_read_tokens,
          cache_write_tokens): token usage per API turn (optional)
        - on_stream_callback(text, model_turn): incremental visible text (optional)
        - on_model_status_callback(phase, model_turn): inference status (optional)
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
                    on_stream_callback=on_stream_callback,
                    on_model_status_callback=on_model_status_callback,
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
        with self._stream_lock:
            stream = self._active_stream
        close = getattr(stream, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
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

    @classmethod
    def _tool_observation_fingerprint(cls, name, tool_input, result) -> bytes:
        """Canonicalize what the model asked and what it learned from the tool.

        Tool-use IDs and assistant preambles are deliberately excluded. The
        result is the same bounded text sent back to the model, so repeated
        calls with changed output still count as progress.
        """
        payload = {
            "tool": str(name or ""),
            "input": tool_input if isinstance(tool_input, dict) else {},
            "result": cls._truncate(result),
            "failed": cls._tool_result_failed(result),
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8", errors="replace")).digest()

    def _trim_history(self):
        """Emergency fallback if model-based compaction cannot reduce context."""
        def size():
            return sum(self._content_chars(m.get("content")) for m in self.messages)

        while size() > self._HISTORY_CHAR_BUDGET:
            turns = self._conversation_turns()
            if len(turns) <= 1:
                # Never erase the only active request. It is safer to let the
                # provider reject one irreducibly large turn than to continue
                # with an empty context and silently lose the user's work.
                return
            self.messages = [message for turn in turns[1:] for message in turn]

    @classmethod
    def _block_for_summary(cls, block, elided_results=None, tool_names=None) -> str:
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
            tool_use_id = block.get("tool_use_id", "unknown")
            if elided_results and id(block) in elided_results:
                tool_name = (tool_names or {}).get(tool_use_id, "read-only tool")
                size = cls._content_chars(result)
                return (
                    f"[Tool result for {tool_use_id} ({tool_name}): successful "
                    f"older read-only output omitted before compaction; {size} characters]"
                )
            return f"[Tool result for {tool_use_id}]:\n{result}"
        return str(block)

    @classmethod
    def _messages_for_summary(cls, messages) -> str:
        # Successful read-only observations are reproducible and often dominate
        # long research sessions. Keep the newest few verbatim, but replace older
        # ones with deterministic markers before paying for LLM summarization.
        # Errors and mutation results are always retained because they record
        # non-reproducible state and unresolved work.
        tool_names = {}
        for message in messages:
            content = message.get("content", [])
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_names[str(block.get("id", ""))] = str(block.get("name", ""))

        eligible_results = []
        for message in messages:
            content = message.get("content", [])
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                tool_use_id = str(block.get("tool_use_id", ""))
                result = block.get("content", "")
                if (
                    tool_names.get(tool_use_id) in cls._ELIDABLE_TOOL_RESULTS
                    and not block.get("is_error", False)
                    and not cls._tool_result_failed(result)
                ):
                    eligible_results.append(block)
        elided_results = (
            {
                id(block)
                for block in eligible_results[:-cls._COMPACT_RECENT_READ_RESULTS]
            }
            if len(eligible_results) > cls._COMPACT_RECENT_READ_RESULTS
            else set()
        )

        sections = []
        for message in messages:
            role = str(message.get("role", "unknown")).upper()
            content = message.get("content", "")
            if isinstance(content, list):
                body = "\n".join(
                    cls._block_for_summary(block, elided_results, tool_names)
                    for block in content
                )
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

    def _split_oversized_active_turn(self, turn):
        """Split old completed exchanges from one oversized active user turn.

        The opening user message is retained verbatim (including attachments)
        and also supplied to the summarizer for context. Assistant tool calls
        stay paired with their following tool-result message.
        """
        if len(turn) <= 1:
            return [], turn

        opening = turn[0]
        groups = []
        index = 1
        while index < len(turn):
            message = turn[index]
            group = [message]
            if (
                message.get("role") == "assistant"
                and self._tool_use_ids(message.get("content"))
                and index + 1 < len(turn)
                and self._is_tool_result_msg(turn[index + 1])
            ):
                group.append(turn[index + 1])
                index += 1
            groups.append(group)
            index += 1

        kept = []
        kept_chars = self._content_chars(opening.get("content"))
        for group in reversed(groups):
            group_chars = sum(
                self._content_chars(message.get("content")) for message in group
            )
            if kept and kept_chars + group_chars > self._COMPACT_KEEP_CHAR_BUDGET:
                break
            kept.insert(0, group)
            kept_chars += group_chars

        old_count = len(groups) - len(kept)
        if old_count <= 0:
            return [], turn
        old_messages = [message for group in groups[:old_count] for message in group]
        recent_messages = [message for group in kept for message in group]
        # Deliberately include the opening request in both halves: the
        # summarizer needs the goal, while the live context must retain the
        # user's exact text and any image/file attachment bytes.
        return [opening, *old_messages], [opening, *recent_messages]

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

        newest = turns[-1]
        newest_chars = sum(
            self._content_chars(message.get("content")) for message in newest
        )
        if newest_chars > self._COMPACT_KEEP_CHAR_BUDGET:
            old_active, recent_active = self._split_oversized_active_turn(newest)
            if old_active:
                prior = [message for turn in turns[:-1] for message in turn]
                return [*prior, *old_active], recent_active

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
                self._COMPACTION_SUMMARY_PREFIX + "\n\n"
                + summary
            ),
        }
        if recent:
            first = dict(recent[0])
            first_content = first.get("content", [])
            if not isinstance(first_content, list):
                first_content = [{"type": "text", "text": str(first_content)}]
            else:
                first_content = list(first_content)
            while (
                first_content
                and isinstance(first_content[0], dict)
                and first_content[0].get("type") == "text"
                and str(first_content[0].get("text", "")).startswith(
                    self._COMPACTION_SUMMARY_PREFIX
                )
            ):
                first_content.pop(0)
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
            "cacheReadTokens": int(
                getattr(usage, "cache_read_input_tokens", 0) or 0
            ),
            "cacheWriteTokens": int(
                getattr(usage, "cache_creation_input_tokens", 0) or 0
            ),
        }

    def _active_tools(self):
        """The tool set for the current mode: everything in Agent mode, only
        the read-only tools in Ask mode. Office-only schemas are omitted unless
        the workspace or recent user context indicates an Excel/VBA task."""
        if self.mode == "ask":
            tools = [t for t in self.mcp_tools if t.get("name") in READ_ONLY_TOOLS]
        else:
            tools = self.mcp_tools
        if not self._office_tools_relevant():
            tools = [
                tool for tool in tools
                if tool.get("name") not in self._OFFICE_TOOL_NAMES
            ]
        return tools

    def _office_tools_relevant(self) -> bool:
        """Detect explicit Office work without scanning the filesystem again."""
        candidates = [self._env_block]

        def collect(content):
            if isinstance(content, str):
                candidates.append(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text":
                        candidates.append(str(block.get("text", "")))
                    elif block.get("type") == "tool_result":
                        candidates.append(str(block.get("content", "")))
                    elif block.get("type") == "tool_use":
                        candidates.append(
                            json.dumps(block.get("input", {}), default=str)
                        )

        # Recent tool output can discover an Office file after a generic user
        # request. Separately retain several genuine user prompts so a long
        # active tool turn cannot push its original Excel/VBA intent out of the
        # rolling message window.
        for message in self.messages[-12:]:
            collect(message.get("content", []))
        user_prompts = 0
        for message in reversed(self.messages):
            if message.get("role") != "user" or self._is_tool_result_msg(message):
                continue
            collect(message.get("content", []))
            user_prompts += 1
            if user_prompts >= 6:
                break
        return bool(self._OFFICE_CONTEXT_PATTERN.search("\n".join(candidates)))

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

    def _messages_for_request(self):
        """Return an outbound-only history with volatile environment context.

        The existing history and its cache marker are not mutated. Appending the
        workspace snapshot *after* that marker leaves the stable conversation
        prefix reusable while still giving every model turn current environment
        details.
        """
        if not self._env_block:
            return self.messages

        messages = list(self.messages)
        environment = {"type": "text", "text": self._env_block}
        if messages and messages[-1].get("role") == "user":
            latest = dict(messages[-1])
            content = latest.get("content", [])
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            elif isinstance(content, list):
                content = list(content)
            else:
                content = []
            latest["content"] = [*content, environment]
            messages[-1] = latest
        else:
            messages.append({"role": "user", "content": [environment]})
        return messages

    def _execute_tool_timed(self, block):
        """Run one tool and return its result plus elapsed milliseconds."""
        started = time.monotonic()
        result = self.tool_executor.execute(block.name, block.input)
        return result, int((time.monotonic() - started) * 1000)

    @staticmethod
    def _stream_access_denied(exc) -> bool:
        """Return whether only streaming is denied or unsupported."""
        message = str(exc)
        lowered = message.lower()
        response = getattr(exc, "response", None)
        status = getattr(exc, "status_code", None)
        if isinstance(response, dict):
            status = (response.get("ResponseMetadata") or {}).get(
                "HTTPStatusCode", status
            )
        action_denied = status == 403 and "invokemodelwithresponsestream" in lowered
        unsupported = status == 400 and any(
            phrase in lowered
            for phrase in (
                "does not support streaming",
                "doesn't support streaming",
                "streaming is not supported",
                "conversestream is not supported",
                "does not support converse stream",
            )
        )
        return action_denied or unsupported

    def _emit_stream_text(self, stream, callback):
        """Forward text promptly while batching tiny token events for the UI."""
        pending = ""
        last_emit = 0.0
        for value in stream.text_stream:
            if not self.is_processing:
                return False
            pending += str(value or "")
            now = time.monotonic()
            if pending and (
                not last_emit or len(pending) >= 120 or now - last_emit >= 0.05
            ):
                callback(pending)
                pending = ""
                last_emit = now
        if not self.is_processing:
            return False
        if pending:
            callback(pending)
        return True

    def _create_message(self, request_args, on_text_delta=None):
        """Call the API via streaming and return the fully-assembled message.

        Prefer streaming for long requests. If an AWS Organizations policy
        blocks only InvokeModelWithResponseStream, retry with InvokeModel. The UI
        receives incremental text while the provider is generating it.
        """
        emitted_text = False

        def emit(value):
            nonlocal emitted_text
            emitted_text = True
            on_text_delta(value)

        if self._streaming_cache_client is not self.client:
            self._streaming_cache_client = self.client
            self._non_streaming_models.clear()
        model_key = str(request_args.get("model") or "").casefold()
        if model_key in self._non_streaming_models:
            return self.client.messages.create(**request_args)

        try:
            with self.client.messages.stream(**request_args) as stream:
                if on_text_delta is not None:
                    with self._stream_lock:
                        self._active_stream = stream
                    try:
                        completed = self._emit_stream_text(stream, emit)
                    finally:
                        with self._stream_lock:
                            if self._active_stream is stream:
                                self._active_stream = None
                    if not completed:
                        return None
                    return stream.get_final_message()
                if self.is_processing:
                    with self._stream_lock:
                        self._active_stream = stream
                    try:
                        response = stream.get_final_message()
                    finally:
                        with self._stream_lock:
                            if self._active_stream is stream:
                                self._active_stream = None
                    return response if self.is_processing else None
                return stream.get_final_message()
        except Exception as exc:
            if on_text_delta is not None and not self.is_processing:
                return None
            if emitted_text or not self._stream_access_denied(exc):
                raise
            self._non_streaming_models.add(model_key)
            self.tool_executor.log(
                "AWS streaming is unavailable for this connection/model; "
                "using bedrock:InvokeModel (non-streaming) for later turns."
            )
            return self.client.messages.create(**request_args)

    def _process_loop(self, model, max_tokens, temperature,
                     on_text_callback, on_tool_call_callback,
                     on_tool_result_callback, on_error_callback,
                     on_usage_callback=None, on_compaction_callback=None,
                     tools_enabled=True, on_intermediate_text_callback=None,
                     on_stream_callback=None, on_model_status_callback=None):
        """Main agent loop - processes messages and tools."""
        model_turns = 0
        seen_tool_observations = set()
        stale_tool_turns = 0
        finalize_reason = None
        while self.is_processing:
            model_turns += 1
            finalizing = finalize_reason is not None or model_turns > self._MAX_MODEL_TURNS
            if finalizing and finalize_reason is None:
                finalize_reason = (
                    f"The {self._MAX_MODEL_TURNS}-turn tool budget was reached. "
                    "All completed work and tool results are preserved."
                )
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
                    if on_model_status_callback is not None:
                        on_model_status_callback("compaction", model_turns)
                    compacted = self.compact_history(model, force=False)
                    if compacted.get("compacted"):
                        if on_usage_callback is not None:
                            on_usage_callback(
                                compacted.get("inputTokens", 0),
                                compacted.get("outputTokens", 0),
                                compacted.get("cacheReadTokens", 0),
                                compacted.get("cacheWriteTokens", 0),
                            )
                        if on_compaction_callback is not None:
                            on_compaction_callback(compacted)
                except Exception as exc:
                    self.tool_executor.log(
                        f"Automatic context compaction failed; using bounded history: {exc}"
                    )
            if not self.is_processing:
                break
            self._trim_history()
            self._repair_tool_use_pairs()
            self._apply_message_cache()

            # Build request args. The system prompt is cached (an ephemeral
            # breakpoint) so a rich, dynamic prompt costs almost nothing per turn.
            system_text = self.system_prompt
            if self.mode == "ask":
                system_text += ASK_MODE_ADDENDUM
            if finalizing:
                system_text += self._FINALIZATION_ADDENDUM.format(
                    reason=finalize_reason
                )
            request_args = {
                "model": model,
                "max_tokens": max_tokens,
                "system": [{
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }],
                "messages": self._messages_for_request(),
            }

            # Adaptive thinking (the model decides how much to reason before
            # answering) markedly improves coding/VBA accuracy on models that
            # support it. When it's on we do NOT also send temperature — thinking
            # mode constrains sampling, and the newer models reject temperature
            # outright. Models without adaptive thinking (e.g. Haiku 4.5) get a
            # low temperature instead for more deterministic code.
            model_key = str(model).casefold()
            if (
                not finalizing
                and self._model_supports_adaptive_thinking(model)
                and model_key not in self._no_thinking_models
            ):
                request_args["thinking"] = {"type": "adaptive"}
            elif (
                self._model_accepts_temperature(model)
                and model_key not in self._no_temperature_models
            ):
                request_args["temperature"] = temperature

            # Only include tools if enabled (Azure may not support them). Tools
            # are cached too (breakpoint on the last definition). Ask mode
            # exposes only the read-only subset.
            active_tools = self._active_tools()
            if (
                not finalizing
                and tools_enabled
                and active_tools
                and model_key not in self._no_tools_models
            ):
                request_args["tools"] = self._cached_tools(active_tools)

            if not self.is_processing:
                break
            try:
                if on_model_status_callback is not None:
                    on_model_status_callback(
                        "finalizing" if finalizing else "inference", model_turns
                    )
                stream_callback = None
                if on_stream_callback is not None:
                    stream_callback = lambda text: on_stream_callback(text, model_turns)
                response = (
                    self._create_message(request_args, on_text_delta=stream_callback)
                    if stream_callback is not None
                    else self._create_message(request_args)
                )
            except Exception as e:
                if not self.is_processing:
                    break
                msg = str(e)
                # If tools not supported, retry without them
                if (
                    "api_not_supported" in msg
                    and tools_enabled
                    and "tools" in request_args
                ):
                    self._no_tools_models.add(model_key)
                    self.tool_executor.log(
                        "Tools are not supported on this endpoint; retrying without tools."
                    )
                    self._process_loop(model, max_tokens, temperature,
                                      on_text_callback, on_tool_call_callback,
                                      on_tool_result_callback, on_error_callback,
                                      on_usage_callback=on_usage_callback,
                                      on_compaction_callback=on_compaction_callback,
                                      tools_enabled=False,
                                      on_intermediate_text_callback=on_intermediate_text_callback,
                                      on_stream_callback=on_stream_callback,
                                      on_model_status_callback=on_model_status_callback)
                    return
                # If the model rejected a param we sent, drop it and retry once.
                retried = False
                if "temperature" in request_args and self._is_sampling_error(msg):
                    request_args.pop("temperature", None)
                    self._no_temperature_models.add(model_key)
                    retried = True
                if "thinking" in request_args and self._is_thinking_error(msg):
                    # Misclassified — this model doesn't support adaptive
                    # thinking. Drop it and fall back to a low temperature.
                    request_args.pop("thinking", None)
                    self._no_thinking_models.add(model_key)
                    if (
                        self._model_accepts_temperature(model)
                        and model_key not in self._no_temperature_models
                    ):
                        request_args["temperature"] = temperature
                    retried = True
                if retried:
                    response = (
                        self._create_message(request_args, on_text_delta=stream_callback)
                        if stream_callback is not None
                        else self._create_message(request_args)
                    )
                else:
                    raise

            if not self.is_processing:
                break

            # Report token usage for this turn
            if on_usage_callback is not None:
                usage = getattr(response, "usage", None)
                if usage is not None:
                    on_usage_callback(
                        int(getattr(usage, "input_tokens", 0) or 0),
                        int(getattr(usage, "output_tokens", 0) or 0),
                        int(getattr(usage, "cache_read_input_tokens", 0) or 0),
                        int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
                    )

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
            has_visible_text = any(
                getattr(block, "type", None) == "text"
                and str(getattr(block, "text", "")).strip()
                for block in assistant_content
            )
            tool_results = []
            turn_observations = []

            tool_use_blocks = [
                block for block in assistant_content
                if getattr(block, "type", None) == "tool_use"
            ]
            parallel_read_batch = (
                not finalizing
                and self.is_processing
                and len(tool_use_blocks) > 1
                and all(
                    getattr(block, "name", "") in self._PARALLEL_READ_TOOLS
                    for block in tool_use_blocks
                )
            )
            parallel_results = iter(())
            if parallel_read_batch:
                # Announce work from the agent thread in model order; callbacks
                # and UI state are deliberately never touched by worker threads.
                for block in assistant_content:
                    if block.type == "text":
                        callback = (
                            on_intermediate_text_callback
                            if on_intermediate_text_callback is not None
                            else on_text_callback
                        )
                        callback(block.text)
                    elif block.type == "tool_use":
                        on_tool_call_callback(block.name, block.input)
                with ThreadPoolExecutor(
                    max_workers=min(
                        self._MAX_PARALLEL_READ_TOOLS, len(tool_use_blocks)
                    ),
                    thread_name_prefix="agent-read",
                ) as pool:
                    outcomes = list(pool.map(self._execute_tool_timed, tool_use_blocks))
                parallel_results = iter(outcomes)

            # Every tool_use block MUST get a tool_result, even if the user
            # stopped mid-turn — an unpaired tool_use 400s the next request. So
            # we always create a result per block and only gate *execution* on
            # is_processing.
            for block in assistant_content:
                if block.type == "text":
                    if not parallel_read_batch:
                        callback = (
                            on_intermediate_text_callback
                            if has_tool_use and on_intermediate_text_callback is not None
                            else on_text_callback
                        )
                        callback(block.text)

                elif block.type == "tool_use":
                    if finalizing:
                        # A provider should not emit tool calls when no schemas
                        # were supplied. Pair the unexpected block for valid
                        # history, but never execute work beyond the budget.
                        result = (
                            "Tool execution skipped because the tool budget was "
                            "reached. Provide the final summary without tools."
                        )
                    elif parallel_read_batch:
                        result, duration_ms = next(parallel_results)
                        on_tool_result_callback(
                            block.name, block.input, result, duration_ms
                        )
                    elif self.is_processing:
                        # Notify about tool call
                        on_tool_call_callback(block.name, block.input)

                        # Execute tool (timed, so the UI can log/analyse performance)
                        result, duration_ms = self._execute_tool_timed(block)
                        if block.name not in READ_ONLY_TOOLS:
                            self.invalidate_environment_cache()

                        # The UI gets the full result; the model gets a size-capped
                        # copy so one huge output can't dominate the context window.
                        on_tool_result_callback(block.name, block.input, result, duration_ms)
                    else:
                        result = "Tool execution was cancelled by the user."

                    model_result = self._truncate(result)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": model_result,
                        "is_error": self._tool_result_failed(result),
                    })
                    if not finalizing:
                        turn_observations.append(
                            self._tool_observation_fingerprint(
                                block.name, block.input, model_result
                            )
                        )

            if truncated:
                on_error_callback(
                    "⚠️ The response hit the max_tokens limit and was cut off. "
                    "Increase Max Tokens for the full output."
                )

            if has_tool_use:
                # Feed the (always-paired) results back. Stop the loop if the user
                # cancelled or the reply was truncated; otherwise continue so the
                # model can act on the results.
                warning_turn = max(
                    1, self._MAX_MODEL_TURNS - self._MODEL_TURN_WARNING_MARGIN
                )
                if not finalizing and model_turns == warning_turn:
                    remaining = self._MAX_MODEL_TURNS - model_turns
                    tool_results.append({
                        "type": "text",
                        "text": (
                            f"Execution budget notice: {remaining} tool-enabled model "
                            "turns remain. Stop expanding scope; finish the current "
                            "high-impact change, run the narrowest necessary checks, "
                            "and provide the final answer. Batch independent work."
                        ),
                    })
                self.messages.append({"role": "user", "content": tool_results})
                if not self.is_processing or truncated:
                    break
                if finalizing:
                    fallback = (
                        "I reached this request's tool budget. Work completed so far "
                        "and its tool results are saved, but the model did not produce "
                        "a final summary. Please review the latest results or ask me "
                        "to continue with the remaining work."
                    )
                    self.messages.append({
                        "role": "assistant",
                        "content": [{"type": "text", "text": fallback}],
                    })
                    on_text_callback(fallback)
                    break

                if turn_observations and all(
                    observation in seen_tool_observations
                    for observation in turn_observations
                ):
                    stale_tool_turns += 1
                else:
                    stale_tool_turns = 0
                seen_tool_observations.update(turn_observations)
                if stale_tool_turns >= self._MAX_STALE_TOOL_TURNS:
                    finalize_reason = (
                        "Multiple tool turns repeated observations already seen in "
                        "this request without producing new information."
                    )
            else:
                if finalizing and not has_visible_text:
                    fallback = (
                        "I reached this request's tool budget. Work and tool results "
                        "up to this point are saved, but no final summary was returned. "
                        "Please ask me to continue if more work is needed."
                    )
                    self.messages[-1]["content"].append(
                        {"type": "text", "text": fallback}
                    )
                    on_text_callback(fallback)
                break
