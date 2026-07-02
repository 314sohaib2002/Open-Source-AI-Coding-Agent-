"use strict";
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __setModuleDefault = (this && this.__setModuleDefault) || (Object.create ? (function(o, v) {
    Object.defineProperty(o, "default", { enumerable: true, value: v });
}) : function(o, v) {
    o["default"] = v;
});
var __importStar = (this && this.__importStar) || (function () {
    var ownKeys = function(o) {
        ownKeys = Object.getOwnPropertyNames || function (o) {
            var ar = [];
            for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) ar[ar.length] = k;
            return ar;
        };
        return ownKeys(o);
    };
    return function (mod) {
        if (mod && mod.__esModule) return mod;
        var result = {};
        if (mod != null) for (var k = ownKeys(mod), i = 0; i < k.length; i++) if (k[i] !== "default") __createBinding(result, mod, k[i]);
        __setModuleDefault(result, mod);
        return result;
    };
})();
Object.defineProperty(exports, "__esModule", { value: true });
exports.ChatViewProvider = void 0;
const vscode = __importStar(require("vscode"));
const path = __importStar(require("path"));
const os = __importStar(require("os"));
const agentClient_1 = require("./agentClient");
const sealedCredentials_1 = require("./sealedCredentials");
const MODELS = ["claude-haiku-4-5", "claude-sonnet-5"];
const DEFAULT_MODEL = "claude-haiku-4-5";
// Guardrails so we don't blow the request size / context window.
const MAX_TEXT_BYTES = 400 * 1024; // 400 KB per text file
const MAX_IMAGE_BYTES = 4 * 1024 * 1024; // 4 MB per image (Anthropic limit ~5MB)
const MAX_ATTACHMENTS = 20;
// Chat-session persistence: rendered transcripts are kept per-workspace so
// reopening the panel (or VS Code) restores the conversation view. The model's
// own context is restored separately by the Python server (sessionFile).
// Multiple sessions are supported: a registry of session metadata plus one
// stored transcript (and one server-side session file) per session.
const LEGACY_TRANSCRIPT_KEY = "aiCodingAgent.transcript"; // pre-1.4 single chat
const SESSIONS_KEY = "aiCodingAgent.sessions";
const CURRENT_SESSION_KEY = "aiCodingAgent.currentSessionId";
const MAX_TRANSCRIPT_ENTRIES = 400;
const MAX_STORED_RESULT_CHARS = 10000;
const MAX_SESSIONS = 50;
function transcriptKey(sessionId) {
    return `aiCodingAgent.transcript:${sessionId}`;
}
const IMAGE_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
};
class ChatViewProvider {
    constructor(extensionUri, log, context) {
        this.extensionUri = extensionUri;
        this.log = log;
        this.context = context;
        this.connected = false;
        this.msgId = 0;
        // "agent" = full tool access; "ask" = read-only Q&A (no edits/commands).
        this.mode = "agent";
        // Whether the file open in the editor is tagged as context (default chip).
        this.activeFileAttached = true;
        // Pending attachments the user has added but not yet sent.
        this.attachments = [];
        // Persisted chat sessions. `transcript` is the current session's rendered
        // history (replayed into the webview when it reopens); `sessionFile` is the
        // file the Python server uses to persist the model-side conversation.
        this.sessions = [];
        this.currentSessionId = "";
        this.transcript = [];
        this.sessionFile = "";
        // Credentials come from the sealed blob shipped inside the .vsix — they are
        // decrypted in memory only and never shown in any UI, setting, or log.
        this.savedApiKey = "";
        this.savedEndpoint = "";
        this.savedModel = DEFAULT_MODEL;
    }
    resolveWebviewView(webviewView) {
        this.view = webviewView;
        webviewView.webview.options = {
            enableScripts: true,
            localResourceRoots: [this.extensionUri],
        };
        webviewView.webview.html = this.getHtml(webviewView.webview);
        webviewView.webview.onDidReceiveMessage((msg) => this.onWebviewMessage(msg));
        // Track the file the user is working on so it can be tagged as context.
        this.updateActiveFile(vscode.window.activeTextEditor);
        this.context.subscriptions.push(vscode.window.onDidChangeActiveTextEditor((ed) => {
            if (this.updateActiveFile(ed)) {
                this.syncUiState();
            }
        }));
        // Load any previously-saved credentials, then hydrate the webview + connect.
        void this.loadAndInit();
    }
    /** Remember the focused editor's file. Returns true if it changed. */
    updateActiveFile(editor) {
        // Ignore focus moving to the webview/output panes — keep the last real file.
        if (!editor || editor.document.uri.scheme !== "file") {
            return false;
        }
        const fsPath = editor.document.uri.fsPath;
        if (this.lastActiveFile?.path === fsPath) {
            return false;
        }
        this.lastActiveFile = {
            name: vscode.workspace.asRelativePath(editor.document.uri, false),
            path: fsPath,
        };
        return true;
    }
    async loadAndInit() {
        const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
        // Set up the storage dir the server uses for model-side session files.
        this.storageDir = this.context.storageUri ?? this.context.globalStorageUri;
        try {
            await vscode.workspace.fs.createDirectory(this.storageDir);
        }
        catch {
            this.storageDir = undefined; // persistence is best-effort
        }
        // Restore the session registry, migrating a pre-1.4 single transcript
        // (and its server session file) into the first registry entry.
        this.sessions = this.context.workspaceState.get(SESSIONS_KEY, []);
        this.currentSessionId = this.context.workspaceState.get(CURRENT_SESSION_KEY, "");
        const legacy = this.context.workspaceState.get(LEGACY_TRANSCRIPT_KEY, []);
        if (this.sessions.length === 0 && legacy.length > 0) {
            const meta = this.newSessionMeta();
            meta.title = this.titleFromTranscript(legacy) || meta.title;
            this.sessions = [meta];
            this.currentSessionId = meta.id;
            await this.context.workspaceState.update(transcriptKey(meta.id), legacy);
            await this.context.workspaceState.update(LEGACY_TRANSCRIPT_KEY, undefined);
            if (this.storageDir) {
                // The old server session file becomes this migrated session's file.
                try {
                    await vscode.workspace.fs.rename(vscode.Uri.joinPath(this.storageDir, "chat-session.json"), vscode.Uri.file(this.sessionFileFor(meta.id)), { overwrite: true });
                }
                catch {
                    /* no old file — nothing to migrate */
                }
            }
            await this.saveSessionRegistry();
        }
        // Make sure a current session exists, then load its transcript.
        if (!this.sessions.some((s) => s.id === this.currentSessionId)) {
            const meta = this.newSessionMeta();
            this.sessions.push(meta);
            this.currentSessionId = meta.id;
            await this.saveSessionRegistry();
        }
        this.transcript = this.context.workspaceState.get(transcriptKey(this.currentSessionId), []);
        this.sessionFile = this.sessionFileFor(this.currentSessionId);
        // Decrypt the sealed credentials shipped inside the extension (in memory
        // only). If absent (dev checkout), the Python backend falls back to the
        // ANTHROPIC_API_KEY environment variable / .env file.
        const sealed = (0, sealedCredentials_1.loadSealedCredentials)(this.extensionUri.fsPath);
        this.savedApiKey = sealed?.apiKey || "";
        this.savedEndpoint = sealed?.endpoint || "";
        if (!sealed) {
            this.log.appendLine("[extension] No sealed credentials found — falling back to ANTHROPIC_API_KEY / .env.");
        }
        // Remove any key an older version stored on this machine.
        await this.context.secrets.delete("aiCodingAgent.apiKey");
        await this.context.globalState.update("aiCodingAgent.endpoint", undefined);
        const storedModel = this.context.globalState.get("aiCodingAgent.model") ||
            cfg.get("model") ||
            DEFAULT_MODEL;
        this.savedModel = MODELS.includes(storedModel) ? storedModel : DEFAULT_MODEL;
        // Tell the webview which model is selected (never the credentials).
        this.postToWebview({ type: "credentials", model: this.savedModel });
        // Restore mode + workspace-tag preferences and hydrate the webview.
        this.mode =
            this.context.globalState.get("aiCodingAgent.mode") === "ask" ? "ask" : "agent";
        this.activeFileAttached = this.context.workspaceState.get("aiCodingAgent.activeFileAttached", true);
        this.syncUiState();
        this.ensureServer();
        this.connect();
    }
    /** Push mode + active-file chip state to the webview. */
    syncUiState() {
        this.postToWebview({
            type: "ui_state",
            mode: this.mode,
            activeFile: this.lastActiveFile || null,
            activeFileAttached: this.activeFileAttached,
        });
    }
    // ── Server lifecycle ──
    ensureServer() {
        if (this.client && this.client.isRunning()) {
            return true;
        }
        this.client = new agentClient_1.AgentClient((m) => this.onServerMessage(m), (code) => {
            this.connected = false;
            this.postToWebview({ type: "status", connected: false });
            this.postToWebview({
                type: "system",
                text: `⚠️ Agent server stopped (code ${code}).`,
            });
        }, this.log, this.extensionUri.fsPath);
        return this.client.start();
    }
    /** Connect using the sealed credentials (or the backend's .env fallback). */
    connect() {
        if (!this.ensureServer() || !this.client) {
            return;
        }
        const workspace = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        this.client.send({
            type: "connect",
            id: ++this.msgId,
            apiKey: this.savedApiKey,
            endpoint: this.savedEndpoint,
            workspace,
            sessionFile: this.sessionFile || undefined,
        });
    }
    // ── Sessions & transcript persistence ──
    newSessionMeta() {
        const now = Date.now();
        return {
            id: now.toString(36) + Math.random().toString(36).slice(2, 8),
            title: "New chat",
            createdAt: now,
            updatedAt: now,
        };
    }
    sessionFileFor(id) {
        return this.storageDir
            ? vscode.Uri.joinPath(this.storageDir, `chat-session-${id}.json`).fsPath
            : "";
    }
    async saveSessionRegistry() {
        await this.context.workspaceState.update(SESSIONS_KEY, this.sessions);
        await this.context.workspaceState.update(CURRENT_SESSION_KEY, this.currentSessionId);
    }
    /** First user message of a transcript, shortened for use as a list title. */
    titleFromTranscript(items) {
        const first = items.find((e) => e.type === "user" && e.text);
        if (!first) {
            return "";
        }
        const t = String(first.text).replace(/\s+/g, " ").trim();
        return t.length > 60 ? t.slice(0, 59) + "…" : t;
    }
    currentSession() {
        return this.sessions.find((s) => s.id === this.currentSessionId);
    }
    /** Append one replayable event and persist the (bounded) transcript. */
    record(entry) {
        this.transcript.push(entry);
        if (this.transcript.length > MAX_TRANSCRIPT_ENTRIES) {
            this.transcript = this.transcript.slice(-MAX_TRANSCRIPT_ENTRIES);
        }
        void this.context.workspaceState.update(transcriptKey(this.currentSessionId), this.transcript);
        // Keep the session's list entry fresh (title comes from the first message).
        const meta = this.currentSession();
        if (meta) {
            meta.updatedAt = Date.now();
            if (meta.title === "New chat") {
                meta.title = this.titleFromTranscript(this.transcript) || meta.title;
            }
            void this.saveSessionRegistry();
        }
    }
    /**
     * Start a fresh chat, keeping the current conversation in History so it can
     * be reopened later.
     */
    async newChat() {
        if (this.transcript.length === 0) {
            vscode.window.showInformationMessage("You're already in a fresh chat.");
            return;
        }
        const meta = this.newSessionMeta();
        this.sessions.push(meta);
        // Cap the registry: drop the oldest sessions (never the one we're opening).
        if (this.sessions.length > MAX_SESSIONS) {
            const dropped = this.sessions
                .sort((a, b) => a.updatedAt - b.updatedAt)
                .slice(0, this.sessions.length - MAX_SESSIONS);
            for (const d of dropped) {
                await this.forgetSession(d.id);
            }
        }
        this.currentSessionId = meta.id;
        this.transcript = [];
        this.sessionFile = this.sessionFileFor(meta.id);
        await this.saveSessionRegistry();
        // Reset the view + pending attachments, and point the server at the new
        // (empty) session file so the model starts with a clean context.
        this.attachments = [];
        this.syncAttachments();
        this.postToWebview({ type: "clear" });
        this.postToWebview({ type: "system", text: "🆕 New chat — the previous conversation is saved in History (🕘)." });
        this.client?.send({ type: "load_session", id: ++this.msgId, sessionFile: this.sessionFile || undefined });
    }
    /** Show the saved sessions and switch to (or delete) one. */
    async showHistory() {
        const ordered = [...this.sessions].sort((a, b) => b.updatedAt - a.updatedAt);
        const items = ordered.map((s) => ({
            id: s.id,
            label: (s.id === this.currentSessionId ? "$(circle-filled) " : "$(comment-discussion) ") + s.title,
            description: new Date(s.updatedAt).toLocaleString(),
            detail: s.id === this.currentSessionId ? "Current chat" : undefined,
            buttons: [{ iconPath: new vscode.ThemeIcon("trash"), tooltip: "Delete this chat" }],
        }));
        const qp = vscode.window.createQuickPick();
        qp.title = "Chat History";
        qp.placeholder = "Select a conversation to open it";
        qp.items = items;
        qp.onDidTriggerItemButton(async (e) => {
            await this.deleteSession(e.item.id);
            qp.items = qp.items.filter((i) => i.id !== e.item.id);
            if (qp.items.length === 0) {
                qp.hide();
            }
        });
        qp.onDidAccept(async () => {
            const picked = qp.selectedItems[0];
            qp.hide();
            if (picked && picked.id !== this.currentSessionId) {
                await this.switchToSession(picked.id);
            }
        });
        qp.onDidHide(() => qp.dispose());
        qp.show();
    }
    async switchToSession(id) {
        const meta = this.sessions.find((s) => s.id === id);
        if (!meta) {
            return;
        }
        this.currentSessionId = id;
        this.transcript = this.context.workspaceState.get(transcriptKey(id), []);
        this.sessionFile = this.sessionFileFor(id);
        await this.saveSessionRegistry();
        this.attachments = [];
        this.syncAttachments();
        this.postToWebview({ type: "clear" });
        this.replayTranscript();
        // Swap the model-side context to this session's saved conversation.
        this.client?.send({ type: "load_session", id: ++this.msgId, sessionFile: this.sessionFile || undefined });
    }
    /** Remove a session's stored data (registry entry, transcript, server file). */
    async forgetSession(id) {
        this.sessions = this.sessions.filter((s) => s.id !== id);
        await this.context.workspaceState.update(transcriptKey(id), undefined);
        const file = this.sessionFileFor(id);
        if (file) {
            try {
                await vscode.workspace.fs.delete(vscode.Uri.file(file));
            }
            catch {
                /* file may not exist */
            }
        }
    }
    async deleteSession(id) {
        await this.forgetSession(id);
        if (id === this.currentSessionId) {
            // Deleted the chat we're in — open the most recent remaining one, or
            // start fresh if none are left.
            const next = [...this.sessions].sort((a, b) => b.updatedAt - a.updatedAt)[0];
            if (next) {
                await this.switchToSession(next.id);
                return;
            }
            const meta = this.newSessionMeta();
            this.sessions.push(meta);
            this.currentSessionId = meta.id;
            this.transcript = [];
            this.sessionFile = this.sessionFileFor(meta.id);
            this.postToWebview({ type: "clear" });
            this.client?.send({ type: "load_session", id: ++this.msgId, sessionFile: this.sessionFile || undefined });
        }
        await this.saveSessionRegistry();
    }
    // ── Export / download ──
    /** Save the current conversation to a Markdown (or JSON) file. */
    async exportConversation() {
        if (this.transcript.length === 0) {
            vscode.window.showInformationMessage("Nothing to export — this chat is empty.");
            return;
        }
        const meta = this.currentSession();
        const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
        const defaultDir = vscode.workspace.workspaceFolders?.[0]?.uri ?? vscode.Uri.file(os.homedir());
        const target = await vscode.window.showSaveDialog({
            title: "Export conversation",
            defaultUri: vscode.Uri.joinPath(defaultDir, `chat-${stamp}.md`),
            filters: { Markdown: ["md"], JSON: ["json"] },
        });
        if (!target) {
            return;
        }
        const asJson = target.fsPath.toLowerCase().endsWith(".json");
        const content = asJson
            ? JSON.stringify(this.transcript, null, 2)
            : this.transcriptToMarkdown(meta?.title || "Conversation");
        try {
            await vscode.workspace.fs.writeFile(target, Buffer.from(content, "utf8"));
            const open = await vscode.window.showInformationMessage(`Conversation exported to ${path.basename(target.fsPath)}.`, "Open File");
            if (open === "Open File") {
                await vscode.window.showTextDocument(target);
            }
        }
        catch (e) {
            vscode.window.showErrorMessage(`Could not export the conversation: ${e}`);
        }
    }
    transcriptToMarkdown(title) {
        const lines = [
            `# ${title}`,
            "",
            `_Exported from AI Coding Agent on ${new Date().toLocaleString()}_`,
            "",
        ];
        for (const e of this.transcript) {
            switch (e.type) {
                case "user": {
                    lines.push("## 👤 You", "");
                    const chips = (e.attachments || [])
                        .map((a) => `\`${a.name}\``)
                        .join(", ");
                    if (chips) {
                        lines.push(`> Attached: ${chips}`, "");
                    }
                    lines.push(String(e.text || ""), "");
                    break;
                }
                case "assistant":
                    lines.push("## 🤖 Agent", "", String(e.text || ""), "");
                    break;
                case "tool_call":
                    lines.push(`### 🔧 Tool: \`${e.tool}\``, "", "```json", JSON.stringify(e.input ?? {}, null, 2), "```", "");
                    break;
                case "tool_result":
                    lines.push("<details><summary>Tool result" +
                        (e.durationMs ? ` (${e.durationMs} ms)` : "") +
                        "</summary>", "", "```", String(e.result ?? ""), "```", "", "</details>", "");
                    break;
                case "error":
                    lines.push(`> ❌ **Error:** ${e.text}`, "");
                    break;
            }
        }
        return lines.join("\n");
    }
    /** Replay the saved transcript into a freshly-(re)opened webview. */
    replayTranscript() {
        if (this.transcript.length) {
            this.postToWebview({ type: "history", items: this.transcript });
        }
    }
    /** Called when the user picks a model in the ⚙️ dropdown. */
    async setModel(model) {
        this.savedModel = MODELS.includes(model) ? model : DEFAULT_MODEL;
        await this.context.globalState.update("aiCodingAgent.model", this.savedModel);
    }
    clearConversation() {
        this.client?.send({ type: "clear", id: ++this.msgId });
        this.postToWebview({ type: "clear" });
        this.attachments = [];
        this.syncAttachments();
        this.transcript = [];
        void this.context.workspaceState.update(transcriptKey(this.currentSessionId), []);
        const meta = this.currentSession();
        if (meta) {
            meta.title = "New chat";
            meta.updatedAt = Date.now();
            void this.saveSessionRegistry();
        }
    }
    // ── Attachments ──────────────────────────────────────────
    newAttId() {
        return "att_" + Math.random().toString(36).slice(2, 10);
    }
    /** Open a native file picker (multi-select) and attach the chosen files. */
    async pickFiles() {
        const uris = await vscode.window.showOpenDialog({
            canSelectMany: true,
            canSelectFolders: false,
            canSelectFiles: true,
            openLabel: "Attach",
            title: "Attach files to the chat",
        });
        if (uris) {
            await this.addUris(uris);
        }
    }
    /** Open a folder picker and attach all (reasonable) files inside it. */
    async pickFolder() {
        const uris = await vscode.window.showOpenDialog({
            canSelectMany: false,
            canSelectFolders: true,
            canSelectFiles: false,
            openLabel: "Attach folder",
            title: "Attach a folder to the chat",
        });
        if (!uris || uris.length === 0) {
            return;
        }
        const folder = uris[0];
        // Collect files under the folder (bounded), skipping noise dirs & big/binary files.
        const collected = [];
        await this.collectFolder(folder, collected, 0);
        if (collected.length === 0) {
            vscode.window.showInformationMessage("No attachable files found in that folder.");
            return;
        }
        await this.addUris(collected);
    }
    async collectFolder(dir, out, depth) {
        if (depth > 4 || out.length >= MAX_ATTACHMENTS) {
            return;
        }
        let entries;
        try {
            entries = await vscode.workspace.fs.readDirectory(dir);
        }
        catch {
            return;
        }
        for (const [name, type] of entries) {
            if (out.length >= MAX_ATTACHMENTS) {
                break;
            }
            const child = vscode.Uri.joinPath(dir, name);
            if (type === vscode.FileType.Directory) {
                if (!ChatViewProvider.SKIP_DIRS.has(name)) {
                    await this.collectFolder(child, out, depth + 1);
                }
            }
            else if (type === vscode.FileType.File) {
                out.push(child);
            }
        }
    }
    /** Read each URI, classify as image/text, encode, and add to the pending list. */
    async addUris(uris) {
        for (const uri of uris) {
            if (this.attachments.length >= MAX_ATTACHMENTS) {
                vscode.window.showWarningMessage(`Attachment limit reached (${MAX_ATTACHMENTS}). Some files were skipped.`);
                break;
            }
            try {
                const bytes = await vscode.workspace.fs.readFile(uri);
                const name = path.basename(uri.fsPath);
                const ext = path.extname(uri.fsPath).toLowerCase();
                const imageType = IMAGE_EXT[ext];
                if (imageType) {
                    if (bytes.byteLength > MAX_IMAGE_BYTES) {
                        this.postToWebview({
                            type: "system",
                            text: `⚠️ Skipped image "${name}" — larger than 4 MB.`,
                        });
                        continue;
                    }
                    this.attachments.push({
                        id: this.newAttId(),
                        kind: "image",
                        name,
                        media_type: imageType,
                        data: Buffer.from(bytes).toString("base64"),
                        size: bytes.byteLength,
                    });
                }
                else {
                    // Treat as text. Reject if it looks binary or is too big.
                    if (bytes.byteLength > MAX_TEXT_BYTES) {
                        this.postToWebview({
                            type: "system",
                            text: `⚠️ Skipped "${name}" — larger than 400 KB.`,
                        });
                        continue;
                    }
                    if (this.looksBinary(bytes)) {
                        this.postToWebview({
                            type: "system",
                            text: `⚠️ Skipped "${name}" — appears to be a binary file.`,
                        });
                        continue;
                    }
                    this.attachments.push({
                        id: this.newAttId(),
                        kind: "text",
                        name,
                        text: Buffer.from(bytes).toString("utf8"),
                        size: bytes.byteLength,
                    });
                }
            }
            catch (e) {
                this.postToWebview({ type: "system", text: `⚠️ Could not read a file: ${e}` });
            }
        }
        this.syncAttachments();
    }
    /** Heuristic: a NUL byte in the first 8 KB means binary. */
    looksBinary(bytes) {
        const n = Math.min(bytes.length, 8192);
        for (let i = 0; i < n; i++) {
            if (bytes[i] === 0) {
                return true;
            }
        }
        return false;
    }
    removeAttachment(id) {
        this.attachments = this.attachments.filter((a) => a.id !== id);
        this.syncAttachments();
    }
    /** Push the current attachment list (metadata only) to the webview for chips. */
    syncAttachments() {
        this.postToWebview({
            type: "attachments",
            items: this.attachments.map((a) => ({
                id: a.id,
                name: a.name,
                kind: a.kind,
                size: a.size,
            })),
        });
    }
    // ── Messages FROM the webview ──
    onWebviewMessage(msg) {
        switch (msg.type) {
            case "webview_ready":
                // The webview (re)loaded its script — rehydrate its state and replay
                // the saved conversation so nothing is lost when the panel reopens.
                this.postToWebview({ type: "credentials", model: this.savedModel });
                this.postToWebview({ type: "status", connected: this.connected });
                this.syncUiState();
                this.syncAttachments();
                this.replayTranscript();
                break;
            case "chat":
                void this.sendChat(msg.text);
                break;
            case "stop":
                this.client?.send({ type: "stop", id: ++this.msgId });
                break;
            case "clear":
                this.clearConversation();
                break;
            case "new_chat":
                void this.newChat();
                break;
            case "history":
                void this.showHistory();
                break;
            case "export":
                void this.exportConversation();
                break;
            case "reconnect":
                this.connect();
                break;
            case "set_model":
                void this.setModel(String(msg.model || ""));
                break;
            case "attach_files":
                void this.pickFiles();
                break;
            case "attach_folder":
                void this.pickFolder();
                break;
            case "remove_attachment":
                this.removeAttachment(msg.id);
                break;
            case "set_mode":
                this.mode = msg.mode === "ask" ? "ask" : "agent";
                void this.context.globalState.update("aiCodingAgent.mode", this.mode);
                break;
            case "set_active_file_attached":
                this.activeFileAttached = !!msg.attached;
                void this.context.workspaceState.update("aiCodingAgent.activeFileAttached", this.activeFileAttached);
                this.syncUiState();
                break;
            case "permission_response":
                this.client?.send({
                    type: "permission_response",
                    id: msg.id,
                    approved: msg.approved,
                    auto: msg.auto,
                });
                break;
            case "file_permission_response":
                this.client?.send({
                    type: "file_permission_response",
                    id: msg.id,
                    approved: msg.approved,
                    auto: msg.auto,
                });
                break;
        }
    }
    async sendChat(text) {
        if (!this.connected) {
            this.postToWebview({
                type: "system",
                text: "⚠️ Not connected. Trying to connect…",
            });
            this.connect();
            return;
        }
        const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
        // Snapshot & clear attachments — they belong to this one message.
        const attachments = this.attachments.map((a) => ({
            kind: a.kind,
            name: a.name,
            media_type: a.media_type,
            data: a.data,
            text: a.text,
        }));
        this.attachments = [];
        this.syncAttachments();
        // The tagged active file goes first so the model reads it as context.
        const activeAtt = await this.readActiveFileAttachment();
        if (activeAtt) {
            attachments.unshift(activeAtt);
        }
        // Record the user's message (chips as metadata only) for replay.
        const chips = [];
        if (activeAtt && this.lastActiveFile) {
            chips.push({ kind: "activefile", name: path.basename(this.lastActiveFile.name) });
        }
        for (const a of attachments) {
            if (a !== activeAtt) {
                chips.push({ kind: a.kind, name: a.name });
            }
        }
        this.record({ type: "user", text: text || "(see attachments)", attachments: chips });
        this.client?.send({
            type: "chat",
            id: ++this.msgId,
            text,
            attachments,
            mode: this.mode,
            model: this.savedModel || cfg.get("model") || DEFAULT_MODEL,
            maxTokens: cfg.get("maxTokens") || 16000,
            temperature: cfg.get("temperature") ?? 0.2,
        });
    }
    /** Read the tagged active file as a text attachment (null if untagged/unreadable). */
    async readActiveFileAttachment() {
        if (!this.activeFileAttached || !this.lastActiveFile) {
            return null;
        }
        try {
            const uri = vscode.Uri.file(this.lastActiveFile.path);
            const bytes = await vscode.workspace.fs.readFile(uri);
            if (bytes.byteLength > MAX_TEXT_BYTES || this.looksBinary(bytes)) {
                return null; // too big / binary — the agent can still read it via tools
            }
            return {
                kind: "text",
                name: `Active file: ${this.lastActiveFile.name}`,
                media_type: undefined,
                data: undefined,
                text: Buffer.from(bytes).toString("utf8"),
            };
        }
        catch {
            return null;
        }
    }
    // ── Messages FROM the server ──
    onServerMessage(m) {
        switch (m.type) {
            case "ready":
                this.log.appendLine("[server] ready");
                break;
            case "connected":
                this.connected = !!m.ok;
                this.postToWebview({ type: "status", connected: this.connected });
                if (!m.ok && m.message) {
                    this.postToWebview({ type: "system", text: `❌ ${m.message}` });
                }
                else if (m.ok) {
                    this.postToWebview({ type: "system", text: "🟢 Connected. Ask me anything!" });
                }
                break;
            case "assistant_text":
                this.record({ type: "assistant", text: m.text });
                this.postToWebview({ type: "assistant", text: m.text });
                break;
            case "tool_call":
                this.record({ type: "tool_call", tool: m.tool, input: m.input });
                this.postToWebview({ type: "tool_call", tool: m.tool, input: m.input });
                break;
            case "tool_result": {
                // Cap what we store — a single huge tool output shouldn't bloat state.
                const stored = typeof m.result === "string" && m.result.length > MAX_STORED_RESULT_CHARS
                    ? m.result.slice(0, MAX_STORED_RESULT_CHARS) + "\n… [truncated in saved history]"
                    : m.result;
                this.record({
                    type: "tool_result",
                    tool: m.tool,
                    result: stored,
                    durationMs: m.durationMs,
                });
                this.postToWebview({
                    type: "tool_result",
                    tool: m.tool,
                    result: m.result,
                    durationMs: m.durationMs,
                });
                break;
            }
            case "usage":
                this.record({
                    type: "usage",
                    inputTokens: m.inputTokens,
                    outputTokens: m.outputTokens,
                });
                this.postToWebview({
                    type: "usage",
                    inputTokens: m.inputTokens,
                    outputTokens: m.outputTokens,
                });
                break;
            case "permission_request":
                this.postToWebview({
                    type: "permission_request",
                    id: m.id,
                    command: m.command,
                    description: m.description,
                });
                break;
            case "file_permission_request":
                this.postToWebview({
                    type: "file_permission_request",
                    id: m.id,
                    path: m.path,
                    old: m.old,
                    new: m.new,
                    action: m.action,
                });
                break;
            case "error":
                this.record({ type: "error", text: m.message });
                this.postToWebview({ type: "error", text: m.message });
                break;
            case "done":
                this.postToWebview({ type: "done" });
                break;
            case "log":
                this.log.appendLine(`[tool] ${m.message}`);
                break;
        }
    }
    postToWebview(msg) {
        this.view?.webview.postMessage(msg);
    }
    dispose() {
        this.client?.stop();
    }
    // ── HTML ──
    getHtml(webview) {
        const nonce = getNonce();
        const scriptUri = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "media", "main.js"));
        const styleUri = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "media", "style.css"));
        return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src ${webview.cspSource} 'unsafe-inline'; script-src 'nonce-${nonce}';" />
  <link href="${styleUri}" rel="stylesheet" />
  <title>AI Coding Agent</title>
