import * as vscode from "vscode";
import { ChatViewProvider } from "./chatViewProvider";

let provider: ChatViewProvider | undefined;

export function activate(context: vscode.ExtensionContext) {
  const log = vscode.window.createOutputChannel("AI Coding Agent");
  context.subscriptions.push(log);
  log.appendLine("[extension] AI Coding Agent activated.");

  provider = new ChatViewProvider(context.extensionUri, log, context);

  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider(
      ChatViewProvider.viewType,
      provider,
      { webviewOptions: { retainContextWhenHidden: true } }
    )
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("aiCodingAgent.openChat", () => {
      vscode.commands.executeCommand("workbench.view.extension.ai-coding-agent");
    }),
    vscode.commands.registerCommand("aiCodingAgent.reconnect", () => {
      provider?.connect();
    }),
    vscode.commands.registerCommand("aiCodingAgent.clearConversation", () => {
      provider?.clearConversation();
    }),
    vscode.commands.registerCommand("aiCodingAgent.newChat", () => {
      void provider?.newChat();
    }),
    vscode.commands.registerCommand("aiCodingAgent.showHistory", () => {
      void provider?.showHistory();
    }),
    vscode.commands.registerCommand("aiCodingAgent.exportConversation", () => {
      void provider?.exportConversation();
    })
  );
}

export function deactivate() {
  provider?.dispose();
}
