"""
MCP Tool Executor - Handles execution of all MCP tools
Includes path sandboxing, dangerous command blocking, and permission prompts.
"""

import ast
import fnmatch
import os
import json
import platform
import shlex
import signal
import ssl
import stat
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import tokenize
import datetime
import re
import html as html_lib
import urllib.error
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional, Callable


# Commands that are always blocked (case-insensitive regex patterns)
BLOCKED_COMMAND_PATTERNS = [
    r'\brm\s+-rf\s+[/\\]',            # rm -rf /
    r'\bformat\s+[a-zA-Z]:',           # format C:
    r'\bmkfs\b',                        # mkfs
    r'\bdd\s+if=',                      # dd if=
    r'>\s*/dev/sd[a-z]',               # write to raw disk
    r'\b:(){ :\|:& };:',              # fork bomb
    r'\bshutdown\b',                    # shutdown
    r'\breboot\b',                      # reboot
    r'\binit\s+[0-6]',                 # init runlevel
    r'\bhalt\b',                        # halt
    r'\bpoweroff\b',                    # poweroff
]

# Tools that do not mutate the workspace/system — the full set allowed in Ask
# mode. ``update_plan`` changes only model-visible bookkeeping. Everything not
# listed here mutates state (writes, deletes, runs commands) and is rejected
# while the executor is in read-only mode.
READ_ONLY_TOOLS = {
    "update_plan",
    "read_file", "list_directory", "search_files", "search_in_files",
    "get_file_info", "check_python", "inspect_python_symbols", "analyze_error", "web_search",
    "fetch_webpage", "read_vba",
}

_SEARCH_IGNORED_DIRS = {
    ".data", ".git", ".hg", ".svn", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".tox", ".venv", "__pycache__", "build", "dist", "env", "node_modules",
    "site-packages", "venv",
}
_SEARCH_MAX_FILE_BYTES = 2 * 1024 * 1024
_PROCESS_OUTPUT_CHAR_CAP = 100_000


class _ProcessCancelled(RuntimeError):
    """Internal signal used when the user stops an active tool process."""

# Warn (log) but allow these patterns
WARNED_COMMAND_PATTERNS = [
    r'\brm\s+-rf\b',                   # rm -rf (not root)
    r'\bsudo\b',                        # sudo
    r'\bcurl\b.*\|\s*(ba)?sh',         # curl | bash
    r'\bwget\b.*\|\s*(ba)?sh',         # wget | bash
    r'\bchmod\s+777\b',               # chmod 777
    r'\bnpm\s+install\s+-g\b',        # global npm install
    r'\bpip\s+install\b(?!.*--user)',  # pip install without --user
]