</head>
<body>
  <div id="header">
    <span id="title">🤖 AI Coding Agent</span>
    <span id="status" class="disconnected">● Disconnected</span>
    <span id="tokens">🎟 ↑0 ↓0</span>
    <span id="header-actions">
      <button id="settings-toggle" class="hdr-btn" title="Model settings">⚙️</button>
    </span>
  </div>
  <div id="connect-bar" class="collapsed">
    <label>Model
      <select id="model">
        <option value="claude-haiku-4-5" selected>claude-haiku-4-5</option>
        <option value="claude-sonnet-5">claude-sonnet-5</option>
      </select>
    </label>
  </div>
  <div id="messages-wrap">
    <div id="messages"></div>
    <button id="jump-bottom" class="hidden" title="Jump to latest message">⬇ Latest</button>
  </div>
  <div id="input-area">
    <div id="attachments" class="empty"></div>
    <textarea id="input" rows="2" placeholder="Ask the agent to build, run, or fix something…"></textarea>
    <div id="buttons">
      <div id="mode-toggle" title="Agent: can edit files & run commands. Ask: read-only — answers questions without changing anything.">
        <button id="mode-agent" class="mode-btn active">🤖 Agent</button>
        <button id="mode-ask" class="mode-btn">💬 Ask</button>
      </div>
      <button id="attach-file" class="icon-btn" title="Attach files or images">📎</button>
      <button id="attach-folder" class="icon-btn" title="Attach a folder">📁</button>
      <button id="send">Send</button>
      <button id="stop" disabled>Stop</button>
      <button id="clear">Clear</button>
    </div>
  </div>
  <script nonce="${nonce}" src="${scriptUri}"></script>
</body>
</html>`;
    }
}
exports.ChatViewProvider = ChatViewProvider;
ChatViewProvider.viewType = "aiCodingAgent.chatView";
ChatViewProvider.SKIP_DIRS = new Set([
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".idea", ".vscode", "out", ".next", "target", "bin", "obj",
]);
function getNonce() {
    let text = "";
    const possible = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
    for (let i = 0; i < 32; i++) {
        text += possible.charAt(Math.floor(Math.random() * possible.length));
    }
    return text;
}
//# sourceMappingURL=chatViewProvider.js.map