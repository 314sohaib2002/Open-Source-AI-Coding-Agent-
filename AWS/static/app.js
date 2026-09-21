(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const ui = {
    shell: $("app-shell"), sidebar: $("sidebar"), sidebarToggle: $("sidebar-toggle"), status: $("connection-status"),
    tokens: $("token-count"), context: $("context-count"), contextPercent: $("context-percent"),
    contextMeter: document.querySelector(".context-meter"), contextMeterFill: $("context-meter-fill"),
    contextDetail: $("context-detail"), contextThreshold: $("context-threshold"),
    workspacePill: $("workspace-pill"), messages: $("messages"),
    welcome: $("welcome"), prompt: $("prompt"), send: $("send-button"),
    compact: $("compact-button"), export: $("export-button"), connect: $("connect-button"),
    forget: $("forget-button"), accessKey: $("access-key"), secretKey: $("secret-key"),
    region: $("region"), model: $("model"), modelOptions: $("model-options"),
    workspace: $("workspace"), applyWorkspace: $("apply-workspace"),
    browseWorkspace: $("browse-workspace"),
    agentMode: $("agent-mode"), askMode: $("ask-mode"), attach: $("attach-button"),
    agentAccess: $("agent-access-button"),
    attachFolder: $("attach-folder-button"), fileInput: $("file-input"), folderInput: $("folder-input"),
    attachmentList: $("attachment-list"), activityLog: $("activity-log"),
    activityCount: $("activity-count"), jumpLatest: $("jump-latest"), toasts: $("toast-region"),
    newChat: $("new-chat-button"), sessionList: $("session-list"),
    staleBuild: $("stale-build"), staleBuildDismiss: $("stale-build-dismiss")
  };

  const CONFIG_KEY = "aws-agent-ui-config-v1";
  const LEGACY_TRANSCRIPT_KEY = "aws-agent-ui-transcript-v1";
  const SESSIONS_KEY = "aws-agent-ui-sessions-v2";
  const TRANSCRIPT_PREFIX = "aws-agent-ui-transcript-v2:";
  const SESSION_KEY = "aws-agent-ui-session-v1";
  const REQUIRED_PROTOCOL_VERSION = 6;
  const MAX_TRANSCRIPT = 400;
  const MAX_STORED_TOOL_RESULT = 2500;
  const MAX_TOTAL_ATTACHMENT_BYTES = 12 * 1024 * 1024;
  const MAX_SESSIONS = 50;
  const TRANSIENT_TRANSCRIPT_TYPES = new Set(["assistant_work", "tool_call", "tool_result"]);
  const INVALID_PLACEHOLDER_MODELS = new Set([
    "global.anthropic.claude-sonnet-5",
    "global.anthropic.claude-fable-5-1",
    "global.anthropic.claude-opus-5"
  ]);
  let socket = null;
  let connected = false;
  let backendCompatible = true;
  let runningBuild = "";
  let staleBuildSeen = "";
  let staleBuildDismissed = false;
  let processing = false;
  let stopping = false;
  let compacting = false;
  let agentAccess = false;
  let accessChanging = false;
  let storageWarningShown = false;
  let mode = "agent";
  let tokensIn = 0;
  let tokensOut = 0;
  let cacheReadTokens = 0;
  let cacheWriteTokens = 0;
  let activityCount = 0;
  let reconnectTimer = null;
  let reconnectDelay = 800;
  let sessionClickTimer = null;
  let attachments = [];
  let pendingToolCards = [];
  let activeWorkGroup = null;
  let turnFileChanges = new Map();
  let streamingRow = null;
  let streamingTurn = 0;
  let turnStartedAt = 0;
  let modelStartedAt = 0;
  let modelClock = null;
  let modelClockLabel = "Waiting for Bedrock";
  let streamScrollFrame = null;
  let streamStickToBottom = false;
  let compactionCardCounter = 0;
  const pendingSessionDeletes = new Set();

  let sessionId = localStorage.getItem(SESSION_KEY);
  if (!isSessionId(sessionId)) {
    sessionId = makeSessionId();
    localStorage.setItem(SESSION_KEY, sessionId);
  }
  let sessions = loadJson(SESSIONS_KEY, []);
  if (!Array.isArray(sessions)) sessions = [];
  sessions = sessions.filter((item) => item && isSessionId(item.id));
  if (!sessions.some((item) => item && item.id === sessionId)) {
    sessions.push({ id: sessionId, title: "New chat", createdAt: Date.now(), updatedAt: Date.now() });
  }
  const legacyTranscript = loadJson(LEGACY_TRANSCRIPT_KEY, []);
  if (Array.isArray(legacyTranscript) && legacyTranscript.length && !localStorage.getItem(transcriptKey(sessionId))) {
    try {
      const serialized = JSON.stringify(legacyTranscript);
      localStorage.removeItem(LEGACY_TRANSCRIPT_KEY);
      localStorage.setItem(transcriptKey(sessionId), serialized);
    } catch {
      try { localStorage.setItem(LEGACY_TRANSCRIPT_KEY, JSON.stringify(legacyTranscript)); } catch { /* storage unavailable */ }
    }
  }
  let transcript = loadTranscript(sessionId);

  function loadJson(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch { return fallback; }
  }

  function makeSessionId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const random = `${Math.random().toString(16).slice(2)}${Math.random().toString(16).slice(2)}`;
    return `${Date.now().toString(16).padStart(12, "0")}${random}`.slice(0, 32).padEnd(32, "0");
  }

  function isSessionId(value) {
    return typeof value === "string" && /^[a-f0-9-]{32,36}$/i.test(value);
  }

  function transcriptKey(id) {
    return `${TRANSCRIPT_PREFIX}${id}`;
  }

  function loadTranscript(id) {
    const value = loadJson(transcriptKey(id), []);
    return Array.isArray(value) ? value : [];
  }

  function saveSessions() {
    sessions = sessions
      .filter((item) => item && item.id)
      .sort((a, b) => Number(b.updatedAt || 0) - Number(a.updatedAt || 0))
      .slice(0, MAX_SESSIONS);
    try { localStorage.setItem(SESSIONS_KEY, JSON.stringify(sessions)); } catch { /* storage unavailable */ }
    renderSessions();
  }

  function sessionTitle(entry) {
    const text = String(entry.text || "").trim().replace(/\s+/g, " ");
    if (text) return text.length > 42 ? `${text.slice(0, 42)}...` : text;
    const firstAttachment = (entry.attachments || [])[0];
    return firstAttachment ? `Attachment: ${firstAttachment.name}` : "New chat";
  }

  function touchSession(entry = null) {
    const session = sessions.find((item) => item.id === sessionId);
    if (!session) return;
    if (entry?.type === "user" && session.title === "New chat") session.title = sessionTitle(entry);
    session.updatedAt = Date.now();
    saveSessions();
  }

  function saveConfig() {
    // Deliberately exclude both credential fields. The server uses Windows DPAPI.
    localStorage.setItem(CONFIG_KEY, JSON.stringify({
      region: ui.region.value.trim(), model: ui.model.value.trim(),
      workspace: ui.workspace.value.trim(), mode
    }));
  }

  function restoreConfig() {
    const cfg = loadJson(CONFIG_KEY, {});
    if (cfg.region) ui.region.value = cfg.region;
    if (cfg.model) ui.model.value = cfg.model;
    if (cfg.workspace) ui.workspace.value = cfg.workspace;
    setMode(cfg.mode === "ask" ? "ask" : "agent", false);
  }

  function essentialTranscript(records) {
    return records
      .filter((item) => item && !TRANSIENT_TRANSCRIPT_TYPES.has(item.type))
      .slice(-MAX_TRANSCRIPT);
  }

  function storeTranscript(id, records) {
    try {
      localStorage.setItem(transcriptKey(id), JSON.stringify(records));
      return true;
    } catch {
      return false;
    }
  }

  function reclaimStoredToolDetails() {
    // Keep actual conversation messages, summaries and edited-file cards. Old
    // terminal/tool detail is reproducible and is the first data to discard
    // when the browser's small localStorage quota is reached.
    [...sessions]
      .sort((a, b) => Number(a.updatedAt || 0) - Number(b.updatedAt || 0))
      .forEach((session) => {
        if (!session?.id || session.id === sessionId) return;
        const records = loadTranscript(session.id);
        const compacted = essentialTranscript(records);
        if (compacted.length !== records.length) storeTranscript(session.id, compacted);
      });
  }

  function saveTranscript(entry) {
    transcript.push(entry);
    if (transcript.length > MAX_TRANSCRIPT) transcript = transcript.slice(-MAX_TRANSCRIPT);
    if (!storeTranscript(sessionId, transcript)) {
      transcript = essentialTranscript(transcript);
      if (!storeTranscript(sessionId, transcript)) {
        reclaimStoredToolDetails();
      }
      const stored = storeTranscript(sessionId, transcript);
      if (!storageWarningShown) {
        toast(
          stored
            ? "Browser storage was full, so older tool details were compacted. Chat messages were preserved."
            : "Browser storage is full. This newest visual history could not be saved; delete an old chat to free space.",
          !stored,
        );
        storageWarningShown = true;
      }
    }
    touchSession(entry);
  }

  function toast(text, isError = false) {
    const node = document.createElement("div");
    node.className = `toast${isError ? " error" : ""}`;
    node.textContent = text;
    ui.toasts.appendChild(node);
    setTimeout(() => node.remove(), 5000);
  }

  function setStatus(on, label) {
    connected = on;
    ui.status.className = `status ${on ? "online" : "offline"}`;
    ui.status.innerHTML = `<i></i>${escapeHtml(label || (on ? "Connected" : "Disconnected"))}`;
  }

  // A server started before your latest edit keeps serving the old module, and
  // REQUIRED_PROTOCOL_VERSION only catches that when the wire format changed.
  // Surface the mismatch so a fix that exists on disk is never mistaken for a
  // fix that is running.
  function applyBuildStatus(status) {
    if (!status || typeof status !== "object") return;
    if (status.build) runningBuild = status.build;
    const stale = status.stale === true;
    if (stale && staleBuildSeen !== status.diskBuild) {
      staleBuildSeen = status.diskBuild || "";
      staleBuildDismissed = false;
      toast("Server is running older code than the files on disk. Restart AWS/start_localhost.ps1 to apply your edits.", true);
    }
    if (!stale) {
      staleBuildSeen = "";
      staleBuildDismissed = false;
    }
    ui.staleBuild.hidden = !stale || staleBuildDismissed;
    ui.status.title = runningBuild
      ? `Running build ${runningBuild}${stale ? " (stale - restart to apply disk changes)" : ""}`
      : "";
  }

  async function pollBuildStatus() {
    try {
      const response = await fetch("/health", { cache: "no-store" });
      if (!response.ok) return;
      applyBuildStatus(await response.json());
    } catch (error) {
      // Offline or mid-restart; the connection status already reflects that.
    }
  }

  function refreshSendButton() {
    const stopMode = processing;
    ui.send.classList.toggle("stop-mode", stopMode);
    ui.send.classList.toggle("stopping", stopping);
    ui.send.disabled = (compacting && !processing) || stopping;
    ui.send.title = stopMode ? (stopping ? "Stopping agent" : "Stop agent and tool processing") : "Send message";
    ui.send.setAttribute("aria-label", ui.send.title);
    ui.send.innerHTML = stopMode
      ? `<span class="stop-indicator" aria-hidden="true"><i></i></span><span>${stopping ? "Stopping..." : "Stop"}</span>`
      : '<span>Send</span><span class="send-arrow" aria-hidden="true">↑</span>';
  }

  function setProcessing(on) {
    if (on && !processing) turnStartedAt = performance.now();
    processing = on;
    if (!on) {
      stopping = false;
      stopModelClock();
    }
    refreshSendButton();
    ui.compact.disabled = on || compacting;
    ui.prompt.disabled = on || compacting;
    refreshAgentAccessButton();
    if (on) showThinking(); else hideThinking();
  }

  function setCompacting(on) {
    compacting = on;
    ui.compact.textContent = on ? "Compacting..." : "Compact";
    ui.compact.classList.toggle("loading", on);
    ui.compact.disabled = on || processing;
    refreshSendButton();
    ui.prompt.disabled = on || processing;
    ui.messages.setAttribute("aria-busy", String(on));
    document.body.classList.toggle("is-compacting", on);
    refreshAgentAccessButton();
  }

  function refreshAgentAccessButton() {
    const available = mode === "agent";
    ui.agentAccess.classList.toggle("hidden", !available);
    ui.agentAccess.classList.toggle("active", agentAccess);
    ui.agentAccess.disabled = !available || processing || compacting || accessChanging;
    ui.agentAccess.setAttribute("aria-pressed", String(agentAccess));
    ui.agentAccess.textContent = agentAccess ? "Terminal + edits allowed" : "Allow terminal + edits";
  }

  function updateAgentAccess(enabled) {
    agentAccess = !!enabled;
    accessChanging = false;
    refreshAgentAccessButton();
  }

  function send(payload) {
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      toast("The localhost server is reconnecting.", true);
      return false;
    }
    socket.send(JSON.stringify(payload));
    return true;
  }

  function connectSocket() {
    clearTimeout(reconnectTimer);
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const activeSocket = new WebSocket(`${scheme}://${location.host}/ws?session_id=${encodeURIComponent(sessionId)}`);
    socket = activeSocket;
    activeSocket.addEventListener("open", () => { if (socket === activeSocket) reconnectDelay = 800; });
    activeSocket.addEventListener("message", (event) => {
      if (socket !== activeSocket) return;
      try { handleServerMessage(JSON.parse(event.data)); } catch { toast("Invalid server response.", true); }
    });
    activeSocket.addEventListener("close", () => {
      if (socket !== activeSocket) return;
      pendingSessionDeletes.clear();
      renderSessions();
      updateAgentAccess(false);
      setStatus(false, "Disconnected");
      stopModelClock();
      freezeStreamingMessage("Connection lost");
      finalizeWorkGroup("Connection lost", true);
      setProcessing(false);
      setCompacting(false);
      removeCompactionProgress();
      reconnectTimer = setTimeout(connectSocket, reconnectDelay);
      reconnectDelay = Math.min(8000, reconnectDelay * 1.7);
    });
  }

  function reconnectForSession() {
    clearTimeout(reconnectTimer);
    const previous = socket;
    socket = null;
    if (previous) previous.close();
    setStatus(false, "Switching chat");
    reconnectDelay = 800;
    connectSocket();
  }

  function handleServerMessage(message) {
    switch (message.type) {
      case "ready":
        backendCompatible = Number(message.protocolVersion || 0) >= REQUIRED_PROTOCOL_VERSION;
        applyBuildStatus(message);
        updateAgentAccess(!!message.agentAccess);
        sessionId = message.sessionId || sessionId;
        localStorage.setItem(SESSION_KEY, sessionId);
        if (!ui.workspace.value) ui.workspace.value = message.workspace || "";
        if (!ui.region.value) ui.region.value = message.region || "us-east-1";
        if (!ui.model.value) ui.model.value = message.model || "";
        if (INVALID_PLACEHOLDER_MODELS.has(ui.model.value)) {
          ui.model.value = message.model || "";
          saveConfig();
          toast("Reset an invalid placeholder model ID. Select an AWS-listed model or paste its exact ID.");
        }
        populateModelOptions(message.models || []);
        updateContext(message.context || {});
        updateWorkspace(message.workspace);
        if (message.historyRestored && !transcript.length) {
          addMessage("system", "Saved model context was restored for this chat. The older visual transcript is unavailable, but the agent can continue from it.", false);
        }
        if (!backendCompatible) {
          addMessage("error", "The localhost backend is an older running process. Restart AWS/start_localhost.ps1 before sending so response streaming and the latest conversation safeguards are active.", false);
        }
        if (ui.workspace.value && ui.workspace.value !== message.workspace) {
          send({ type: "set_workspace", workspace: ui.workspace.value });
        }
        break;
      case "connected":
        setStatus(true, backendCompatible ? "Connected" : "Restart required");
        ui.accessKey.value = "";
        ui.secretKey.value = "";
        toast(`${message.restored ? "Restored" : "Saved"} Bedrock connection in ${message.region}. AWS validates it on the first message.`);
        break;
      case "models":
        populateModelOptions(message.models || []);
        break;
      case "credential_restore_error":
        setStatus(false, "Disconnected");
        toast(message.message || "Saved AWS keys could not be restored.", true);
        break;
      case "credentials_forgotten":
        setStatus(false, "Disconnected");
        toast("Saved AWS keys were removed.");
        break;
      case "workspace":
        ui.workspace.value = message.path || ui.workspace.value;
        updateWorkspace(message.path);
        saveConfig();
        toast("Workspace sandbox updated.");
        break;
      case "workspace_picker":
        ui.browseWorkspace.disabled = !!message.open;
        ui.browseWorkspace.textContent = message.open ? "Choosing…" : "Browse…";
        break;
      case "model_status":
        if (message.phase === "inference") {
          startModelClock(Number(message.turn || 0), "Waiting for Bedrock");
        } else if (message.phase === "compaction") {
          startModelClock(Number(message.turn || 0), "Compacting context");
        } else if (message.phase === "finalizing") {
          startModelClock(Number(message.turn || 0), "Preparing final answer");
        }
        break;
      case "assistant_delta":
        appendAssistantDelta(message.text || "", Number(message.turn || 0));
        break;
      case "assistant":
        stopModelClock();
        if (message.final === false) {
          discardStreamingMessage();
          addWorkNote(message.text || "", true);
          updateWorkGroup("Continuing with tools...");
        } else {
          finalizeWorkGroup("Completed");
          finalizeStreamingMessage(message.text || "");
          flushEditedFilesSummary(true);
        }
        break;
      case "tool_call":
        stopModelClock();
        addToolCard(message.tool, message.input, true);
        break;
      case "tool_result":
        applyToolResult(message, true);
        break;
      case "file_changed":
        trackFileChange(message);
        break;
      case "usage":
        {
          const inputTokens = safeTokenCount(message.inputTokens);
          const outputTokens = safeTokenCount(message.outputTokens);
          const cacheRead = safeTokenCount(message.cacheReadTokens);
          const cacheWrite = safeTokenCount(message.cacheWriteTokens);
          tokensIn += inputTokens;
          tokensOut += outputTokens;
          cacheReadTokens += cacheRead;
          cacheWriteTokens += cacheWrite;
          saveUsageSnapshot();
          renderTokenUsage();
          saveTranscript({
            type: "usage",
            inputTokens,
            outputTokens,
            cacheReadTokens: cacheRead,
            cacheWriteTokens: cacheWrite,
          });
        }
        break;
      case "context":
        updateContext(message);
        break;
      case "compaction_started":
        setCompacting(true);
        showCompactionProgress();
        break;
      case "compacted": {
        hideThinking();
        setCompacting(false);
        addCompactionResult(message, true);
        updateContext(message.after || {});
        if (processing) showThinking();
        break;
      }
      case "compaction_failed":
        setCompacting(false);
        removeCompactionProgress();
        addMessage("error", message.message || "Context compaction failed.", true);
        break;
      case "session_deleted":
        finishDeleteSession(message.sessionId);
        break;
      case "agent_access":
        updateAgentAccess(!!message.enabled);
        toast(message.enabled ? "Agent mode can now run terminal commands and edit files without individual prompts." : "Terminal and edit approvals are required again.");
        break;
      case "permission_request":
        hideThinking();
        addPermission("command", message);
        break;
      case "file_permission_request":
        hideThinking();
        addPermission("file", message);
        break;
      case "log":
        addActivity(message.message || "");
        break;
      case "error":
        hideThinking();
        stopModelClock();
        freezeStreamingMessage("Stream interrupted");
        finalizeWorkGroup("Stopped with an error", true);
        accessChanging = false;
        refreshAgentAccessButton();
        pendingSessionDeletes.clear();
        renderSessions();
        removeCompactionProgress();
        addMessage("error", message.message || "Unknown error", true);
        flushEditedFilesSummary(true);
        setProcessing(false);
        setCompacting(false);
        break;
      case "done":
        stopModelClock();
        freezeStreamingMessage(stopping ? "Stopped" : "Incomplete");
        finalizeWorkGroup(stopping ? "Stopped" : "Completed");
        flushEditedFilesSummary(true);
        setProcessing(false);
        break;
      case "cleared":
        resetConversation();
        break;
    }
  }

  function updateWorkspace(value) {
    if (!value) return;
    ui.workspacePill.textContent = value;
    ui.workspacePill.title = value;
  }

  function renderSessions() {
    ui.sessionList.textContent = "";
    const ordered = [...sessions].sort((a, b) => Number(b.updatedAt || 0) - Number(a.updatedAt || 0));
    ordered.forEach((session) => {
      const row = document.createElement("div");
      row.className = `session-row${session.id === sessionId ? " active" : ""}`;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "session-item";
      button.title = `${session.title || "New chat"}\nDouble-click to rename`;
      const title = document.createElement("span");
      title.className = "session-title";
      title.textContent = session.title || "New chat";
      const time = document.createElement("span");
      time.className = "session-time";
      time.textContent = session.updatedAt ? new Date(session.updatedAt).toLocaleDateString([], { month: "short", day: "numeric" }) : "";
      button.append(title, time);
      button.addEventListener("click", (event) => {
        if (event.detail > 1) return;
        clearTimeout(sessionClickTimer);
        sessionClickTimer = setTimeout(() => {
          sessionClickTimer = null;
          switchSession(session.id);
        }, 220);
      });
      button.addEventListener("dblclick", (event) => {
        event.preventDefault();
        clearTimeout(sessionClickTimer);
        sessionClickTimer = null;
        startSessionRename(row, button, session);
      });
      button.addEventListener("keydown", (event) => {
        if (event.key !== "F2") return;
        event.preventDefault();
        startSessionRename(row, button, session);
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "session-delete";
      remove.textContent = "×";
      remove.title = `Delete ${session.title || "chat"}`;
      remove.setAttribute("aria-label", remove.title);
      remove.disabled = pendingSessionDeletes.has(session.id);
      remove.addEventListener("click", () => requestDeleteSession(session.id, session.title));
      row.append(button, remove);
      ui.sessionList.appendChild(row);
    });
  }

  function startSessionRename(row, button, session) {
    if (!row || row.classList.contains("editing") || pendingSessionDeletes.has(session.id)) return;
    const remove = row.querySelector(".session-delete");
    row.classList.add("editing");
    if (remove) remove.disabled = true;
    const editor = document.createElement("input");
    editor.type = "text";
    editor.className = "session-title-input";
    editor.value = session.title || "New chat";
    editor.maxLength = 80;
    editor.setAttribute("aria-label", "Rename chat");
    editor.title = "Enter to save · Escape to cancel";
    button.replaceWith(editor);

    let settled = false;
    const finish = (save) => {
      if (settled) return;
      settled = true;
      if (save) {
        const title = editor.value.trim().replace(/\s+/g, " ").slice(0, 80);
        session.title = title || "New chat";
        saveSessions();
      } else {
        renderSessions();
      }
    };
    editor.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        finish(true);
      } else if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
      }
    });
    editor.addEventListener("blur", () => finish(true));
    editor.addEventListener("click", (event) => event.stopPropagation());
    requestAnimationFrame(() => {
      editor.focus();
      editor.select();
    });
  }

  function showWelcome() {
    if (!document.getElementById("welcome")) ui.messages.appendChild(ui.welcome);
  }

  function loadSessionView() {
    cancelStreamScroll();
    ui.messages.textContent = "";
    tokensIn = 0;
    tokensOut = 0;
    cacheReadTokens = 0;
    cacheWriteTokens = 0;
    activityCount = 0;
    pendingToolCards = [];
    activeWorkGroup = null;
    turnFileChanges = new Map();
    attachments = [];
    renderTokenUsage();
    ui.activityCount.textContent = "0";
    ui.activityLog.innerHTML = '<span class="muted">No tool activity yet.</span>';
    renderAttachments();
    updateContext({});
    if (transcript.length) replayTranscript(); else showWelcome();
  }

  function switchSession(id) {
    if (!id || id === sessionId) return;
    if (processing || compacting || pendingSessionDeletes.size) {
      toast("Wait for the current operation before switching chats.", true);
      return;
    }
    sessionId = id;
    localStorage.setItem(SESSION_KEY, sessionId);
    transcript = loadTranscript(sessionId);
    loadSessionView();
    renderSessions();
    reconnectForSession();
  }

  function newChat() {
    clearTimeout(sessionClickTimer);
    sessionClickTimer = null;
    if (processing || compacting || pendingSessionDeletes.size) {
      toast("Wait for the current operation before starting a new chat.", true);
      return;
    }
    const now = Date.now();
    const id = makeSessionId();
    sessions.push({ id, title: "New chat", createdAt: now, updatedAt: now });
    saveSessions();
    sessionId = id;
    localStorage.setItem(SESSION_KEY, sessionId);
    transcript = [];
    try { localStorage.setItem(transcriptKey(sessionId), "[]"); } catch { /* storage unavailable */ }
    loadSessionView();
    renderSessions();
    reconnectForSession();
    ui.prompt.focus();
  }

  function requestDeleteSession(id, title) {
    clearTimeout(sessionClickTimer);
    sessionClickTimer = null;
    if (processing || compacting || pendingSessionDeletes.size) {
      toast("Wait for the current operation before deleting a chat.", true);
      return;
    }
    if (!backendCompatible) {
      toast("Restart the localhost backend before deleting a chat.", true);
      return;
    }
    if (!confirm(`Delete "${title || "New chat"}" and its saved model context?`)) return;
    if (send({ type: "delete_session", sessionId: id })) {
      pendingSessionDeletes.add(id);
      renderSessions();
    }
  }

  function finishDeleteSession(id) {
    if (!id || !pendingSessionDeletes.has(id)) return;
    pendingSessionDeletes.delete(id);
    try { localStorage.removeItem(transcriptKey(id)); } catch { /* storage unavailable */ }
    const deletedCurrent = id === sessionId;
    sessions = sessions.filter((item) => item.id !== id);

    if (deletedCurrent) {
      if (!sessions.length) {
        const now = Date.now();
        sessions.push({ id: makeSessionId(), title: "New chat", createdAt: now, updatedAt: now });
      }
      sessions.sort((a, b) => Number(b.updatedAt || 0) - Number(a.updatedAt || 0));
      sessionId = sessions[0].id;
      localStorage.setItem(SESSION_KEY, sessionId);
      transcript = loadTranscript(sessionId);
      loadSessionView();
    }
    saveSessions();
    if (deletedCurrent) reconnectForSession();
    toast("Chat deleted.");
  }

  function formatTokens(value) {
    const amount = Number(value || 0);
    return amount >= 1000 ? `${(amount / 1000).toFixed(amount >= 10000 ? 0 : 1)}k` : String(amount);
  }

  function safeTokenCount(value) {
    const amount = Number(value);
    return Number.isFinite(amount) && amount > 0 ? Math.floor(amount) : 0;
  }

  function saveUsageSnapshot() {
    const session = sessions.find((item) => item?.id === sessionId);
    if (!session) return;
    session.usage = {
      inputTokens: tokensIn,
      outputTokens: tokensOut,
      cacheReadTokens,
      cacheWriteTokens,
    };
  }

  function renderTokenUsage() {
    ui.tokens.textContent = `↑${tokensIn.toLocaleString()} ↓${tokensOut.toLocaleString()} · cache R${cacheReadTokens.toLocaleString()} W${cacheWriteTokens.toLocaleString()}`;
    ui.tokens.title = `Input tokens: ${tokensIn.toLocaleString()}; output tokens: ${tokensOut.toLocaleString()}; prompt-cache read tokens: ${cacheReadTokens.toLocaleString()}; prompt-cache write tokens: ${cacheWriteTokens.toLocaleString()}`;
  }

  function updateContext(stats) {
    const estimated = Number(stats.estimatedTokens || 0);
    const budget = Number(stats.budgetTokens || 0);
    const percent = Number(stats.percent || 0);
    const threshold = Number(stats.autoCompactPercent || 100);
    ui.context.textContent = `Context ${percent}% | auto ${threshold}%`;
    ui.context.title = `Estimated active model context: ${estimated.toLocaleString()} of ${budget.toLocaleString()} tokens; automatic compaction at ${threshold}%`;
    ui.context.classList.toggle("warning", percent >= 65 && percent < 85);
    ui.context.classList.toggle("danger", percent >= 85);
    ui.contextPercent.textContent = `${percent}%`;
    ui.contextDetail.textContent = `About ${formatTokens(estimated)} of ${formatTokens(budget)} tokens`;
    ui.contextThreshold.textContent = `Automatically compacts at ${threshold}% to reduce token usage.`;
    ui.contextMeterFill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    ui.contextMeter.setAttribute("aria-valuenow", String(Math.max(0, Math.min(100, percent))));
    ui.contextMeter.classList.toggle("warning", percent >= 65 && percent < 85);
    ui.contextMeter.classList.toggle("danger", percent >= 85);
  }

  function populateModelOptions(models) {
    ui.modelOptions.textContent = "";
    models.forEach((model) => {
      if (!model || !model.id) return;
      const option = document.createElement("option");
      option.value = model.id;
      option.label = model.label || model.id;
      ui.modelOptions.appendChild(option);
    });
  }

  function hideWelcome() {
    const node = document.getElementById("welcome");
    if (node) node.remove();
  }

  function nearBottom() {
    return ui.messages.scrollHeight - ui.messages.scrollTop - ui.messages.clientHeight < 100;
  }

  function scrollBottom(force = false) {
    if (force || nearBottom()) requestAnimationFrame(() => { ui.messages.scrollTop = ui.messages.scrollHeight; });
  }

  function scheduleStreamScroll() {
    streamStickToBottom = true;
    if (streamScrollFrame) return;
    streamScrollFrame = requestAnimationFrame(() => {
      streamScrollFrame = null;
      if (streamStickToBottom) ui.messages.scrollTop = ui.messages.scrollHeight;
      streamStickToBottom = false;
    });
  }

  function cancelStreamScroll() {
    if (streamScrollFrame) cancelAnimationFrame(streamScrollFrame);
    streamScrollFrame = null;
    streamStickToBottom = false;
  }

  function addMessage(role, text, record = false, messageAttachments = []) {
    const shouldScroll = nearBottom();
    hideWelcome();
    const row = document.createElement("article");
    row.className = `message ${role}`;
    const avatar = document.createElement("div");
    avatar.className = "message-avatar";
    avatar.textContent = role === "user" ? "YOU" : role === "assistant" ? "AI" : role === "system" ? "SYS" : "!";
    const content = document.createElement("div");
    const head = document.createElement("div");
    head.className = "message-head";
    head.textContent = role === "user" ? "You" : role === "assistant" ? "Agent" : role === "system" ? "System" : "Error";
    const body = document.createElement("div");
    body.className = "message-body";
    if (role === "assistant" || role === "system") {
      body.innerHTML = renderMarkdown(text);
      linkifyFileReferences(body);
    } else {
      body.textContent = text;
    }
    content.append(head, body);
    if (role === "user" && messageAttachments.length) {
      content.appendChild(renderSentAttachments(messageAttachments));
    }
    row.append(avatar, content);
    ui.messages.appendChild(row);
    if (record) {
      const safeAttachments = messageAttachments.map(({ name, kind, size }) => ({ name, kind, size }));
      saveTranscript({ type: role, text, attachments: safeAttachments });
    }
    if (shouldScroll) scheduleStreamScroll();
    return row;
  }

  function formatElapsed(startedAt) {
    if (!startedAt) return "0s";
    const seconds = Math.max(0, (performance.now() - startedAt) / 1000);
    return seconds < 10 ? `${seconds.toFixed(1)}s` : `${Math.round(seconds)}s`;
  }

  function refreshModelClock() {
    if (!processing || !modelStartedAt) return;
    const elapsed = formatElapsed(modelStartedAt);
    if (streamingRow && streamingRow.isConnected) {
      const head = streamingRow.querySelector(".message-head");
      if (head) head.textContent = `Agent · Generating · ${elapsed}`;
    } else {
      updateWorkGroup(`${modelClockLabel} · ${elapsed}`);
    }
  }

  function startModelClock(turn, label) {
    if (modelClock && streamingTurn === turn && modelClockLabel === label) return;
    stopModelClock();
    if (streamingRow) discardStreamingMessage();
    modelStartedAt = performance.now();
    streamingTurn = turn;
    modelClockLabel = label || "Waiting for Bedrock";
    updateWorkGroup(`${modelClockLabel} · 0s`);
    modelClock = setInterval(refreshModelClock, 250);
  }

  function stopModelClock() {
    if (modelClock) clearInterval(modelClock);
    modelClock = null;
    modelStartedAt = 0;
    modelClockLabel = "Waiting for Bedrock";
  }

  function appendAssistantDelta(text, turn) {
    if (!text || !processing) return;
    const shouldScroll = nearBottom();
    if (streamingRow && streamingTurn !== turn) discardStreamingMessage();
    streamingTurn = turn;
    if (!streamingRow) {
      streamingRow = addMessage("assistant", "", false);
      streamingRow.classList.add("streaming");
      streamingRow.setAttribute("aria-live", "off");
      streamingRow.setAttribute("aria-busy", "true");
      if (activeWorkGroup) {
        const steps = Number(activeWorkGroup.dataset.steps || 0);
        if (!steps) {
          activeWorkGroup.remove();
          activeWorkGroup = null;
        } else {
          updateWorkGroup("Generating answer...");
        }
      }
    }
    const body = streamingRow.querySelector(".message-body");
    if (body) body.appendChild(document.createTextNode(text));
    refreshModelClock();
    if (shouldScroll) scheduleStreamScroll();
  }

  function discardStreamingMessage() {
    if (streamingRow && streamingRow.isConnected) streamingRow.remove();
    streamingRow = null;
    streamingTurn = 0;
  }

  function freezeStreamingMessage(label) {
    if (!streamingRow || !streamingRow.isConnected) {
      discardStreamingMessage();
      return;
    }
    const head = streamingRow.querySelector(".message-head");
    const body = streamingRow.querySelector(".message-body");
    streamingRow.setAttribute("aria-live", "polite");
    if (head) head.textContent = `Agent · ${label} · Partial`;
    streamingRow.classList.remove("streaming");
    streamingRow.classList.add("partial");
    streamingRow.setAttribute("aria-busy", "false");
    saveTranscript({ type: "assistant_partial", text: body?.textContent || "", label });
    streamingRow = null;
    streamingTurn = 0;
  }

  function finalizeStreamingMessage(text) {
    const finalText = String(text || "");
    if (!streamingRow || !streamingRow.isConnected) {
      discardStreamingMessage();
      const row = addMessage("assistant", finalText, true);
      const head = row.querySelector(".message-head");
      if (head) head.textContent = `Agent · ${formatElapsed(turnStartedAt)}`;
      return;
    }
    const shouldScroll = nearBottom();
    const row = streamingRow;
    const body = row.querySelector(".message-body");
    const head = row.querySelector(".message-head");
    row.setAttribute("aria-live", "polite");
    if (body) {
      body.innerHTML = renderMarkdown(finalText);
      linkifyFileReferences(body);
    }
    if (head) head.textContent = `Agent · ${formatElapsed(turnStartedAt)}`;
    row.classList.remove("streaming");
    row.setAttribute("aria-busy", "false");
    saveTranscript({ type: "assistant", text: finalText });
    streamingRow = null;
    streamingTurn = 0;
    if (shouldScroll) scheduleStreamScroll();
  }

  function addPartialMessage(text, label) {
    const row = addMessage("assistant", "", false);
    row.classList.add("partial");
    const head = row.querySelector(".message-head");
    const body = row.querySelector(".message-body");
    if (head) head.textContent = `Agent · ${label || "Stopped"} · Partial`;
    if (body) body.textContent = String(text || "");
    return row;
  }

  function formatBytes(value) {
    const bytes = Number(value || 0);
    if (!bytes) return "";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function renderSentAttachments(items) {
    const list = document.createElement("div");
    list.className = "sent-attachments";
    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = `sent-attachment ${item.kind === "image" ? "image" : "file"}`;
      if (item.kind === "image" && item.data && item.media_type) {
        const preview = document.createElement("img");
        preview.src = `data:${item.media_type};base64,${item.data}`;
        preview.alt = item.name || "Attached image";
        preview.loading = "lazy";
        card.appendChild(preview);
      } else {
        const icon = document.createElement("span");
        icon.className = "attachment-icon";
        icon.textContent = item.kind === "image" ? "IMG" : "FILE";
        card.appendChild(icon);
      }
      const copy = document.createElement("span");
      copy.className = "attachment-copy";
      const name = document.createElement("strong");
      name.textContent = item.name || "attachment";
      const detail = document.createElement("small");
      detail.textContent = `${item.kind === "image" ? "Image" : "Text file"}${item.size ? ` | ${formatBytes(item.size)}` : ""}`;
      copy.append(name, detail);
      card.appendChild(copy);
      list.appendChild(card);
    });
    return list;
  }

  function showThinking() {
    ensureWorkGroup();
    updateWorkGroup("Thinking...");
    scrollBottom(true);
  }

  function hideThinking() {
    const row = document.getElementById("thinking-row");
    if (row) row.remove();
  }

  function ensureWorkGroup() {
    if (activeWorkGroup && activeWorkGroup.isConnected) return activeWorkGroup;
    hideWelcome();
    const group = document.createElement("details");
    group.className = "work-group running";
    group.dataset.steps = "0";
    group.setAttribute("aria-live", "off");
    const summary = document.createElement("summary");
    summary.innerHTML = `
      <span class="work-group-indicator" aria-hidden="true"><i></i></span>
      <span class="work-group-copy"><strong>Agent work</strong><small>Thinking...</small></span>
      <span class="work-group-count">Working</span>
      <span class="work-group-chevron" aria-hidden="true"></span>`;
    const items = document.createElement("div");
    items.className = "work-group-items";
    group.append(summary, items);
    ui.messages.appendChild(group);
    activeWorkGroup = group;
    return group;
  }

  function updateWorkGroup(status, increment = false) {
    const group = ensureWorkGroup();
    if (increment) group.dataset.steps = String(Number(group.dataset.steps || 0) + 1);
    const count = Number(group.dataset.steps || 0);
    const statusNode = group.querySelector(".work-group-copy small");
    const countNode = group.querySelector(".work-group-count");
    if (statusNode && status) statusNode.textContent = status;
    if (countNode) countNode.textContent = count ? `${count} step${count === 1 ? "" : "s"}` : "Working";
  }

  function addWorkNote(text, record = false) {
    if (!text) return;
    const group = ensureWorkGroup();
    const note = document.createElement("div");
    note.className = "work-note";
    const label = document.createElement("strong");
    label.textContent = "Agent note";
    const body = document.createElement("div");
    body.className = "message-body";
    body.innerHTML = renderMarkdown(text);
    linkifyFileReferences(body);
    note.append(label, body);
    group.querySelector(".work-group-items").appendChild(note);
    updateWorkGroup("Planning the next step...", true);
    if (record) saveTranscript({ type: "assistant_work", text });
    scrollBottom();
  }

  function finalizeWorkGroup(status = "Completed", failed = false) {
    const group = activeWorkGroup;
    if (!group || !group.isConnected) {
      activeWorkGroup = null;
      return;
    }
    const count = Number(group.dataset.steps || 0);
    if (!count) {
      group.remove();
      activeWorkGroup = null;
      return;
    }
    pendingToolCards.forEach((card) => {
      if (!group.contains(card)) return;
      if (card._toolTimer) clearInterval(card._toolTimer);
      const toolStatus = card.querySelector(".tool-status");
      if (toolStatus && !toolStatus.classList.contains("ok") && !toolStatus.classList.contains("fail")) {
        toolStatus.textContent = status === "Stopped" ? "stopped" : "incomplete";
        toolStatus.classList.add("fail");
      }
    });
    pendingToolCards = pendingToolCards.filter((card) => !group.contains(card));
    group.open = false;
    const didFail = failed || group.classList.contains("failed");
    group.classList.remove("running", "needs-attention", "complete", "failed");
    group.classList.add(didFail ? "failed" : "complete");
    const statusNode = group.querySelector(".work-group-copy small");
    const countNode = group.querySelector(".work-group-count");
    if (statusNode) statusNode.textContent = didFail && status === "Completed" ? "Completed with tool errors" : status;
    if (countNode) countNode.textContent = `${count} step${count === 1 ? "" : "s"}`;
    activeWorkGroup = null;
  }

  function showCompactionProgress() {
    hideWelcome();
    let card = document.getElementById("compaction-progress-card");
    if (card) return card;
    card = document.createElement("section");
    card.id = "compaction-progress-card";
    card.className = "compaction-card running";
    card.setAttribute("role", "status");
    card.setAttribute("aria-live", "polite");
    card.setAttribute("aria-atomic", "true");
    card.innerHTML = `
      <div class="compaction-orb" aria-hidden="true"><i></i><i></i><span>AI</span></div>
      <div class="compaction-card-content">
        <div class="compaction-card-head">
          <strong>Compacting context</strong>
          <span class="compaction-badge">In progress</span>
        </div>
        <p>Summarizing older turns while preserving goals, decisions, file changes, and next steps.</p>
        <div class="compaction-progress" aria-hidden="true"><span></span></div>
      </div>`;
    ui.messages.appendChild(card);
    scrollBottom(true);
    return card;
  }

  function removeCompactionProgress() {
    const card = document.getElementById("compaction-progress-card");
    if (card) card.remove();
  }

  function addCompactionResult(message, record = false) {
    removeCompactionProgress();
    hideWelcome();
    const compacted = !!message.compacted;
    const automatic = !!message.automatic;
    const before = Number(message.before?.estimatedTokens || 0);
    const after = Number(message.after?.estimatedTokens || (compacted ? 0 : before));
    const saved = Math.max(0, before - after);
    const savedPercent = before > 0 ? Math.round((saved / before) * 100) : 0;

    const card = document.createElement("section");
    card.className = `compaction-card complete${compacted ? " minimized" : " empty"}`;

    const icon = document.createElement("div");
    icon.className = "compaction-result-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = compacted ? "✓" : "i";

    const content = document.createElement("div");
    content.className = "compaction-card-content";
    const head = document.createElement("div");
    head.className = "compaction-card-head";
    head.setAttribute("role", "status");
    head.setAttribute("aria-live", "polite");
    head.setAttribute("aria-atomic", "true");
    const title = document.createElement("strong");
    title.textContent = compacted ? "Context compacted" : "Nothing to compact";
    const badge = document.createElement("span");
    badge.className = "compaction-badge";
    badge.textContent = automatic ? "Automatic" : "Manual";
    head.append(title, badge);

    const body = document.createElement("div");
    body.className = "compaction-card-body";
    body.id = `compaction-card-body-${++compactionCardCounter}`;

    if (compacted) {
      const inlineMetrics = document.createElement("span");
      inlineMetrics.className = "compaction-inline-metrics";
      inlineMetrics.textContent = `~${formatTokens(before)} → ~${formatTokens(after)} · ${savedPercent}% smaller`;
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "compaction-toggle";
      toggle.setAttribute("aria-controls", body.id);

      const setExpanded = (expanded) => {
        body.hidden = !expanded;
        card.classList.toggle("minimized", !expanded);
        toggle.setAttribute("aria-expanded", String(expanded));
        toggle.textContent = expanded ? "Minimize" : "Show details";
      };
      toggle.addEventListener("click", () => {
        setExpanded(toggle.getAttribute("aria-expanded") !== "true");
      });
      head.append(inlineMetrics, toggle);
      setExpanded(false);
    }

    const description = document.createElement("p");
    description.textContent = compacted
      ? "Older turns were summarized into a smaller working context. Your visible chat remains unchanged."
      : "Start a longer conversation before compacting its model context.";
    body.appendChild(description);
    content.append(head, body);

    if (compacted) {
      const metrics = document.createElement("div");
      metrics.className = "compaction-metrics";
      metrics.innerHTML = `
        <span><small>Before</small><strong>~${formatTokens(before)}</strong></span>
        <b aria-hidden="true">→</b>
        <span><small>After</small><strong>~${formatTokens(after)}</strong></span>
        <em>Saved ~${formatTokens(saved)} tokens</em>`;
      body.appendChild(metrics);
    }

    if (compacted && message.summary) {
      const details = document.createElement("details");
      details.className = "compaction-summary";
      const summaryTitle = document.createElement("summary");
      summaryTitle.textContent = "Show compacted summary";
      const summaryBody = document.createElement("div");
      summaryBody.className = "message-body compaction-summary-body";
      let summaryRendered = false;
      details.addEventListener("toggle", () => {
        summaryTitle.textContent = details.open
          ? "Hide compacted summary"
          : "Show compacted summary";
        if (details.open && !summaryRendered) {
          summaryBody.innerHTML = renderMarkdown(message.summary);
          linkifyFileReferences(summaryBody);
          summaryRendered = true;
        }
      });
      details.append(summaryTitle, summaryBody);
      body.appendChild(details);
    }

    card.append(icon, content);
    ui.messages.appendChild(card);
    if (record) {
      saveTranscript({
        type: "compaction",
        compacted,
        automatic,
        summary: String(message.summary || ""),
        before: { estimatedTokens: before },
        after: { estimatedTokens: after },
      });
    }
    scrollBottom(true);
    return card;
  }

  function toolTarget(tool, input) {
    if (tool === "inspect_python_symbols" && input) return String(input.query || input.path || "");
    if (tool === "update_plan" && Array.isArray(input?.steps)) {
      const completed = input.steps.filter((step) => step?.status === "completed").length;
      const active = input.steps.find((step) => step?.status === "in_progress");
      return `${completed}/${input.steps.length} done${active?.step ? ` · ${active.step}` : ""}`;
    }
    const fields = { read_file: "path", write_file: "path", edit_file: "path", list_directory: "path", check_python: "path", run_python_and_fix: "script_path", run_terminal_command: "command", search_files: "pattern", search_in_files: "query", web_search: "query", fetch_webpage: "url" };
    const key = fields[tool];
    return key && input && input[key] != null ? String(input[key]) : "";
  }

  function addToolCard(tool, input, record = false) {
    hideWelcome();
    const group = ensureWorkGroup();
    const details = document.createElement("details");
    details.className = "tool-card";
    const summary = document.createElement("summary");
    const name = document.createElement("span");
    name.className = "tool-name";
    name.textContent = `⚙ ${tool || "tool"}`;
    const target = document.createElement("span");
    target.className = "tool-target";
    target.textContent = toolTarget(tool, input);
    target.title = target.textContent;
    const status = document.createElement("span");
    status.className = "tool-status";
    const startedAt = performance.now();
    status.textContent = "running · 0s";
    summary.append(name, target, status);
    const pre = document.createElement("pre");
    pre.className = "tool-details";
    pre.textContent = JSON.stringify(input || {}, null, 2);
    details.append(summary, pre);
    group.querySelector(".work-group-items").appendChild(details);
    details._toolTimer = setInterval(() => {
      status.textContent = `running · ${formatElapsed(startedAt)}`;
    }, 250);
    pendingToolCards.push(details);
    updateWorkGroup(`Running ${tool || "tool"}...`, true);
    if (record) saveTranscript({ type: "tool_call", tool, input });
    scrollBottom();
    return details;
  }

  function toolResultFailed(raw) {
    const text = String(raw || "");
    if (/^\s*(error|permission error|command was rejected|the user rejected|tool execution was cancelled)/i.test(text)) return true;
    if (/python syntax check:\s*failed/i.test(text)) return true;
    if (/\bEXIT CODE:\s*(?:-\d+|[1-9]\d*)\b/i.test(text)) return true;
    if (text.trimStart().startsWith("{")) {
      try {
        const payload = JSON.parse(text);
        if (payload && payload.ok === false) return true;
      } catch { /* non-JSON tool output */ }
    }
    return false;
  }

  function applyToolResult(message, record = false) {
    const card = pendingToolCards.shift();
    if (!card) return;
    if (card._toolTimer) clearInterval(card._toolTimer);
    const raw = String(message.result || "");
    const failed = toolResultFailed(raw);
    const status = card.querySelector(".tool-status");
    status.textContent = failed ? "failed" : `${message.durationMs || 0} ms`;
    status.classList.add(failed ? "fail" : "ok");
    const pre = card.querySelector(".tool-details");
    pre.textContent += `\n\nResult:\n${raw}`;
    if (activeWorkGroup) {
      if (failed) activeWorkGroup.classList.add("failed");
      updateWorkGroup(failed ? `${message.tool || "Tool"} failed` : `${message.tool || "Tool"} completed`);
    }
    if (record) saveTranscript({ type: "tool_result", tool: message.tool, result: raw.slice(0, MAX_STORED_TOOL_RESULT), durationMs: message.durationMs || 0 });
  }

  function trackFileChange(message) {
    const path = String(message.path || "").trim().replace(/\\/g, "/");
    if (!path) return;
    if (message.changed === false) {
      turnFileChanges.delete(path.toLowerCase());
      return;
    }
    turnFileChanges.set(path.toLowerCase(), {
      path,
      additions: Math.max(0, Number(message.additions) || 0),
      deletions: Math.max(0, Number(message.deletions) || 0),
      action: String(message.action || "edit").toLowerCase(),
    });
  }

  function editedFileRow(file) {
    const row = document.createElement("div");
    const deleted = file.action.startsWith("delete");
    row.className = `edited-file-row${deleted ? " deleted" : ""}`;
    const link = document.createElement("a");
    link.href = "#";
    link.className = "vscode-file-link edited-file-link";
    link.dataset.path = file.path;
    link.dataset.line = "1";
    link.dataset.column = "1";
    link.title = `${deleted ? "Deleted: " : "Open in VS Code: "}${file.path}`;
    link.setAttribute("aria-label", link.title);
    const path = document.createElement("span");
    path.textContent = file.path;
    const icon = document.createElement("span");
    icon.className = "vscode-link-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "↗";
    link.append(path, icon);

    const counts = document.createElement("span");
    counts.className = "edited-file-counts";
    const additions = document.createElement("ins");
    additions.textContent = `+${file.additions}`;
    const deletions = document.createElement("del");
    deletions.textContent = `-${file.deletions}`;
    counts.append(additions, deletions);
    row.append(link, counts);
    return row;
  }

  function addEditedFilesSummary(files, record = false) {
    const normalized = (Array.isArray(files) ? files : [])
      .filter((file) => file && String(file.path || "").trim())
      .map((file) => ({
        path: String(file.path).replace(/\\/g, "/"),
        additions: Math.max(0, Number(file.additions) || 0),
        deletions: Math.max(0, Number(file.deletions) || 0),
        action: String(file.action || "edit").toLowerCase(),
      }));
    if (!normalized.length) return null;

    hideWelcome();
    const card = document.createElement("section");
    card.className = "edited-files-card";
    const header = document.createElement("div");
    header.className = "edited-files-head";
    const icon = document.createElement("span");
    icon.className = "edited-files-icon";
    icon.textContent = "±";
    icon.setAttribute("aria-hidden", "true");
    const copy = document.createElement("div");
    copy.className = "edited-files-copy";
    const title = document.createElement("strong");
    title.textContent = `Edited ${normalized.length} ${normalized.length === 1 ? "file" : "files"}`;
    const total = document.createElement("span");
    const totalAdditions = normalized.reduce((sum, file) => sum + file.additions, 0);
    const totalDeletions = normalized.reduce((sum, file) => sum + file.deletions, 0);
    total.className = "edited-files-total";
    total.innerHTML = `<ins>+${totalAdditions}</ins> <del>-${totalDeletions}</del>`;
    copy.append(title, total);
    const review = document.createElement("button");
    review.type = "button";
    review.className = "edited-files-review";
    review.textContent = "Review";
    review.setAttribute("aria-expanded", "true");
    const body = document.createElement("div");
    body.className = "edited-files-body";
    normalized.slice(0, 3).forEach((file) => body.appendChild(editedFileRow(file)));
    if (normalized.length > 3) {
      const more = document.createElement("details");
      more.className = "edited-files-more";
      const moreTitle = document.createElement("summary");
      moreTitle.textContent = `Show ${normalized.length - 3} more ${normalized.length - 3 === 1 ? "file" : "files"}`;
      const moreRows = document.createElement("div");
      normalized.slice(3).forEach((file) => moreRows.appendChild(editedFileRow(file)));
      more.append(moreTitle, moreRows);
      body.appendChild(more);
    }
    review.addEventListener("click", () => {
      const expanded = review.getAttribute("aria-expanded") === "true";
      review.setAttribute("aria-expanded", String(!expanded));
      body.hidden = expanded;
    });
    header.append(icon, copy, review);
    card.append(header, body);
    ui.messages.appendChild(card);
    if (record) saveTranscript({ type: "edited_files", files: normalized });
    scrollBottom(true);
    return card;
  }

  function flushEditedFilesSummary(record = false) {
    if (!turnFileChanges.size) return null;
    const files = Array.from(turnFileChanges.values());
    turnFileChanges = new Map();
    return addEditedFilesSummary(files, record);
  }

  function addPermission(kind, data) {
    const group = ensureWorkGroup();
    const card = document.createElement("div");
    card.className = "permission-card";
    const title = document.createElement("div");
    title.className = "permission-title";
    title.textContent = kind === "file" ? `Allow ${data.action || "file change"}?` : "Allow terminal command?";
    const pre = document.createElement("pre");
    pre.textContent = kind === "file" ? `${data.path || ""}\n\n${makeDiff(data.old || "", data.new || "")}` : `${data.description || ""}\n\n${data.command || ""}`;
    const actions = document.createElement("div");
    actions.className = "permission-actions";
    let settled = false;
    [["Allow once", true, false], ["Always allow", true, true], ["Deny", false, false]].forEach(([label, approved, auto]) => {
      const button = document.createElement("button");
      button.className = approved ? "primary compact" : "danger compact";
      button.textContent = label;
      button.addEventListener("click", () => {
        if (settled) return;
        if (!send({ type: kind === "file" ? "file_permission_response" : "permission_response", id: data.id, approved, auto })) return;
        settled = true;
        actions.querySelectorAll("button").forEach((item) => { item.disabled = true; });
        actions.remove();
        card.classList.add("resolved");
        title.textContent = approved ? `✓ ${label}` : "✕ Denied";
        group.classList.remove("needs-attention");
        group.open = false;
        updateWorkGroup(approved ? "Permission granted; continuing..." : "Permission denied; continuing...");
        if (processing) showThinking();
      });
      actions.appendChild(button);
    });
    card.append(title, pre, actions);
    group.querySelector(".work-group-items").appendChild(card);
    group.classList.add("needs-attention");
    group.open = true;
    updateWorkGroup("Your approval is required", true);
    scrollBottom(true);
  }

  function makeDiff(oldText, newText) {
    const before = oldText.split("\n");
    const after = newText.split("\n");
    const output = [];
    for (let i = 0; i < Math.max(before.length, after.length); i++) {
      if (before[i] === after[i]) output.push(`  ${before[i] || ""}`);
      else {
        if (before[i] !== undefined) output.push(`- ${before[i]}`);
        if (after[i] !== undefined) output.push(`+ ${after[i]}`);
      }
    }
    return output.join("\n");
  }

  function addActivity(text) {
    if (!activityCount) ui.activityLog.textContent = "";
    activityCount += 1;
    ui.activityCount.textContent = String(activityCount);
    const line = document.createElement("div");
    line.textContent = text;
    ui.activityLog.appendChild(line);
    ui.activityLog.scrollTop = ui.activityLog.scrollHeight;
  }

  function renderMarkdown(source) {
    const blocks = [];
    let text = String(source || "").replace(/```([^\n]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const index = blocks.push({ lang: lang.trim() || "code", code }) - 1;
      return `\n\u001fAWS_CODE_${index}\u001f\n`;
    });
    const lines = text.split(/\r?\n/);
    const out = [];
    let list = null;
    let paragraph = [];
    const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
    const flushParagraph = () => {
      if (!paragraph.length) return;
      out.push(`<p>${paragraph.map((line) => inline(line)).join(" ")}</p>`);
      paragraph = [];
    };
    const closeFlow = () => { flushParagraph(); closeList(); };

    for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
      const raw = lines[lineIndex];
      const line = raw.trimEnd();
      const trimmed = line.trim();
      const token = trimmed.match(/^\u001fAWS_CODE_(\d+)\u001f$/);

      if (!trimmed) {
        closeFlow();
        continue;
      }

      if (token) {
        closeFlow();
        const block = blocks[Number(token[1])];
        if (!block) {
          paragraph.push(trimmed);
          continue;
        }
        out.push(`<div class="code-block"><header><span>${escapeHtml(block.lang)}</span><button class="copy-code">Copy</button></header><pre>${escapeHtml(block.code)}</pre></div>`);
        continue;
      }

      const nextLine = lines[lineIndex + 1] || "";
      const headerCells = splitTableRow(trimmed);
      const separatorCells = splitTableRow(nextLine.trim());
      if (headerCells && separatorCells && headerCells.length === separatorCells.length && separatorCells.every((cell) => /^:?-{3,}:?$/.test(cell))) {
        closeFlow();
        const alignments = separatorCells.map((cell) => cell.startsWith(":") && cell.endsWith(":") ? "center" : cell.endsWith(":") ? "right" : "left");
        out.push('<div class="markdown-table-wrap"><table><thead><tr>');
        headerCells.forEach((cell, index) => out.push(`<th class="align-${alignments[index]}">${inline(cell)}</th>`));
        out.push("</tr></thead><tbody>");
        lineIndex += 2;
        while (lineIndex < lines.length) {
          const rowCells = splitTableRow(lines[lineIndex].trim());
          if (!rowCells) break;
          out.push("<tr>");
          headerCells.forEach((_, index) => out.push(`<td class="align-${alignments[index]}">${inline(rowCells[index] || "")}</td>`));
          out.push("</tr>");
          lineIndex += 1;
        }
        out.push("</tbody></table></div>");
        lineIndex -= 1;
        continue;
      }

      const heading = trimmed.match(/^(#{1,6})\s+(.+)$/);
      if (heading) {
        closeFlow();
        const level = heading[1].length;
        out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
        continue;
      }

      if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
        closeFlow();
        out.push("<hr>");
        continue;
      }

      if (/^>\s?/.test(trimmed)) {
        closeFlow();
        const quote = [];
        while (lineIndex < lines.length && /^>\s?/.test(lines[lineIndex].trim())) {
          quote.push(lines[lineIndex].trim().replace(/^>\s?/, ""));
          lineIndex += 1;
        }
        out.push(`<blockquote>${quote.map((entry) => entry ? `<p>${inline(entry)}</p>` : "<br>").join("")}</blockquote>`);
        lineIndex -= 1;
        continue;
      }

      const unordered = trimmed.match(/^[-*+]\s+(.+)$/);
      const ordered = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (unordered || ordered) {
        flushParagraph();
        const wantedList = unordered ? "ul" : "ol";
        if (list !== wantedList) { closeList(); list = wantedList; out.push(`<${list}>`); }
        let item = (unordered || ordered)[1];
        const task = item.match(/^\[([ xX])\]\s+(.+)$/);
        if (task) {
          item = task[2];
          out.push(`<li class="task-item"><input type="checkbox" disabled${task[1].toLowerCase() === "x" ? " checked" : ""}><span>${inline(item)}</span></li>`);
        } else {
          out.push(`<li>${inline(item)}</li>`);
        }
        continue;
      }

      closeList();
      paragraph.push(trimmed);
    }
    closeFlow();
    return out.join("");
  }

  function splitTableRow(value) {
    const text = String(value || "").trim();
    if (!text.includes("|")) return null;
    const content = text.replace(/^\|/, "").replace(/\|$/, "");
    const cells = [];
    let cell = "";
    for (let index = 0; index < content.length; index += 1) {
      const char = content[index];
      if (char === "\\" && content[index + 1] === "|") {
        cell += "|";
        index += 1;
      } else if (char === "|") {
        cells.push(cell.trim());
        cell = "";
      } else {
        cell += char;
      }
    }
    cells.push(cell.trim());
    return cells;
  }

  function parseFileReference(value) {
    const raw = String(value || "").trim();
    if (!raw || raw.length > 500 || /[\r\n\0]/.test(raw)) return null;

    let path = raw;
    let line = 1;
    let column = 1;
    const hashLocation = path.match(/^(.*?)#L(\d+)(?:C(\d+))?$/i);
    const colonLocation = path.match(/^(.*?):(\d+)(?::(\d+))?$/);
    const location = hashLocation || colonLocation;
    if (location) {
      path = location[1];
      line = Math.max(1, Number(location[2]) || 1);
      column = Math.max(1, Number(location[3]) || 1);
    }

    path = path.replace(/\\/g, "/").replace(/^\.\//, "");
    if (/^(?:https?|mailto|file|vscode):/i.test(path)) return null;
    const segments = path.split("/");
    if (segments.includes("..")) return null;
    const basename = segments[segments.length - 1] || "";
    const knownNames = /^(?:Dockerfile(?:\..+)?|Makefile|Procfile|Gemfile|Rakefile|Jenkinsfile|LICENSE|README)$/i;
    const commonExtension = /\.(?:py|pyw|js|mjs|cjs|jsx|ts|tsx|java|cs|fs|fsx|go|rs|rb|php|swift|kt|kts|scala|vue|svelte|html?|css|scss|sass|less|sql|json|jsonc|ya?ml|toml|ini|cfg|conf|env|xml|md|mdx|txt|csv|sh|bash|zsh|ps1|bat|cmd|c|cc|cpp|cxx|h|hh|hpp|hxx|bas|vba|ipynb|xlsx|xlsm)$/i;
    if (!/\.[a-z0-9][a-z0-9._-]*$/i.test(basename) && !knownNames.test(basename)) return null;
    if (segments.length === 1 && !commonExtension.test(basename) && !knownNames.test(basename)) return null;
    return { path, line, column };
  }

  function linkifyFileReferences(container) {
    container.querySelectorAll("code").forEach((code) => {
      if (code.closest("pre, a")) return;
      const reference = parseFileReference(code.textContent);
      if (!reference) return;
      const link = document.createElement("a");
      link.href = "#";
      link.className = "vscode-file-link";
      link.dataset.path = reference.path;
      link.dataset.line = String(reference.line);
      link.dataset.column = String(reference.column);
      link.title = `Open ${reference.path} in VS Code`;
      link.setAttribute("aria-label", link.title);
      link.appendChild(code.cloneNode(true));
      const icon = document.createElement("span");
      icon.className = "vscode-link-icon";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = "↗";
      link.appendChild(icon);
      code.replaceWith(link);
    });
  }

  function vscodeUriFor(link) {
    const reference = parseFileReference(link.dataset.path);
    if (!reference) return null;
    const workspace = String(ui.workspace.value || "").trim().replace(/\\/g, "/").replace(/\/+$/, "");
    const absolute = /^[a-z]:\//i.test(reference.path) || reference.path.startsWith("/");
    if (!absolute && !workspace) return null;

    let target = absolute ? reference.path : `${workspace}/${reference.path}`;
    target = target.replace(/\/\.(?=\/|$)/g, "");
    if (workspace && absolute) {
      const root = workspace.toLowerCase();
      const candidate = target.toLowerCase();
      if (candidate !== root && !candidate.startsWith(`${root}/`)) return null;
    }

    const encoded = target
      .split("/")
      .map((segment) => encodeURIComponent(segment))
      .join("/")
      .replace(/^([a-z])%3A/i, "$1:");
    const line = Math.max(1, Number(link.dataset.line) || 1);
    const column = Math.max(1, Number(link.dataset.column) || 1);
    return `vscode://file/${encoded}:${line}:${column}`;
  }

  function inline(value) {
    let output = escapeHtml(value);
    // GitHub-flavored Markdown commonly uses <br> inside table cells. Permit
    // only that inert tag; every other raw HTML tag remains escaped.
    output = output.replace(/&lt;br\s*\/?&gt;/gi, "<br>");
    const tokens = [];
    const stash = (html) => `\u0000${tokens.push(html) - 1}\u0000`;
    const emphasis = (text) => text
      .replace(/\*\*\*([^*]+)\*\*\*/g, "<strong><em>$1</em></strong>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/~~([^~]+)~~/g, "<del>$1</del>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>");

    output = output.replace(/`([^`\n]+)`/g, (_, code) => stash(`<code>${code}</code>`));
    output = output.replace(/\[([^\]]+)\]\(((?:https?:\/\/|mailto:)[^\s)]+)\)/gi, (_, label, href) => {
      const external = /^https?:\/\//i.test(href);
      return stash(`<a href="${href}"${external ? ' target="_blank" rel="noopener noreferrer"' : ""}>${emphasis(label)}</a>`);
    });
    output = emphasis(output);
    for (let index = tokens.length - 1; index >= 0; index -= 1) {
      output = output.split(`\u0000${index}\u0000`).join(tokens[index]);
    }
    return output;
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[char]));
  }

  async function loadFiles(fileList) {
    const files = Array.from(fileList || []).slice(0, 20 - attachments.length);
    for (const file of files) {
      try {
        const attachedBytes = attachments.reduce((total, item) => total + Number(item.size || 0), 0);
        if (attachedBytes + file.size > MAX_TOTAL_ATTACHMENT_BYTES) {
          toast("Attachments are limited to 12 MB per message.", true);
          continue;
        }
        if (file.type.startsWith("image/")) {
          if (file.size > 4 * 1024 * 1024) { toast(`${file.name} is larger than 4 MB.`, true); continue; }
          const dataUrl = await readDataUrl(file);
          attachments.push({ id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()), kind: "image", name: file.name, media_type: file.type, data: dataUrl.split(",", 2)[1], size: file.size });
        } else {
          if (file.size > 400 * 1024) { toast(`${file.name} is larger than 400 KB.`, true); continue; }
          const text = await file.text();
          if (text.slice(0, 8192).includes("\0")) { toast(`${file.name} appears to be binary.`, true); continue; }
          attachments.push({ id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()), kind: "text", name: file.webkitRelativePath || file.name, text, size: file.size });
        }
      } catch { toast(`Could not read ${file.name}.`, true); }
    }
    renderAttachments();
  }

  function readDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  function renderAttachments() {
    ui.attachmentList.textContent = "";
    attachments.forEach((attachment) => {
      const chip = document.createElement("div");
      chip.className = "attachment-chip";
      const text = document.createElement("span");
      text.textContent = `${attachment.kind === "image" ? "▧" : "◇"} ${attachment.name}`;
      const remove = document.createElement("button");
      remove.textContent = "×";
      remove.title = "Remove attachment";
      remove.addEventListener("click", () => { attachments = attachments.filter((item) => item.id !== attachment.id); renderAttachments(); });
      chip.append(text, remove);
      ui.attachmentList.appendChild(chip);
    });
  }

  function submitPrompt() {
    const text = ui.prompt.value.trim();
    if (processing || compacting || (!text && !attachments.length)) return;
    if (text.toLowerCase() === "/compact" && !attachments.length) {
      ui.prompt.value = "";
      requestCompaction();
      return;
    }
    if (!backendCompatible) { toast("Restart the localhost backend before sending.", true); return; }
    if (!connected) { toast("Connect to AWS Bedrock first.", true); return; }
    const sentAttachments = attachments.slice();
    const payloadAttachments = attachments.map(({ id, size, ...item }) => item);
    if (!send({ type: "chat", text, attachments: payloadAttachments, mode, model: ui.model.value.trim() })) return;
    turnFileChanges = new Map();
    addMessage("user", text, true, sentAttachments);
    attachments = [];
    renderAttachments();
    ui.prompt.value = "";
    ui.prompt.style.height = "";
    saveConfig();
    setProcessing(true);
  }

  function stopProcessing() {
    if (!processing || stopping) return;
    if (!send({ type: "stop" })) return;
    stopping = true;
    refreshSendButton();
  }

  function handleSendAction() {
    if (processing) stopProcessing();
    else submitPrompt();
  }

  function requestCompaction() {
    if (processing || compacting) return;
    if (!backendCompatible) { toast("Restart the localhost backend before compacting.", true); return; }
    if (!connected) { toast("Connect to AWS Bedrock first.", true); return; }
    saveConfig();
    if (send({ type: "compact", model: ui.model.value.trim() })) {
      setCompacting(true);
      showCompactionProgress();
    }
  }

  function setMode(value, persist = true) {
    mode = value;
    ui.agentMode.classList.toggle("active", value === "agent");
    ui.askMode.classList.toggle("active", value === "ask");
    if (value === "ask" && agentAccess) {
      updateAgentAccess(false);
      if (persist) send({ type: "set_agent_access", enabled: false, mode: "ask" });
    } else {
      refreshAgentAccessButton();
    }
    if (persist) saveConfig();
  }

  function toggleAgentAccess() {
    if (mode !== "agent" || processing || compacting || accessChanging) return;
    const enabled = !agentAccess;
    if (enabled && !confirm("Allow this Agent-mode chat to run terminal commands and make file changes without asking each time?")) return;
    if (!backendCompatible) { toast("Restart the localhost backend before changing agent access.", true); return; }
    if (send({ type: "set_agent_access", enabled, mode })) {
      accessChanging = true;
      refreshAgentAccessButton();
    }
  }

  function resetConversation() {
    cancelStreamScroll();
    ui.messages.textContent = "";
    transcript = [];
    localStorage.removeItem(transcriptKey(sessionId));
    tokensIn = tokensOut = 0;
    cacheReadTokens = cacheWriteTokens = 0;
    saveUsageSnapshot();
    activityCount = 0;
    renderTokenUsage();
    ui.activityCount.textContent = "0";
    ui.activityLog.innerHTML = '<span class="muted">No tool activity yet.</span>';
    pendingToolCards = [];
    activeWorkGroup = null;
    turnFileChanges = new Map();
    removeCompactionProgress();
    updateContext({});
    setProcessing(false);
    showWelcome();
    touchSession();
    toast("Conversation cleared.");
  }

  function replayTranscript() {
    // Make replay idempotent so a reconnect/view refresh cannot double totals.
    tokensIn = tokensOut = 0;
    cacheReadTokens = cacheWriteTokens = 0;
    const savedUsage = sessions.find((item) => item?.id === sessionId)?.usage;
    const hasSavedUsage = savedUsage && typeof savedUsage === "object";
    if (hasSavedUsage) {
      tokensIn = safeTokenCount(savedUsage.inputTokens);
      tokensOut = safeTokenCount(savedUsage.outputTokens);
      cacheReadTokens = safeTokenCount(savedUsage.cacheReadTokens);
      cacheWriteTokens = safeTokenCount(savedUsage.cacheWriteTokens);
    }
    if (!Array.isArray(transcript) || !transcript.length) {
      renderTokenUsage();
      return;
    }
    transcript.forEach((entry, entryIndex) => {
      if (entry.type === "user") {
        finalizeWorkGroup("Completed");
        addMessage(entry.type, entry.text || "", false, entry.attachments || []);
      }
      else if (entry.type === "assistant") {
        // Older saved transcripts predate the explicit final/intermediate flag.
        // If a tool call follows before the next user turn, this was a working
        // note and belongs inside the collapsed process group.
        let legacyIntermediate = false;
        for (let index = entryIndex + 1; index < transcript.length; index += 1) {
          const nextType = transcript[index]?.type;
          if (nextType === "user") break;
          if (nextType === "tool_call") { legacyIntermediate = true; break; }
        }
        if (legacyIntermediate) addWorkNote(entry.text || "", false);
        else {
          finalizeWorkGroup("Completed");
          addMessage(entry.type, entry.text || "", false, entry.attachments || []);
        }
      }
      else if (entry.type === "error") {
        finalizeWorkGroup("Stopped with an error", true);
        addMessage(entry.type, entry.text || "", false, entry.attachments || []);
      }
      else if (entry.type === "system") {
        addMessage(entry.type, entry.text || "", false, entry.attachments || []);
      }
      else if (entry.type === "assistant_work") addWorkNote(entry.text || "", false);
      else if (entry.type === "assistant_partial") addPartialMessage(entry.text || "", entry.label);
      else if (entry.type === "compaction") addCompactionResult(entry, false);
      else if (entry.type === "edited_files") addEditedFilesSummary(entry.files, false);
      else if (entry.type === "tool_call") addToolCard(entry.tool, entry.input, false);
      else if (entry.type === "tool_result") applyToolResult(entry, false);
      else if (entry.type === "usage" && !hasSavedUsage) {
        tokensIn += safeTokenCount(entry.inputTokens);
        tokensOut += safeTokenCount(entry.outputTokens);
        cacheReadTokens += safeTokenCount(entry.cacheReadTokens);
        cacheWriteTokens += safeTokenCount(entry.cacheWriteTokens);
      }
    });
    if (!hasSavedUsage) saveUsageSnapshot();
    finalizeWorkGroup("Completed");
    renderTokenUsage();
    scrollBottom(true);
  }

  function exportConversation() {
    const blob = new Blob([JSON.stringify(transcript, null, 2)], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    const current = sessions.find((item) => item.id === sessionId);
    const safeTitle = String(current?.title || "chat").replace(/[^a-z0-9_-]+/gi, "-").replace(/^-|-$/g, "").slice(0, 40) || "chat";
    link.download = `bedrock-agent-${safeTitle}-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  ui.connect.addEventListener("click", () => {
    saveConfig();
    const ok = send({ type: "connect", accessKey: ui.accessKey.value, secretKey: ui.secretKey.value, region: ui.region.value.trim(), workspace: ui.workspace.value.trim() });
    if (ok) { ui.connect.disabled = true; setTimeout(() => { ui.connect.disabled = false; }, 1200); }
  });
  ui.forget.addEventListener("click", () => {
    if (confirm("Forget the DPAPI-encrypted AWS keys and disconnect?")) {
      send({ type: "forget_credentials" });
    }
  });
  ui.applyWorkspace.addEventListener("click", () => send({ type: "set_workspace", workspace: ui.workspace.value.trim() }));
  ui.browseWorkspace.addEventListener("click", () => send({ type: "pick_workspace" }));
  ui.send.addEventListener("click", handleSendAction);
  ui.compact.addEventListener("click", requestCompaction);
  ui.agentAccess.addEventListener("click", toggleAgentAccess);
  ui.newChat.addEventListener("click", newChat);
  ui.export.addEventListener("click", exportConversation);
  ui.staleBuildDismiss.addEventListener("click", () => {
    staleBuildDismissed = true;
    ui.staleBuild.hidden = true;
  });
  ui.agentMode.addEventListener("click", () => setMode("agent"));
  ui.askMode.addEventListener("click", () => setMode("ask"));
  ui.attach.addEventListener("click", () => ui.fileInput.click());
  ui.attachFolder.addEventListener("click", () => ui.folderInput.click());
  ui.fileInput.addEventListener("change", async () => { await loadFiles(ui.fileInput.files); ui.fileInput.value = ""; });
  ui.folderInput.addEventListener("change", async () => { await loadFiles(ui.folderInput.files); ui.folderInput.value = ""; });
  ui.sidebarToggle.addEventListener("click", () => {
    ui.sidebar.classList.toggle("closed");
    ui.shell.classList.toggle("sidebar-closed", ui.sidebar.classList.contains("closed"));
  });
  ui.jumpLatest.addEventListener("click", () => scrollBottom(true));
  ui.messages.addEventListener("scroll", () => {
    const pinned = nearBottom();
    if (!pinned) streamStickToBottom = false;
    ui.jumpLatest.classList.toggle("hidden", pinned);
  });
  ui.messages.addEventListener("click", async (event) => {
    const fileLink = event.target.closest(".vscode-file-link");
    if (fileLink) {
      event.preventDefault();
      const uri = vscodeUriFor(fileLink);
      if (!uri) {
        toast("This file reference is outside the selected workspace or the workspace is unavailable.", true);
        return;
      }
      window.location.href = uri;
      return;
    }
    const button = event.target.closest(".copy-code");
    if (!button) return;
    const code = button.closest(".code-block").querySelector("pre").textContent;
    await navigator.clipboard.writeText(code);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 1200);
  });
  ui.prompt.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); submitPrompt(); } });
  ui.prompt.addEventListener("input", () => { ui.prompt.style.height = "auto"; ui.prompt.style.height = `${Math.min(ui.prompt.scrollHeight, 180)}px`; });
  document.querySelectorAll(".starter").forEach((button) => button.addEventListener("click", () => { ui.prompt.value = button.dataset.prompt || ""; ui.prompt.focus(); }));
  [ui.region, ui.model, ui.workspace].forEach((field) => field.addEventListener("change", saveConfig));

  restoreConfig();
  saveSessions();
  replayTranscript();
  connectSocket();
  // Sources are usually edited while this page stays open, so re-check rather
  // than trusting only the value captured at connection time.
  pollBuildStatus();
  setInterval(pollBuildStatus, 20000);
})();
