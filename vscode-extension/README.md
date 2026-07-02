# AI Coding Agent — VS Code Extension

Connects your Python **Agentic Coding** backend (`agent_server.py` + `backend/`) to a
chat panel inside VS Code. Same agent loop, tools and permission prompts you had in the
Tkinter GUI — now living in the editor sidebar.

## How it works

```
VS Code Extension (TypeScript)                Python backend (reused)
┌──────────────────────────┐   stdin/stdout   ┌───────────────────────┐
│ Webview chat UI (main.js)│  ◄────JSON────►  │ agent_server.py       │
│ ChatViewProvider.ts      │                  │  └ AgentCore          │
│ AgentClient.ts (spawns   │                  │  └ MCPToolExecutor    │
│  the python process)     │                  │  └ MCP_TOOLS          │
└──────────────────────────┘                  └───────────────────────┘
```

The extension spawns `python agent_server.py`, sends chat/permission messages as
newline-delimited JSON, and renders assistant text, tool calls, results and
permission dialogs in a sidebar webview.

## One-time setup

1. **Install Python deps** (in the project root, not this folder):
   ```
   pip install anthropic
   ```

2. **Install extension deps + build** (inside `vscode-extension/`):
   ```
   npm install
   npm run compile
   ```

3. **Configure your API key** — open VS Code settings and set:
   - `aiCodingAgent.apiKey` — your Anthropic API key
     *(or leave empty and set the `ANTHROPIC_API_KEY` env var / project `.env`)*
   - `aiCodingAgent.model` — e.g. `claude-sonnet-4-6`
   - `aiCodingAgent.pythonPath` — path to Python if `python` isn't on PATH
   - `aiCodingAgent.serverPath` — only if `agent_server.py` isn't auto-found

## Run it

- Open the `vscode-extension` folder in VS Code and press **F5**
  (launches an *Extension Development Host* window).
- In that window, open your project folder as the workspace.
- Click the 🤖 robot icon in the Activity Bar → the **Chat** panel appears.
- Type a request and hit **Enter**.

## Package as an installable `.vsix` (optional)

```
npm install -g @vscode/vsce
vsce package
```

Then in VS Code: *Extensions → ⋯ → Install from VSIX…*

## Notes
- The agent's file/terminal tools are sandboxed to your open workspace folder.
- Terminal commands and file writes prompt for approval right in the chat, with an
  "Auto-approve for this session" option — mirroring the desktop app.
