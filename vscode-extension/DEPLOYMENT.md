# Deploying the AI Coding Agent extension to your team

The extension now **bundles the Python backend** (`server/agent_server.py` + `backend/`)
inside the `.vsix`, so teammates only need **Python + the `anthropic` package** — they
do **not** need to clone your repo.

---

## Option 1 — Share the `.vsix` file (recommended for teams)

This is the simplest and works fully offline / privately.

### You (the author) build it once:

```powershell
cd vscode-extension
npm install            # first time only
npm run package        # bundles backend + compiles + creates the .vsix
```

This produces **`ai-coding-agent-1.0.0.vsix`**.

### Distribute it
Put the `.vsix` somewhere your team can reach:
- A shared drive / SharePoint / Teams channel
- An internal file server
- A GitHub Release (attach the `.vsix` as an asset)

### Each teammate installs it (2 ways):

**A) From the UI:**
1. Open VS Code → **Extensions** panel (`Ctrl+Shift+X`)
2. Click the **⋯** (top-right of the panel) → **Install from VSIX…**
3. Select `ai-coding-agent-1.0.0.vsix`

**B) From the command line:**
```powershell
code --install-extension ai-coding-agent-1.0.0.vsix
```

### Teammate prerequisites (one-time)
1. **Python 3.9+** installed and on PATH (or set `aiCodingAgent.pythonPath`).
2. The **anthropic** package. The extension will **auto-prompt to install it** on first
   run — or they can run manually:
   ```powershell
   python -m pip install anthropic
   ```
3. Open the 🤖 panel — it connects automatically. There is **no API key or
   endpoint to enter**: credentials ship sealed inside the `.vsix`
   (see `OWNER-README.md` for the `npm run seal` workflow).

That's it. No repo, no build tools, no keys needed on their side.

### Optional — VBA / Excel macro support

The `read_vba`, `import_vba_module`, and `run_excel_macro` tools need extra
packages (and Excel). They degrade gracefully if missing — the tool just returns
an install hint instead of crashing. To enable them (Windows + Excel):

```powershell
python -m pip install oletools pywin32
```

Also enable Excel → File → Options → Trust Center → Trust Center Settings →
Macro Settings → **"Trust access to the VBA project object model"** before
importing/running macros. (The bundled `server/requirements.txt` lists these.)

---

## Option 2 — Open VSX Registry (free, auto-updates)

If you want teammates to **search + auto-update** without sharing files:

1. Create an account at <https://open-vsx.org> and get a token.
2. Publish:
   ```powershell
   npx ovsx publish ai-coding-agent-1.0.0.vsix -p <YOUR_TOKEN>
   ```
3. Teammates enable Open VSX in VS Code (or use VSCodium/Cursor, which use it by
   default) and search **"AI Coding Agent"**.

---

## Option 3 — Official VS Code Marketplace (public)

For public distribution with the widest reach:

1. Create a **publisher** at <https://marketplace.visualstudio.com/manage>
   (needs an Azure DevOps org + a Personal Access Token).
2. Set `"publisher"` in `package.json` to your publisher ID.
3. Log in and publish:
   ```powershell
   npx vsce login <your-publisher-id>
   npm run publish
   ```
4. Anyone can now search **"AI Coding Agent"** in the Extensions panel.

> Note: Marketplace listings are **public**. For an internal-only tool, prefer
> Option 1 or 2.

---

## Releasing updates

1. Bump the `"version"` in `package.json` (e.g. `1.0.1`).
2. Re-run `npm run package` (or `npm run publish` for registries).
3. Re-share the new `.vsix` (Option 1) or it auto-updates (Options 2/3).

---

## Troubleshooting for teammates

| Symptom | Fix |
|---------|-----|
| "anthropic not installed" | Click **Install now** in the prompt, then run *AI Coding Agent: Reconnect* |
| "Could not find agent_server.py" | Should never happen (it's bundled) — reinstall the `.vsix` |
| Python not found | Set `aiCodingAgent.pythonPath` to the full python.exe path |
| Wrong Python (missing anthropic) | Point `aiCodingAgent.pythonPath` at the venv/python that has it |
