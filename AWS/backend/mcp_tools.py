"""
MCP Tool Definitions (Model Context Protocol style)
"""

MCP_TOOLS = [
    {
        "name": "update_plan",
        "description": "Create or update a short execution plan for a genuinely multi-step task. Use once after initial exploration and again only when step status or scope materially changes; skip it for simple questions and one-step edits.",
        "input_schema": {
            "type": "object",
            "properties": {
                "explanation": {
                    "type": "string",
                    "description": "Optional concise reason for creating or revising the plan."
                },
                "steps": {
                    "type": "array",
                    "description": "Ordered plan with 2-12 short, verifiable steps.",
                    "minItems": 2,
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "string", "description": "Concrete action or checkpoint."},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"]
                            }
                        },
                        "required": ["step", "status"]
                    }
                }
            },
            "required": ["steps"]
        }
    },
    {
        "name": "read_file",
        "description": "Read a contiguous page of a text file with 1-based line numbers. Large files are bounded by line and character budgets so the middle is never silently removed; follow the returned next offset to continue. For binary Office workbooks (.xlsm/.xlsb/.docm) use read_vba instead.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The absolute or relative file path to read."},
                "offset": {"type": "integer", "description": "1-based line number to start reading from. Default 1."},
                "limit": {"type": "integer", "description": "Maximum number of lines to return (1-2000). Default 400; a character budget may end the page earlier."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "write_file",
        "description": "Write content to a file at the given path. Creates the file if it doesn't exist, overwrites if it does.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The file path to write to."},
                "content": {"type": "string", "description": "The content to write to the file."}
            },
            "required": ["path", "content"]
        }
    },
    {
        "name": "edit_file",
        "description": "Edit a file by replacing an exact block of text. old_text must be copied verbatim from a read_file result (including indentation) and must be UNIQUE in the file — include a few surrounding lines to anchor it. Line-ending (CRLF/LF) and trailing-whitespace differences are tolerated automatically. Prefer this over write_file for changing existing files.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The file path to edit."},
                "old_text": {"type": "string", "description": "The exact text to find and replace. Must be unique unless replace_all is true."},
                "new_text": {"type": "string", "description": "The new text to replace the old text with."},
                "replace_all": {"type": "boolean", "description": "Replace every occurrence instead of requiring a unique match. Default false."}
            },
            "required": ["path", "old_text", "new_text"]
        }
    },
    {
        "name": "list_directory",
        "description": "List all files and directories in the given path.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The directory path to list."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "create_directory",
        "description": "Create a new directory (and parent directories if needed).",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The directory path to create."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "delete_path",
        "description": "Delete a file or directory at the given path.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The path to delete."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "move_path",
        "description": "Move/rename a file or directory from source to destination.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "The source path."},
                "destination": {"type": "string", "description": "The destination path."}
            },
            "required": ["source", "destination"]
        }
    },
    {
        "name": "run_terminal_command",
        "description": "Execute a terminal/shell command and return stdout and stderr. Use for running scripts, git commands, installing packages, etc.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to execute."},
                "working_directory": {"type": "string", "description": "The working directory to run the command in. Must be inside the workspace. Defaults to current directory."},
                "timeout_seconds": {"type": "integer", "description": "Max seconds to wait (10-600). Default 120. Use a larger value for package installs and builds."}
            },
            "required": ["command"]
        }
    },
    {
        "name": "search_files",
        "description": "Search for files matching a pattern in a directory (recursive).",
        "input_schema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "The directory to search in."},
                "pattern": {"type": "string", "description": "The glob pattern to match (e.g. '*.py', '*.js')."}
            },
            "required": ["directory", "pattern"]
        }
    },
    {
        "name": "search_in_files",
        "description": "Search for a text pattern inside files within a directory (like grep).",
        "input_schema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "The directory to search in."},
                "query": {"type": "string", "description": "Regex pattern to search for (case-insensitive). If the pattern is not valid regex it is matched as a literal substring."},
                "file_pattern": {"type": "string", "description": "Optional glob pattern to filter files (e.g. '*.py'). Defaults to '*'."}
            },
            "required": ["directory", "query"]
        }
    },
    {
        "name": "get_file_info",
        "description": "Get metadata about a file or directory (size, modified date, permissions, etc.).",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The path to get info about."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "check_python",
        "description": "Fast, read-only Python syntax validation using the AST parser. Checks one .py file or a directory without importing or executing project code. Use immediately after Python edits, then run the project's focused tests.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Python file or directory to check, relative to the workspace or absolute."},
                "recursive": {"type": "boolean", "description": "For a directory, check subdirectories while skipping virtual environments and caches. Default true."},
                "max_files": {"type": "integer", "description": "Maximum Python files to check (1-500). Default 200."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "inspect_python_symbols",
        "description": "Build a fast, read-only AST index of Python classes, functions, async functions, signatures, line ranges, and first docstring lines without importing the code. Use it to localize relevant definitions before reading or editing files.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Python file or directory to inspect, relative to the workspace or absolute."},
                "query": {"type": "string", "description": "Optional case-insensitive text used to filter file paths, qualified names, kinds, and signatures."},
                "max_results": {"type": "integer", "description": "Maximum symbols to return (1-300). Default 100."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "run_python_and_fix",
        "description": "Run a Python script with the nearest project virtual-environment interpreter, without shell interpolation. Returns stdout, stderr, exit code, timing, and structured traceback details. After a failure, inspect the reported source, fix it, and rerun.",
        "input_schema": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string", "description": "Path to the Python script to run."},
                "args": {"type": "string", "description": "Optional command-line arguments. Quote values containing spaces."},
                "auto_fix": {"type": "boolean", "description": "If true, append structured traceback analysis. Default true."},
                "working_directory": {"type": "string", "description": "Directory from which to run. Defaults to the selected workspace root."},
                "timeout_seconds": {"type": "integer", "description": "Timeout from 10-600 seconds. Default 120."}
            },
            "required": ["script_path"]
        }
    },
    {
        "name": "analyze_error",
        "description": "Analyze a Python traceback or error message to extract structured information (file, line, error type, message).",
        "input_schema": {
            "type": "object",
            "properties": {
                "error_text": {"type": "string", "description": "The error message or traceback to analyze."}
            },
            "required": ["error_text"]
        }
    },
    {
        "name": "web_search",
        "description": "Search the web for information. Use this to find documentation, solutions to errors, API references, or any information not available locally.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The search query to look up on the web."},
                "num_results": {"type": "integer", "description": "Number of results to return (1-10). Default is 5."}
            },
            "required": ["query"]
        }
    },
    {
        "name": "fetch_webpage",
        "description": "Fetch and extract the main text content from a webpage URL. Useful for reading documentation, articles, or any web page.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL of the webpage to fetch."}
            },
            "required": ["url"]
        }
    },
    {
        "name": "read_vba",
        "description": "Extract and read the VBA source (modules, classes, forms) embedded in an Office file such as .xlsm, .xlsb, .xls, .docm, or .xlam. Use this instead of read_file for macro-enabled Office workbooks.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the Office file to extract VBA from."}
            },
            "required": ["path"]
        }
    },
    {
        "name": "import_vba_module",
        "description": "Import a VBA module into a macro-enabled workbook (.xlsm) via Excel automation. Supply either module_path (a .bas/.cls file on disk) or raw code. Requires Windows, Excel installed, and 'Trust access to the VBA project object model' enabled. Typical flow: author a .bas file → import_vba_module → run_excel_macro → read the error → fix → re-import.",
        "input_schema": {
            "type": "object",
            "properties": {
                "workbook_path": {"type": "string", "description": "Path to the .xlsm (or other macro-enabled) workbook."},
                "module_path": {"type": "string", "description": "Path to a .bas/.cls file to import. Use this OR code."},
                "code": {"type": "string", "description": "Raw VBA source to import. Use this OR module_path."},
                "module_name": {"type": "string", "description": "Module name when importing raw code (adds the VB_Name header if missing)."},
                "save": {"type": "boolean", "description": "Save the workbook after importing. Default true."}
            },
            "required": ["workbook_path"]
        }
    },
    {
        "name": "run_excel_macro",
        "description": "Run a VBA macro in a workbook via Excel automation and capture its return value or runtime error (Err.Number + a fix hint). This is the VBA equivalent of run_python_and_fix — run a macro, read the error, fix the code, re-import, and re-run. Requires Windows and Excel installed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "workbook_path": {"type": "string", "description": "Path to the workbook containing the macro."},
                "macro_name": {"type": "string", "description": "Macro to run, e.g. 'Module1.MyMacro' or a fully qualified \"'Book.xlsm'!Module1.MyMacro\"."},
                "save": {"type": "boolean", "description": "Save the workbook after the macro runs. Default false."}
            },
            "required": ["workbook_path", "macro_name"]
        }
    }
]
