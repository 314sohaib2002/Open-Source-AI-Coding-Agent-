"""
Settings Panel - Configuration and controls
"""

import tkinter as tk

try:
    from backend.models import DEFAULT_PRESET
except ImportError:
    DEFAULT_PRESET = None


class SettingsPanel:
    """Manages the settings sidebar with API, model, and workspace configuration."""

    def __init__(self, parent, colors, model_presets, mcp_tools, db=None):
        self.parent = parent
        self.colors = colors
        self.model_presets = model_presets
        self.mcp_tools = mcp_tools
        self.db = db  # Database reference

        # Pre-fill the model fields from the configured default preset
        # (falling back to the first preset if it's missing).
        default_name = DEFAULT_PRESET if DEFAULT_PRESET in model_presets else next(iter(model_presets))
        default_preset = model_presets[default_name]

        # Variables
        self.api_key_var = tk.StringVar()
        self.endpoint_var = tk.StringVar()
        self.model_var = tk.StringVar(value=default_preset.get("model", ""))
        self.max_tokens_var = tk.StringVar(value=str(default_preset.get("max_tokens", 8192)))
        self.temp_var = tk.StringVar(value=str(default_preset.get("temperature", 1)))

        self._build_ui()

    def _build_ui(self):
        c = self.colors
        
        # Create canvas with scrollbar for scrollable sidebar
        self.canvas = tk.Canvas(self.parent, bg=c["bg_dark"], highlightthickness=0)
        scrollbar = tk.Scrollbar(self.parent, orient="vertical", command=self.canvas.yview)
        self.scroll_frame = tk.Frame(self.canvas, bg=c["bg_dark"])

        # Configure scroll region when content changes
        self.scroll_frame.bind("<Configure>", self._on_frame_configure)
        
        # Create window in canvas
        self.canvas_window = self.canvas.create_window((0, 0), window=self.scroll_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        
        # Bind canvas resize to update inner frame width
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        
        # Enable mousewheel scrolling
        self.scroll_frame.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._on_mousewheel))
        self.scroll_frame.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        
        scroll_frame = self.scroll_frame  # Alias for cleaner code below

        pad = {"padx": 10, "pady": 4}

        # ── Connection ──
        tk.Label(scroll_frame, text="⚙️ CONNECTION", font=("Segoe UI", 10, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(anchor="w", padx=10, pady=(12, 4))

        tk.Label(scroll_frame, text="API Key:", bg=c["bg_dark"], fg=c["text"],
                font=("Segoe UI", 9)).pack(anchor="w", padx=10)
        api_entry = tk.Entry(scroll_frame, textvariable=self.api_key_var, show="•",
                           bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
                           relief="flat", font=("Consolas", 10))
        api_entry.pack(fill="x", **pad)

        tk.Label(scroll_frame, text="Endpoint URL (optional):", bg=c["bg_dark"], fg=c["text"],
                font=("Segoe UI", 9)).pack(anchor="w", padx=10)
        ep_entry = tk.Entry(scroll_frame, textvariable=self.endpoint_var,
                          bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
                          relief="flat", font=("Consolas", 10))
        ep_entry.pack(fill="x", **pad)

        self.connect_btn = tk.Button(scroll_frame, text="🔌 Connect", font=("Segoe UI", 10, "bold"),
                                    bg=c["accent"], fg=c["bg_dark"], relief="flat", cursor="hand2")
        self.connect_btn.pack(fill="x", padx=10, pady=(6, 10))

        # ── Model Selection ──
        sep = tk.Frame(scroll_frame, bg=c["border"], height=1)
        sep.pack(fill="x", padx=10, pady=4)

        tk.Label(scroll_frame, text="🧠 MODEL", font=("Segoe UI", 10, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(anchor="w", padx=10, pady=(8, 4))

        tk.Label(scroll_frame, text="Model / Deployment ID:", bg=c["bg_dark"], fg=c["text"],
                font=("Segoe UI", 9)).pack(anchor="w", padx=10)
        self.model_entry = tk.Entry(scroll_frame, textvariable=self.model_var,
                                   bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
                                   relief="flat", font=("Consolas", 10))
        self.model_entry.pack(fill="x", **pad)

        tk.Label(scroll_frame, text="Max Tokens:", bg=c["bg_dark"], fg=c["text"],
                font=("Segoe UI", 9)).pack(anchor="w", padx=10)
        tk.Entry(scroll_frame, textvariable=self.max_tokens_var,
                bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
                relief="flat", font=("Consolas", 10)).pack(fill="x", **pad)

        tk.Label(scroll_frame, text="Temperature:", bg=c["bg_dark"], fg=c["text"],
                font=("Segoe UI", 9)).pack(anchor="w", padx=10)
        tk.Entry(scroll_frame, textvariable=self.temp_var,
                bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
                relief="flat", font=("Consolas", 10)).pack(fill="x", **pad)

        # ── Working Directory ──
        sep2 = tk.Frame(scroll_frame, bg=c["border"], height=1)
        sep2.pack(fill="x", padx=10, pady=4)

        tk.Label(scroll_frame, text="📁 WORKSPACE", font=("Segoe UI", 10, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(anchor="w", padx=10, pady=(8, 4))

        self.dir_btn = tk.Button(scroll_frame, text="📂 Change Working Directory",
                               font=("Segoe UI", 9), bg=c["bg_light"], fg=c["text"],
                               relief="flat", cursor="hand2")
        self.dir_btn.pack(fill="x", **pad)

        # ── Actions ──
        sep3 = tk.Frame(scroll_frame, bg=c["border"], height=1)
        sep3.pack(fill="x", padx=10, pady=4)

        tk.Label(scroll_frame, text="🛠️ ACTIONS", font=("Segoe UI", 10, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(anchor="w", padx=10, pady=(8, 4))

        self.clear_btn = tk.Button(scroll_frame, text="🗑️ Clear Conversation",
                                  font=("Segoe UI", 9), bg=c["bg_light"], fg=c["text"],
                                  relief="flat", cursor="hand2")
        self.clear_btn.pack(fill="x", **pad)

        self.export_btn = tk.Button(scroll_frame, text="💾 Export Conversation",
                                   font=("Segoe UI", 9), bg=c["bg_light"], fg=c["text"],
                                   relief="flat", cursor="hand2")
        self.export_btn.pack(fill="x", **pad)

        # ── Session History ──
        sep4 = tk.Frame(scroll_frame, bg=c["border"], height=1)
        sep4.pack(fill="x", padx=10, pady=4)

        tk.Label(scroll_frame, text="📚 SESSION HISTORY", font=("Segoe UI", 10, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(anchor="w", padx=10, pady=(8, 4))

        # Session history frame (scrollable list)
        self.session_frame = tk.Frame(scroll_frame, bg=c["bg_dark"])
        self.session_frame.pack(fill="x", padx=10, pady=4)
        
        self._refresh_session_list()

        # Refresh button
        refresh_btn = tk.Button(scroll_frame, text="🔄 Refresh Sessions",
                               font=("Segoe UI", 9), bg=c["bg_light"], fg=c["text"],
                               relief="flat", cursor="hand2", command=self._refresh_session_list)
        refresh_btn.pack(fill="x", padx=10, pady=(4, 8))

        # ── Tools List ──
        sep5 = tk.Frame(scroll_frame, bg=c["border"], height=1)
        sep5.pack(fill="x", padx=10, pady=4)

        # Collapsible tools section
        self.tools_expanded = False
        self.tools_header = tk.Frame(scroll_frame, bg=c["bg_dark"])
        self.tools_header.pack(fill="x", padx=10, pady=(8, 4))
        
        self.tools_toggle_btn = tk.Label(self.tools_header, text="▶", font=("Segoe UI", 10),
                                         bg=c["bg_dark"], fg=c["accent"], cursor="hand2")
        self.tools_toggle_btn.pack(side="left")
        self.tools_toggle_btn.bind("<Button-1>", lambda e: self._toggle_tools())
        
        tk.Label(self.tools_header, text=" 🔧 AVAILABLE TOOLS", font=("Segoe UI", 10, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(side="left")
        
        tools_count = len(self.mcp_tools)
        tk.Label(self.tools_header, text=f" ({tools_count})", font=("Segoe UI", 9),
                bg=c["bg_dark"], fg=c["text_dim"]).pack(side="left")

        self.tools_frame = tk.Frame(scroll_frame, bg=c["bg_dark"])
        # Tools frame is initially hidden

        tool_names = [t["name"] for t in self.mcp_tools]
        emoji_map = {
            "read_file": "📖", "write_file": "✍️", "edit_file": "✏️",
            "list_directory": "📂", "create_directory": "📁", "delete_path": "🗑️",
            "move_path": "📦", "run_terminal_command": "💻",
            "search_files": "🔍", "search_in_files": "🔎", "get_file_info": "ℹ️",
            "run_python_and_fix": "🐍", "analyze_error": "🔍",
            "web_search": "🌐", "fetch_webpage": "📄"
        }
        for tn in tool_names:
            emoji = emoji_map.get(tn, "🔧")
            tk.Label(self.tools_frame, text=f"  {emoji} {tn}", bg=c["bg_dark"], fg=c["text_dim"],
                    font=("Consolas", 8)).pack(anchor="w", padx=12)

    def _toggle_tools(self):
        """Toggle tools list visibility."""
        if self.tools_expanded:
            self.tools_frame.pack_forget()
            self.tools_toggle_btn.config(text="▶")
            self.tools_expanded = False
        else:
            self.tools_frame.pack(fill="x", after=self.tools_header)
            self.tools_toggle_btn.config(text="▼")
            self.tools_expanded = True

    def _refresh_session_list(self):
        """Refresh the session history list."""
        # Clear existing items
        for widget in self.session_frame.winfo_children():
            widget.destroy()
        
        c = self.colors
        
        if not self.db:
            tk.Label(self.session_frame, text="  No database connected",
                    font=("Segoe UI", 8, "italic"), bg=c["bg_dark"], fg=c["text_dim"]).pack(anchor="w")
            return
        
        sessions = self.db.get_all_sessions(limit=8)
        
        if not sessions:
            tk.Label(self.session_frame, text="  No sessions yet",
                    font=("Segoe UI", 8, "italic"), bg=c["bg_dark"], fg=c["text_dim"]).pack(anchor="w")
            return
        
        for session in sessions:
            session_item = tk.Frame(self.session_frame, bg=c["bg_dark"])
            session_item.pack(fill="x", pady=2)
            
            # Indicator for active session
            is_active = session.get('is_active', False)
            indicator = "●" if is_active else "○"
            indicator_color = c["success"] if is_active else c["text_dim"]
            
            tk.Label(session_item, text=indicator, font=("Segoe UI", 8),
                    bg=c["bg_dark"], fg=indicator_color).pack(side="left", padx=(0, 5))
            
            # Session name (truncated)
            name = session['name'][:22] + "..." if len(session['name']) > 22 else session['name']
            name_label = tk.Label(session_item, text=name, font=("Segoe UI", 8),
                                 bg=c["bg_dark"], fg=c["text"], cursor="hand2")
            name_label.pack(side="left")
            
            # Message count
            msg_count = session.get('message_count', 0)
            tk.Label(session_item, text=f"({msg_count})", font=("Segoe UI", 7),
                    bg=c["bg_dark"], fg=c["text_dim"]).pack(side="right")

    def _on_frame_configure(self, event):
        """Update scroll region when frame content changes."""
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event):
        """Update inner frame width when canvas is resized."""
        # Make the inner frame fill the canvas width
        self.canvas.itemconfig(self.canvas_window, width=event.width)

    def _on_mousewheel(self, event):
        """Handle mousewheel scrolling."""
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def get_api_key(self):
        return self.api_key_var.get().strip()

    def get_endpoint(self):
        return self.endpoint_var.get().strip()

    def get_model_config(self):
        return {
            "model": self.model_var.get().strip(),
            "max_tokens": self._safe_int(self.max_tokens_var.get(), 8192),
            "temperature": self._safe_float(self.temp_var.get(), 1.0),
        }

    @staticmethod
    def _safe_int(value, default):
        """Parse an int, falling back to a default on bad input."""
        try:
            return max(1, int(float(value)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_float(value, default):
        """Parse a float clamped to the API's 0-1 temperature range."""
        try:
            return min(1.0, max(0.0, float(value)))
        except (TypeError, ValueError):
            return default