class SimpleHTMLTextExtractor(HTMLParser):
    """Simple HTML parser to extract text content."""
    
    def __init__(self):
        super().__init__()
        self.text_parts = []
        self.skip_tags = {'script', 'style', 'nav', 'footer', 'header', 'aside'}
        self.current_tag = None
        
    def handle_starttag(self, tag, attrs):
        self.current_tag = tag
        
    def handle_endtag(self, tag):
        if tag in ('p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.text_parts.append('\n')
        self.current_tag = None
        
    def handle_data(self, data):
        if self.current_tag not in self.skip_tags:
            text = data.strip()
            if text:
                self.text_parts.append(text + ' ')
    
    def get_text(self):
        return ''.join(self.text_parts).strip()


class DuckDuckGoResultParser(HTMLParser):
    """Extract result links and snippets from DuckDuckGo HTML/Lite pages."""

    _LINK_CLASSES = {"result__a", "result-link"}
    _SNIPPET_CLASSES = {"result__snippet", "result-snippet"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.snippets = []
        self._link = None
        self._link_depth = 0
        self._snippet_parts = None
        self._snippet_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set(attrs.get("class", "").split())

        if self._link_depth:
            self._link_depth += 1
        elif tag == "a" and classes.intersection(self._LINK_CLASSES):
            self._link = {"url": attrs.get("href", ""), "parts": []}
            self._link_depth = 1

        if self._snippet_depth:
            self._snippet_depth += 1
        elif classes.intersection(self._SNIPPET_CLASSES):
            self._snippet_parts = []
            self._snippet_depth = 1

    def handle_endtag(self, tag):
        if self._link_depth:
            self._link_depth -= 1
            if self._link_depth == 0 and self._link is not None:
                title = " ".join(self._link["parts"]).strip()
                if title and self._link["url"]:
                    self.links.append((self._link["url"], title))
                self._link = None

        if self._snippet_depth:
            self._snippet_depth -= 1
            if self._snippet_depth == 0 and self._snippet_parts is not None:
                self.snippets.append(" ".join(self._snippet_parts).strip())
                self._snippet_parts = None

    def handle_data(self, data):
        text = " ".join(data.split())
        if not text:
            return
        if self._link is not None:
            self._link["parts"].append(text)
        if self._snippet_parts is not None:
            self._snippet_parts.append(text)


class MCPToolExecutor:
    """Executes MCP tools and returns results. Includes safety features and permission prompts."""

    def __init__(self, log_callback: Optional[Callable[[str], None]] = None,
                 sandbox_root: Optional[str] = None,
                 permission_callback: Optional[Callable[[str, str], bool]] = None,
                 file_permission_callback: Optional[Callable[[str, str, str, str], bool]] = None,
                 file_change_callback: Optional[Callable[[str, str, str, str], None]] = None):
        """
        Args:
            log_callback: Function to call for logging tool activity.
            sandbox_root: If set, restricts file operations to this directory.
            permission_callback: Function to request user permission for terminal commands.
                                 Takes (command, description) and returns True if approved.
            file_permission_callback: Function to request approval for file changes.
                                 Takes (path, old_content, new_content, action) and
                                 returns True if approved.
            file_change_callback: Called after a text file is changed successfully.
                                 Takes (path, old_content, new_content, action).
        """
        log_sink: Callable[[str], None] = log_callback or print
        self._log_lock = threading.RLock()

        def synchronized_log(message: str) -> None:
            # Independent read-only tools may run concurrently. Serialize an
            # arbitrary host callback so GUI/event sinks never need to be
            # thread-safe merely to receive executor diagnostics.
            with self._log_lock:
                log_sink(message)

        self.log: Callable[[str], None] = synchronized_log
        self._sandbox_root: Optional[Path] = (
            Path(sandbox_root).resolve() if sandbox_root else None
        )
        self._permission_callback: Optional[Callable[[str, str], bool]] = permission_callback
        self._file_permission_callback = file_permission_callback
        self._file_change_callback = file_change_callback
        self._auto_approve_commands = False  # Can be toggled by user
        self._auto_approve_files = False      # Can be toggled by user
        self._process_lock = threading.Lock()
        self._current_process = None
        self._cancel_event = threading.Event()
        # Ask mode: when True, every non-read-only tool is rejected before it
        # runs — a hard guarantee on top of the model-side tool filtering.
        self.read_only = False

    @property
    def sandbox_root(self) -> Optional[Path]:
        return self._sandbox_root

    @sandbox_root.setter
    def sandbox_root(self, value: Optional[str]):
        self._sandbox_root = Path(value).resolve() if value else None

    def _check_path_sandbox(self, path: str) -> Path:
        """
        Resolve a path and verify it falls within the sandbox root.
        Raises PermissionError if the path escapes the sandbox.
        """
        candidate = Path(path).expanduser()
        if not candidate.is_absolute() and self._sandbox_root is not None:
            candidate = self._sandbox_root / candidate
        p = candidate.resolve()

        if self._sandbox_root is not None:
            try:
                p.relative_to(self._sandbox_root)
            except ValueError:
                raise PermissionError(
                    f"Access denied: '{p}' is outside the allowed workspace "
                    f"'{self._sandbox_root}'. Change your working directory first."
                )
        return p

    def _display_path(self, path: Path) -> str:
        """Return a stable workspace-relative path when possible."""
        try:
            if self._sandbox_root is not None:
                return path.relative_to(self._sandbox_root).as_posix()
        except ValueError:
            pass
        return str(path)

    @staticmethod
    def _bounded_process_output(value: str) -> str:
        """Keep command output useful without flooding model/UI memory."""
        text = str(value or "")
        if len(text) <= _PROCESS_OUTPUT_CHAR_CAP:
            return text
        keep = _PROCESS_OUTPUT_CHAR_CAP // 2
        omitted = len(text) - (keep * 2)
        return (
            text[:keep]
            + f"\n\n[... {omitted} output characters omitted ...]\n\n"
            + text[-keep:]
        )

    @staticmethod
    def _glob_matches(relative_path: Path, pattern: str) -> bool:
        normalized = relative_path.as_posix()
        return (
            fnmatch.fnmatch(relative_path.name, pattern)
            or fnmatch.fnmatch(normalized, pattern)
            or relative_path.match(pattern)
        )

    @staticmethod
    def _python_syntax_diagnostic(path: Path) -> tuple[dict | None, int]:
        """Parse one Python source file without importing or executing it."""
        try:
            with tokenize.open(path) as source_file:
                source = source_file.read()
            ast.parse(source, filename=str(path))
            return None, len(source.splitlines())
        except SyntaxError as exc:
            return {
                "file": str(path),
                "line": int(exc.lineno or 0),
                "column": int(exc.offset or 0),
                "error_type": type(exc).__name__,
                "message": str(exc.msg or exc),
                "source": (exc.text or "").rstrip(),
            }, 0
        except (LookupError, OSError, UnicodeError) as exc:
            return {
                "file": str(path),
                "line": 0,
                "column": 0,
                "error_type": type(exc).__name__,
                "message": str(exc),
                "source": "",
            }, 0

    def _python_syntax_note(self, path: Path) -> str:
        if path.suffix.lower() != ".py":
            return ""
        error, _line_count = self._python_syntax_diagnostic(path)
        if error is None:
            return "\nPython syntax check: passed."
        return (
            "\nPython syntax check: FAILED - "
            f"{error['error_type']} at {self._display_path(path)}:"
            f"{error['line']}:{error['column']}: {error['message']}"
        )

    def _check_command_safety(self, command: str) -> tuple[bool, str]:
        """
        Check if a shell command is safe to execute.
        Returns (is_safe, message).
        """
        cmd_lower = command.lower().strip()

        # Check blocked patterns
        for pattern in BLOCKED_COMMAND_PATTERNS:
            if re.search(pattern, cmd_lower):
                return False, (
                    f"🚫 BLOCKED: Command matches dangerous pattern '{pattern}'. "
                    f"This command could cause irreversible damage."
                )

        # Check warned patterns (allow but log)
        warnings = []
        for pattern in WARNED_COMMAND_PATTERNS:
            if re.search(pattern, cmd_lower):
                warnings.append(pattern)

        if warnings:
            self.log(f"⚠️ Warning: command matched patterns: {warnings}")

        return True, ""

    def reset_cancellation(self) -> None:
        """Prepare the executor for a new user turn."""
        self._cancel_event.clear()

    @staticmethod
    def _terminate_process(process) -> None:
        if process is None or process.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    def cancel_current_process(self) -> None:
        """Cancel future tools and terminate the active terminal/Python process."""
        self._cancel_event.set()
        with self._process_lock:
            process = self._current_process
        self._terminate_process(process)

    def _run_cancellable_process(self, command, *, shell: bool, cwd: str,
                                 timeout_seconds: int, env=None):
        """Run a subprocess that responds promptly to the chat Stop action."""
        if self._cancel_event.is_set():
            raise _ProcessCancelled()
        popen_args = {
            "shell": shell,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "errors": "replace",
            "cwd": cwd,
            "env": env,
        }
        if os.name != "nt":
            popen_args["start_new_session"] = True
        process = subprocess.Popen(command, **popen_args)
        with self._process_lock:
            self._current_process = process
        started = time.monotonic()
        try:
            while True:
                if self._cancel_event.is_set():
                    self._terminate_process(process)
                    try:
                        process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                    raise _ProcessCancelled()
                remaining = timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    self._terminate_process(process)
                    try:
                        process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                    raise subprocess.TimeoutExpired(command, timeout_seconds)
                try:
                    stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                    return subprocess.CompletedProcess(
                        command, process.returncode, stdout=stdout, stderr=stderr
                    )
                except subprocess.TimeoutExpired:
                    continue
        finally:
            with self._process_lock:
                if self._current_process is process:
                    self._current_process = None

    def execute(self, tool_name: str, tool_input: dict) -> str:
        """Route tool calls to the correct handler."""
        if self._cancel_event.is_set():
            return "Tool execution was cancelled by the user."
        if self.read_only and tool_name not in READ_ONLY_TOOLS:
            self.log(f"🚫 Blocked '{tool_name}' — Ask mode is read-only")
            return (f"Error: '{tool_name}' is disabled in Ask mode (read-only). "
                    "No files or system state may be changed. Explain the change "
                    "instead and ask the user to switch to Agent mode to apply it.")
        handler = getattr(self, f"_tool_{tool_name}", None)
        if handler is None:
            return f"Error: Unknown tool '{tool_name}'"
        try:
            return handler(**tool_input)
        except PermissionError as e:
            self.log(f"🚫 Permission denied: {e}")
            return f"Permission Error: {e}"
        except Exception as e:
            return f"Error executing {tool_name}: {str(e)}"

    def _tool_update_plan(self, steps: list, explanation: str = "") -> str:
        """Validate and echo a bounded plan into the durable model history."""
        if not isinstance(steps, list) or not 2 <= len(steps) <= 12:
            return "Error: A plan must contain between 2 and 12 steps."
        allowed = {"pending", "in_progress", "completed"}
        normalized = []
        for index, item in enumerate(steps, 1):
            if not isinstance(item, dict):
                return f"Error: Plan step {index} must be an object."
            if not isinstance(item.get("step"), str):
                return f"Error: Plan step {index} description must be text."
            if not isinstance(item.get("status"), str):
                return f"Error: Plan step {index} status must be text."
            text = " ".join(item["step"].split())
            status = item["status"].strip().lower()
            if not text:
                return f"Error: Plan step {index} must have a description."
            if status not in allowed:
                return (
                    f"Error: Plan step {index} has invalid status '{status}'. "
                    "Use pending, in_progress, or completed."
                )
            normalized.append({"step": text[:240], "status": status})

        active = sum(step["status"] == "in_progress" for step in normalized)
        incomplete = any(step["status"] != "completed" for step in normalized)
        if active > 1 or (incomplete and active != 1):
            return "Error: An unfinished plan must have exactly one in_progress step."

        if not isinstance(explanation, str):
            return "Error: Plan explanation must be text."
        payload = {
            "ok": True,
            "explanation": " ".join(explanation.split())[:400],
            "completed": sum(step["status"] == "completed" for step in normalized),
            "total": len(normalized),
            "steps": normalized,
        }
        self.log(f"Plan updated: {payload['completed']}/{payload['total']} completed")
        return json.dumps(payload, ensure_ascii=False)

    # ─── File Tools ──────────────────────────────────────────

    # Files bigger than this are paginated so a single read can't blow the
    # context window. The model can request more with offset/limit.
    _READ_DEFAULT_LINES = 400
    _READ_MAX_LINES = 2000
    _READ_CHAR_BUDGET = 18_000

    def _tool_read_file(self, path: str, offset: int = 1, limit: int = None) -> str:
        """Read a file and return it with 1-based line numbers.

        Line numbers let the model reference and edit exact locations. Large
        files are paginated: `offset` is the first line (1-based), `limit` the
        max number of lines. Each page also has a character budget so it reaches
        the model intact instead of being middle-truncated. Binary/Office files
        (.xlsm, .docx, etc.) should be
        read with the dedicated tools instead — this returns a hint for those.
        """
        p = self._check_path_sandbox(path)
        if not p.exists():
            return f"Error: File not found: {p}"
        if not p.is_file():
            return f"Error: Path is not a file: {p}"

        # Steer the model to the right tool for binary Office containers.
        if p.suffix.lower() in {".xlsm", ".xlsb", ".xls", ".docm", ".dotm", ".xlam"}:
            return (
                f"'{p.name}' is a binary Office workbook — read_file cannot show its "
                f"contents. Use read_vba to extract its macros/modules instead."
            )

        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return f"Error reading file: {e}"

        lines = content.splitlines()
        total = len(lines)

        try:
            offset = max(1, int(offset))
        except (TypeError, ValueError):
            offset = 1
        if limit is None:
            limit = self._READ_DEFAULT_LINES
        try:
            limit = min(self._READ_MAX_LINES, max(1, int(limit)))
        except (TypeError, ValueError):
            limit = self._READ_DEFAULT_LINES

        start = offset - 1
        if start >= total and total:
            return f"Error: offset {offset} is beyond the end of {p} ({total} lines)."
        requested_end = min(total, start + limit)
        width = len(str(requested_end)) if requested_end else 1
        rendered_lines = []
        rendered_chars = 0
        line_truncated = False
        for index in range(start, requested_end):
            rendered = f"{index + 1:>{width}}\t{lines[index]}"
            if rendered_lines and rendered_chars + len(rendered) + 1 > self._READ_CHAR_BUDGET:
                break
            if not rendered_lines and len(rendered) > self._READ_CHAR_BUDGET:
                rendered = rendered[:self._READ_CHAR_BUDGET] + " ... [line truncated]"
                line_truncated = True
            rendered_lines.append(rendered)
            rendered_chars += len(rendered) + 1
            if line_truncated:
                break
        end = start + len(rendered_lines)
        numbered = "\n".join(rendered_lines)

        self.log(f"📖 Read file: {p} (lines {start + 1}-{end} of {total})")

        header = f"File: {p} ({total} lines total)"
        if end < total:
            header += (f" — showing lines {start + 1}-{end}. "
                       f"Call read_file again with offset={end + 1} for more.")
        elif start > 0:
            header += f" — showing lines {start + 1}-{end}."
        return header + "\n" + numbered

    def _request_file_change(self, path: Path, old: str, new: str, action: str) -> bool:
        """Ask the user to approve a file change (shows a diff). True if approved."""
        if self._auto_approve_files or not self._file_permission_callback:
            return True
        return bool(self._file_permission_callback(str(path), old, new, action))

    def _notify_file_change(self, path: Path, old: str, new: str, action: str) -> None:
        """Report a completed change without allowing UI failures to fail the tool."""
        if not self._file_change_callback:
            return
        try:
            self._file_change_callback(str(path), old, new, action)
        except Exception as exc:
            self.log(f"Could not report file change for {path}: {exc}")

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        """Replace a file atomically so an interrupted write cannot truncate it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        previous_mode = None
        if path.exists():
            try:
                previous_mode = stat.S_IMODE(path.stat().st_mode)
            except OSError:
                previous_mode = None
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if previous_mode is not None:
                os.chmod(temporary, previous_mode)
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _tool_write_file(self, path: str, content: str) -> str:
        p = self._check_path_sandbox(path)
        try:
            existed = p.exists() and p.is_file()
            old = ""
            if existed:
                try:
                    old = p.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    old = ""

            action = "Overwrite" if existed else "Create"
            if not self._request_file_change(p, old, content, action):
                self.log(f"⛔ File {action.lower()} rejected by user: {p}")
                return f"The user rejected the request to {action.lower()} {p}."

            self._atomic_write_bytes(p, content.encode("utf-8"))
            self._notify_file_change(p, old, content, action)
            verb = "Overwrote" if existed else "Created"
            self.log(f"✍️ {verb} file: {p} ({len(content)} chars)")
            return (
                f"Successfully wrote {len(content)} characters to {p}"
                + self._python_syntax_note(p)
            )
        except Exception as e:
            return f"Error writing file: {e}"

    @staticmethod
    def _normalize_newlines(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n")

    @staticmethod
    def _locate_loose(content: str, old: str):
        """Find line-aligned matches of `old` in `content`, ignoring trailing
        whitespace per line (tolerates trailing-space / indentation drift).
        Returns a list of (start_line, end_line) 0-based, end-exclusive, or None.
        """
        content_lines = content.split("\n")
        old_lines = old.split("\n")
        if old_lines and old_lines[-1] == "":
            old_lines = old_lines[:-1]
        if not old_lines:
            return None
        stripped_old = [ln.rstrip() for ln in old_lines]
        n = len(old_lines)
        matches = []
        for i in range(len(content_lines) - n + 1):
            if [content_lines[i + j].rstrip() for j in range(n)] == stripped_old:
                matches.append((i, i + n))
        return matches or None

    @staticmethod
    def _apply_loose(content: str, spans, new: str, replace_all: bool) -> str:
        content_lines = content.split("\n")
        new_block = new.split("\n")
        if new_block and new_block[-1] == "":
            new_block = new_block[:-1]
        if not replace_all:
            spans = spans[:1]
        for start, end in sorted(spans, reverse=True):  # end-first keeps indices valid
            content_lines[start:end] = new_block
        return "\n".join(content_lines)

    def _tool_edit_file(self, path: str, old_text: str, new_text: str,
                        replace_all: bool = False) -> str:
        p = self._check_path_sandbox(path)
        if not p.exists():
            return f"Error: File not found: {p}"
        try:
            # Read raw so we can detect the real line-ending style — read_text()
            # would normalize CRLF→LF and we'd silently rewrite the whole file.
            raw = p.read_bytes()
        except Exception as e:
            return f"Error reading file: {e}"

        uses_crlf = b"\r\n" in raw
        original = raw.decode("utf-8", errors="replace")
        content = self._normalize_newlines(original)
        old = self._normalize_newlines(old_text)
        new = self._normalize_newlines(new_text)

        if old == "":
            return "Error: old_text is empty. Provide the exact text to replace."

        count = content.count(old)
        matched_via = "exact"

        if count == 0:
            # Fallback: line-aligned match tolerant of trailing whitespace and
            # CRLF/LF drift — the usual cause of "text not found" on Windows.
            located = self._locate_loose(content, old)
            if not located:
                return (
                    f"Error: Could not find the specified text in {p}. "
                    f"Read the file first and copy old_text exactly, including "
                    f"indentation. Include a few surrounding lines to anchor it."
                )
            if len(located) > 1 and not replace_all:
                return (
                    f"Error: old_text matches {len(located)} places in {p} "
                    f"(whitespace-insensitive). Add more surrounding context to "
                    f"make it unique, or pass replace_all=true."
                )
            new_content = self._apply_loose(content, located, new, replace_all)
            n = len(located) if replace_all else 1
            matched_via = "whitespace-insensitive"
        else:
            if count > 1 and not replace_all:
                return (
                    f"Error: old_text appears {count} times in {p}. Add more "
                    f"surrounding context to make it unique, or pass "
                    f"replace_all=true to replace every occurrence."
                )
            new_content = content.replace(old, new, count if replace_all else 1)
            n = count if replace_all else 1

        if new_content == content:
            return f"No changes made: old_text and new_text are identical in {p}."

        out_new = new_content.replace("\n", "\r\n") if uses_crlf else new_content

        if not self._request_file_change(p, original, out_new, "Edit"):
            self.log(f"⛔ File edit rejected by user: {p}")
            return f"The user rejected the request to edit {p}."

        try:
            # Write bytes atomically so the chosen line endings are preserved
            # and an interrupted write cannot leave a partially written file.
            self._atomic_write_bytes(p, out_new.encode("utf-8"))
        except Exception as e:
            return f"Error writing file: {e}"

        self._notify_file_change(p, original, out_new, "Edit")

        self.log(f"✏️ Edited file: {p} ({matched_via}, {n} replacement(s))")
        return (
            f"Successfully edited {p} — {n} replacement(s) [{matched_via} match]."
            + self._python_syntax_note(p)
        )

    # ─── Directory Tools ─────────────────────────────────────

    def _tool_list_directory(self, path: str) -> str:
        p = self._check_path_sandbox(path)
        if not p.exists():
            return f"Error: Directory not found: {p}"
        if not p.is_dir():
            return f"Error: Path is not a directory: {p}"
        try:
            entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            lines = []
            for entry in entries:
                prefix = "📁" if entry.is_dir() else "📄"
                size = ""
                if entry.is_file():
                    try:
                        s = entry.stat().st_size
                        size = f" ({s} bytes)"
                    except OSError:
                        size = " (size unknown)"
                lines.append(f"  {prefix} {entry.name}{size}")
            self.log(f"📂 Listed directory: {p} ({len(entries)} entries)")
            return f"Directory: {p}\n" + "\n".join(lines) if lines else f"Directory {p} is empty."
        except Exception as e:
            return f"Error listing directory: {e}"

    def _tool_create_directory(self, path: str) -> str:
        p = self._check_path_sandbox(path)
        try:
            if p.exists():
                if p.is_dir():
                    return f"Directory already exists: {p}"
                return f"Error: A file already exists at {p}"
            if not self._request_file_change(p, "", "[directory]", "Create directory"):
                self.log(f"⛔ Directory creation rejected by user: {p}")
                return f"The user rejected the request to create directory {p}."
            p.mkdir(parents=True, exist_ok=True)
            self.log(f"📁 Created directory: {p}")
            return f"Successfully created directory: {p}"
        except Exception as e:
            return f"Error creating directory: {e}"

    def _tool_delete_path(self, path: str) -> str:
        p = self._check_path_sandbox(path)
        if not p.exists():
            return f"Error: Path not found: {p}"
        try:
            if p.is_file():
                try:
                    if p.stat().st_size <= _SEARCH_MAX_FILE_BYTES:
                        old = p.read_text(encoding="utf-8", errors="replace")
                    else:
                        old = f"[File contents omitted: {p.stat().st_size} bytes]"
                except Exception:
                    old = ""
                if not self._request_file_change(p, old, "", "Delete file"):
                    self.log(f"⛔ File deletion rejected by user: {p}")
                    return f"The user rejected the request to delete {p}."
                p.unlink()
                self._notify_file_change(p, old, "", "Delete")
                self.log(f"🗑️ Deleted file: {p}")
                return f"Successfully deleted file: {p}"
            elif p.is_dir():
                entries = sorted(child.name for child in p.iterdir())
                preview = "[directory]\n" + "\n".join(entries[:100])
                if len(entries) > 100:
                    preview += f"\n... and {len(entries) - 100} more entries"
                if not self._request_file_change(p, preview, "", "Delete directory"):
                    self.log(f"⛔ Directory deletion rejected by user: {p}")
                    return f"The user rejected the request to delete directory {p}."
                shutil.rmtree(p)
                self.log(f"🗑️ Deleted directory: {p}")
                return f"Successfully deleted directory: {p}"
            else:
                return f"Error: Unknown path type: {p}"
        except Exception as e:
            return f"Error deleting path: {e}"

    def _tool_move_path(self, source: str, destination: str) -> str:
        src = self._check_path_sandbox(source)
        dst = self._check_path_sandbox(destination)
        if not src.exists():
            return f"Error: Source not found: {src}"
        if src == dst:
            return f"No changes made: source and destination are both {src}."
        try:
            if not self._request_file_change(
                src,
                f"Path: {src}",
                f"Path: {dst}",
                "Move or rename",
            ):
                self.log(f"⛔ Move rejected by user: {src} → {dst}")
                return f"The user rejected the request to move {src} to {dst}."
            shutil.move(str(src), str(dst))
            self.log(f"📦 Moved: {src} → {dst}")
            return f"Successfully moved {src} to {dst}"
        except Exception as e:
            return f"Error moving path: {e}"

    # ─── Terminal Tool ───────────────────────────────────────

    def _tool_run_terminal_command(self, command: str, working_directory: str = None,
                                   timeout_seconds: int = 120) -> str:
        # Safety check
        is_safe, message = self._check_command_safety(command)
        if not is_safe:
            self.log(f"🚫 Blocked command: {command}")
            return message

        # The working directory must stay inside the sandbox like every file
        # path. Checked before prompting so the user is never asked to approve
        # a command that would be refused anyway.
        if working_directory:
            cwd = str(self._check_path_sandbox(working_directory))
        else:
            # Web sessions must not change the process-wide cwd: one browser
            # tab should never affect another session's terminal commands.
            cwd = str(self._sandbox_root) if self._sandbox_root else os.getcwd()

        # Permission check - ask user before running
        if not self._auto_approve_commands and self._permission_callback:
            description = self._get_command_description(command)
            approved = self._permission_callback(command, description)
            if not approved:
                self.log(f"⛔ Command rejected by user: {command}")
                return "Command was rejected by user. The user chose not to run this command."

        try:
            timeout_seconds = min(max(10, int(timeout_seconds)), 600)
        except (TypeError, ValueError):
            timeout_seconds = 120

        self.log(f"💻 Running command: {command}")
        try:
            result = self._run_cancellable_process(
                command,
                shell=True,
                cwd=cwd,
                timeout_seconds=timeout_seconds,
            )
            output = ""
            if result.stdout:
                output += f"STDOUT:\n{self._bounded_process_output(result.stdout)}\n"
            if result.stderr:
                output += f"STDERR:\n{self._bounded_process_output(result.stderr)}\n"
            output += f"EXIT CODE: {result.returncode}"
            self.log(f"  ↳ Exit code: {result.returncode}")
            return output if output.strip() else "Command completed with no output."
        except _ProcessCancelled:
            return "Tool execution was cancelled by the user."
        except subprocess.TimeoutExpired:
            return (f"Error: Command timed out after {timeout_seconds} seconds. "
                    f"For long installs/builds, retry with a larger timeout_seconds (max 600).")
        except Exception as e:
            return f"Error running command: {e}"

    def _get_command_description(self, command: str) -> str:
        """Generate a human-readable description of what a command does."""
        cmd_lower = command.lower().strip()
        
        if cmd_lower.startswith('pip install'):
            return "Install Python packages"
        elif cmd_lower.startswith('npm install'):
            return "Install Node.js packages"
        elif cmd_lower.startswith('git '):
            return "Run Git version control command"
        elif cmd_lower.startswith('python ') or cmd_lower.startswith('py '):
            return "Run Python script"
        elif cmd_lower.startswith('node '):
            return "Run Node.js script"
        elif 'mkdir' in cmd_lower:
            return "Create directory"
        elif 'rm ' in cmd_lower or 'del ' in cmd_lower:
            return "Delete files/folders"
        elif 'cd ' in cmd_lower:
            return "Change directory"
        elif 'ls' in cmd_lower or 'dir' in cmd_lower:
            return "List directory contents"
        elif 'cat ' in cmd_lower or 'type ' in cmd_lower:
            return "Display file contents"
        elif 'curl ' in cmd_lower or 'wget ' in cmd_lower:
            return "Download from web"
        else:
            return "Execute shell command"

    def set_auto_approve(self, enabled: bool):
        """Enable or disable auto-approval of commands."""
        self._auto_approve_commands = enabled
        self.log(f"🔧 Auto-approve commands: {'ON' if enabled else 'OFF'}")

    def set_auto_approve_files(self, enabled: bool):
        """Enable or disable auto-approval of file changes."""
        self._auto_approve_files = enabled
        self.log(f"🔧 Auto-approve file changes: {'ON' if enabled else 'OFF'}")

    # ─── Search Tools ────────────────────────────────────────

    @staticmethod
    def _walk_project(root: Path):
        """Walk source files deterministically while skipping generated trees."""
        for current, directories, files in os.walk(root):
            directories[:] = sorted(
                directory
                for directory in directories
                if directory not in _SEARCH_IGNORED_DIRS
            )
            yield Path(current), directories, sorted(files)

    def _tool_search_files(self, directory: str, pattern: str) -> str:
        p = self._check_path_sandbox(directory)
        if not p.exists():
            return f"Error: Directory not found: {p}"
        if not p.is_dir():
            return f"Error: Search path is not a directory: {p}"
        try:
            matches = []
            truncated = False
            for current, directories, files in self._walk_project(p):
                for name in [*directories, *files]:
                    candidate = current / name
                    relative = candidate.relative_to(p)
                    if self._glob_matches(relative, pattern):
                        suffix = "/" if candidate.is_dir() else ""
                        matches.append(relative.as_posix() + suffix)
                        if len(matches) >= 100:
                            truncated = True
                            break
                if truncated:
                    break
            self.log(f"🔍 Searched for '{pattern}' in {p}: {len(matches)} results")
            if not matches:
                return f"No files matching '{pattern}' found in {p}"
            qualifier = "at least " if truncated else ""
            result = f"Found {qualifier}{len(matches)} matches:\n" + "\n".join(matches)
            if truncated:
                result += "\n... results capped at 100. Narrow the directory or pattern for more."
            return result
        except Exception as e:
            return f"Error searching files: {e}"

    def _tool_search_in_files(self, directory: str, query: str, file_pattern: str = "*") -> str:
        p = self._check_path_sandbox(directory)
        if not p.exists():
            return f"Error: Directory not found: {p}"
        if not p.is_dir():
            return f"Error: Search path is not a directory: {p}"
        try:
            # The tool is documented as accepting a regex; honor that. If the
            # query isn't a valid regex, fall back to a literal substring match
            # so a stray '(' never turns into zero results.
            try:
                rx = re.compile(query, re.IGNORECASE)
                matcher = lambda line: rx.search(line)
            except re.error:
                q = query.lower()
                matcher = lambda line: q in line.lower()

            results = []
            files_scanned = 0
            skipped_large = 0
            for current, _directories, files in self._walk_project(p):
                for name in files:
                    fpath = current / name
                    relative = fpath.relative_to(p)
                    if not self._glob_matches(relative, file_pattern):
                        continue
                    try:
                        if fpath.stat().st_size > _SEARCH_MAX_FILE_BYTES:
                            skipped_large += 1
                            continue
                    except OSError:
                        continue
                    files_scanned += 1
                    try:
                        text = fpath.read_text(encoding="utf-8", errors="ignore")
                        for i, line in enumerate(text.splitlines(), 1):
                            if matcher(line):
                                results.append(f"  {relative.as_posix()}:{i}: {line.strip()}")
                                if len(results) >= 100:
                                    break
                    except (OSError, UnicodeDecodeError):
                        continue
                    if len(results) >= 100:
                        break
                if len(results) >= 100:
                    break
            self.log(f"🔎 Searched for '{query}' in {p}: {len(results)} matches")
            if not results:
                return (
                    f"No matches for '{query}' in {p} "
                    f"({files_scanned} files scanned, {skipped_large} large files skipped)."
                )
            suffix = (
                "\n... results capped at 100; narrow the query for more."
                if len(results) >= 100 else ""
            )
            return (
                f"Found {len(results)} matches in {files_scanned} files:\n"
                + "\n".join(results)
                + suffix
            )
        except Exception as e:
            return f"Error searching in files: {e}"

    # ─── Info Tool ───────────────────────────────────────────

    def _tool_get_file_info(self, path: str) -> str:
        p = self._check_path_sandbox(path)
        if not p.exists():
            return f"Error: Path not found: {p}"
        try:
            stat = p.stat()
            info = {
                "path": str(p),
                "type": "directory" if p.is_dir() else "file",
                "size_bytes": stat.st_size,
                "modified": datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "created": datetime.datetime.fromtimestamp(stat.st_ctime).isoformat(),
            }
            if p.is_file():
                info["extension"] = p.suffix
            self.log(f"ℹ️ File info: {p}")
            return json.dumps(info, indent=2)
        except Exception as e:
            return f"Error getting file info: {e}"

    # ─── Python Runner with Auto-Fix Support ─────────────────

    def _tool_check_python(self, path: str, recursive: bool = True,
                           max_files: int = 200) -> str:
        """Syntax-check Python source with AST parsing; never import or execute it."""
        target = self._check_path_sandbox(path)
        if not target.exists():
            return f"Error: Path not found: {target}"
        try:
            max_files = min(500, max(1, int(max_files)))
        except (TypeError, ValueError):
            max_files = 200

        if target.is_file():
            if target.suffix.lower() != ".py":
                return f"Error: Not a Python file: {target}"
            candidates = [target]
            truncated = False
        else:
            candidates = []
            truncated = False
            for current, directories, files in self._walk_project(target):
                if not recursive:
                    directories[:] = []
                for name in files:
                    if name.lower().endswith(".py"):
                        candidates.append(current / name)
                        if len(candidates) >= max_files:
                            truncated = True
                            break
                if truncated:
                    break

        started = time.monotonic()
        errors = []
        total_lines = 0
        for candidate in candidates:
            error, line_count = self._python_syntax_diagnostic(candidate)
            total_lines += line_count
            if error is not None:
                error["file"] = self._display_path(candidate)
                errors.append(error)
        duration_ms = int((time.monotonic() - started) * 1000)
        result = {
            "ok": not errors,
            "python": platform.python_version(),
            "checked_files": len(candidates),
            "checked_lines": total_lines,
            "duration_ms": duration_ms,
            "truncated": truncated,
            "errors": errors,
        }
        self.log(
            f"Python syntax check: {len(candidates)} files, "
            f"{len(errors)} errors, {duration_ms} ms"
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _tool_inspect_python_symbols(self, path: str, query: str = "",
                                     max_results: int = 100) -> str:
        """Build a compact AST symbol index without importing project modules."""
        target = self._check_path_sandbox(path)
        if not target.exists():
            return f"Error: Path not found: {target}"
        try:
            max_results = min(300, max(1, int(max_results)))
        except (TypeError, ValueError):
            max_results = 100
        if target.is_file():
            if target.suffix.lower() != ".py":
                return f"Error: Not a Python file: {target}"
            candidates = [target]
        else:
            candidates = []
            for current, _directories, files in self._walk_project(target):
                candidates.extend(current / name for name in files if name.lower().endswith(".py"))
                if len(candidates) >= 500:
                    candidates = candidates[:500]
                    break

        wanted = str(query or "").casefold().strip()
        symbols = []
        parse_errors = []

        class SymbolVisitor(ast.NodeVisitor):
            def __init__(self, file_name: str):
                self.file_name = file_name
                self.parents = []

            def record(self, node, kind: str, signature: str = ""):
                qualified = ".".join([*self.parents, node.name])
                haystack = f"{self.file_name} {kind} {qualified} {signature}".casefold()
                if wanted and wanted not in haystack:
                    return
                docstring = ast.get_docstring(node, clean=True) or ""
                symbols.append({
                    "file": self.file_name,
                    "line": int(getattr(node, "lineno", 0) or 0),
                    "end_line": int(getattr(node, "end_lineno", 0) or 0),
                    "kind": kind,
                    "name": qualified,
                    "signature": signature,
                    "summary": docstring.splitlines()[0][:240] if docstring else "",
                })

            def visit_ClassDef(self, node):
                bases = ", ".join(ast.unparse(base) for base in node.bases)
                self.record(node, "class", f"({bases})" if bases else "")
                self.parents.append(node.name)
                self.generic_visit(node)
                self.parents.pop()

            def visit_FunctionDef(self, node):
                self.record(node, "function", f"({ast.unparse(node.args)})")
                self.parents.append(node.name)
                self.generic_visit(node)
                self.parents.pop()

            def visit_AsyncFunctionDef(self, node):
                self.record(node, "async function", f"({ast.unparse(node.args)})")
                self.parents.append(node.name)
                self.generic_visit(node)
                self.parents.pop()

        files_scanned = 0
        truncated = False
        for candidate_index, candidate in enumerate(candidates):
            files_scanned += 1
            try:
                with tokenize.open(candidate) as source_file:
                    tree = ast.parse(source_file.read(), filename=str(candidate))
                SymbolVisitor(self._display_path(candidate)).visit(tree)
            except (SyntaxError, LookupError, OSError, UnicodeError) as exc:
                parse_errors.append({
                    "file": self._display_path(candidate),
                    "line": int(getattr(exc, "lineno", 0) or 0),
                    "message": str(exc),
                })
            if len(symbols) >= max_results:
                truncated = len(symbols) > max_results or candidate_index < len(candidates) - 1
                break

        symbols.sort(key=lambda item: (item["file"].casefold(), item["line"], item["name"]))
        result = {
            "query": query,
            "files_scanned": files_scanned,
            "symbols": symbols[:max_results],
            "parse_errors": parse_errors[:20],
            "truncated": truncated,
        }
        self.log(
            f"Python symbol inspection: {files_scanned} files, "
            f"{len(result['symbols'])} matching symbols"
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _project_python_interpreter(self, anchor: Path) -> Path:
        """Prefer the nearest project virtual environment, then this host Python."""
        workspace = self._sandbox_root
        current = anchor if anchor.is_dir() else anchor.parent
        bases = []
        while True:
            bases.append(current)
            if workspace is None or current == workspace or workspace not in current.parents:
                break
            current = current.parent
        for base in bases:
            for environment in (".venv", "venv", "env"):
                relative = Path(environment) / (
                    "Scripts/python.exe" if os.name == "nt" else "bin/python"
                )
                candidate = base / relative
                if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                    return candidate
        return Path(sys.executable)

    @staticmethod
    def _python_arguments(args) -> list[str]:
        if args is None or args == "":
            return []
        if isinstance(args, list):
            return [str(value) for value in args]
        values = shlex.split(str(args), posix=os.name != "nt")
        if os.name == "nt":
            values = [
                value[1:-1]
                if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}
                else value
                for value in values
            ]
        return values

    def _tool_run_python_and_fix(self, script_path: str, args="", auto_fix: bool = True,
                                 working_directory: str = None,
                                 timeout_seconds: int = 120) -> str:
        """Run a Python script safely and return structured error info if it fails."""
        p = self._check_path_sandbox(script_path)
        if not p.exists():
            return f"Error: Script not found: {p}"
        if not p.is_file() or p.suffix.lower() != ".py":
            return f"Error: Not a Python file: {p}"

        if working_directory:
            cwd_path = self._check_path_sandbox(working_directory)
            if not cwd_path.is_dir():
                return f"Error: Working directory not found: {cwd_path}"
        else:
            cwd_path = self._sandbox_root or p.parent
        try:
            timeout_seconds = min(max(10, int(timeout_seconds)), 600)
            command = [
                str(self._project_python_interpreter(p)),
                str(p),
                *self._python_arguments(args),
            ]
        except (TypeError, ValueError) as exc:
            return f"Error: Invalid Python arguments or timeout: {exc}"
        command_text = subprocess.list2cmdline(command)

        # Same permission gate as run_terminal_command — running a script is
        # executing code, so it must not silently bypass user approval.
        if not self._auto_approve_commands and self._permission_callback:
            approved = self._permission_callback(command_text, f"Run Python script {p.name}")
            if not approved:
                self.log(f"⛔ Script run rejected by user: {command_text}")
                return "Command was rejected by user. The user chose not to run this script."

        self.log(f"🐍 Running Python: {command_text}")
        try:
            started = time.monotonic()
            environment = os.environ.copy()
            environment.setdefault("PYTHONUTF8", "1")
            environment.setdefault("PYTHONUNBUFFERED", "1")
            result = self._run_cancellable_process(
                command,
                shell=False,
                cwd=str(cwd_path),
                timeout_seconds=timeout_seconds,
                env=environment,
            )
            duration_ms = int((time.monotonic() - started) * 1000)

            output = (
                f"COMMAND: {command_text}\n"
                f"WORKING DIRECTORY: {cwd_path}\n"
                f"DURATION: {duration_ms} ms\n"
            )
            if result.stdout:
                output += f"STDOUT:\n{self._bounded_process_output(result.stdout)}\n"
            
            if result.returncode != 0 and result.stderr and auto_fix:
                # Parse the error for structured output
                error_info = self._parse_python_error(result.stderr)
                output += f"STDERR:\n{self._bounded_process_output(result.stderr)}\n"
                output += f"\n--- ERROR ANALYSIS ---\n"
                output += json.dumps(error_info, indent=2)
                output += f"\n\nTo fix this error, read the file '{error_info.get('file', 'unknown')}' "
                output += f"around line {error_info.get('line', 'unknown')} and correct the issue."
                self.log(f"  ❌ Error in {error_info.get('file', 'unknown')}:{error_info.get('line', '?')}")
            elif result.stderr:
                output += f"STDERR:\n{self._bounded_process_output(result.stderr)}\n"
            
            output += f"\nEXIT CODE: {result.returncode}"
            
            if result.returncode == 0:
                self.log(f"  ✅ Script ran successfully")
            
            return output if output.strip() else "Script completed with no output."
            
        except _ProcessCancelled:
            return "Tool execution was cancelled by the user."
        except subprocess.TimeoutExpired:
            return f"Error: Script timed out after {timeout_seconds} seconds."
        except Exception as e:
            return f"Error running script: {e}"

    def _parse_python_error(self, stderr: str) -> dict:
        """Parse a Python traceback to extract file, line, error type, and message."""
        info = {
            "file": None,
            "line": None,
            "error_type": None,
            "message": None,
            "context": None
        }

        lines = stderr.strip().split('\n')
        
        # Find the last "File" line (usually the most relevant)
        file_pattern = r'File "([^"]+)", line (\d+)'
        for line in reversed(lines):
            match = re.search(file_pattern, line)
            if match:
                info["file"] = match.group(1)
                info["line"] = int(match.group(2))
                break

        # Find the error type and message (usually the last line)
        for line in reversed(lines):
            # Match patterns like "TypeError: ..." or "SyntaxError: ..."
            error_match = re.match(r'^(\w+Error|\w+Exception|KeyboardInterrupt): (.+)$', line)
            if error_match:
                info["error_type"] = error_match.group(1)
                info["message"] = error_match.group(2)
                break
            # Also match "SyntaxError: invalid syntax" without colon in message
            simple_match = re.match(r'^(\w+Error|\w+Exception):\s*(.*)$', line)
            if simple_match:
                info["error_type"] = simple_match.group(1)
                info["message"] = simple_match.group(2) or "No details"
                break

        # Get context (the line of code that caused the error)
        for i, line in enumerate(lines):
            if line.strip().startswith('^'):  # Caret pointing to error
                if i > 0:
                    info["context"] = lines[i-1].strip()
                break

        return info

    def _tool_analyze_error(self, error_text: str) -> str:
        """Analyze an error message and return structured information."""
        self.log("🔍 Analyzing error...")
        
        info = self._parse_python_error(error_text)
        
        # Add suggestions based on error type
        suggestions = {
            "SyntaxError": "Check for missing colons, brackets, quotes, or indentation issues.",
            "IndentationError": "Check that indentation is consistent (use 4 spaces, no tabs).",
            "NameError": "The variable/function is not defined. Check spelling or add an import.",
            "ImportError": "The module could not be imported. Check if it's installed or spelled correctly.",
            "ModuleNotFoundError": "Install the missing module with pip: pip install <module_name>",
            "TypeError": "Check function arguments - wrong type or number of arguments.",
            "AttributeError": "The object doesn't have this attribute/method. Check the object type.",
            "KeyError": "The key doesn't exist in the dictionary. Check available keys.",
            "IndexError": "List index out of range. Check the list length.",
            "ValueError": "Invalid value passed. Check the expected format/type.",
            "FileNotFoundError": "The file path doesn't exist. Check the path is correct.",
        }
        
        if info["error_type"] in suggestions:
            info["suggestion"] = suggestions[info["error_type"]]
        
        result = json.dumps(info, indent=2)
        self.log(f"  📋 {info.get('error_type', 'Unknown')}: {info.get('message', 'No message')}")
        return result

    # ─── Web Search Tools ────────────────────────────────────

    def _tool_web_search(self, query: str, num_results: int = 5) -> str:
        """Search public web endpoints without requiring a search API key."""
        self.log(f"🌐 Web search: {query}")
        query = str(query or "").strip()
        if not query:
            return "Error searching web: query cannot be empty"

        try:
            num_results = min(max(1, int(num_results)), 10)
        except (TypeError, ValueError):
            num_results = 5

        failures = []
        providers = (
            ("DuckDuckGo", self._search_duckduckgo),
            ("Bing RSS", self._search_bing_rss),
        )
        for provider_name, search in providers:
            try:
                results = search(query, num_results)
            except (urllib.error.URLError, urllib.error.HTTPError, ET.ParseError, ValueError) as exc:
                failures.append(f"{provider_name}: {exc}")
                continue
            except Exception as exc:
                failures.append(f"{provider_name}: {type(exc).__name__}")
                continue

            if not results:
                failures.append(f"{provider_name}: no parseable results")
                continue

            relevant = self._rank_relevant_results(results, query)
            if not relevant:
                failures.append(
                    f"{provider_name}: {len(results)} results were unrelated to the query"
                )
                continue

            output = f"Web search results for: {query}\nSource: {provider_name}\n\n"
            for i, result in enumerate(relevant, 1):
                output += f"{i}. {result['title']}\n"
                output += f"   URL: {result['url']}\n"
                output += f"   {result['snippet']}\n\n"

            self.log(
                f"  ↳ Found {len(relevant)} relevant of {len(results)} "
                f"results via {provider_name}"
            )
            return output

        detail = "; ".join(failures)
        return (
            f"Error searching web: all providers failed ({detail})\n"
            "No usable results were returned. Do not answer from guesswork or "
            "invent sources: state that the search was unavailable, or retry "
            "with different wording."
        )

    # Query words that carry no topical signal, so they are ignored when
    # judging whether a provider actually answered the question asked.
    _SEARCH_STOPWORDS = frozenset({
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do",
        "does", "for", "from", "how", "in", "into", "is", "it", "its", "of",
        "on", "or", "that", "the", "then", "there", "this", "to", "was",
        "what", "when", "where", "which", "why", "with",
    })

    @classmethod
    def _query_terms(cls, query: str) -> list:
        """Distinct topical tokens of a query, preserving their order."""
        terms = []
        for token in re.findall(r"[a-z0-9]+", str(query or "").lower()):
            if len(token) < 2 or token in cls._SEARCH_STOPWORDS:
                continue
            if token not in terms:
                terms.append(token)
        return terms

    @staticmethod
    def _matched_term_count(result: dict, terms: list) -> int:
        haystack = " ".join((
            str(result.get("title", "")),
            str(result.get("snippet", "")),
            str(result.get("url", "")),
        )).lower()
        return sum(1 for term in terms if term in haystack)

    @classmethod
    def _rank_relevant_results(cls, results: list, query: str) -> list:
        """Drop results that do not actually address the query, best first.

        When the primary provider is blocked, a keyword-matching fallback can
        answer a completely different question - a search for "mini-swe-agent"
        returning MINI car dealerships. Handing that back as authoritative
        search output is worse than handing back nothing, because the model
        cannot tell it is noise and may present it as researched fact.
        """
        terms = cls._query_terms(query)
        if not terms:
            return list(results)
        # Short queries cannot demand two matches; longer ones must match more
        # than a single incidental word to count as an answer.
        required = 1 if len(terms) <= 2 else 2
        scored = []
        for result in results:
            matched = cls._matched_term_count(result, terms)
            if matched < required:
                continue
            # Beyond the floor, a result must match more than a quarter of the
            # query (integer form of matched/terms > 0.25, avoiding float edge
            # cases) unless it matches several terms outright.
            if matched < 4 and matched * 4 <= len(terms):
                continue
            scored.append((matched, result))
        # Stable sort keeps provider order among equally relevant results.
        scored.sort(key=lambda item: item[0], reverse=True)
        return [result for _matched, result in scored]

    @staticmethod
    def _browser_headers(accept: str = "text/html") -> dict:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0 Safari/537.36"
            ),
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
            "Cache-Control": "no-cache",
        }

    def _search_duckduckgo(self, query: str, max_results: int) -> list:
        """Query DuckDuckGo's HTML endpoint and parse its current layouts."""
        payload = urllib.parse.urlencode({"q": query}).encode("utf-8")
        headers = self._browser_headers()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["Origin"] = "https://html.duckduckgo.com"
        headers["Referer"] = "https://html.duckduckgo.com/"
        request = urllib.request.Request(
            "https://html.duckduckgo.com/html/",
            data=payload,
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            page = response.read(2_000_000).decode("utf-8", errors="replace")

        lowered = page.lower()
        block_markers = (
            "anomaly-modal",
            "bots use duckduckgo",
            "challenge-form",
            "captcha",
        )
        if any(marker in lowered for marker in block_markers):
            raise ValueError("automated request was blocked")
        return self._parse_ddg_results(page, max_results)

    def _search_bing_rss(self, query: str, max_results: int) -> list:
        """Use Bing's RSS representation as a stable no-key fallback."""
        encoded_query = urllib.parse.quote_plus(query)
        request = urllib.request.Request(
            f"https://www.bing.com/search?format=rss&q={encoded_query}",
            headers=self._browser_headers("application/rss+xml, application/xml, text/xml"),
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            document = response.read(2_000_000)

        root = ET.fromstring(document)
        results = []
        for item in root.findall(".//item"):
            title = " ".join((item.findtext("title") or "").split())
            url = (item.findtext("link") or "").strip()
            description = item.findtext("description") or ""
            snippet_parser = SimpleHTMLTextExtractor()
            snippet_parser.feed(html_lib.unescape(description))
            snippet = " ".join(snippet_parser.get_text().split())
            if title and url.startswith(("http://", "https://")):
                results.append({
                    "title": title,
                    "url": url,
                    "snippet": snippet[:300] or "No description available",
                })
            if len(results) >= max_results:
                break
        return results

    def _parse_ddg_results(self, html: str, max_results: int) -> list:
        """Parse DuckDuckGo HTML without depending on exact tag nesting."""
        parser = DuckDuckGoResultParser()
        parser.feed(html)
        results = []

        for i, (url, title) in enumerate(parser.links):
            if url.startswith("//"):
                url = "https:" + url
            parsed_url = urllib.parse.urlparse(url)
            redirect_target = urllib.parse.parse_qs(parsed_url.query).get("uddg")
            if redirect_target:
                url = redirect_target[0]
            if not url.startswith(("http://", "https://")):
                continue

            snippet = parser.snippets[i] if i < len(parser.snippets) else ""
            results.append({
                "title": " ".join(title.split()),
                "url": url,
                "snippet": " ".join(snippet.split())[:300] or "No description available",
            })
            if len(results) >= max_results:
                break

        return results

    # Bound one fetch so a huge page cannot exhaust memory, and accept the text
    # content types documentation sites actually serve.
    _FETCH_MAX_BYTES = 4 * 1024 * 1024
    _TEXT_CONTENT_MARKERS = (
        "text/html", "text/plain", "application/xhtml", "text/markdown",
        "application/json", "application/xml", "text/xml",
    )

    @staticmethod
    def _decode_page(raw: bytes, charset: Optional[str] = None) -> str:
        """Decode page bytes using the declared charset, then the HTML meta tag.

        Assuming UTF-8 for every page turns the curly quotes and dashes that
        documentation sites use into mojibake when the page is really cp1252 or
        latin-1, which then reaches the model as corrupted source text.
        """
        candidates = []
        if charset:
            candidates.append(charset)
        # <meta charset=...> / <meta ... content="text/html; charset=...">
        match = re.search(
            rb"""<meta[^>]+charset=["']?\s*([a-zA-Z0-9_.:-]+)""", raw[:4096], re.IGNORECASE
        )
        if match:
            candidates.append(match.group(1).decode("ascii", errors="ignore"))
        candidates.append("utf-8")

        for candidate in candidates:
            if not candidate:
                continue
            try:
                return raw.decode(candidate)
            except (LookupError, UnicodeDecodeError):
                continue
        # Last resort: never fail the fetch over one undecodable byte.
        return raw.decode("utf-8", errors="ignore")

    def _tool_fetch_webpage(self, url: str) -> str:
        """Fetch and extract text content from a webpage."""
        self.log(f"📄 Fetching: {url}")
        
        try:
            # Validate URL
            if not url.startswith(('http://', 'https://')):
                url = 'https://' + url
            
            # Verify certificates: a downgraded context would let any local
            # proxy silently rewrite documentation the model then trusts.
            ctx = ssl.create_default_context()

            headers = self._browser_headers(
                'text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5'
            )
            headers['Accept-Encoding'] = 'gzip, deflate'
            req = urllib.request.Request(url, headers=headers)

            with urllib.request.urlopen(req, timeout=20, context=ctx) as response:
                content_type = (response.headers.get('Content-Type') or '').lower()
                if not any(marker in content_type for marker in self._TEXT_CONTENT_MARKERS):
                    return f"Error: URL does not point to text content (got {content_type})"
                raw = response.read(self._FETCH_MAX_BYTES)
                encoding = (response.headers.get('Content-Encoding') or '').lower()
                charset = response.headers.get_content_charset()

            # decompressobj (not gzip.decompress) so a page truncated at the
            # byte cap still yields the part that was received.
            if 'gzip' in encoding:
                raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw)
            elif 'deflate' in encoding:
                raw = zlib.decompressobj(-zlib.MAX_WBITS).decompress(raw)
            html = self._decode_page(raw, charset)
            
            # Extract text using simple HTML parser
            parser = SimpleHTMLTextExtractor()
            parser.feed(html)
            text = parser.get_text()
            
            # Limit output size
            if len(text) > 8000:
                text = text[:8000] + "\n\n... (content truncated)"
            
            self.log(f"  ↳ Fetched {len(text)} chars")
            return f"Content from {url}:\n\n{text}"
            
        except urllib.error.HTTPError as e:
            return f"HTTP Error {e.code}: {e.reason}"
        except urllib.error.URLError as e:
            return f"URL Error: {e.reason}"
        except Exception as e:
            return f"Error fetching webpage: {e}"

    # ─── VBA / Office Automation Tools ───────────────────────
    # Read macros from workbooks (olevba), and inject + run them via Excel COM
    # (pywin32) so the agent can execute a macro, catch the runtime error, and
    # auto-fix — the VBA equivalent of run_python_and_fix. Windows + Excel only.

    _MACRO_SUFFIXES = {".xlsm", ".xlsb", ".xls", ".xlam", ".docm", ".dotm", ".pptm"}

    # Common VBA runtime errors → targeted fix hints (Err.Number as string).
    VBA_ERROR_HINTS = {
        "5": "Invalid procedure call or argument — check the arguments passed.",
        "6": "Overflow — value too large for its type. Use Long instead of Integer.",
        "9": "Subscript out of range — a sheet/range name or array index does not exist. Verify names and bounds (VBA arrays are 1-based by default).",
        "11": "Division by zero — guard the denominator before dividing.",
        "13": "Type mismatch — incompatible types assigned. Check Dim types and conversions (CLng/CStr/CDbl).",
        "53": "File not found — verify the path and that the file exists.",
        "70": "Permission denied — the file/resource is open elsewhere or read-only.",
        "91": "Object variable or With block variable not set — you used an object before 'Set obj = ...'.",
        "424": "Object required — expected an object; likely a typo or a missing Set.",
        "438": "Object doesn't support this property or method — wrong member name for that object type.",
        "1004": "Application-defined or object-defined error — usually a bad Range/Sheets(...) reference, a protected sheet, or an invalid name.",
    }

    def _approve_action(self, command: str, description: str) -> bool:
        """Permission gate for actions that execute/modify (COM, macros)."""
        if self._auto_approve_commands or not self._permission_callback:
            return True
        return bool(self._permission_callback(command, description))

    @staticmethod
    def _com_error_text(exc: Exception) -> str:
        """Extract a readable message (and VBA error number if present) from a
        pywin32 com_error or generic exception."""
        parts = []
        num = None
        args = getattr(exc, "args", ()) or ()
        for a in args:
            if isinstance(a, tuple):
                for item in a:
                    if isinstance(item, str) and item.strip():
                        parts.append(item.strip())
            elif isinstance(a, str) and a.strip():
                parts.append(a.strip())
            elif isinstance(a, int):
                num = a
        text = " | ".join(dict.fromkeys(parts)) or str(exc)
        m = re.search(r"\b(\d{1,5})\b", text)
        if m and m.group(1) in MCPToolExecutor.VBA_ERROR_HINTS:
            num = m.group(1)
        return text, (str(num) if num is not None else None)

    def _tool_read_vba(self, path: str) -> str:
        """Extract VBA source (modules/classes/forms) from an Office workbook."""
        p = self._check_path_sandbox(path)
        if not p.exists():
            return f"Error: File not found: {p}"
        try:
            from oletools.olevba import VBA_Parser
        except ImportError:
            return ("Error: 'oletools' is not installed. Run: pip install oletools "
                    "(needed to read VBA from Office files).")
        try:
            parser = VBA_Parser(str(p))
            if not parser.detect_vba_macros():
                parser.close()
                return f"No VBA macros found in {p}."
            chunks = []
            for (_fn, stream_path, vba_filename, vba_code) in parser.extract_macros():
                code = (vba_code or "").strip()
                if not code:
                    continue
                chunks.append(
                    f"' ===== Module: {vba_filename} (stream: {stream_path}) =====\n{code}"
                )
            parser.close()
            if not chunks:
                return f"No VBA code extracted from {p}."
            body = "\n\n".join(chunks)
            self.log(f"📗 Extracted VBA from {p} ({len(chunks)} module(s))")
            if len(body) > 20000:
                body = body[:20000] + "\n\n... (VBA output truncated)"
            return f"VBA modules in {p}:\n\n{body}"
        except Exception as e:
            return f"Error extracting VBA: {e}"

    def _com_excel(self):
        """Start a hidden Excel instance on the current (worker) thread. Returns
        (excel, pythoncom) or raises with an install hint. COM must be
        initialised per-thread — the agent loop runs off the main thread."""
        try:
            import pythoncom
            import win32com.client
        except ImportError:
            raise RuntimeError(
                "pywin32 is not installed. Run: pip install pywin32 "
                "(Windows with Excel installed is required for macro execution)."
            )
        pythoncom.CoInitialize()
        excel = win32com.client.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        return excel, pythoncom

    def _tool_import_vba_module(self, workbook_path: str, module_path: str = None,
                                code: str = None, module_name: str = None,
                                save: bool = True) -> str:
        """Import a .bas/.cls module (from a file or raw code) into a workbook."""
        wb_path = self._check_path_sandbox(workbook_path)
        if not wb_path.exists():
            return f"Error: Workbook not found: {wb_path}"
        if wb_path.suffix.lower() not in self._MACRO_SUFFIXES:
            return (f"Error: {wb_path.name} is not macro-enabled. Save it as .xlsm "
                    f"before importing VBA.")
        if not module_path and not code:
            return "Error: provide either module_path (a .bas/.cls file) or code."

        import tempfile
        tmp_created = None
        try:
            if module_path:
                src = self._check_path_sandbox(module_path)
                if not src.exists():
                    return f"Error: Module file not found: {src}"
                import_file = str(src)
            else:
                header = ""
                if module_name and "Attribute VB_Name" not in code:
                    header = f'Attribute VB_Name = "{module_name}"\n'
                fd, tmp = tempfile.mkstemp(suffix=".bas")
                os.close(fd)
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(header + code)
                import_file = tmp
                tmp_created = tmp

            if not self._approve_action(
                f"Import VBA into {wb_path.name}",
                f"Inject a VBA module into {wb_path.name} via Excel COM",
            ):
                return f"The user rejected importing VBA into {wb_path}."

            excel = pythoncom = wb = None
            try:
                excel, pythoncom = self._com_excel()
                wb = excel.Workbooks.Open(str(wb_path))
                try:
                    proj = wb.VBProject
                except Exception:
                    return ("Error: Cannot access the VBA project. Enable Excel > "
                            "File > Options > Trust Center > Trust Center Settings > "
                            "Macro Settings > 'Trust access to the VBA project object "
                            "model', then retry.")
                proj.VBComponents.Import(import_file)
                if save:
                    wb.Save()
                self.log(f"📥 Imported VBA module into {wb_path.name}")
                return f"Successfully imported VBA module into {wb_path.name}."
            finally:
                if wb is not None:
                    try:
                        wb.Close(SaveChanges=save)
                    except Exception:
                        pass
                if excel is not None:
                    try:
                        excel.Quit()
                    except Exception:
                        pass
                if pythoncom is not None:
                    pythoncom.CoUninitialize()
        except RuntimeError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error importing VBA: {e}"
        finally:
            if tmp_created:
                try:
                    os.remove(tmp_created)
                except OSError:
                    pass

    def _tool_run_excel_macro(self, workbook_path: str, macro_name: str,
                              save: bool = False) -> str:
        """Open a workbook, run a macro, and capture its result or VBA error.
        For Function macros the return value is captured; for Subs, success is
        reported. On a runtime error, the Err info + a fix hint are returned."""
        wb_path = self._check_path_sandbox(workbook_path)
        if not wb_path.exists():
            return f"Error: Workbook not found: {wb_path}"

        if not self._approve_action(
            f"Run macro {macro_name} in {wb_path.name}",
            f"Execute VBA macro '{macro_name}' in {wb_path.name} via Excel COM",
        ):
            return f"The user rejected running macro '{macro_name}'."

        self.log(f"🧩 Running VBA macro: {macro_name} in {wb_path.name}")
        excel = pythoncom = wb = None
        try:
            excel, pythoncom = self._com_excel()
            wb = excel.Workbooks.Open(str(wb_path))
            ref = macro_name if "!" in macro_name else f"'{wb.Name}'!{macro_name}"
            try:
                result = excel.Application.Run(ref)
            except Exception as run_exc:
                text, num = self._com_error_text(run_exc)
                out = f"❌ Macro '{macro_name}' raised a runtime error.\nDetails: {text}"
                if num and num in self.VBA_ERROR_HINTS:
                    out += f"\nErr.Number {num}: {self.VBA_ERROR_HINTS[num]}"
                out += ("\n\nTo fix: read the module source, correct the offending "
                        "line, re-import with import_vba_module, then re-run.")
                self.log(f"  ❌ VBA error: {text}")
                return out
            if save:
                wb.Save()
            self.log("  ✅ Macro completed")
            if result is None:
                return f"✅ Macro '{macro_name}' ran successfully (no return value)."
            return f"✅ Macro '{macro_name}' returned: {result!r}"
        except RuntimeError as e:
            return f"Error: {e}"
        except Exception as e:
            text, num = self._com_error_text(e)
            hint = f"\nErr.Number {num}: {self.VBA_ERROR_HINTS[num]}" if num in self.VBA_ERROR_HINTS else ""
            return f"Error running macro: {text}{hint}"
        finally:
            if wb is not None:
                try:
                    wb.Close(SaveChanges=save)
                except Exception:
                    pass
            if excel is not None:
                try:
                    excel.Quit()
                except Exception:
                    pass
            if pythoncom is not None:
                pythoncom.CoUninitialize()
