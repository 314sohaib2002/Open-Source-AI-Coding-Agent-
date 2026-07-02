import * as cp from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

export type ServerMessage = { type: string; [key: string]: any };

/**
 * Spawns and communicates with the Python agent_server.py process over
 * newline-delimited JSON on stdin/stdout.
 */
export class AgentClient {
  private proc: cp.ChildProcess | undefined;
  private buffer = "";
  private readonly onMessage: (msg: ServerMessage) => void;
  private readonly onExit: (code: number | null) => void;
  private readonly log: vscode.OutputChannel;

  private readonly extensionPath: string;

  constructor(
    onMessage: (msg: ServerMessage) => void,
    onExit: (code: number | null) => void,
    log: vscode.OutputChannel,
    extensionPath: string
  ) {
    this.onMessage = onMessage;
    this.onExit = onExit;
    this.log = log;
    this.extensionPath = extensionPath;
  }

  public isRunning(): boolean {
    return !!this.proc && !this.proc.killed;
  }

  /**
   * Locate agent_server.py. Priority:
   *   1. Explicit `aiCodingAgent.serverPath` setting
   *   2. The backend bundled inside the extension (server/agent_server.py)
   *   3. The workspace root / its parent (dev mode from the repo)
   */
  private resolveServerPath(): string | undefined {
    const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
    const configured = (cfg.get<string>("serverPath") || "").trim();
    if (configured && fs.existsSync(configured)) {
      return configured;
    }

    // Bundled server shipped inside the .vsix
    const bundled = path.join(this.extensionPath, "server", "agent_server.py");
    if (fs.existsSync(bundled)) {
      return bundled;
    }

    // Dev fallbacks: workspace root & parent
    const candidates: string[] = [];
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

  public start(): boolean {
    if (this.isRunning()) {
      return true;
    }

    const serverPath = this.resolveServerPath();
    if (!serverPath || !fs.existsSync(serverPath)) {
      vscode.window.showErrorMessage(
        "AI Coding Agent: Could not find agent_server.py. Set 'aiCodingAgent.serverPath' in settings."
      );
      return false;
    }

    const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
    const pythonPath = cfg.get<string>("pythonPath") || "python";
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
    } catch (e) {
      vscode.window.showErrorMessage(`AI Coding Agent: Failed to start Python: ${e}`);
      return false;
    }

    this.proc.stdout?.on("data", (data: Buffer) => this.handleStdout(data));
    this.proc.stderr?.on("data", (data: Buffer) => {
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

  private handleStdout(data: Buffer) {
    this.buffer += data.toString();
    let idx: number;
    while ((idx = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, idx).trim();
      this.buffer = this.buffer.slice(idx + 1);
      if (!line) {
        continue;
      }
      try {
        const msg = JSON.parse(line) as ServerMessage;
        // Detect the "anthropic not installed" error and offer to fix it.
        if (
          msg.type === "error" &&
          typeof msg.message === "string" &&
          msg.message.toLowerCase().includes("anthropic")
        ) {
          this.offerInstallDependency();
        }
        this.onMessage(msg);
      } catch (e) {
        this.log.appendLine(`[client] Failed to parse line: ${line}`);
      }
    }
  }

  /** Prompt the user to pip-install the missing `anthropic` package. */
  private offerInstallDependency(): void {
    const cfg = vscode.workspace.getConfiguration("aiCodingAgent");
    const pythonPath = cfg.get<string>("pythonPath") || "python";
    vscode.window
      .showErrorMessage(
        "AI Coding Agent: The Python 'anthropic' package is not installed.",
        "Install now"
      )
      .then((choice) => {
        if (choice === "Install now") {
          const term = vscode.window.createTerminal("AI Coding Agent — Setup");
          term.show();
          term.sendText(`${pythonPath} -m pip install anthropic`);
          vscode.window.showInformationMessage(
            "Installing 'anthropic'… once it finishes, run 'AI Coding Agent: Reconnect'."
          );
        }
      });
  }

  public send(msg: ServerMessage): void {
    if (!this.proc || !this.proc.stdin) {
      this.log.appendLine("[client] Cannot send — server not running.");
      return;
    }
    this.proc.stdin.write(JSON.stringify(msg) + "\n");
  }

  public stop(): void {
    if (this.proc) {
      this.proc.kill();
      this.proc = undefined;
    }
  }
}
