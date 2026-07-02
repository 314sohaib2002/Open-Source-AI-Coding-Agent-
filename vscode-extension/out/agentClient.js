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
exports.AgentClient = void 0;
const cp = __importStar(require("child_process"));
const fs = __importStar(require("fs"));
const path = __importStar(require("path"));
const vscode = __importStar(require("vscode"));
/**
 * Spawns and communicates with the Python agent_server.py process over
 * newline-delimited JSON on stdin/stdout.
 */
class AgentClient {
    constructor(onMessage, onExit, log, extensionPath) {
        this.buffer = "";
        this.onMessage = onMessage;
        this.onExit = onExit;
        this.log = log;
        this.extensionPath = extensionPath;
    }
    isRunning() {
        return !!this.proc && !this.proc.killed;
    }
    /**
     * Locate agent_server.py. Priority:
     *   1. Explicit `aiCodingAgent.serverPath` setting
     *   2. The backend bundled inside the extension (server/agent_server.py)
     *   3. The workspace root / its parent (dev mode from the repo)
     */
    resolveServerPath() {
        const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
        const configured = (cfg.get("serverPath") || "").trim();
        if (configured && fs.existsSync(configured)) {
            return configured;
        }
        // Bundled server shipped inside the .vsix
        const bundled = path.join(this.extensionPath, "server", "agent_server.py");
        if (fs.existsSync(bundled)) {
            return bundled;
        }
        // Dev fallbacks: workspace root & parent
        const candidates = [];
        const folders = vscode.workspace.workspaceFolders;
        if (folders) {
            for (const f of folders) {
                candidates.push(path.join(f.uri.fsPath, "agent_server.py"));
                candidates.push(path.join(f.uri.fsPath, "..", "agent_server.py"));
            }
        }
        for (const c of candidates) {
            if (fs.existsSync(c)) {
                return c;
            }
        }
        return configured || undefined;
    }
    start() {
        if (this.isRunning()) {
            return true;
        }
        const serverPath = this.resolveServerPath();
        if (!serverPath || !fs.existsSync(serverPath)) {
            vscode.window.showErrorMessage("AI Coding Agent: Could not find agent_server.py. Set 'aiCodingAgent.serverPath' in settings.");
            return false;
        }
        const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
        const pythonPath = cfg.get("pythonPath") || "python";
        const cwd = path.dirname(serverPath);
        this.log.appendLine(`[client] Spawning: ${pythonPath} ${serverPath}`);
        try {
            this.proc = cp.spawn(pythonPath, [serverPath], {
                cwd,
                env: {
                    ...process.env,
                    PYTHONUNBUFFERED: "1",
                    // Force UTF-8 so emoji in tool logs don't crash on Windows (cp1252)
                    PYTHONIOENCODING: "utf-8",
                    PYTHONUTF8: "1",
                },
            });
        }
        catch (e) {
            vscode.window.showErrorMessage(`AI Coding Agent: Failed to start Python: ${e}`);
            return false;
        }
        this.proc.stdout?.on("data", (data) => this.handleStdout(data));
        this.proc.stderr?.on("data", (data) => {
            this.log.appendLine(`[server-stderr] ${data.toString()}`);
        });
        this.proc.on("exit", (code) => {
            this.log.appendLine(`[client] Server exited with code ${code}`);
            this.proc = undefined;
            this.onExit(code);
        });
        this.proc.on("error", (err) => {
            vscode.window.showErrorMessage(`AI Coding Agent: Python process error: ${err.message}`);
        });
        return true;
    }
    handleStdout(data) {
        this.buffer += data.toString();
        let idx;
        while ((idx = this.buffer.indexOf("\n")) >= 0) {
            const line = this.buffer.slice(0, idx).trim();
            this.buffer = this.buffer.slice(idx + 1);
            if (!line) {
                continue;
            }
            try {
                const msg = JSON.parse(line);
                // Detect the "anthropic not installed" error and offer to fix it.
                if (msg.type === "error" &&
                    typeof msg.message === "string" &&
                    msg.message.toLowerCase().includes("anthropic")) {
                    this.offerInstallDependency();
                }
                this.onMessage(msg);
            }
            catch (e) {
                this.log.appendLine(`[client] Failed to parse line: ${line}`);
            }
        }
    }
    /** Prompt the user to pip-install the missing `anthropic` package. */
    offerInstallDependency() {
        const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
        const pythonPath = cfg.get("pythonPath") || "python";
        vscode.window
            .showErrorMessage("AI Coding Agent: The Python 'anthropic' package is not installed.", "Install now")
            .then((choice) => {
            if (choice === "Install now") {
                const term = vscode.window.createTerminal("AI Coding Agent — Setup");
                term.show();
                term.sendText(`${pythonPath} -m pip install anthropic`);
                vscode.window.showInformationMessage("Installing 'anthropic'… once it finishes, run 'AI Coding Agent: Reconnect'.");
            }
        });
    }
    send(msg) {
        if (!this.proc || !this.proc.stdin) {
            this.log.appendLine("[client] Cannot send — server not running.");
            return;
        }
        this.proc.stdin.write(JSON.stringify(msg) + "\n");
    }
    stop() {
        if (this.proc) {
            this.proc.kill();
            this.proc = undefined;
        }
    }
}
exports.AgentClient = AgentClient;
//# sourceMappingURL=agentClient.js.map