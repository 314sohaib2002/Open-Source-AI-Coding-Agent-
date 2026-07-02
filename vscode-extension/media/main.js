// @ts-check
(function () {
  const vscode = acquireVsCodeApi();

  const messagesEl = document.getElementById("messages");
  const inputEl = /** @type {HTMLTextAreaElement} */ (document.getElementById("input"));
  const sendBtn = /** @type {HTMLButtonElement} */ (document.getElementById("send"));
  const stopBtn = /** @type {HTMLButtonElement} */ (document.getElementById("stop"));
  const clearBtn = /** @type {HTMLButtonElement} */ (document.getElementById("clear"));
  const statusEl = document.getElementById("status");
  const tokensEl = document.getElementById("tokens");

  const settingsToggle = document.getElementById("settings-toggle");
  const connectBar = document.getElementById("connect-bar");
  const modelEl = /** @type {HTMLSelectElement} */ (document.getElementById("model"));

  const attachFileBtn = /** @type {HTMLButtonElement} */ (document.getElementById("attach-file"));
  const attachFolderBtn = /** @type {HTMLButtonElement} */ (document.getElementById("attach-folder"));
  const attachmentsEl = document.getElementById("attachments");
  const modeAgentBtn = /** @type {HTMLButtonElement} */ (document.getElementById("mode-agent"));
  const modeAskBtn = /** @type {HTMLButtonElement} */ (document.getElementById("mode-ask"));
  const jumpBottomBtn = /** @type {HTMLButtonElement} */ (document.getElementById("jump-bottom"));

  // Current pending attachments (metadata mirrored from the extension side).
  let currentAttachments = [];

  // Ask/Agent mode + the active-file context chip (extension side owns both;
  // this is the mirrored state used for rendering).
  let mode = "agent";
  let activeFileInfo = null; // {name, path} of the file open in the editor
  let activeFileAttached = true;

  const PLACEHOLDERS = {
    agent: "Ask the agent to build, run, or fix something…",
    ask: "Ask a question about your code — read-only, nothing will be changed…",
  };

  function setMode(m, notify) {
    mode = m === "ask" ? "ask" : "agent";
    modeAgentBtn.classList.toggle("active", mode === "agent");
    modeAskBtn.classList.toggle("active", mode === "ask");
    document.body.classList.toggle("ask-mode", mode === "ask");
    inputEl.placeholder = PLACEHOLDERS[mode];
    if (notify) vscode.postMessage({ type: "set_mode", mode });
  }

  modeAgentBtn.addEventListener("click", () => setMode("agent", true));
  modeAskBtn.addEventListener("click", () => setMode("ask", true));

  attachFileBtn.addEventListener("click", () => vscode.postMessage({ type: "attach_files" }));
  attachFolderBtn.addEventListener("click", () => vscode.postMessage({ type: "attach_folder" }));

  settingsToggle.addEventListener("click", () => {
    connectBar.classList.toggle("collapsed");
  });

  modelEl.addEventListener("change", () => {
    vscode.postMessage({ type: "set_model", model: modelEl.value });
    addMessage("system", "🧠 Model set to " + modelEl.value);
  });

  let tokensIn = 0;
  let tokensOut = 0;
  let processing = false;

  // icon, human verb, and which input field names the target of the action.
  const TOOL_LABELS = {
    read_file: ["📖", "Read", "path"],
    write_file: ["✍️", "Write", "path"],
    edit_file: ["✏️", "Edit", "path"],
    list_directory: ["📂", "List", "path"],
    create_directory: ["📁", "Create folder", "path"],
    delete_path: ["🗑️", "Delete", "path"],
    move_path: ["📦", "Move", "source"],
    run_terminal_command: ["💻", "Run", "command"],
    search_files: ["🔍", "Find files", "pattern"],
    search_in_files: ["🔎", "Search", "query"],
    get_file_info: ["ℹ️", "Inspect", "path"],
    run_python_and_fix: ["🐍", "Run Python", "script_path"],
    analyze_error: ["🩺", "Analyze error", null],
    web_search: ["🌐", "Web search", "query"],
    fetch_webpage: ["📄", "Fetch", "url"],
    read_vba: ["📖", "Read VBA", "path"],
    import_vba_module: ["📥", "Import VBA", "workbook_path"],
    run_excel_macro: ["▶️", "Run macro", "macro_name"],
  };

  // ── Auto-scroll that respects the reader ──
  // Only snap to the bottom when the user is already near it. The moment they
  // scroll up to read earlier messages, incoming content stops yanking them
  // back down — you stay put until you scroll back to the bottom yourself.
  let stickToBottom = true;
  const BOTTOM_THRESHOLD = 80; // px from the bottom still counts as "at bottom"

  function atBottom() {
    return (
      messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight <=
      BOTTOM_THRESHOLD
    );
  }

  // Re-evaluate stickiness whenever the user scrolls by hand, and offer a
  // one-click way back down once they've scrolled up.
  messagesEl.addEventListener("scroll", () => {
    stickToBottom = atBottom();
    jumpBottomBtn.classList.toggle("hidden", stickToBottom);
  });

  jumpBottomBtn.addEventListener("click", () => scrollToBottom(true));

  // Pass force=true to always scroll (e.g. right after the user hits Send).
  function scrollToBottom(force) {
    if (!force && !stickToBottom) return;
    // Defer one frame so freshly-inserted nodes are laid out before we measure.
    requestAnimationFrame(() => {
      messagesEl.scrollTop = messagesEl.scrollHeight;
      stickToBottom = true;
      jumpBottomBtn.classList.add("hidden");
    });
  }

  // Keep the view pinned to the bottom across panel resizes if we were there.
  window.addEventListener("resize", () => {
    if (stickToBottom) scrollToBottom(true);
  });

  function el(tag, className, text) {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function formatSize(bytes) {
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  // Render the active-file context chip (always first, like Copilot's
  // "current file" tag). Removable with ✕; a ghost chip re-adds it.
  function renderActiveFileChip() {
    if (!activeFileInfo) return;
    if (activeFileAttached) {
      const chip = el("span", "chip workspace");
      chip.title = "Active file: " + activeFileInfo.path +
        "\nIts contents are sent with your message. Click ✕ to drop it from context.";
      chip.appendChild(el("span", "chip-icon", "📄"));
      chip.appendChild(el("span", "chip-name", baseName(activeFileInfo.name)));
      const x = el("button", "chip-remove", "✕");
      x.title = "Remove the active file from context";
      x.addEventListener("click", () =>
        vscode.postMessage({ type: "set_active_file_attached", attached: false })
      );
      chip.appendChild(x);
      attachmentsEl.appendChild(chip);
    } else {
      const ghost = el("button", "chip ghost");
      ghost.title = "Re-add the active file as context";
      ghost.appendChild(el("span", "chip-icon", "＋"));
      ghost.appendChild(el("span", "chip-name", "📄 " + baseName(activeFileInfo.name)));
      ghost.addEventListener("click", () =>
        vscode.postMessage({ type: "set_active_file_attached", attached: true })
      );
      attachmentsEl.appendChild(ghost);
    }
  }

  function baseName(p) {
    const parts = String(p).split(/[\\/]/);
    return parts[parts.length - 1] || p;
  }

  // Render the pending-attachment chips above the input.
  function renderAttachments(items) {
    if (items) currentAttachments = items;
    attachmentsEl.innerHTML = "";
    renderActiveFileChip();
    if (currentAttachments.length === 0 && !activeFileInfo) {
      attachmentsEl.classList.add("empty");
      return;
    }
    attachmentsEl.classList.remove("empty");
    currentAttachments.forEach((a) => {
      const chip = el("span", "chip");
      const icon = a.kind === "image" ? "🖼️" : "📄";
      chip.appendChild(el("span", "chip-icon", icon));
      chip.appendChild(el("span", "chip-name", a.name));
      chip.appendChild(el("span", "chip-size", formatSize(a.size)));
      const x = el("button", "chip-remove", "✕");
      x.title = "Remove";
      x.addEventListener("click", () =>
        vscode.postMessage({ type: "remove_attachment", id: a.id })
      );
      chip.appendChild(x);
      attachmentsEl.appendChild(chip);
    });
  }

  function addMessage(role, text, attachments) {
    const wrap = el("div", `msg ${role}`);
    const label = el("div", "msg-role", roleLabel(role));
    // Tag questions sent in Ask mode so the transcript shows which mode ran.
    if (role === "user" && mode === "ask") {
      label.appendChild(el("span", "mode-badge", "ASK"));
    }
    const body = el("div", "msg-body");
    // Render assistant replies as Markdown; everything else stays plain text.
    if (role === "assistant") {
      body.classList.add("markdown");
      body.innerHTML = renderMarkdown(text);
    } else {
      body.textContent = text;
    }
    wrap.appendChild(label);
    // Show attachment chips on the user's message bubble.
    if (attachments && attachments.length) {
      const attWrap = el("div", "msg-attachments");
      attachments.forEach((a) => {
        const icon = a.kind === "image" ? "🖼️" : a.kind === "activefile" ? "📄" : "📎";
        attWrap.appendChild(el("span", "msg-chip", `${icon} ${a.name}`));
      });
      wrap.appendChild(attWrap);
    }
    wrap.appendChild(body);
    messagesEl.appendChild(wrap);
    scrollToBottom();
  }

  // ── "Thinking…" indicator ──
  // One persistent element that sits at the bottom of the transcript while
  // the agent is working (between send → done), so the pane never looks dead.
  const thinkingEl = el("div", "msg thinking-msg");
  thinkingEl.appendChild(el("span", "thinking-label", "🤖 Working"));
  const dotsWrap = el("span", "dots");
  for (let d = 0; d < 3; d++) dotsWrap.appendChild(el("span", "dot", "●"));
  thinkingEl.appendChild(dotsWrap);

  function showThinking() {
    messagesEl.appendChild(thinkingEl); // appendChild moves it to the end
    scrollToBottom();
  }

  function hideThinking() {
    if (thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
  }

  // ────────────────────────────────────────────────────────────
  // Minimal, dependency-free Markdown → HTML renderer.
  // CSP-safe (no external libs). Escapes all HTML first, so user/model
  // content can't inject markup.
  // ────────────────────────────────────────────────────────────
  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  // UTF-8 safe base64 (btoa alone breaks on non-latin1 chars / emoji).
  function b64encode(str) {
    return btoa(unescape(encodeURIComponent(str)));
  }
  function b64decode(str) {
    return decodeURIComponent(escape(atob(str)));
  }

  // ────────────────────────────────────────────────────────────
  // Lightweight, dependency-free syntax highlighter.
  // Tokenizes source into spans (comments, strings, numbers, keywords…).
  // Works well for C-family / Python / JS / TS / JSON / shell.
  // ────────────────────────────────────────────────────────────
  const LANG_KEYWORDS = {
    python: "and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield None True False self print",
    javascript: "abstract await async break case catch class const continue debugger default delete do else export extends finally for function if import in instanceof let new return super switch this throw try typeof var void while with yield null true false undefined of static get set",
    typescript: "abstract await async break case catch class const continue debugger default delete do else enum export extends finally for function if implements import in instanceof interface let namespace new private protected public readonly return super switch this throw try type typeof var void while with yield null true false undefined of static get set string number boolean any unknown never void",
    json: "true false null",
    bash: "if then else elif fi for while do done case esac function in return export local echo cd ls cat pip python npm node git sudo rm mkdir",
  };
  LANG_KEYWORDS.js = LANG_KEYWORDS.javascript;
  LANG_KEYWORDS.ts = LANG_KEYWORDS.typescript;
  LANG_KEYWORDS.py = LANG_KEYWORDS.python;
  LANG_KEYWORDS.sh = LANG_KEYWORDS.bash;
  LANG_KEYWORDS.shell = LANG_KEYWORDS.bash;
  LANG_KEYWORDS.powershell = LANG_KEYWORDS.bash;
  LANG_KEYWORDS.ps1 = LANG_KEYWORDS.bash;

  function normalizeLang(lang) {
    const l = (lang || "").trim().toLowerCase();
    const map = {
      js: "javascript", jsx: "javascript", mjs: "javascript",
      ts: "typescript", tsx: "typescript",
      py: "python", py3: "python",
      sh: "bash", shell: "bash", zsh: "bash", console: "bash",
      ps: "powershell", ps1: "powershell", pwsh: "powershell",
      yml: "yaml",
    };
    return map[l] || l;
  }

  function highlightCode(code, lang) {
    lang = normalizeLang(lang);
    const kwSet = new Set(
      (LANG_KEYWORDS[lang] || LANG_KEYWORDS[lang === "powershell" ? "bash" : ""] || "").split(/\s+/)
    );

    const commentPrefix =
      lang === "python" || lang === "bash" || lang === "yaml" || lang === "powershell"
        ? "#"
        : null;

    // Token regex: comments (both styles), strings, numbers, identifiers.
    // Order matters — comments and strings are matched before identifiers so
    // their inner words aren't tokenized separately.
    const parts = [];
    // #-style comment for python/bash/yaml/powershell (whole rest of line)
    if (commentPrefix === "#") {
      parts.push("(#[^\\n]*)"); // group 1: hash comment
    } else {
      parts.push("(//[^\\n]*|/\\*[\\s\\S]*?\\*/)"); // group 1: C-style comment
    }
    parts.push("(\"(?:\\\\.|[^\"\\\\])*\"|'(?:\\\\.|[^'\\\\])*'|`(?:\\\\.|[^`\\\\])*`)"); // 2: strings
    parts.push("(\\b\\d[\\d_.]*(?:e[+-]?\\d+)?\\b)"); // 3: numbers
    parts.push("([A-Za-z_$][\\w$]*)"); // 4: identifiers
    const tokenRe = new RegExp(parts.join("|"), "g");

    let result = "";
    let lastIndex = 0;
    let m;

    while ((m = tokenRe.exec(code))) {
      result += escapeHtml(code.slice(lastIndex, m.index));
      const comment = m[1];
      const str = m[2];
      const num = m[3];
      const ident = m[4];
      const full = m[0];

      if (comment !== undefined) {
        result += `<span class="tok-comment">${escapeHtml(comment)}</span>`;
      } else if (str !== undefined) {
        result += `<span class="tok-string">${escapeHtml(str)}</span>`;
      } else if (num !== undefined) {
        result += `<span class="tok-number">${escapeHtml(num)}</span>`;
      } else if (ident !== undefined) {
        if (kwSet.has(ident)) {
          result += `<span class="tok-keyword">${escapeHtml(ident)}</span>`;
        } else {
          const after = code[m.index + ident.length];
          if (after === "(") {
            result += `<span class="tok-func">${escapeHtml(ident)}</span>`;
          } else {
            result += escapeHtml(ident);
          }
        }
      } else {
        result += escapeHtml(full);
      }
      lastIndex = m.index + full.length;
    }
    result += escapeHtml(code.slice(lastIndex));
    return result;
  }

  // Inline formatting: code, bold, italic, strikethrough, links.
  function renderInline(text) {
    let out = escapeHtml(text);

    // Inline code `...` (protect its contents from further formatting)
    const codeStore = [];
    out = out.replace(/`([^`]+)`/g, (_, code) => {
      codeStore.push(code);
      return `\u0000CODE${codeStore.length - 1}\u0000`;
    });

    // Links [text](url)
    out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, url) => {
      const safeUrl = /^(https?:|mailto:)/i.test(url) ? url : "#";
      return `<a href="${safeUrl}" title="${url}">${label}</a>`;
    });

    // Bold **text** or __text__
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/__([^_]+)__/g, "<strong>$1</strong>");

    // Italic *text* or _text_
    out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    out = out.replace(/(^|[^a-zA-Z0-9])_([^_]+)_/g, "$1<em>$2</em>");

    // Strikethrough ~~text~~
    out = out.replace(/~~([^~]+)~~/g, "<del>$1</del>");

    // Restore inline code
    out = out.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => `<code>${codeStore[+i]}</code>`);

    return out;
  }

  function renderMarkdown(md) {
    const lines = String(md).replace(/\r\n/g, "\n").split("\n");
    const html = [];
    let i = 0;

    // List/paragraph accumulators handled inline within the loop
    while (i < lines.length) {
      let line = lines[i];

      // Fenced code block ```lang
      const fence = line.match(/^\s*```(.*)$/);
      if (fence) {
        const lang = (fence[1] || "").trim();
        const codeLines = [];
        i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) {
          codeLines.push(lines[i]);
          i++;
        }
        i++; // skip closing fence
        const raw = codeLines.join("\n");
        const highlighted = highlightCode(raw, lang);
        // Base64-encode the raw code so the copy button restores it exactly.
        const enc = b64encode(raw);
        const label = lang ? normalizeLang(lang) : "code";
        html.push(
          `<div class="code-wrap">` +
            `<div class="code-head">` +
              `<span class="code-lang">${escapeHtml(label)}</span>` +
              `<button class="code-copy" data-code="${enc}" title="Copy code">📋 Copy</button>` +
            `</div>` +
            `<pre class="code-block"><code>${highlighted}</code></pre>` +
          `</div>`
        );
        continue;
      }

      // Horizontal rule
      if (/^\s*([-*_])\1\1+\s*$/.test(line)) {
        html.push("<hr />");
        i++;
        continue;
      }

      // Headings
      const heading = line.match(/^\s*(#{1,6})\s+(.*)$/);
      if (heading) {
        const level = heading[1].length;
        html.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
        i++;
        continue;
      }

      // Blockquote
      if (/^\s*>\s?/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ""));
          i++;
        }
        html.push(`<blockquote>${renderMarkdown(quote.join("\n"))}</blockquote>`);
        continue;
      }

      // Table (header row + separator of ---|---)
      if (
        line.includes("|") &&
        i + 1 < lines.length &&
        /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) &&
        lines[i + 1].includes("-")
      ) {
        const parseRow = (row) =>
          row.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
        const headers = parseRow(line);
        i += 2; // skip header + separator
        const bodyRows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") {
          bodyRows.push(parseRow(lines[i]));
          i++;
        }
        let t = '<table><thead><tr>';
        headers.forEach((h) => (t += `<th>${renderInline(h)}</th>`));
        t += "</tr></thead><tbody>";
        bodyRows.forEach((r) => {
          t += "<tr>";
          r.forEach((c) => (t += `<td>${renderInline(c)}</td>`));
          t += "</tr>";
        });
        t += "</tbody></table>";
        html.push(t);
        continue;
      }

      // Unordered list
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, ""));
          i++;
        }
        html.push("<ul>" + items.map((it) => `<li>${renderInline(it)}</li>`).join("") + "</ul>");
        continue;
      }

      // Ordered list
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
          i++;
        }
        html.push("<ol>" + items.map((it) => `<li>${renderInline(it)}</li>`).join("") + "</ol>");
        continue;
      }

      // Blank line
      if (line.trim() === "") {
        i++;
        continue;
      }

      // Paragraph (gather consecutive non-empty, non-special lines)
      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        !/^\s*(#{1,6})\s+/.test(lines[i]) &&
        !/^\s*```/.test(lines[i]) &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+\.\s+/.test(lines[i]) &&
        !/^\s*>\s?/.test(lines[i]) &&
        !/^\s*([-*_])\1\1+\s*$/.test(lines[i])
      ) {
        para.push(lines[i]);
        i++;
      }
      if (para.length) {
        html.push(`<p>${renderInline(para.join(" "))}</p>`);
      }
    }

    return html.join("\n");
  }

  function roleLabel(role) {
    switch (role) {
      case "user": return "You";
      case "assistant": return "🤖 Agent";
      case "system": return "System";
      case "error": return "❌ Error";
      default: return role;
    }
  }

  function addToolCall(tool, input) {
    const [icon, verb, key] = TOOL_LABELS[tool] || ["🔧", tool, null];
    let targetText = "";
    if (key && input && input[key] !== undefined && input[key] !== null) {
      targetText = truncateText(String(input[key]), 60);
    }

    const details = document.createElement("details");
    details.className = "tool-card";
    const summary = el("summary", null);
    summary.appendChild(el("span", "tool-title",
      targetText ? `${icon} ${verb}: ` : `${icon} ${verb}`));
    if (targetText) summary.appendChild(el("span", "tool-target", targetText));
    const status = el("span", "tool-status", "⏳");
    summary.appendChild(status);
    details.appendChild(summary);

    const pre = el("pre", "tool-input");
    pre.textContent = JSON.stringify(input, null, 2);
    details.appendChild(pre);
    const result = el("pre", "tool-result");
    result.textContent = "⏳ running…";
    details.appendChild(result);
    details.dataset.tool = tool;
    messagesEl.appendChild(details);
    scrollToBottom();
    return details;
  }

  // Track most recent tool card per tool to attach result
  let lastToolCard = null;

  /** Fill the most recent tool card with its result (live or replayed). */
  function applyToolResult(m) {
    const card = lastToolCard;
    if (!card) return;
    const res = card.querySelector(".tool-result");
    if (res) {
      let text = m.result || "";
      if (m.durationMs) text += `\n⏱ ${m.durationMs} ms`;
      res.textContent = text;
    }
    // Flip the summary's ⏳ to ✓ / ✗ based on the outcome.
    const status = card.querySelector(".tool-status");
    if (status) {
      const failed = /^\s*(error|permission error|the user rejected)/i.test(m.result || "");
      status.textContent = failed ? "✗" : "✓";
      status.classList.add(failed ? "failed" : "ok");
    }
  }

  /** Re-render a saved conversation after the panel/window was reopened. */
  function replayHistory(items) {
    if (!items || !items.length) return;
    hideThinking();
    messagesEl.innerHTML = "";
    tokensIn = 0;
    tokensOut = 0;
    items.forEach((m) => {
      switch (m.type) {
        case "user":
          addMessage("user", m.text, m.attachments);
          break;
        case "assistant":
          addMessage("assistant", m.text);
          break;
        case "tool_call":
          lastToolCard = addToolCall(m.tool, m.input);
          break;
        case "tool_result":
          applyToolResult(m);
          break;
        case "error":
          addMessage("error", m.text);
          break;
        case "usage":
          tokensIn += m.inputTokens || 0;
          tokensOut += m.outputTokens || 0;
          break;
      }
    });
    tokensEl.textContent = `🎟 ↑${tokensIn} ↓${tokensOut}`;
    scrollToBottom(true);
  }

  function setProcessing(on) {
    processing = on;
    sendBtn.disabled = on;
    stopBtn.disabled = !on;
    inputEl.disabled = on;
  }

  // ── Permission dialog ──
  // Compact card: one header line + a collapsible detail (diff / command) +
  // an action dropdown. Once an action is chosen the card collapses to a
  // single summary line so the transcript stays tidy.
  function addPermissionDialog(kind, data) {
    const wrap = el("div", "permission");

    const titleText = kind === "file"
      ? `${capitalize(String(data.action || "Edit"))} file`
      : "Run command";
    const targetText = kind === "file"
      ? baseName(data.path || "")
      : truncateText(data.command || "", 48);

    const head = el("div", "perm-head");
    head.appendChild(el("span", "perm-icon", "🔒"));
    const title = el("span", "perm-title", titleText);
    head.appendChild(title);
    const target = el("span", "perm-target", targetText);
    target.title = kind === "file" ? (data.path || "") : (data.command || "");
    head.appendChild(target);
    wrap.appendChild(head);

    // Details: the file diff is important — show it open; the full command
    // stays one click away (its start is already visible in the header).
    const details = el("details", "perm-details");
    details.open = kind === "file";
    details.appendChild(el("summary", null, kind === "file" ? "View diff" : "View full command"));
    const pre = el("pre", kind === "file" ? "perm-diff" : "perm-cmd");
    pre.textContent = kind === "file"
      ? makeDiff(data.old || "", data.new || "")
      : ((data.description ? data.description + "\n\n" : "") + (data.command || ""));
    details.appendChild(pre);
    wrap.appendChild(details);

    // Action dropdown — "Always allow" both approves and enables session-wide
    // auto-approval for this kind of action, in a single unambiguous choice.
    const row = el("div", "perm-row");
    row.appendChild(el("span", "perm-question", "Allow this?"));
    const select = document.createElement("select");
    select.className = "perm-select";
    const OPTIONS = [
      ["", "Choose…"],
      ["allow", "✅ Allow once"],
      ["always", "✅ Always allow (this session)"],
      ["deny", "❌ Deny"],
    ];
    OPTIONS.forEach(([value, label]) => {
      const o = document.createElement("option");
      o.value = value;
      o.textContent = label;
      if (!value) {
        o.disabled = true;
        o.selected = true;
      }
      select.appendChild(o);
    });
    row.appendChild(select);
    wrap.appendChild(row);

    messagesEl.appendChild(wrap);
    scrollToBottom();

    select.addEventListener("change", () => {
      const v = select.value;
      if (!v) return;
      const approved = v !== "deny";
      const auto = v === "always";
      vscode.postMessage({
        type: kind === "file" ? "file_permission_response" : "permission_response",
        id: data.id,
        approved,
        auto,
      });
      // Collapse to a one-line summary (details stay reachable via the arrow).
      row.remove();
      details.open = false;
      wrap.classList.add("resolved", approved ? "approved" : "denied");
      title.textContent = approved
        ? (auto ? `✅ ${titleText} — always allowed` : `✅ ${titleText} — allowed`)
        : `❌ ${titleText} — denied`;
      // The agent resumes working once the permission is answered.
      if (processing) showThinking();
    });
  }

  function capitalize(s) {
    return s ? s.charAt(0).toUpperCase() + s.slice(1).toLowerCase() : s;
  }

  function truncateText(s, n) {
    s = String(s);
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }

  function makeDiff(oldStr, newStr) {
    const oldLines = oldStr.split("\n");
    const newLines = newStr.split("\n");
    const out = [];
    const max = Math.max(oldLines.length, newLines.length);
    for (let i = 0; i < max; i++) {
      const o = oldLines[i];
      const n = newLines[i];
      if (o === n) {
        if (o !== undefined) out.push("  " + o);
      } else {
        if (o !== undefined) out.push("- " + o);
        if (n !== undefined) out.push("+ " + n);
      }
    }
    return out.join("\n") || "(no textual changes)";
  }

  // ── Send handlers ──
  function doSend() {
    const text = inputEl.value.trim();
    if (processing) return;
    // Allow sending if there's text OR at least one attachment.
    if (!text && currentAttachments.length === 0) return;

    // Chips shown on the sent bubble: active-file tag first, then attachments.
    const sentAttachments = [];
    if (activeFileInfo && activeFileAttached) {
      sentAttachments.push({ kind: "activefile", name: baseName(activeFileInfo.name) });
    }
    currentAttachments.forEach((a) => sentAttachments.push(a));
    // Sending is an explicit action — always jump to the newest message.
    stickToBottom = true;
    addMessage("user", text || "(see attachments)", sentAttachments);
    inputEl.value = "";
    inputEl.style.height = ""; // reset auto-grow
    setProcessing(true);
    showThinking();
    // The extension owns the real attachment payloads; it clears them on send.
    vscode.postMessage({ type: "chat", text });
  }

  sendBtn.addEventListener("click", doSend);
  stopBtn.addEventListener("click", () => vscode.postMessage({ type: "stop" }));
  clearBtn.addEventListener("click", () => {
    vscode.postMessage({ type: "clear" });
  });

  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      doSend();
    }
  });

  // Auto-grow the input with its content (up to ~7 lines) so long prompts
  // stay visible without manual resizing.
  inputEl.addEventListener("input", () => {
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(inputEl.scrollHeight, 170) + "px";
  });

  // Copy-to-clipboard for code blocks (event delegation).
  messagesEl.addEventListener("click", (e) => {
    const btn = /** @type {HTMLElement} */ (e.target).closest(".code-copy");
    if (!btn) return;
    const encoded = btn.getAttribute("data-code") || "";
    let text = "";
    try {
      text = b64decode(encoded);
    } catch {
      text = "";
    }
    const done = () => {
      const original = btn.innerHTML;
      btn.innerHTML = "✅ Copied";
      btn.classList.add("copied");
      setTimeout(() => {
        btn.innerHTML = original;
        btn.classList.remove("copied");
      }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else {
      fallbackCopy(text, done);
    }
  });

  function fallbackCopy(text, done) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      done();
    } catch {
      /* ignore */
    }
    document.body.removeChild(ta);
  }

  // ── Messages from extension ──
  window.addEventListener("message", (event) => {
    const m = event.data;
    switch (m.type) {
      case "credentials":
        if (m.model) modelEl.value = m.model;
        break;
      case "attachments":
        renderAttachments(m.items);
        break;
      case "ui_state":
        setMode(m.mode, false);
        activeFileInfo = m.activeFile || null;
        activeFileAttached = !!m.activeFileAttached;
        renderAttachments(null); // re-render chips with the new active-file state
        break;
      case "status":
        if (m.connected) {
          statusEl.textContent = "● Connected";
          statusEl.className = "connected";
          connectBar.classList.add("collapsed");
        } else {
          statusEl.textContent = "● Disconnected";
          statusEl.className = "disconnected";
        }
        break;
      case "assistant":
        addMessage("assistant", m.text);
        if (processing) showThinking(); // more turns may follow until "done"
        break;
      case "system":
        addMessage("system", m.text);
        break;
      case "error":
        hideThinking();
        addMessage("error", m.text);
        setProcessing(false);
        break;
      case "tool_call":
        lastToolCard = addToolCall(m.tool, m.input);
        if (processing) showThinking();
        break;
      case "tool_result":
        applyToolResult(m);
        break;
      case "history":
        replayHistory(m.items);
        break;
      case "usage":
        tokensIn += m.inputTokens || 0;
        tokensOut += m.outputTokens || 0;
        tokensEl.textContent = `🎟 ↑${tokensIn} ↓${tokensOut}`;
        break;
      case "permission_request":
        hideThinking(); // waiting on the user, not the model
        addPermissionDialog("command", m);
        break;
      case "file_permission_request":
        hideThinking();
        addPermissionDialog("file", m);
        break;
      case "done":
        hideThinking();
        setProcessing(false);
        break;
      case "clear":
        hideThinking();
        messagesEl.innerHTML = "";
        stickToBottom = true;
        tokensIn = 0; tokensOut = 0;
        tokensEl.textContent = "🎟 ↑0 ↓0";
        break;
    }
  });

  addMessage("system", "Starting agent server…");

  // Tell the extension the script is live — it answers with the current
  // status, model, UI state, and the saved conversation (history replay).
  vscode.postMessage({ type: "webview_ready" });
})();
