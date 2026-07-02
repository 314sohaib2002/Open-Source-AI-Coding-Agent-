"""
AI Coding Agent Assistant
A GUI-based coding assistant similar to GitHub Copilot / Claude Code
with MCP-like tool integration, terminal access, and file management.

Usage:
    pip install anthropic
    pip install python-dotenv   # optional, for robust .env parsing
    python GUI.py
"""

import os
import tkinter as tk
from backend import MCP_TOOLS, MCPToolExecutor, AgentCore, MODEL_PRESETS
from frontend import CodingAgentApp


# ──────────────────────────────────────────────────────────────
# ENTRY POINT
# ──────────────────────────────────────────────────────────────

def main():
    root = tk.Tk()

    # Set icon if possible
    try:
        root.iconname("AI Agent")
    except Exception:
        pass

    # Initialize backend components
    # sandbox_root defaults to cwd — restricts file tools to the workspace
    tool_executor = MCPToolExecutor(sandbox_root=os.getcwd())
    agent_core = AgentCore(client=None, tool_executor=tool_executor, mcp_tools=MCP_TOOLS)

    # Initialize frontend
    app = CodingAgentApp(root, agent_core, tool_executor, MCP_TOOLS, MODEL_PRESETS)  # noqa: F841
    root.mainloop()


if __name__ == "__main__":
    main()
