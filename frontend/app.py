"""
Main Application - Integrates all UI components
"""

import anthropic
import os
import json
import queue
import difflib
import threading
import tkinter as tk
from tkinter import messagebox, filedialog, simpledialog, colorchooser

from .styles import AppStyles
from .chat_panel import ChatPanel
from .settings_panel import SettingsPanel
from .tool_log_panel import ToolLogPanel

# Import config functions for auto-loading credentials
try:
    from backend.config import get_api_key, get_endpoint
except ImportError:
    def get_api_key(): return ''
    def get_endpoint(): return ''

# Branding / version metadata
try:
    from backend import __version__ as APP_VERSION, APP_NAME, APP_TAGLINE
except ImportError:
    APP_VERSION, APP_NAME, APP_TAGLINE = "1.0.0", "AI Coding Agent", ""

# Import database
try:
    from backend.database import get_database
except ImportError:
    def get_database(): return None


class CodingAgentApp:
    """Main application window that integrates all components."""

    def __init__(self, root, agent_core, tool_executor, mcp_tools, model_presets):
        self.root = root
        self.root.title(f"🤖 {APP_NAME} v{APP_VERSION}")
        self.root.geometry("1400x900")
        self.root.minsize(1000, 700)

        # Backend components
        self.agent_core = agent_core
        self.tool_executor = tool_executor
        self.mcp_tools = mcp_tools
        self.model_presets = model_presets

        # Database
        self.db = get_database()
        self.current_session_id = None

        # State
        self.client = None
        self.working_directory = os.getcwd()
        self.msg_queue = queue.Queue()
        self.sidebar_visible = True  # Track sidebar visibility
        self.tokens_in = 0           # Accumulated input tokens (this run)
        self.tokens_out = 0          # Accumulated output tokens (this run)

        # Setup styles (restore saved theme + accent preference)
        saved_theme = self.db.get_setting("theme", "Dark") if self.db else "Dark"
        saved_accent = (self.db.get_setting("accent", "") if self.db else "") or None
        self.styles = AppStyles(theme=saved_theme, accent=saved_accent)
        self.colors = self.styles.colors
        self.style = self.styles.setup_styles()

        self._set_window_icon()  # Needs self.colors, so set it after styles
        self._build_ui()
        self._poll_queue()
        self._load_or_create_session()
        self._setup_keyboard_shortcuts()

    def _build_ui(self):
        c = self.colors
        self.root.configure(bg=c["bg_dark"])

        # ── TOP BAR ──
        top_bar = tk.Frame(self.root, bg=c["bg_medium"], height=50)
        top_bar.pack(fill="x", side="top")
        top_bar.pack_propagate(False)

        # Sidebar toggle button (arrow)
        self.sidebar_toggle_btn = tk.Button(
            top_bar, text="◀", font=("Segoe UI", 12, "bold"),
            bg=c["bg_light"], fg=c["accent"], relief="flat",
            width=3, cursor="hand2", command=self._toggle_sidebar,
            activebackground=c["bg_medium"], activeforeground=c["accent_hover"]
        )
        self.sidebar_toggle_btn.pack(side="left", padx=(10, 5), pady=8)

        tk.Label(top_bar, text="🤖 AI Coding Agent", font=("Segoe UI", 14, "bold"),
                bg=c["bg_medium"], fg=c["accent"]).pack(side="left", padx=10)

        # Working dir display
        self.dir_label = tk.Label(top_bar, text=f"📁 {self.working_directory}",
                                 font=("Consolas", 9), bg=c["bg_medium"], fg=c["text_dim"])
        self.dir_label.pack(side="left", padx=20)

        # Session indicator (from database)
        self.session_label = tk.Label(top_bar, text="📝 New Session", font=("Segoe UI", 9),
                                     bg=c["bg_medium"], fg=c["text_dim"], cursor="hand2")
        self.session_label.pack(side="left", padx=10)
        self.session_label.bind("<Button-1>", lambda e: self._show_session_menu(e))

        # Status indicator
        self.status_label = tk.Label(top_bar, text="● Disconnected", font=("Segoe UI", 9),
                                    bg=c["bg_medium"], fg=c["error"])
        self.status_label.pack(side="right", padx=15)

        # Token usage indicator
        self.token_label = tk.Label(top_bar, text="🎟 ↑0 ↓0", font=("Consolas", 9),
                                    bg=c["bg_medium"], fg=c["text_dim"])
        self.token_label.pack(side="right", padx=10)

        # Database stats button
        self.stats_btn = tk.Button(
            top_bar, text="📊", font=("Segoe UI", 10),
            bg=c["bg_light"], fg=c["text"], relief="flat",
            width=3, cursor="hand2", command=self._show_stats,
            activebackground=c["bg_medium"]
        )
        self.stats_btn.pack(side="right", padx=5, pady=8)

        # About button
        self.about_btn = tk.Button(
            top_bar, text="ℹ️", font=("Segoe UI", 10),
            bg=c["bg_light"], fg=c["text"], relief="flat",
            width=3, cursor="hand2", command=self._show_about,
            activebackground=c["bg_medium"]
        )
        self.about_btn.pack(side="right", padx=5, pady=8)

        # Theme / appearance button
        self.theme_btn = tk.Button(
            top_bar, text="🎨", font=("Segoe UI", 10),
            bg=c["bg_light"], fg=c["text"], relief="flat",
            width=3, cursor="hand2", command=self._show_theme_menu,
            activebackground=c["bg_medium"]
        )
        self.theme_btn.pack(side="right", padx=5, pady=8)

        # ── MAIN CONTAINER ──
        self.main_container = tk.Frame(self.root, bg=c["bg_dark"])
        self.main_container.pack(fill="both", expand=True)

        # ── LEFT: Settings Panel (Collapsible Sidebar) ──
        self.sidebar_frame = tk.Frame(self.main_container, bg=c["bg_dark"], width=320)
        self.sidebar_frame.pack(side="left", fill="y")
        self.sidebar_frame.pack_propagate(False)
        
        self.settings_panel = SettingsPanel(self.sidebar_frame, c, self.model_presets, self.mcp_tools, self.db)
        self.settings_panel.connect_btn.config(command=self._connect)
        self.settings_panel.dir_btn.config(command=self._change_directory)
        self.settings_panel.clear_btn.config(command=self._clear_conversation)
        self.settings_panel.export_btn.config(command=self._export_conversation)

        # Sidebar resize handle
        self.resize_handle = tk.Frame(self.main_container, bg=c["border"], width=4, cursor="sb_h_double_arrow")
        self.resize_handle.pack(side="left", fill="y")
        self._setup_sidebar_resize()

        # ── RIGHT: Chat (fills) + collapsible Tool Activity Log (docked bottom) ──
        right_container = tk.Frame(self.main_container, bg=c["bg_dark"])
        right_container.pack(side="left", fill="both", expand=True)

        # Tool log area — packed at the bottom so it can collapse to just its header
        tool_frame = tk.Frame(right_container, bg=c["bg_dark"])
        tool_frame.pack(side="bottom", fill="x")
        self.tool_log_panel = ToolLogPanel(tool_frame, c, db=self.db)

        # Chat area — fills the remaining space
        chat_frame = tk.Frame(right_container, bg=c["bg_dark"])
        chat_frame.pack(side="top", fill="both", expand=True)
        self.chat_panel = ChatPanel(chat_frame, c, self._send_message, self._stop_processing)

        # Update tool executor callbacks
        self.tool_executor.log = self._tool_log
        self.tool_executor._permission_callback = self._request_terminal_permission
        self.tool_executor._file_permission_callback = self._request_file_permission
        
        # Auto-load credentials from .env
        self._load_env_credentials()

    # ── SIDEBAR TOGGLE ──
    def _toggle_sidebar(self):
        """Toggle sidebar visibility."""
        if self.sidebar_visible:
            # Hide sidebar
            self._sidebar_width = self.sidebar_frame.winfo_width()  # Save current width
            self.sidebar_frame.pack_forget()
            self.resize_handle.pack_forget()
            self.sidebar_toggle_btn.config(text="▶")
            self.sidebar_visible = False
            # Save preference to database
            if self.db:
                self.db.set_setting("sidebar_visible", False)
        else:
            # Show sidebar - rebuild the layout
            self._rebuild_main_layout()
            self.sidebar_toggle_btn.config(text="◀")
            self.sidebar_visible = True
            # Save preference to database
            if self.db:
                self.db.set_setting("sidebar_visible", True)

    def _rebuild_main_layout(self):
        """Rebuild the main layout with sidebar visible."""
        # Get all children and their current configs
        children = list(self.main_container.winfo_children())
        
        # Unpack everything
        for child in children:
            child.pack_forget()
        
        # Repack in correct order
        self.sidebar_frame.pack(side="left", fill="y")
        self.resize_handle.pack(side="left", fill="y")
        
        # Find and repack the right container
        for child in children:
            if child not in (self.sidebar_frame, self.resize_handle):
                child.pack(side="left", fill="both", expand=True)

    def _setup_sidebar_resize(self):
        """Setup sidebar resize functionality."""
        def on_drag_start(event):
            self.resize_handle._drag_start_x = event.x_root
            self.resize_handle._start_width = self.sidebar_frame.winfo_width()

        def on_drag(event):
            delta = event.x_root - self.resize_handle._drag_start_x
            new_width = max(200, min(500, self.resize_handle._start_width + delta))
            self.sidebar_frame.config(width=new_width)

        def on_drag_end(event):
            # Save sidebar width preference
            if self.db:
                self.db.set_setting("sidebar_width", self.sidebar_frame.winfo_width())

        self.resize_handle.bind("<Button-1>", on_drag_start)
        self.resize_handle.bind("<B1-Motion>", on_drag)
        self.resize_handle.bind("<ButtonRelease-1>", on_drag_end)

    def _setup_keyboard_shortcuts(self):
        """Setup keyboard shortcuts for the application."""
        # Ctrl+B: Toggle sidebar
        self.root.bind("<Control-b>", lambda e: self._toggle_sidebar())
        
        # Ctrl+N: New session
        self.root.bind("<Control-n>", lambda e: self._new_session())
        
        # Ctrl+F: Search messages
        self.root.bind("<Control-f>", lambda e: self._show_search_dialog())
        
        # Ctrl+S: Export conversation (save)
        self.root.bind("<Control-s>", lambda e: self._export_conversation())
        
        # Escape: Close any open dialogs
        self.root.bind("<Escape>", lambda e: self._close_dialogs())
        
        # F1: Show keyboard shortcuts help
        self.root.bind("<F1>", lambda e: self._show_shortcuts_help())

    def _close_dialogs(self):
        """Close any open dialogs."""
        for widget in self.root.winfo_children():
            if isinstance(widget, tk.Toplevel):
                widget.destroy()

    def _show_shortcuts_help(self):
        """Show keyboard shortcuts help dialog."""
        c = self.colors
        dialog = tk.Toplevel(self.root)
        dialog.title("⌨️ Keyboard Shortcuts")
        dialog.geometry("350x300")
        dialog.configure(bg=c["bg_dark"])
        dialog.transient(self.root)
        
        # Center dialog
        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 175
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 150
        dialog.geometry(f"+{x}+{y}")
        
        tk.Label(dialog, text="⌨️ Keyboard Shortcuts", font=("Segoe UI", 14, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(pady=(20, 15))
        
        shortcuts = [
            ("Ctrl + B", "Toggle sidebar"),
            ("Ctrl + N", "New session"),
            ("Ctrl + F", "Search messages"),
            ("Ctrl + S", "Export conversation"),
            ("Enter", "Send message"),
            ("Shift + Enter", "New line in input"),
            ("Escape", "Close dialogs"),
            ("F1", "Show this help"),
        ]
        
        frame = tk.Frame(dialog, bg=c["bg_dark"])
        frame.pack(fill="both", expand=True, padx=20, pady=10)
        
        for key, desc in shortcuts:
            row = tk.Frame(frame, bg=c["bg_dark"])
            row.pack(fill="x", pady=4)
            
            tk.Label(row, text=key, font=("Consolas", 10, "bold"),
                    bg=c["bg_light"], fg=c["accent"], width=15,
                    padx=8, pady=4).pack(side="left")
            tk.Label(row, text=desc, font=("Segoe UI", 10),
                    bg=c["bg_dark"], fg=c["text"]).pack(side="left", padx=10)
        
        tk.Button(dialog, text="Close", command=dialog.destroy,
                 bg=c["accent"], fg=c["bg_dark"], relief="flat",
                 font=("Segoe UI", 10, "bold"), cursor="hand2").pack(pady=15)

    def _show_search_dialog(self):
        """Show search dialog for messages."""
        c = self.colors
        dialog = tk.Toplevel(self.root)
        dialog.title("🔍 Search Messages")
        dialog.geometry("500x400")
        dialog.configure(bg=c["bg_dark"])
        dialog.transient(self.root)
        
        # Center dialog
        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 250
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 200
        dialog.geometry(f"+{x}+{y}")
        
        # Search input
        search_frame = tk.Frame(dialog, bg=c["bg_dark"])
        search_frame.pack(fill="x", padx=20, pady=15)
        
        tk.Label(search_frame, text="🔍", font=("Segoe UI", 14),
                bg=c["bg_dark"], fg=c["accent"]).pack(side="left")
        
        search_var = tk.StringVar()
        search_entry = tk.Entry(search_frame, textvariable=search_var,
                               bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
                               font=("Segoe UI", 11), relief="flat", width=40)
        search_entry.pack(side="left", padx=10, fill="x", expand=True)
        search_entry.focus()
        
        # Results area
        results_frame = tk.Frame(dialog, bg=c["bg_dark"])
        results_frame.pack(fill="both", expand=True, padx=20, pady=10)
        
        results_list = tk.Listbox(results_frame, bg=c["bg_light"], fg=c["text"],
                                  font=("Segoe UI", 10), relief="flat",
                                  selectbackground=c["accent"], selectforeground=c["bg_dark"],
                                  height=12)
        results_scrollbar = tk.Scrollbar(results_frame, command=results_list.yview)
        results_list.config(yscrollcommand=results_scrollbar.set)
        
        results_scrollbar.pack(side="right", fill="y")
        results_list.pack(side="left", fill="both", expand=True)
        
        # Status label
        status_label = tk.Label(dialog, text="Type to search...", font=("Segoe UI", 9),
                               bg=c["bg_dark"], fg=c["text_dim"])
        status_label.pack(pady=5)
        
        def do_search(*args):
            query = search_var.get().strip()
            results_list.delete(0, tk.END)
            
            if not query or not self.db:
                status_label.config(text="Type to search...")
                return
            
            results = self.db.search_messages(query, limit=50)
            
            if results:
                status_label.config(text=f"Found {len(results)} results")
                for r in results:
                    role = r['role'].capitalize()
                    content = r['content'][:80].replace('\n', ' ')
                    results_list.insert(tk.END, f"[{role}] {content}...")
            else:
                status_label.config(text="No results found")
        
        search_var.trace_add("write", do_search)
        search_entry.bind("<Return>", do_search)
        
        tk.Button(dialog, text="Close", command=dialog.destroy,
                 bg=c["bg_light"], fg=c["text"], relief="flat",
                 font=("Segoe UI", 10), cursor="hand2").pack(pady=10)

    # ── SESSION MANAGEMENT ──
    def _load_or_create_session(self):
        """Load active session or create a new one."""
        if not self.db:
            return
        
        # Try to load active session
        session = self.db.get_active_session()
        
        if session:
            self.current_session_id = session['id']
            self.session_label.config(text=f"📝 {session['name'][:30]}")
            self._tool_log(f"📂 Loaded session: {session['name']}")
            
            # Load previous messages into chat (optional - for continuity)
            # self._load_session_messages(session['id'])
        else:
            # Create new session
            self.current_session_id = self.db.create_session(
                working_directory=self.working_directory,
                model_config=self.settings_panel.get_model_config()
            )
            self.session_label.config(text="📝 New Session")
            self._tool_log("📝 Created new session")
        
        # Load preferences
        self._load_preferences()

    def _load_preferences(self):
        """Load user preferences from database."""
        if not self.db:
            return
        
        # Sidebar visibility
        sidebar_visible = self.db.get_setting("sidebar_visible", True)
        if not sidebar_visible:
            self._toggle_sidebar()
        
        # Sidebar width
        sidebar_width = self.db.get_setting("sidebar_width", 320)
        self.sidebar_frame.config(width=sidebar_width)

    def _show_session_menu(self, event):
        """Show session management menu."""
        c = self.colors
        menu = tk.Menu(self.root, tearoff=0, bg=c["bg_light"], fg=c["text"],
                      activebackground=c["accent"], activeforeground=c["bg_dark"],
                      font=("Segoe UI", 10))
        
        menu.add_command(label="📝 New Session", command=self._new_session)
        menu.add_command(label="✏️ Rename Session", command=self._rename_session)
        menu.add_separator()
        
        # Add recent sessions
        if self.db:
            sessions = self.db.get_all_sessions(limit=10)
            if sessions:
                menu.add_command(label="─── Recent Sessions ───", state="disabled")
                for session in sessions:
                    name = session['name'][:30]
                    msg_count = session.get('message_count', 0)
                    label = f"  {name} ({msg_count} msgs)"
                    menu.add_command(
                        label=label,
                        command=lambda sid=session['id']: self._switch_session(sid)
                    )
        
        menu.add_separator()
        menu.add_command(label="🗑️ Delete Session", command=self._delete_session)
        
        menu.tk_popup(event.x_root, event.y_root)

    def _new_session(self):
        """Create a new session."""
        if not self.db:
            return
        
        # Clear current chat
        self.agent_core.clear_messages()
        self.chat_panel.clear_chat()
        self._reset_token_usage()

        # Create new session
        self.current_session_id = self.db.create_session(
            working_directory=self.working_directory,
            model_config=self.settings_panel.get_model_config()
        )
        self.session_label.config(text="📝 New Session")
        self._tool_log("📝 Created new session")

    def _rename_session(self):
        """Rename current session."""
        if not self.db or not self.current_session_id:
            return
        
        session = self.db.get_session(self.current_session_id)
        current_name = session['name'] if session else "Session"
        
        new_name = simpledialog.askstring(
            "Rename Session",
            "Enter new session name:",
            initialvalue=current_name,
            parent=self.root
        )
        
        if new_name:
            self.db.rename_session(self.current_session_id, new_name)
            self.session_label.config(text=f"📝 {new_name[:30]}")
            self._tool_log(f"✏️ Session renamed to: {new_name}")

    def _switch_session(self, session_id: int):
        """Switch to a different session."""
        if not self.db:
            return
        
        # Clear current chat
        self.agent_core.clear_messages()
        self.chat_panel.clear_chat()
        self._reset_token_usage()

        # Set new active session
        self.db.set_active_session(session_id)
        self.current_session_id = session_id
        
        session = self.db.get_session(session_id)
        if session:
            self.session_label.config(text=f"📝 {session['name'][:30]}")
            self._tool_log(f"📂 Switched to session: {session['name']}")

    def _delete_session(self):
        """Delete current session."""
        if not self.db or not self.current_session_id:
            return
        
        if messagebox.askyesno("Delete Session", "Are you sure you want to delete this session?"):
            self.db.delete_session(self.current_session_id)
            self._tool_log("🗑️ Session deleted")
            self._new_session()

    def _show_stats(self):
        """Show database statistics."""
        if not self.db:
            messagebox.showinfo("Stats", "Database not connected")
            return
        
        stats = self.db.get_stats()
        tool_stats = self.db.get_tool_usage_stats()
        
        c = self.colors
        dialog = tk.Toplevel(self.root)
        dialog.title("📊 Statistics")
        dialog.geometry("400x350")
        dialog.configure(bg=c["bg_dark"])
        dialog.transient(self.root)
        
        # Center dialog
        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 200
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 175
        dialog.geometry(f"+{x}+{y}")
        
        tk.Label(dialog, text="📊 Database Statistics", font=("Segoe UI", 14, "bold"),
                bg=c["bg_dark"], fg=c["accent"]).pack(pady=(20, 15))
        
        stats_text = f"""
        📝 Total Sessions: {stats['total_sessions']}
        💬 Total Messages: {stats['total_messages']}
        🔧 Total Tool Calls: {stats['total_tool_calls']}
        🔖 Total Bookmarks: {stats['total_bookmarks']}
        
        📁 Database: {stats['database_path']}
        """
        
        tk.Label(dialog, text=stats_text, font=("Consolas", 10),
                bg=c["bg_dark"], fg=c["text"], justify="left").pack(padx=20, pady=10)
        
        if tool_stats:
            tk.Label(dialog, text="🔧 Top Tools Used:", font=("Segoe UI", 11, "bold"),
                    bg=c["bg_dark"], fg=c["accent"]).pack(anchor="w", padx=20, pady=(10, 5))
            
            for ts in tool_stats[:5]:
                tool_text = f"  • {ts['tool_name']}: {ts['count']} calls"
                tk.Label(dialog, text=tool_text, font=("Consolas", 9),
                        bg=c["bg_dark"], fg=c["text_dim"]).pack(anchor="w", padx=20)
        
        tk.Button(dialog, text="Close", command=dialog.destroy,
                 bg=c["accent"], fg=c["bg_dark"], relief="flat",
                 font=("Segoe UI", 10, "bold"), cursor="hand2").pack(pady=20)

    # ── BRANDING ──
    def _set_window_icon(self):
        """Set the window/taskbar icon.

        Prefers a real asset (assets/icon.png or icon.ico next to the app) so a
        logo can be dropped in for selling; otherwise draws a simple branded mark.
        """
        try:
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            for name in ("assets/icon.png", "icon.png"):
                png = os.path.join(here, name)
                if os.path.exists(png):
                    self._icon_img = tk.PhotoImage(file=png)
                    self.root.iconphoto(True, self._icon_img)
                    return
            ico = os.path.join(here, "assets", "icon.ico")
            if os.path.exists(ico):
                self.root.iconbitmap(ico)
                return
            # Fallback: draw a small accent "robot" mark programmatically
            self._icon_img = self._generate_icon()
            self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass  # Icon is cosmetic — never block startup

    def _generate_icon(self):
        """Build a simple 32x32 branded icon (accent robot face) as a PhotoImage."""
        size = 32
        accent = self.colors["accent"]
        dark = self.colors["bg_dark"]
        img = tk.PhotoImage(width=size, height=size)
        # Rounded-ish accent body with a dark face and two eyes
        for y in range(size):
            for x in range(size):
                border = 3
                rounded_corner = (x < border + 2 and y < border + 2)
                if border <= x < size - border and border <= y < size - border and not rounded_corner:
                    color = accent
                    # Face panel
                    if 9 <= x < 23 and 11 <= y < 22:
                        color = dark
                    # Eyes
                    if y in (14, 15, 16) and x in (12, 13, 19, 20):
                        color = accent
                    img.put(color, (x, y))
        return img

    def _show_about(self):
        """Show the About / version dialog."""
        c = self.colors
        dialog = tk.Toplevel(self.root)
        dialog.title(f"About {APP_NAME}")
        dialog.geometry("420x320")
        dialog.configure(bg=c["bg_dark"])
        dialog.transient(self.root)
        dialog.resizable(False, False)

        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 210
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 160
        dialog.geometry(f"+{x}+{y}")

        tk.Label(dialog, text="🤖", font=("Segoe UI", 40),
                bg=c["bg_dark"], fg=c["accent"]).pack(pady=(24, 4))
        tk.Label(dialog, text=APP_NAME, font=("Segoe UI", 16, "bold"),
                bg=c["bg_dark"], fg=c["text_bright"]).pack()
        tk.Label(dialog, text=f"Version {APP_VERSION}", font=("Segoe UI", 9),
                bg=c["bg_dark"], fg=c["text_dim"]).pack(pady=(2, 12))
        tk.Label(dialog, text=APP_TAGLINE, font=("Segoe UI", 10), wraplength=360,
                justify="center", bg=c["bg_dark"], fg=c["text"]).pack(padx=20)

        tk.Frame(dialog, bg=c["border"], height=1).pack(fill="x", padx=30, pady=16)

        tk.Label(dialog, text="Powered by Anthropic Claude  •  Built with Python + Tkinter",
                font=("Segoe UI", 8), bg=c["bg_dark"], fg=c["text_dim"]).pack()

        tk.Button(dialog, text="Close", command=dialog.destroy,
                 bg=c["accent"], fg=c["bg_dark"], relief="flat",
                 font=("Segoe UI", 10, "bold"), cursor="hand2", width=12).pack(pady=18)

    # ── THEMING ──
    def _show_theme_menu(self):
        """Popup menu for choosing a theme or accent colour."""
        c = self.colors
        menu = tk.Menu(self.root, tearoff=0, bg=c["bg_light"], fg=c["text"],
                      activebackground=c["accent"], activeforeground=c["bg_dark"],
                      font=("Segoe UI", 10))
        current = self.styles.theme_name
        menu.add_command(label=f"{'● ' if current == 'Dark' else '   '}🌙  Dark Theme",
                        command=lambda: self._apply_theme("Dark"))
        menu.add_command(label=f"{'● ' if current == 'Light' else '   '}☀️  Light Theme",
                        command=lambda: self._apply_theme("Light"))
        menu.add_separator()
        menu.add_command(label="🎨  Accent Colour…", command=self._pick_accent)

        x = self.theme_btn.winfo_rootx()
        y = self.theme_btn.winfo_rooty() + self.theme_btn.winfo_height()
        menu.tk_popup(x, y)

    def _pick_accent(self):
        """Let the user pick a custom accent colour and apply it live."""
        chosen = colorchooser.askcolor(color=self.colors.get("accent"),
                                       title="Choose accent colour", parent=self.root)
        if chosen and chosen[1]:
            self._apply_theme(self.styles.theme_name, accent=chosen[1])

    def _apply_theme(self, theme_name=None, accent=None):
        """Switch theme/accent live by remapping every widget's colours."""
        if theme_name is None:
            theme_name = self.styles.theme_name
        new = AppStyles.build_palette(theme_name, accent)

        # Map every old colour value to its new counterpart (by semantic key)
        old = dict(self.colors)
        cmap = {}
        for key, value in old.items():
            if key in new and new[key] != value:
                cmap[value] = new[key]

        # Recolour all existing widgets, then update the shared palette in place
        self._retheme_widget(self.root, cmap)
        self.colors.clear()
        self.colors.update(new)

        # Refresh ttk styles + text-tag colours that aren't plain widget options
        self.styles.theme_name = theme_name
        self.styles.setup_styles()
        self.chat_panel.refresh_tags()
        self.tool_log_panel.refresh_tags()

        # Persist preference
        if self.db:
            self.db.set_setting("theme", theme_name)
            self.db.set_setting("accent", accent or "")
        self._tool_log(f"🎨 Theme set to {theme_name}" + (f" · accent {accent}" if accent else ""))

    def _retheme_widget(self, widget, cmap):
        """Recursively swap any of a widget's colours that appear in the colour map."""
        color_options = (
            "background", "foreground", "activebackground", "activeforeground",
            "selectbackground", "selectforeground", "insertbackground",
            "highlightbackground", "highlightcolor", "troughcolor", "disabledforeground",
        )
        for opt in color_options:
            try:
                current = str(widget.cget(opt))
            except (tk.TclError, AttributeError):
                continue
            if current in cmap:
                try:
                    widget.configure(**{opt: cmap[current]})
                except tk.TclError:
                    pass
        for child in widget.winfo_children():
            self._retheme_widget(child, cmap)

    # ── AUTO-LOAD CREDENTIALS ──
    def _load_env_credentials(self):
        """Load API credentials from .env file into the settings panel."""
        api_key = get_api_key()
        endpoint = get_endpoint()
        
        if api_key:
            self.settings_panel.api_key_var.set(api_key)
            self._tool_log("🔑 Loaded API key from .env")
        if endpoint:
            self.settings_panel.endpoint_var.set(endpoint)
            self._tool_log(f"🌐 Loaded endpoint from .env: {endpoint}")

    # ── TERMINAL PERMISSION DIALOG ──
    def _request_terminal_permission(self, command: str, description: str) -> bool:
        """Request permission to run a command.

        This is invoked from the agent worker thread, but Tkinter is not
        thread-safe — so we marshal the dialog onto the main thread and block
        the worker until the user responds.
        """
        result = {"approved": False}
        done = threading.Event()
        self._enqueue(self._show_permission_dialog, command, description, result, done)
        done.wait()  # Block the worker thread until the main thread answers
        return result["approved"]

    def _show_permission_dialog(self, command: str, description: str,
                                result: dict, done: threading.Event):
        """Run the permission dialog on the main thread, always releasing the worker."""
        try:
            result["approved"] = self._build_permission_dialog(command, description)
        finally:
            # Guarantee the waiting worker thread is released, even on error
            done.set()

    def _build_permission_dialog(self, command: str, description: str) -> bool:
        """Build and show the permission dialog; returns True if approved."""
        approved = [False]  # Use list to allow modification in nested function

        dialog = tk.Toplevel(self.root)
        dialog.title("🔒 Terminal Command Permission")
        dialog.geometry("550x280")
        dialog.configure(bg=self.colors["bg_dark"])
        dialog.transient(self.root)
        dialog.grab_set()
        
        # Center the dialog
        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 275
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 140
        dialog.geometry(f"+{x}+{y}")
        
        c = self.colors
        
        # Header
        tk.Label(dialog, text="🤖 AI wants to run a terminal command",
                font=("Segoe UI", 12, "bold"), bg=c["bg_dark"], fg=c["accent"]
        ).pack(pady=(20, 10))
        
        # Description
        tk.Label(dialog, text=f"Action: {description}",
                font=("Segoe UI", 10), bg=c["bg_dark"], fg=c["text"]
        ).pack(pady=(0, 10))
        
        # Command display
        cmd_frame = tk.Frame(dialog, bg=c["bg_light"], padx=15, pady=10)
        cmd_frame.pack(fill="x", padx=20, pady=10)
        
        tk.Label(cmd_frame, text="Command:", font=("Segoe UI", 9, "bold"),
                bg=c["bg_light"], fg=c["text_dim"]).pack(anchor="w")
        
        cmd_text = tk.Text(cmd_frame, height=2, wrap="word", font=("Consolas", 10),
                          bg=c["bg_dark"], fg=c["warning"], relief="flat",
                          padx=10, pady=5)
        cmd_text.insert("1.0", command)
        cmd_text.config(state="disabled")
        cmd_text.pack(fill="x", pady=(5, 0))
        
        # Buttons
        btn_frame = tk.Frame(dialog, bg=c["bg_dark"])
        btn_frame.pack(pady=20)
        
        def approve():
            approved[0] = True
            dialog.destroy()

        def reject():
            approved[0] = False
            dialog.destroy()

        tk.Button(btn_frame, text="✅ Allow", font=("Segoe UI", 11, "bold"),
                 bg=c["success"], fg=c["bg_dark"], width=12, relief="flat",
                 cursor="hand2", command=approve).pack(side="left", padx=10)

        tk.Button(btn_frame, text="❌ Deny", font=("Segoe UI", 11, "bold"),
                 bg=c["error"], fg=c["bg_dark"], width=12, relief="flat",
                 cursor="hand2", command=reject).pack(side="left", padx=10)

        # Auto-approve checkbox
        auto_var = tk.BooleanVar()
        tk.Checkbutton(dialog, text="Auto-approve future commands in this session",
                      variable=auto_var, font=("Segoe UI", 9),
                      bg=c["bg_dark"], fg=c["text_dim"], selectcolor=c["bg_light"],
                      activebackground=c["bg_dark"], activeforeground=c["text"]
        ).pack(pady=(0, 10))

        # Handle dialog close
        dialog.protocol("WM_DELETE_WINDOW", reject)

        # Wait for user response (nested event loop on the main thread)
        dialog.wait_window()

        # Update auto-approve setting if checked
        if auto_var.get() and approved[0]:
            self.tool_executor.set_auto_approve(True)

        return approved[0]

    # ── FILE CHANGE DIFF PREVIEW ──
    def _request_file_permission(self, path: str, old: str, new: str, action: str) -> bool:
        """Request approval for a file change (called from the worker thread)."""
        result = {"approved": False}
        done = threading.Event()
        self._enqueue(self._show_diff_dialog, path, old, new, action, result, done)
        done.wait()
        return result["approved"]

    def _show_diff_dialog(self, path, old, new, action, result, done):
        """Run the diff-approval dialog on the main thread, always releasing the worker."""
        try:
            result["approved"] = self._build_diff_dialog(path, old, new, action)
        finally:
            done.set()

    def _build_diff_dialog(self, path, old, new, action) -> bool:
        """Show a red/green diff of a pending file change; return True if approved."""
        c = self.colors
        approved = [False]

        dialog = tk.Toplevel(self.root)
        dialog.title(f"🔍 Review File Change — {action}")
        dialog.geometry("760x560")
        dialog.configure(bg=c["bg_dark"])
        dialog.transient(self.root)
        dialog.grab_set()

        dialog.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 380
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 280
        dialog.geometry(f"+{x}+{y}")

        # Header
        tk.Label(dialog, text=f"🤖 AI wants to {action.lower()} a file",
                font=("Segoe UI", 12, "bold"), bg=c["bg_dark"], fg=c["accent"]
                ).pack(pady=(16, 2))
        tk.Label(dialog, text=path, font=("Consolas", 9),
                bg=c["bg_dark"], fg=c["text_dim"], wraplength=720
                ).pack(pady=(0, 8))

        # Summary of additions / removals
        old_lines = old.splitlines()
        new_lines = new.splitlines()
        diff = list(difflib.unified_diff(old_lines, new_lines, lineterm="", n=3))
        adds = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
        dels = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
        tk.Label(dialog, text=f"  ＋{adds} added    －{dels} removed",
                font=("Segoe UI", 9, "bold"), bg=c["bg_dark"], fg=c["text"]
                ).pack(pady=(0, 6))

        # Diff view
        diff_frame = tk.Frame(dialog, bg=c["border"])
        diff_frame.pack(fill="both", expand=True, padx=16, pady=4)

        diff_text = tk.Text(diff_frame, wrap="none", bg="#0d1117", fg=c["text"],
                           font=("Consolas", 9), relief="flat", padx=10, pady=8,
                           selectbackground="#264f78", selectforeground="#ffffff")
        vsb = tk.Scrollbar(diff_frame, command=diff_text.yview)
        hsb = tk.Scrollbar(diff_frame, orient="horizontal", command=diff_text.xview)
        diff_text.config(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        vsb.pack(side="right", fill="y")
        hsb.pack(side="bottom", fill="x")
        diff_text.pack(side="left", fill="both", expand=True, padx=1, pady=1)

        diff_text.tag_configure("add", background="#0f2916", foreground="#56d364")
        diff_text.tag_configure("del", background="#3a0d0d", foreground="#f85149")
        diff_text.tag_configure("hunk", foreground="#58a6ff")
        diff_text.tag_configure("meta", foreground="#8b949e")

        if diff:
            for line in diff:
                if line.startswith("+++") or line.startswith("---"):
                    tag = "meta"
                elif line.startswith("@@"):
                    tag = "hunk"
                elif line.startswith("+"):
                    tag = "add"
                elif line.startswith("-"):
                    tag = "del"
                else:
                    tag = None
                diff_text.insert("end", line + "\n", tag)
        else:
            diff_text.insert("end", "(No textual changes — file content is identical.)", "meta")
        diff_text.config(state="disabled")

        # Buttons
        btn_frame = tk.Frame(dialog, bg=c["bg_dark"])
        btn_frame.pack(pady=12)

        def approve():
            approved[0] = True
            dialog.destroy()

        def reject():
            approved[0] = False
            dialog.destroy()

        tk.Button(btn_frame, text="✅ Apply Change", font=("Segoe UI", 11, "bold"),
                 bg=c["success"], fg=c["bg_dark"], width=16, relief="flat",
                 cursor="hand2", command=approve).pack(side="left", padx=10)
        tk.Button(btn_frame, text="❌ Reject", font=("Segoe UI", 11, "bold"),
                 bg=c["error"], fg=c["bg_dark"], width=14, relief="flat",
                 cursor="hand2", command=reject).pack(side="left", padx=10)

        auto_var = tk.BooleanVar()
        tk.Checkbutton(dialog, text="Auto-approve file changes for this session",
                      variable=auto_var, font=("Segoe UI", 9),
                      bg=c["bg_dark"], fg=c["text_dim"], selectcolor=c["bg_light"],
                      activebackground=c["bg_dark"], activeforeground=c["text"]
                      ).pack(pady=(0, 10))

        dialog.protocol("WM_DELETE_WINDOW", reject)
        dialog.wait_window()

        if auto_var.get() and approved[0]:
            self.tool_executor.set_auto_approve_files(True)

        return approved[0]

    # ── QUEUE POLLING (thread-safe UI updates) ──
    def _poll_queue(self):
        while not self.msg_queue.empty():
            action, args = self.msg_queue.get_nowait()
            try:
                action(*args)
            except Exception as e:
                print(f"[queue] action {getattr(action, '__name__', action)} failed: {e}")
        self.root.after(50, self._poll_queue)

    def _enqueue(self, action, *args):
        self.msg_queue.put((action, args))

    # ── CONNECTION ──
    def _connect(self):
        api_key = self.settings_panel.get_api_key()
        if not api_key:
            messagebox.showwarning("Missing API Key", "Please enter your API key.")
            return

        endpoint = self.settings_panel.get_endpoint()
        try:
            kwargs = {"api_key": api_key}
            if endpoint:
                kwargs["base_url"] = endpoint
            self.client = anthropic.Anthropic(**kwargs)
            self.agent_core.client = self.client
            
            self.status_label.config(text="● Connected", fg=self.colors["success"])
            self._tool_log("✅ Connected to Anthropic API")
            
            model_config = self.settings_panel.get_model_config()
            self.chat_panel.append_message("system", 
                f"🟢 Connected successfully! You can now start chatting.\n"
                f"   Model: {model_config['model']}\n"
                f"   Working Dir: {self.working_directory}")
        except Exception as e:
            self.status_label.config(text="● Error", fg=self.colors["error"])
            messagebox.showerror("Connection Error", str(e))

    # ── DIRECTORY ──
    def _change_directory(self):
        d = filedialog.askdirectory(initialdir=self.working_directory)
        if d:
            self.working_directory = d
            os.chdir(d)
            # Keep the tool sandbox in sync so file tools can reach the new workspace
            self.tool_executor.sandbox_root = d
            self.dir_label.config(text=f"📁 {d}")
            self._tool_log(f"📁 Changed working directory to: {d}")

    # ── CHAT I/O ──
    def _send_message(self, text):
        if self.agent_core.is_processing:
            return
        if not self.client:
            messagebox.showwarning("Not Connected", "Please connect to the API first.")
            return

        self.chat_panel.append_message("user", text)
        self.agent_core.add_user_message(text)
        
        # Save message to database
        if self.db and self.current_session_id:
            self.db.add_message(self.current_session_id, "user", text, "text")

        self.chat_panel.set_processing_state(True)
        self.chat_panel.append_message("system", "⏳ Thinking...")

        model_config = self.settings_panel.get_model_config()

        self.agent_core.process_async(
            model=model_config["model"],
            max_tokens=model_config["max_tokens"],
            temperature=model_config["temperature"],
            on_text_callback=lambda text: self._enqueue(self._handle_assistant_message, text),
            on_tool_call_callback=self._on_tool_call,
            on_tool_result_callback=lambda name, inp, result, ms: self._enqueue(self._on_tool_result, name, inp, result, ms),
            on_error_callback=lambda error: self._enqueue(self.chat_panel.append_message, "error", f"❌ Error: {error}"),
            on_complete_callback=lambda: self._enqueue(self._finish_processing),
            on_usage_callback=lambda i, o: self._enqueue(self._update_token_usage, i, o),
        )

    def _handle_assistant_message(self, text):
        """Handle assistant message and save to database."""
        self.chat_panel.append_message("assistant", text)
        # Save to database
        if self.db and self.current_session_id:
            self.db.add_message(self.current_session_id, "assistant", text, "text")

    # Friendly one-line summaries for each tool call
    _TOOL_LABELS = {
        "read_file": ("📖", "Reading", "path"),
        "write_file": ("✍️", "Writing", "path"),
        "edit_file": ("✏️", "Editing", "path"),
        "list_directory": ("📂", "Listing", "path"),
        "create_directory": ("📁", "Creating folder", "path"),
        "delete_path": ("🗑️", "Deleting", "path"),
        "move_path": ("📦", "Moving", "source"),
        "run_terminal_command": ("💻", "Running", "command"),
        "search_files": ("🔍", "Searching files", "pattern"),
        "search_in_files": ("🔎", "Searching in files", "query"),
        "get_file_info": ("ℹ️", "Inspecting", "path"),
        "run_python_and_fix": ("🐍", "Running Python", "script_path"),
        "analyze_error": ("🩺", "Analyzing error", "error_text"),
        "web_search": ("🌐", "Web search", "query"),
        "fetch_webpage": ("📄", "Fetching", "url"),
    }

    def _on_tool_call(self, tool_name, tool_input):
        """Render a compact, collapsible tool-call card in the chat."""
        icon, verb, key = self._TOOL_LABELS.get(tool_name, ("🔧", "Using tool", None))
        target = ""
        if key and isinstance(tool_input, dict) and tool_input.get(key) is not None:
            target = str(tool_input[key])
            if len(target) > 70:
                target = target[:67] + "..."

        title = f"{verb}: {target}" if target else f"{verb} ({tool_name})"

        details = json.dumps(tool_input, indent=2, ensure_ascii=False)
        if len(details) > 800:
            details = details[:800] + "\n..."

        self._enqueue(self.chat_panel.begin_tool_call, icon, title, details)

    def _on_tool_result(self, tool_name, tool_input, result, duration_ms=0):
        result_display = result
        if len(result_display) > 2000:
            result_display = result_display[:2000] + "\n... (truncated)"
        if duration_ms:
            result_display += f"\n⏱ {duration_ms} ms"
        self.chat_panel.end_tool_call(result_display)

        # Record tool usage so the Statistics dialog has real data
        if self.db and self.current_session_id:
            success = not str(result).lower().startswith(("error", "permission error"))
            try:
                self.db.log_tool_usage(
                    self.current_session_id, tool_name,
                    input_data=tool_input, output_data=str(result)[:1000],
                    success=success, execution_time_ms=duration_ms,
                )
            except Exception:
                pass  # Never let analytics logging break the chat flow

    def _update_token_usage(self, input_tokens, output_tokens):
        """Accumulate and display token usage in the top bar."""
        self.tokens_in += int(input_tokens or 0)
        self.tokens_out += int(output_tokens or 0)
        self.token_label.config(text=f"🎟 ↑{self.tokens_in:,} ↓{self.tokens_out:,}")

    def _stop_processing(self):
        self.agent_core.stop_processing()
        self.chat_panel.set_processing_state(False)
        self.chat_panel._remove_thinking_indicator()
        self.chat_panel.append_message("system", "⏹ Processing stopped by user.")

    def _finish_processing(self):
        self.chat_panel.set_processing_state(False)
        # Clear any lingering "Thinking..." indicator (e.g. tool-only turns)
        self.chat_panel._remove_thinking_indicator()

    # ── TOOL LOG ──
    def _tool_log(self, message):
        self._enqueue(self.tool_log_panel.log, message)

    # ── ACTIONS ──
    def _reset_token_usage(self):
        """Reset the accumulated token counter and its display."""
        self.tokens_in = 0
        self.tokens_out = 0
        self.token_label.config(text="🎟 ↑0 ↓0")

    def _clear_conversation(self):
        if messagebox.askyesno("Clear Conversation", "Are you sure? This will reset the entire conversation."):
            self.agent_core.clear_messages()
            self.chat_panel.clear_chat()
            self._reset_token_usage()
            self._tool_log("🗑️ Conversation cleared")

    def _export_conversation(self):
        filepath = filedialog.asksaveasfilename(
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("Text", "*.txt"), ("All Files", "*.*")]
        )
        if filepath:
            try:
                export_data = []
                for msg in self.agent_core.get_messages():
                    export_msg = {"role": msg["role"]}
                    content = msg["content"]
                    if isinstance(content, list):
                        serialized = []
                        for item in content:
                            if hasattr(item, '__dict__'):
                                serialized.append({"type": getattr(item, 'type', 'unknown'),
                                                 "text": getattr(item, 'text', str(item))})
                            else:
                                serialized.append(item)
                        export_msg["content"] = serialized
                    else:
                        export_msg["content"] = str(content)
                    export_data.append(export_msg)

                with open(filepath, "w", encoding="utf-8") as f:
                    json.dump(export_data, f, indent=2, default=str, ensure_ascii=False)
                self._tool_log(f"💾 Conversation exported to {filepath}")
            except Exception as e:
                messagebox.showerror("Export Error", str(e))
