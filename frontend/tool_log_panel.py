"""
Tool Log Panel - Collapsible tool activity log (click the header to expand/collapse).
"""

import tkinter as tk
from tkinter import scrolledtext, filedialog
import datetime


class ToolLogPanel:
    """Manages a collapsible tool activity log display."""

    def __init__(self, parent, colors, db=None):
        self.parent = parent
        self.colors = colors
        self.db = db
        self.log_entries = []      # Store log entries for export
        self.expanded = True       # Whether the log body is visible
        self._build_ui()

        # Restore the saved collapsed/expanded preference
        if self.db is not None:
            saved = self.db.get_setting("tool_log_expanded", True)
            if not saved:
                self._set_expanded(False)

    def _build_ui(self):
        c = self.colors

        # ── Clickable header (acts as the dropdown toggle) ──
        self.header = tk.Frame(self.parent, bg=c["bg_medium"], cursor="hand2")
        self.header.pack(fill="x")

        self.toggle_arrow = tk.Label(self.header, text="▼", font=("Segoe UI", 10),
                                     bg=c["bg_medium"], fg=c["accent"], cursor="hand2")
        self.toggle_arrow.pack(side="left", padx=(10, 2), pady=4)

        self.title_label = tk.Label(self.header, text="🔧 Tool Activity Log",
                                    font=("Segoe UI", 10, "bold"),
                                    bg=c["bg_medium"], fg=c["accent"], cursor="hand2")
        self.title_label.pack(side="left", padx=2, pady=4)

        # Log entry counter
        self.counter_label = tk.Label(self.header, text="0 entries", font=("Segoe UI", 8),
                                      bg=c["bg_medium"], fg=c["text_dim"])
        self.counter_label.pack(side="left", padx=10)

        # Export / Clear buttons (right aligned)
        export_log_btn = tk.Button(self.header, text="💾", font=("Segoe UI", 8),
                                   bg=c["bg_light"], fg=c["text_dim"], relief="flat",
                                   command=self._export_log, cursor="hand2",
                                   activebackground=c["bg_medium"])
        export_log_btn.pack(side="right", padx=5, pady=3)

        clear_log_btn = tk.Button(self.header, text="Clear", font=("Segoe UI", 8),
                                  bg=c["bg_light"], fg=c["text_dim"], relief="flat",
                                  command=self.clear_log, cursor="hand2",
                                  activebackground=c["bg_medium"])
        clear_log_btn.pack(side="right", padx=5, pady=3)

        # Clicking anywhere on the header (except the buttons) toggles the panel
        for widget in (self.header, self.toggle_arrow, self.title_label, self.counter_label):
            widget.bind("<Button-1>", lambda e: self.toggle())

        # ── Collapsible body ──
        self.body = tk.Frame(self.parent, bg=c["bg_dark"])
        self.body.pack(fill="both", expand=True)

        self.tool_log_display = scrolledtext.ScrolledText(
            self.body, wrap="word", state="disabled",
            bg=c["tool_bg"], fg=c["text_dim"],
            font=("Consolas", 9), relief="flat", padx=10, pady=5, height=8
        )
        self.tool_log_display.pack(fill="both", expand=True)

        # Configure tags for different log types
        self.tool_log_display.tag_configure("log_time", foreground=c["text_dim"])
        self.tool_log_display.tag_configure("log_msg", foreground=c["text"])
        self.tool_log_display.tag_configure("log_success", foreground=c.get("success", "#3fb950"))
        self.tool_log_display.tag_configure("log_error", foreground=c.get("error", "#f85149"))
        self.tool_log_display.tag_configure("log_warning", foreground=c.get("warning", "#d29922"))
        self.tool_log_display.tag_configure("log_info", foreground=c.get("info", "#58a6ff"))

    def refresh_tags(self):
        """Re-apply log colour tags from the current palette (live theme change)."""
        c = self.colors
        self.tool_log_display.tag_configure("log_time", foreground=c["text_dim"])
        self.tool_log_display.tag_configure("log_msg", foreground=c["text"])
        self.tool_log_display.tag_configure("log_success", foreground=c.get("success", "#3fb950"))
        self.tool_log_display.tag_configure("log_error", foreground=c.get("error", "#f85149"))
        self.tool_log_display.tag_configure("log_warning", foreground=c.get("warning", "#d29922"))
        self.tool_log_display.tag_configure("log_info", foreground=c.get("info", "#58a6ff"))

    # ── Collapse / expand ──
    def toggle(self):
        """Toggle the visibility of the log body."""
        self._set_expanded(not self.expanded)
        if self.db is not None:
            self.db.set_setting("tool_log_expanded", self.expanded)

    def _set_expanded(self, expanded: bool):
        """Show or hide the log body and update the arrow indicator."""
        self.expanded = expanded
        if expanded:
            self.body.pack(fill="both", expand=True)
            self.toggle_arrow.config(text="▼")
        else:
            self.body.pack_forget()
            self.toggle_arrow.config(text="▶")

    def log(self, message, level="info"):
        """Add a log entry with timestamp."""
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        full_timestamp = datetime.datetime.now().isoformat()

        # Store for export
        self.log_entries.append({
            "timestamp": full_timestamp,
            "message": message,
            "level": level
        })

        # Determine tag based on message content
        tag = "log_msg"
        if "✅" in message or "success" in message.lower():
            tag = "log_success"
        elif "❌" in message or "🚫" in message or "error" in message.lower():
            tag = "log_error"
        elif "⚠️" in message or "warning" in message.lower():
            tag = "log_warning"
        elif "ℹ️" in message or "🔧" in message:
            tag = "log_info"

        self.tool_log_display.config(state="normal")
        self.tool_log_display.insert("end", f"[{timestamp}] ", "log_time")
        self.tool_log_display.insert("end", message + "\n", tag)
        self.tool_log_display.config(state="disabled")
        self.tool_log_display.see("end")

        # Update counter (and nudge the panel open so new activity is visible)
        self.counter_label.config(text=f"{len(self.log_entries)} entries")

    def clear_log(self):
        """Clear all log entries."""
        self.tool_log_display.config(state="normal")
        self.tool_log_display.delete("1.0", "end")
        self.tool_log_display.config(state="disabled")
        self.log_entries = []
        self.counter_label.config(text="0 entries")

    def _export_log(self):
        """Export log entries to a file."""
        if not self.log_entries:
            return

        filepath = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            title="Export Tool Log"
        )

        if filepath:
            try:
                with open(filepath, 'w', encoding='utf-8') as f:
                    f.write("AI Coding Agent - Tool Activity Log\n")
                    f.write("=" * 50 + "\n\n")
                    for entry in self.log_entries:
                        f.write(f"[{entry['timestamp']}] {entry['message']}\n")
                self.log(f"📁 Log exported to {filepath}")
            except Exception as e:
                self.log(f"❌ Export failed: {e}")
